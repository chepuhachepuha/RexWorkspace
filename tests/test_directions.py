import time
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QMessageBox, QTextEdit

from rex_workspace.app import MainWindow, MugLayoutPage, PrintLayoutPage, create_application
from rex_workspace.print_layout import PrintPreferencesStore
from rex_workspace.directions import Direction, ShopDestination
from rex_workspace.directions_settings import DirectionDialog
from rex_workspace.file_operations import RouteConflictError
from rex_workspace.mug_layout_settings import MugLayoutPreferencesStore, MugLayoutPresetStore
from rex_workspace.parsing import ParsedArticle, ParsedDelivery
from rex_workspace.resizer import config_manager, database
from rex_workspace.workflow import WorkflowRepository, WorkflowStage
from rex_workspace.workflow_service import WorkflowCoordinator
from rex_workspace.workspace_settings import WorkspaceSettings, load_workspace_settings, save_workspace_settings


class DirectionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_application(["rex-directions-test"])

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.rules = (
            Direction("mugs", "Кружки", category="Кружки", resize=True, layout="mug", final_folder="Кружки"),
            Direction("bags", "Пакеты", category="Пакеты", final_folder="Готовые пакеты"),
            Direction("shop", "Без ресайза", shop="Магазин", marketplace="WB", final_folder="Готовые принты"),
        )
        self.settings = WorkspaceSettings(str(self.root), self.rules)
        self.repository = WorkflowRepository(self.root / "workflow.db")
        self.workflow = WorkflowCoordinator(self.repository, self.settings)

    def make_job(self, *categories, shop="Магазин", marketplace="WB"):
        job = self.workflow.create_job(ParsedDelivery(
            str(self.root / "Поставка утро 25.09.pdf"), marketplace, shop,
            tuple(ParsedArticle(f"ART{index}", "M", "") for index in range(len(categories))), "Готово",
        ))
        folder = self.root / "Результаты поиска"
        folder.mkdir(exist_ok=True)
        positions = []
        for index, category in enumerate(categories):
            file = folder / f"{index + 1}. ART{index} [M].png"
            Image.new("RGBA", (100, 50), (255, 0, 0, 128)).save(file)
            positions.append({"category": category, "status": "Найден", "copied_file": str(file)})
        job.stage = WorkflowStage.ARTICLES_REVIEW
        job.articles_state = {"positions": positions}
        self.repository.save_job(job)
        return job, folder

    def legacy_manual_job(self, job, folder):
        """A saved snapshot from before the external handoff was retired."""
        accepted = self.workflow.accept_articles_folder(job.job_id, str(folder))
        bags = next(run for run in accepted.direction_runs if run.key == "bags")
        bags.stages[:0] = [WorkflowStage.MANUAL_SEND.value, WorkflowStage.MANUAL_WAIT.value]
        bags.manual_inbox = str(Path(bags.root) / "Ручная/Вход" / accepted.destination_folder_name)
        bags.manual_outbox = str(Path(bags.root) / "Ручная/Выход" / accepted.destination_folder_name)
        self.repository.save_job(accepted)
        return accepted

    def wait_for(self, predicate):
        deadline = time.monotonic() + 10
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertTrue(predicate())

    def test_folder_name_learns_words_and_disambiguates_reserved_paths(self):
        job, folder = self.make_job("Кружки")
        job.file_name = "альфарекс озон кружки 23.10 - 1.pdf"
        self.repository.save_job(job)
        self.assertEqual(self.workflow.destination_folder_name(job), "23.10 alpharex ozon krujki - 1")
        self.workflow.rename_destination_folder(job.job_id, "23.10 alpharex ozon kruzhki - 1")
        next_job, _ = self.make_job("Кружки")
        next_job.file_name = job.file_name
        self.repository.save_job(next_job)
        reopened = WorkflowCoordinator(WorkflowRepository(self.repository.path), self.settings)
        self.assertEqual(reopened.destination_folder_name(next_job), "23.10 alpharex ozon kruzhki - 1")
        preview = reopened.direction_preview(job := self.repository.get_job(job.job_id))[0]
        accepted = reopened.accept_articles_folder(job.job_id, str(folder))
        self.assertEqual(preview.final_path, accepted.direction_runs[0].final_path)
        self.assertEqual(Path(preview.final_path).name, "23.10 alpharex ozon kruzhki - 1")
        self.assertIn(next_job.job_id[:8], reopened.direction_preview(next_job)[0].final_path)
        with self.assertRaises(ValueError):
            reopened.rename_destination_folder(job.job_id, "other")
        reopened.rename_destination_folder(next_job.job_id, "23.10 custom folder")
        self.assertEqual(self.repository.folder_word_corrections(), {"кружки": "kruzhki"})

    def test_rule_order_filters_fallback_paths_and_persistence(self):
        job, _ = self.make_job(" КРУЖКИ ", "")
        self.assertEqual([run.key for run in self.workflow.direction_preview(job)], ["mugs", "shop"])
        self.workflow.settings = replace(self.settings, directions=self.rules[::-1])
        self.assertEqual([run.key for run in self.workflow.direction_preview(job)], ["mugs", "shop"])
        job.marketplace = "OZON"
        self.assertEqual([run.key for run in self.workflow.direction_preview(job)], ["mugs", "default"])
        disabled = replace(self.rules[0], enabled=False)
        self.workflow.settings = replace(self.settings, directions=(disabled,))
        self.assertEqual([run.key for run in self.workflow.direction_preview(job)], ["default"])
        path = self.root / "workspace.json"
        save_workspace_settings(self.settings, path)
        self.assertEqual(load_workspace_settings(path), self.settings)
        with self.assertRaises(ValueError):
            replace(self.rules[0], final_folder="../Печать").validate(self.settings.working_root)
        self.settings.working_root.mkdir()
        ready = self.settings.working_root / "!READY"
        ready.mkdir()
        (ready / "Вне рабочей").symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            replace(self.rules[0], final_folder="Вне рабочей").validate(self.settings.working_root)

    def test_direct_print_sheets_use_configured_ready_subfolder_and_stop_after_confirmation(self):
        rule = Direction("prints", "Принты", layout="print", final_folder="Общие/Одежда",
                         shop_destinations=(
                             ShopDestination(("Магазин",), "Озон", ("OZON",)),
                             ShopDestination(("Магазин",), "ВБ/Никита/!РУЧНАЯ", ("WB",)),
                         ))
        self.workflow.settings = replace(self.settings, directions=(rule,))
        dialog = DirectionDialog(rule, self.settings.working_root, ((), {}, ("WB", "OZON")))
        self.addCleanup(dialog.close)
        dialog.show()
        self.assertEqual(dialog.stage_picker.stages, ("print",))
        self.assertTrue(dialog.final_folder.isVisible())
        self.assertEqual(dialog.loose_files.currentText(), "Подпапка !РУЧНАЯ")
        self.assertIn("!РУЧНАЯ", dialog.local_path.text())
        dialog.accept()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        jobs = []
        root = self.settings.working_root / "!READY"
        for platform, parent in (("WB", "ВБ/Никита"), ("OZON", "Озон"), ("", "Общие/Одежда")):
            job, folder = self.make_job("Футболки", marketplace=platform or "PDF")
            if platform:
                job.articles_state.update(trigu_number="123", trigu_marketplace=platform.lower())
            job.destination_folder_name = "prints"
            self.repository.save_job(job)
            accepted = self.workflow.accept_articles_folder(job.job_id, str(folder))
            run, = accepted.direction_runs
            self.assertEqual(run.stage, WorkflowStage.PRINT_LAYOUT_REVIEW)
            target = root / parent / "!РУЧНАЯ"
            self.assertEqual(Path(run.final_path), target)
            jobs.append((job.job_id, run, target))
        self.assertFalse(root.exists())
        page = PrintLayoutPage(MugLayoutPresetStore(self.root / "presets.json"),
                               preferences_store=PrintPreferencesStore(self.root / "print.json"),
                               workflow=self.workflow)
        self.addCleanup(page.close)
        page.show()
        self.wait_for(lambda: len(page.groups) == 3 and all(g.result for g in page.groups))
        self.assertFalse(self.workflow.directions_for(WorkflowStage.MUG_LAYOUT_REVIEW))
        self.enterContext(patch.object(QMessageBox, "information"))
        errors = self.enterContext(patch.object(QMessageBox, "critical"))
        warnings = self.enterContext(patch.object(QMessageBox, "warning"))
        for (job_id, run, target), fmt in zip(jobs, ("PNG", "PDF", "TIFF")):
            page.select_direction(job_id, run.key)
            self.assertEqual(Path(page.output_path.text()), target)
            self.assertEqual(page.current_group().paths, run.files)
            page.print_list.selectAll()
            page.remove_selected_files()
            self.assertEqual(page.current_group().paths, run.files)
            page.export_format.setCurrentText(fmt)
            page.export_button.click()
            self.wait_for(lambda: page.confirm_workflow_button.isEnabled() or errors.called or warnings.called)
            errors.assert_not_called()
            warnings.assert_not_called()
            output, = target.glob(f"prints_001_w_*m_h_*m.{fmt.lower()}")
            self.assertEqual(list(self.repository.get_job(job_id).direction_runs[0].tool_outputs), [str(output)])
            page.confirm_workflow_button.click()
            saved = self.repository.get_job(job_id)
            self.assertEqual(saved.stage, WorkflowStage.COMPLETED)
            self.assertEqual(saved.direction_runs[0].files, [str(output)])
        self.assertFalse(page.groups)
        self.assertFalse((self.settings.working_root / "!РУЧНАЯ").exists())

    def test_inline_stage_chain_passes_resized_prints_to_auto_layout_and_ready(self):
        job, folder = self.make_job("Футболки")
        self.enterContext(patch.object(config_manager, "CONFIG_PATH", self.root / "resizer.json"))
        self.enterContext(patch.object(database, "DB_PATH", self.root / "resizer.db"))
        self.enterContext(patch("rex_workspace.app.PrintPreferencesStore",
                                return_value=PrintPreferencesStore(self.root / "print.json")))
        self.enterContext(patch("rex_workspace.app.APP_DIR", self.root))
        path = self.root / "workspace.json"
        self.enterContext(patch("rex_workspace.app.save_workspace_settings", lambda value: save_workspace_settings(value, path)))
        self.enterContext(patch.object(QMessageBox, "information"))
        warning = self.enterContext(patch.object(QMessageBox, "warning"))
        critical = self.enterContext(patch.object(QMessageBox, "critical"))
        window = MainWindow(
            self.repository, self.settings, MugLayoutPresetStore(self.root / "presets.json"),
            MugLayoutPreferencesStore(self.root / "canvas.json"),
        )
        self.addCleanup(window.close)
        window.resize(1040, 680)
        window.show()
        window.sidebar.buttons[6].click()
        board = window.settings_page.directions_settings
        window.settings_page.tabs.setCurrentWidget(board)
        line = board.lines[-1]
        line.steps["stages"].click()
        picker = line.editor.stage_picker
        for tool in ("resize", "print"):
            QTest.mouseClick(picker.add_buttons[tool], Qt.MouseButton.LeftButton)
        board.save.click()
        self.assertEqual(load_workspace_settings(path).directions[-1].processing_stages, ("resize", "print"))
        accepted = window.workflow.accept_articles_folder(job.job_id, str(folder))
        run, = accepted.direction_runs
        self.assertEqual(run.stages, ["resizer_review", "print_layout_review", "final_review"])
        window._open_workflow_stage(run.stage.value, job.job_id, run.key)
        resizer = window.resizer_page
        resizer.table.item(0, 6).setText("2.54")
        resizer.process_current.click()
        self.wait_for(resizer.confirm_workflow.isEnabled)
        self.assertFalse(window.workflow.directions_for(WorkflowStage.PRINT_LAYOUT_REVIEW))
        resizer.confirm_workflow.click()
        window._open_workflow_stage(WorkflowStage.PRINT_LAYOUT_REVIEW.value, job.job_id, run.key)
        page = window.print_layout_page
        self.wait_for(page.export_button.isEnabled)
        with Image.open(page.paths[0]) as image:
            self.assertEqual(image.width, 300)
        page.export_format.setCurrentText("PNG")
        page.export_button.click()
        self.wait_for(lambda: page.confirm_workflow_button.isEnabled() or warning.called or critical.called)
        warning.assert_not_called()
        critical.assert_not_called()
        page.confirm_workflow_button.click()
        self.assertFalse(Path(run.final_path).exists())
        window._open_workflow_stage(WorkflowStage.FINAL_REVIEW.value, job.job_id, run.key)
        window.final_processing_page.confirm_batch()
        done = self.repository.get_job(job.job_id)
        self.assertEqual(done.stage, WorkflowStage.COMPLETED)
        result, = Path(run.final_path).glob("*.png")
        self.assertEqual(done.direction_runs[0].files, [str(result)])
        self.assertIn("_001_w_", result.name)

    def test_print_route_after_resize_and_protection_of_output_path(self):
        rule = Direction("prints", "Принты", layout="print", resize=True, final_folder="Озон")
        self.workflow.settings = replace(self.settings, directions=(rule,))
        job, folder = self.make_job("Футболки")
        job.articles_state.update(trigu_number="123", trigu_marketplace="OZON")
        self.repository.save_job(job)
        accepted = self.workflow.accept_articles_folder(job.job_id, str(folder))
        run, = accepted.direction_runs
        self.assertFalse(self.workflow.directions_for(WorkflowStage.PRINT_LAYOUT_REVIEW))
        resized = self.workflow.tool_directory(accepted, run, WorkflowStage.RESIZER_REVIEW) / "resized.png"
        resized.parent.mkdir(parents=True)
        Image.new("RGB", (120, 80), "red").save(resized)
        self.workflow.record_tool_outputs(job.job_id, run.key, run.stage, [resized])
        self.workflow.confirm_tool(job.job_id, run.key, run.stage)
        (saved, prints), = self.workflow.directions_for(WorkflowStage.PRINT_LAYOUT_REVIEW)
        self.assertEqual(prints.files, [str(resized)])
        target = Path(prints.final_path)
        self.assertEqual(target, self.settings.working_root / "!READY/Озон/!РУЧНАЯ")
        self.workflow.settings = self.settings
        self.assertEqual(self.workflow.tool_directory(saved, prints, prints.stage), target)
        target.parent.mkdir(parents=True)
        target.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.workflow.tool_directory(saved, prints, prints.stage)

    def test_direct_sheets_validate_parent_suffix_and_legacy_confirmed_path(self):
        rule = Direction("sheets", "Листы", layout="print", final_folder="!READY/Озон/!РУЧНАЯ")
        root = self.settings.working_root
        rule.validate(root)
        for invalid in ("", ".", "..", "../Озон", str(self.root), "!READY/"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                replace(rule, final_folder=invalid).validate(root)
        self.workflow.settings = replace(self.settings, directions=(rule,))
        job, folder = self.make_job("Футболки")
        job.articles_state.update(trigu_marketplace="WB")
        self.repository.save_job(job)
        accepted = self.workflow.accept_articles_folder(job.job_id, str(folder))
        run, = accepted.direction_runs
        self.assertEqual(Path(run.final_path), root / "!READY/Озон/!РУЧНАЯ")
        old = root / "!РУЧНАЯ/WB"
        run.final_path = str(old)
        self.repository.save_job(accepted)
        loaded = self.repository.get_job(job.job_id)
        self.assertEqual(self.workflow.tool_directory(loaded, loaded.direction_runs[0], run.stage), old)
        ready = root / "!READY"
        ready.mkdir(parents=True)
        (ready / "Озон").symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            rule.validate(root)

    def test_rule_editor_automatic_layout_filters_and_paths(self):
        dialog = DirectionDialog(self.rules[1], self.settings.working_root,
                                 (("Пакеты", "Кружки", "Одежда"),
                                  {"OZON": ("Первый", "Второй", "Третий"), "WB": ("Магазин ВБ",)}, ("WB", "OZON")))
        dialog.show()
        self.assertFalse(hasattr(dialog, "manual_inbox"))
        self.assertEqual(set(dialog.stage_picker.add_buttons), {"resize", "print", "mug"})
        dialog.stage_picker.add_buttons["mug"].click()
        self.assertFalse(dialog.stage_picker.add_buttons["print"].isVisible())
        dialog.category.set_category_checked("Кружки")
        dialog.shop.set_category_checked("Первый")
        dialog.shop.set_category_checked("Второй")
        dialog.shop.set_category_checked("Магазин ВБ")
        dialog._add_shop_branch(("Первый", "Магазин ВБ"), "Озон/Мелочь")
        dialog.marketplace.set_category_checked("OZON")
        branches = dialog.shop_branches[0].shops
        for combo in (dialog.shop, branches):
            self.assertEqual({combo.itemText(i) for i in range(combo.count())}, {"Первый", "Второй", "Третий"})
        self.assertCountEqual(dialog.shop.checked_values(), ["Первый", "Второй"])
        self.assertEqual(branches.checked_values(), ["Первый"])
        dialog.except_categories.set_category_checked("Одежда")
        dialog.final_folder.setText("!READY/Озон/На печать")
        dialog.accept()
        self.assertEqual(dialog.rule.marketplace, ("OZON",))
        self.assertTrue(dialog.rule.matches("Кружки", "Первый", "OZON"))
        self.assertTrue(dialog.rule.matches("Пакеты", "Второй", "OZON"))
        self.assertFalse(dialog.rule.matches("Пакеты", "Третий", "OZON"))
        path = self.root / "workspace.json"
        save_workspace_settings(replace(self.settings, directions=(dialog.rule,)), path)
        self.assertEqual(load_workspace_settings(path).directions, (dialog.rule,))
        self.assertEqual(dialog.rule.except_categories, ("Одежда",))
        self.assertEqual(dialog.rule.shop_destinations, (ShopDestination(("Первый",), "Озон/Мелочь"),))
        self.assertEqual(dialog.rule.layout, "mug")
        self.assertEqual(dialog.rule.final_folder, "Озон/На печать")

    def test_category_route_has_priority_and_shop_is_fallback_inside_ready(self):
        job, _ = self.make_job("Шопперы", "Кружки", "Футболки", "Кепки", shop="Никита озон", marketplace="OZON")
        shop = Direction("shop", "Ресайз", shop="Никита озон", resize=True, final_folder="Озон/Никита")
        mugs = Direction("mugs", "Кружки", category="Кружки", layout="mug", final_folder="Кружки")
        self.workflow.settings = replace(self.settings, directions=(shop, mugs))
        runs = {run.key: run for run in self.workflow.direction_preview(job)}
        root = self.settings.working_root.resolve() / "!READY"
        self.assertEqual(runs["mugs"].categories, ["Кружки"])
        self.assertEqual(runs["mugs"].stage, WorkflowStage.MUG_LAYOUT_REVIEW)
        self.assertEqual(Path(runs["mugs"].final_path).parent, root / "Кружки")
        self.assertEqual(runs["shop"].categories, ["Кепки", "Футболки", "Шопперы"])
        self.assertEqual(runs["shop"].stage, WorkflowStage.RESIZER_REVIEW)
        self.assertEqual(Path(runs["shop"].final_path).parent, root / "Озон" / "Никита")
        self.assertFalse(root.exists())

    def test_exclusions_skip_first_matching_rule(self):
        job, _ = self.make_job("Кружки", "Одежда")
        resizer = Direction("resize", "Ресайз", shop="Магазин", resize=True, except_categories=("КРУЖКИ",))
        mugs = replace(self.rules[0], resize=False)
        self.workflow.settings = replace(self.settings, directions=(resizer, mugs))
        runs = {run.key: run for run in self.workflow.direction_preview(job)}
        self.assertEqual(runs["resize"].categories, ["Одежда"])
        self.assertEqual(runs["resize"].stage, WorkflowStage.RESIZER_REVIEW)
        self.assertEqual(runs["mugs"].categories, ["Кружки"])
        self.assertEqual(runs["mugs"].stage, WorkflowStage.MUG_LAYOUT_REVIEW)

    def test_node_branches_show_selection_and_route_same_shop_by_marketplace(self):
        dialog = DirectionDialog(
            Direction("route", "Ресайз", resize=True), self.settings.working_root,
            (("Кружки", "Футболки"), {"OZON": ("Никита", "Озон магазин"), "WB": ("Никита", "ВБ магазин")}, ("OZON", "WB")),
        )
        self.addCleanup(dialog.close)
        dialog.show()
        dialog.category.set_category_checked("Кружки")
        dialog.category.set_category_checked("Футболки")
        dialog._add_shop_branch(("Никита", "Озон магазин"), "Озон/Принты", ("OZON",))
        dialog._add_shop_branch(("Никита", "ВБ магазин"), "ВБ/Принты", ("WB",))
        summaries = {widget.accessibleName(): widget.toPlainText() for widget in dialog.canvas.findChildren(QTextEdit)}
        self.assertEqual(summaries["Выбрано · Категории"], "Кружки\nФутболки")
        self.assertEqual(len(dialog.canvas.links), 7)
        for branch, expected in zip(dialog.shop_branches, (["Никита", "Озон магазин"], ["Никита", "ВБ магазин"])):
            summary = branch.store_node.findChildren(QTextEdit)[1]
            self.assertCountEqual(summary.toPlainText().splitlines(), expected)
        dialog.accept()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        path = self.root / "workspace.json"
        save_workspace_settings(replace(self.settings, directions=(dialog.rule,)), path)
        self.workflow.settings = load_workspace_settings(path)
        for platform, folder in (("OZON", "Озон"), ("WB", "ВБ")):
            job, _ = self.make_job("Футболки", shop="Никита", marketplace=platform)
            run, = self.workflow.direction_preview(job)
            self.assertEqual(Path(run.final_path).parent.parent.name, folder)

    def test_shop_branch_overrides_marketplace_default_without_changing_processing(self):
        rule = Direction(
            "oz", "Озон", marketplace="OZON", final_folder="Озон", resize=True,
            shop_destinations=(
                ShopDestination(("Первый", "Второй"), "Озон/Мелочь"),
                ShopDestination(("Никита",), "Озон/Никита"),
            ),
        )
        self.workflow.settings = replace(self.settings, directions=(rule,))
        for shop, platform, path in (
            ("Первый", "OZON", "Озон/Мелочь"),
            ("второй", "OZON", "Озон/Мелочь"),
            ("Никита", "OZON", "Озон/Никита"),
            ("Другой", "OZON", "Озон"),
            ("Никита", "WB", "Готовые"),
        ):
            job, _ = self.make_job("Одежда", shop=shop, marketplace=platform)
            run, = self.workflow.direction_preview(job)
            base = self.settings.working_root.resolve() / "!READY"
            self.assertEqual(Path(run.final_path).parent, base / path)
            self.assertEqual(run.stage, WorkflowStage.RESIZER_REVIEW if platform == "OZON" else WorkflowStage.FINAL_REVIEW)

    def test_manual_mug_folder_uses_saved_transliteration_and_keeps_edit(self):
        job, _ = self.make_job("Кружки")
        job.file_name = "Кружки 23.10.pdf"
        self.repository.save_job(job)
        self.workflow.rename_destination_folder(job.job_id, "23.10 kruzhki")
        folder = self.root / "Кружки 23.10"
        folder.mkdir()
        Image.new("RGBA", (100, 50), "red").save(folder / "print.png")
        page = MugLayoutPage(
            MugLayoutPresetStore(self.root / "presets.json"), workflow=self.workflow,
            preferences_store=MugLayoutPreferencesStore(self.root / "canvas.json"),
        )
        self.addCleanup(page.close)
        page.add_paths([str(folder)])
        self.assertEqual(page.base_name.text(), "23.10 kruzhki")
        page.base_name.setText("23.10 custom")
        page.add_paths([str(folder)])
        self.assertEqual(page.base_name.text(), "23.10 custom")

    def test_pdf_is_supported_by_resizer_but_requires_compatible_layout(self):
        job, folder = self.make_job("Кружки")
        position = job.articles_state["positions"][0]
        print_path = Path(position["copied_file"])
        unsupported = print_path.with_suffix(".pdf")
        print_path.rename(unsupported)
        position["copied_file"] = str(unsupported)
        self.repository.save_job(job)
        with self.assertRaisesRegex(ValueError, "не поддерживает"):
            self.workflow.accept_articles_folder(job.job_id, str(folder))
        self.assertEqual(self.repository.get_job(job.job_id).stage, WorkflowStage.ARTICLES_REVIEW)
        self.workflow.settings = replace(self.settings, directions=(Direction("resize", "Печать", resize=True),))
        accepted = self.workflow.accept_articles_folder(job.job_id, str(folder))
        self.assertEqual(accepted.direction_runs[0].stage, WorkflowStage.RESIZER_REVIEW)

    def test_resizer_uses_store_parameters_after_copy_and_repository_reload(self):
        self.enterContext(patch.object(config_manager, "CONFIG_PATH", self.root / "resizer.json"))
        self.enterContext(patch.object(database, "DB_PATH", self.root / "resizer.db"))
        config_manager.add_store("Поиск WB")
        config_manager.save_sizes_for("Поиск WB", "Обычные", "Грудь", {"M": [3, None]})
        config_manager.save_sizes_for("Поиск WB", "Дети", "Грудь", {"M": [8, None]})
        settings = replace(self.settings, directions=(Direction("resizer", "На ресайз", resize=True),))
        self.workflow.settings = settings
        job, folder = self.make_job("ФУТБОЛКИ", "Сумки", "", shop="Поиск WB")
        job.articles_state["trigu_shop"] = "Магазин в Trigu"
        self.repository.save_job(job)
        self.workflow.accept_articles_folder(job.job_id, str(folder))

        repository = WorkflowRepository(self.root / "workflow.db")
        reloaded = repository.get_job(job.job_id).direction_runs[0]
        self.assertEqual(reloaded.file_categories, {
            reloaded.files[0]: "ФУТБОЛКИ", reloaded.files[1]: "Сумки",
        })
        window = MainWindow(repository, settings)
        self.addCleanup(window.close)
        window._open_workflow_stage(WorkflowStage.RESIZER_REVIEW.value, job.job_id, reloaded.key)
        rows = window.resizer_page._shown_files()
        self.assertEqual(window.resizer_page.table.cellWidget(0, 3).currentText(), "Поиск WB")
        self.assertEqual([(row["type"], row["width"]) for row in rows], [("Обычные", "3")] * 3)
        window.resizer_page.table.cellWidget(1, 4).setCurrentText("Дети")
        self.assertEqual([(row["type"], row["width"]) for row in rows], [
            ("Обычные", "3"), ("Дети", "8"), ("Обычные", "3"),
        ])

    def test_resizer_selectors_only_offer_configured_presets_for_trigu_shop(self):
        self.enterContext(patch.object(config_manager, "CONFIG_PATH", self.root / "resizer.json"))
        self.enterContext(patch.object(database, "DB_PATH", self.root / "resizer.db"))
        articles_stores = self.root / "articles-stores.json"
        articles_stores.write_text('{"Trigu only": {"WB": {}}}', encoding="utf-8")
        self.enterContext(patch("rex_workspace.articles.core.store_manager.STORES_FILE", str(articles_stores)))
        config_manager.add_store("Печать")
        config_manager.save_sizes_for("Печать", "Обычные", "Грудь", {"M": [6, None]})
        settings = replace(self.settings, directions=(Direction("resizer", "На ресайз", resize=True),))
        self.workflow.settings = settings
        job, folder = self.make_job("Футболки", shop="Trigu only")
        job.articles_state["trigu_shop"] = "Trigu only"
        self.repository.save_job(job)
        accepted = self.workflow.accept_articles_folder(job.job_id, str(folder))

        window = MainWindow(self.repository, settings)
        self.addCleanup(window.close)
        window._open_workflow_stage(WorkflowStage.RESIZER_REVIEW.value, job.job_id, accepted.direction_runs[0].key)
        page = window.resizer_page
        store_combo = page.table.cellWidget(0, 3)
        for combo in (store_combo, page.global_store):
            self.assertEqual([combo.itemText(index) for index in range(combo.count())], ["", "Печать"])
        self.assertEqual(store_combo.currentText(), "")
        self.assertEqual(page.table.item(0, 6).text(), "")
        store_combo.setCurrentText("Печать")
        self.assertEqual(page.table.item(0, 6).text(), "6")
        self.assertEqual(self.repository.get_job(job.job_id).store, "Trigu only")

        config_manager.add_store("Общий пресет")
        config_manager.save_sizes_for("Общий пресет", "Обычные", "Грудь", {"M": [7, None]})
        config_manager.save_trigu_preset_links({"trigu ONLY": "Общий пресет", "Другой Trigu": "Общий пресет"})
        page.refresh_settings()
        self.assertEqual(page.table.cellWidget(0, 3).currentText(), "Печать")
        database.save_override("ART0", "M", 9, None, "Trigu only", "Грудь", "Обычные")
        for shop, width in (("Trigu only", "9.0"), ("Другой Trigu", "7")):
            another, prints = self.make_job("Футболки", shop=shop)
            another.articles_state["trigu_shop"] = shop
            self.repository.save_job(another)
            routed = self.workflow.accept_articles_folder(another.job_id, str(prints))
            page.refresh_directions()
            window._open_workflow_stage(WorkflowStage.RESIZER_REVIEW.value, another.job_id, routed.direction_runs[0].key)
            self.assertEqual(page.table.cellWidget(0, 3).currentText(), "Общий пресет")
            self.assertEqual(page.table.item(0, 6).text(), width)
            page.table.item(0, 6).setText("8")
            task = page._make_tasks(page._shown_files())[0]
            self.assertEqual(task["override"][0], shop)

    def test_optional_resize_sidebar_and_delivery(self):
        job, folder = self.make_job("Одежда")
        run = self.workflow.accept_articles_folder(job.job_id, str(folder)).direction_runs[0]
        self.enterContext(patch.object(config_manager, "CONFIG_PATH", self.root / "resizer.json"))
        self.enterContext(patch.object(database, "DB_PATH", self.root / "resizer.db"))
        window = MainWindow(
            self.repository, self.settings, MugLayoutPresetStore(self.root / "presets.json"),
            MugLayoutPreferencesStore(self.root / "canvas.json"),
        )
        self.addCleanup(window.close)
        window.show()
        window.sidebar.buttons[2].click()
        page = window.resizer_page
        self.assertTrue(page.bypass_toggle.isVisible())
        self.assertTrue(page.bypass_list.isHidden())
        self.assertEqual(page._shown_files(), [])
        self.assertEqual(page.folder_list.count(), 0)
        page.bypass_toggle.click()
        self.assertTrue(page.bypass_list.isVisible())
        self.assertEqual(page.bypass_list.item(0).checkState(), Qt.CheckState.Unchecked)
        page.bypass_list.setCurrentRow(0)
        QTest.keyClick(page.bypass_list, Qt.Key.Key_Space)
        self.wait_for(lambda: page.folder_list.count() == 1)
        page.refresh_directions()
        self.assertEqual(page._active_direction(), (job.job_id, run.key))
        self.assertEqual(page.folder_list.currentItem().checkState(), Qt.CheckState.Checked)
        self.assertEqual(page.bypass_list.count(), 0)
        QTest.keyClick(page.folder_list, Qt.Key.Key_Space)
        self.wait_for(lambda: page.bypass_list.count() == 1)
        self.assertEqual(self.repository.get_job(job.job_id).direction_runs, [run])
        self.workflow.set_optional_resize(job.job_id, run.key, True)
        stage = WorkflowStage.RESIZER_REVIEW
        output = self.workflow.tool_directory(job, run, stage) / "result.png"
        output.parent.mkdir(parents=True)
        Image.new("RGB", (10, 10)).save(output)
        self.workflow.record_tool_outputs(job.job_id, run.key, stage, [output])
        with self.assertRaises(ValueError):
            self.workflow.set_optional_resize(job.job_id, run.key, False)
        self.workflow.confirm_tool(job.job_id, run.key, stage)
        page.refresh_directions()
        self.assertEqual(page.bypass_list.count(), 0)
        self.workflow.confirm_direction_final(job.job_id, run.key)
        self.assertEqual((Path(run.final_path) / output.name).read_bytes(), output.read_bytes())

    def test_optional_resize_only_changes_one_unprocessed_branch(self):
        job, folder = self.make_job("Кружки", "Одежда", "Пакеты")
        mugs, manual, direct = self.legacy_manual_job(job, folder).direction_runs
        with self.assertRaises(ValueError):
            self.workflow.set_optional_resize(job.job_id, mugs.key, False)
        self.workflow.set_optional_resize(job.job_id, manual.key, True)
        runs = self.repository.get_job(job.job_id).direction_runs
        self.assertEqual([runs[0], runs[2]], [mugs, direct])
        self.assertEqual(runs[1].stages, [WorkflowStage.RESIZER_REVIEW.value, *manual.stages])
        self.workflow.set_optional_resize(job.job_id, manual.key, False)
        self.workflow.confirm_manual(job.job_id, manual.key, WorkflowStage.MANUAL_SEND)
        with self.assertRaises(ValueError):
            self.workflow.set_optional_resize(job.job_id, manual.key, True)

    def test_hover_on_layout_lists_and_canvases_uses_photos_then_prints(self):
        rules = (Direction("mugs", "Кружки", category="Кружки", layout="mug"),
                 Direction("prints", "Принты", category="Принты", layout="print"))
        self.workflow.settings = replace(self.settings, directions=rules)
        job, folder = self.make_job("Кружки", "Принты")
        for i, position in enumerate(job.articles_state["positions"]):
            position["photo_url"] = f"https://example.invalid/{i}"
        self.repository.save_job(job)
        accepted = self.workflow.accept_articles_folder(job.job_id, str(folder))
        window = MainWindow(self.repository, self.workflow.settings)
        self.addCleanup(window.close)
        window.show()
        for i, run in enumerate(accepted.direction_runs):
            with self.subTest(layout=run.key):
                window._open_workflow_stage(run.stage.value, job.job_id, run.key)
                page = window.pages.currentWidget()
                self.wait_for(lambda: page.result and page.result.sheets)
                hover = page.print_hover
                photo = QPixmap(150, 300)
                photo.fill(Qt.GlobalColor.blue)
                listing = page.print_list
                point = listing.visualItemRect(listing.item(0)).center()
                QTest.mouseMove(page.group_list.viewport(), page.group_list.viewport().rect().center())
                with patch.object(hover.photos, "get", return_value=photo) as get:
                    QTest.mouseMove(listing.viewport(), point)
                    QTest.qWait(80)
                    self.assertFalse(hover.popup.isVisible())
                    self.wait_for(hover.popup.isVisible)
                    self.assertEqual(get.call_args.args[0][2], f"https://example.invalid/{i}")
                    self.assertEqual(hover.image.pixmap().height(), 288)
                    self.assertEqual(hover.image.accessibleName(), "Фото Trigu")
                    self.assertFalse(listing.selectedItems())
                    QTest.mouseClick(listing.viewport(), Qt.MouseButton.LeftButton, pos=point)
                    self.assertFalse(hover.popup.isVisible())
                    self.assertEqual(len(listing.selectedItems()), 1)
                canvas = page.canvas
                graphic = next(item for item in canvas.scene().items() if item.data(1))
                center = canvas.mapFromScene(graphic.sceneBoundingRect().center())
                with patch.object(hover.photos, "get", return_value=QPixmap()):
                    QTest.mouseMove(canvas.viewport(), center)
                    self.wait_for(lambda: hover.popup.isVisible() and not hover.image.pixmap().isNull())
                    self.assertEqual(hover.image.accessibleName(), "Принт")
                    self.assertIn("ART", hover.caption.text())
                    self.assertIsNone(canvas.dragged)
                    previous = hover.photo_key
                    QTest.mouseMove(page.group_list.viewport(), page.group_list.viewport().rect().center())
                    self.wait_for(lambda: not hover.popup.isVisible())
                    hover.photos.ready.emit(previous, photo)
                    self.assertFalse(hover.popup.isVisible())
                page.current_group().photo_urls.clear()
                with patch.object(hover.photos, "get") as get:
                    QTest.mouseMove(listing.viewport(), point)
                    self.wait_for(lambda: hover.popup.isVisible() and not hover.image.pixmap().isNull())
                    self.assertEqual(hover.image.accessibleName(), "Принт")
                    get.assert_not_called()
                    window.sidebar.buttons[0].click()
                    self.assertFalse(hover.popup.isVisible())

    def test_reviewed_routes_through_real_tools_and_manual_handoff(self):
        job, folder = self.make_job("Кружки", "Одежда", "Пакеты")
        url = "https://example.invalid/mug.png"
        job.articles_state["positions"][0]["photo_url"] = url
        job.articles_state["positions"][1]["photo_url"] = "https://example.invalid/shirt.png"
        self.repository.save_job(job)
        self.workflow.rename_destination_folder(job.job_id, "25.09 mugs approved")
        self.enterContext(patch.object(config_manager, "CONFIG_PATH", self.root / "resizer.json"))
        self.enterContext(patch.object(database, "DB_PATH", self.root / "resizer.db"))
        self.enterContext(patch.object(QMessageBox, "information"))
        warning = self.enterContext(patch.object(QMessageBox, "warning"))
        critical = self.enterContext(patch.object(QMessageBox, "critical"))
        window = MainWindow(
            self.repository, self.settings, MugLayoutPresetStore(self.root / "presets.json"),
            MugLayoutPreferencesStore(self.root / "canvas.json"),
        )
        self.addCleanup(window.close)
        window.resize(1040, 680)
        window.show()
        supplies = window.pages.widget(0)
        self.assertEqual(len(supplies.items), 1)
        self.assertIn("Без ресайза", supplies.items[0].route)
        self.assertFalse(self.settings.working_root.exists())

        resizer = window.resizer_page
        direct_print = folder / "1. ART0 [M].png"
        unrelated = self.root / direct_print.name
        unrelated.write_bytes(direct_print.read_bytes())
        resizer.add_paths([str(direct_print), str(unrelated)])
        self.assertEqual(resizer.table.cellWidget(0, 0).photo_key[2], url)
        self.assertIsNone(resizer.table.cellWidget(1, 0).photo_key)
        job.articles_state["positions"][0]["photo_url"] = "https://example.invalid/current.png"
        self.repository.save_job(job)
        stale_source = resizer.table.cellWidget(0, 0).mockup_source
        self.assertEqual(resizer._current_photo_key(*stale_source)[2], "https://example.invalid/current.png")
        job.articles_state["positions"][0]["photo_url"] = url
        self.repository.save_job(job)

        accepted = self.legacy_manual_job(job, folder)
        self.assertEqual(accepted.stage, WorkflowStage.ROUTING)
        mugs, manual, bypass = accepted.direction_runs
        self.assertEqual(mugs.stage, WorkflowStage.RESIZER_REVIEW)
        self.assertEqual(manual.stage, WorkflowStage.MANUAL_SEND)
        self.assertEqual(bypass.stage, WorkflowStage.FINAL_REVIEW)
        window.workflow.settings = replace(self.settings, directions=())
        self.assertEqual(window.workflow.direction_preview(self.repository.get_job(job.job_id)), accepted.direction_runs)

        window._open_workflow_stage(WorkflowStage.RESIZER_REVIEW.value, job.job_id, mugs.key)
        resizer = window.resizer_page
        self.assertEqual([item["name"] for item in resizer._shown_files()], ["1. ART0 [M].png"])
        self.assertEqual(mugs.file_photos, {mugs.files[0]: url})
        self.assertFalse(bypass.file_photos)
        preview = resizer.table.cellWidget(0, 0)
        key = preview.photo_key
        self.assertEqual(key, ((job.job_id, mugs.key), mugs.files[0], url))
        image = QPixmap(100, 200)
        image.fill()
        resizer.mockups.images[key] = image
        resizer.eventFilter(preview, QEvent(QEvent.Type.Enter))
        QTest.qWait(100)
        self.assertFalse(resizer._thumbnail.isVisible())
        self.wait_for(resizer._thumbnail.isVisible)
        self.assertEqual(resizer._thumbnail.pixmap().height(), 288)
        resizer.eventFilter(preview, QEvent(QEvent.Type.Leave))
        resizer._hover_ready(key, image)
        self.assertFalse(resizer._thumbnail.isVisible())
        self.assertFalse(resizer.confirm_workflow.isEnabled())
        resizer.table.item(0, 6).setText("2.54")
        resizer.process_current.click()
        self.wait_for(resizer.confirm_workflow.isEnabled)
        resizer.table.item(0, 6).setText("3.00")
        self.assertFalse(resizer.confirm_workflow.isEnabled())
        resizer.process_current.click()
        self.wait_for(resizer.confirm_workflow.isEnabled)
        resizer.confirm_workflow.click()
        self.assertNotIn(key, resizer.mockups.images)
        self.assertFalse(self.repository.get_job(job.job_id).direction_runs[0].file_photos)

        window._open_workflow_stage(WorkflowStage.MUG_LAYOUT_REVIEW.value, job.job_id, mugs.key)
        mug_page = window.mug_layout_page
        self.assertEqual(mug_page.current_group().photo_urls, {Path(mug_page.paths[0]).name: url})
        self.assertEqual(len(mug_page.paths), 1)
        self.assertEqual(mug_page.base_name.text(), "25.09 mugs approved")
        with Image.open(mug_page.paths[0]) as image:
            self.assertEqual(image.width, 354)
        self.wait_for(mug_page.export_button.isEnabled)
        mug_page.export_button.click()
        self.wait_for(mug_page.confirm_workflow_button.isEnabled)
        window.close()
        window = MainWindow(
            WorkflowRepository(self.repository.path), replace(
                self.settings, working_parent=str(self.root / "Новая папка"), directions=(),
            ),
            MugLayoutPresetStore(self.root / "presets.json"), MugLayoutPreferencesStore(self.root / "canvas.json"),
        )
        self.addCleanup(window.close)
        window.show()
        window._open_workflow_stage(WorkflowStage.MUG_LAYOUT_REVIEW.value, job.job_id, mugs.key)
        self.assertTrue(window.mug_layout_page.confirm_workflow_button.isEnabled())
        window.mug_layout_page.confirm_workflow_button.click()

        window._open_workflow_stage(WorkflowStage.MANUAL_SEND.value, job.job_id, manual.key)
        final = window.final_processing_page
        self.assertIs(window.pages.currentWidget(), final)
        self.assertEqual(final._current_review().stage, WorkflowStage.MANUAL_SEND.value)
        final.confirm_batch()
        original = Path(manual.manual_inbox) / "3. ART2 [M].png"
        self.assertTrue(original.is_file())
        self.assertFalse(final.confirm_button.isEnabled())
        layout = Path(manual.manual_outbox) / "Лист 1.psd"
        layout.write_bytes(original.read_bytes())
        (layout.parent / ".DS_Store").write_bytes(b"metadata")
        final.refresh_workflow_jobs()
        self.assertTrue(final.confirm_button.isEnabled())
        final.confirm_batch()

        bypass_dir = Path(bypass.final_path)
        bypass_dir.mkdir(parents=True)
        collision = bypass_dir / "2. ART1 [M].png"
        collision.write_bytes(b"existing")
        final.select_direction(job.job_id, bypass.key)
        with self.assertRaises(RouteConflictError):
            final.confirm_batch()
        self.assertEqual(collision.read_bytes(), b"existing")
        collision.unlink()
        final.confirm_batch()
        self.assertEqual(self.repository.get_job(job.job_id).stage, WorkflowStage.ROUTING)
        final.select_direction(job.job_id, manual.key)
        final.confirm_batch()
        final.select_direction(job.job_id, mugs.key)
        final.confirm_batch()
        self.assertEqual(self.repository.get_job(job.job_id).stage, WorkflowStage.COMPLETED)
        final.back_requested.emit()
        self.assertIs(window.pages.currentWidget(), window.pages.widget(0))
        self.assertEqual([path.name for path in Path(manual.final_path).iterdir()], [layout.name])
        self.assertEqual(sorted(path.name for path in bypass_dir.iterdir()), [collision.name])
        sheets = list(Path(mugs.final_path).glob("*.png"))
        self.assertEqual(len(sheets), 1)
        self.assertTrue(sheets[0].name.startswith("25.09 mugs approved_"))
        with Image.open(sheets[0]) as sheet:
            self.assertAlmostEqual(sheet.info["dpi"][0], 300, places=1)
        self.assertEqual(len(list(folder.glob("*.png"))), 3)
        warning.assert_not_called()
        critical.assert_not_called()
