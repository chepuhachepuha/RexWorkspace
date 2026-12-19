import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QTextEdit

from rex_workspace.app import create_application
from rex_workspace.directions import Direction, ShopDestination
from rex_workspace.directions_settings import DirectionsSettings, DirectionCheckDialog
from rex_workspace.file_operations import RouteConflictError
from rex_workspace.ready_results import ReadyResultsDialog, ready_branches
from rex_workspace.workflow import WorkflowJob, WorkflowRepository, WorkflowStage
from rex_workspace.workflow_service import WorkflowCoordinator
from rex_workspace.workspace_settings import WorkspaceSettings, load_workspace_settings, save_workspace_settings


class DirectionLinesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_application(["rex-lines-test"])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.settings = WorkspaceSettings(str(self.root), (
            Direction("shop", "Озон", shop="Никита", marketplace="OZON", final_folder="Озон/Никита"),
            Direction("cups", "Кружки", category="Кружки", final_folder="Кружки", loose_files=True),
        ))
        self.repo = WorkflowRepository(self.root / "workflow.db")
        self.workflow = WorkflowCoordinator(self.repo, self.settings)

    def supply(self, *categories):
        job = WorkflowJob.create("Озон 23.10", "OZON", "Никита", ())
        job.stage = WorkflowStage.ARTICLES_REVIEW
        folder = self.root / job.job_id
        folder.mkdir()
        positions = []
        for index, category in enumerate(categories):
            path = folder / f"{index}. PNG.png"
            path.write_bytes(f"{category} {index}".encode())
            positions.append(dict(category=category, copied_file=str(path), status="Найден"))
        job.articles_state = {"positions": positions}
        self.repo.save_job(job)
        return job, folder

    def board(self):
        board = DirectionsSettings(
            self.settings, lambda: (("Кружки", "Сумки"), {"OZON": ["Никита", "Мария"]}, ("OZON", "WB")),
            workflow=self.workflow,
        )
        self.addCleanup(board.close)
        board.resize(900, 520)
        board.show()
        self.app.processEvents()
        return board

    def test_edit_line_inline_preview_draft_and_save(self):
        board = self.board()
        job, _ = self.supply("Кружки", "Сумки")
        line = board.lines[0]
        QTest.mouseClick(line.steps["filters"], Qt.MouseButton.LeftButton)
        self.assertTrue(line.editor.category.isVisible())
        self.assertFalse(line.editor.final_folder.isVisible())
        line.editor.shop.set_category_checked("Мария")
        line.steps["stages"].click()
        line.editor.stage_picker.add_buttons["resize"].click()
        self.assertTrue(line.rule.resize)
        line.steps["path"].click()
        line.editor.loose_files.setCurrentIndex(1)
        line.editor.final_folder.setText("Озон/Прочие")
        self.assertTrue(line.rule.loose_files)
        self.assertEqual(line.rule.final_folder, "Озон/Прочие")
        line.editor.add_branch.click()
        branch = line.editor.shop_branches[0]
        branch.markets.set_category_checked("OZON")
        branch.shops.set_category_checked("Никита")
        branch.path.setText("Озон/Печать")
        self.assertIn("Озон/Печать", line.steps["path"].toolTip())
        self.assertTrue(board.save.isEnabled())
        checks = []
        with patch.object(DirectionCheckDialog, "exec", lambda dialog: checks.append(dialog)):
            board._check_paths()
            check, = checks
            runs = check.workflow.direction_preview(job)
            self.assertEqual(runs[1].stage, WorkflowStage.RESIZER_REVIEW)
            self.assertEqual(Path(runs[1].final_path), self.settings.working_root / "!READY/Озон/Печать")
        self.assertFalse(self.settings.working_root.exists())
        self.assertEqual(self.workflow.direction_preview(job)[1].stage, WorkflowStage.FINAL_REVIEW)
        self.app.processEvents()
        self.assertEqual(board.area.horizontalScrollBar().maximum(), 0)
        path = self.root / "workspace.json"
        board.changed.connect(lambda rules: save_workspace_settings(replace(self.settings, directions=rules), path))
        board.save.click()
        saved = load_workspace_settings(path)
        self.assertEqual(saved.directions, board.rules())
        self.assertEqual(saved.directions[0].shop_destinations, (ShopDestination(("Никита",), "Озон/Печать", ("OZON",)),))
        board.set_settings(saved)
        self.assertFalse(board.save.isEnabled())

    def test_legacy_lines_become_automatic_without_changing_saved_runs(self):
        path = self.root / "workspace.json"
        saved = {"working_parent": str(self.root), "directions": [
            {"key": "local", "name": "Ручные · с ресайзом", "layout": "manual_local",
             "enabled": False, "resize": True, "shop": ["Никита"]},
            {"key": "bags", "name": "Сумки", "category": "Сумки", "layout": "manual",
             "manual_inbox": "Отдать", "manual_outbox": "Принять", "final_folder": "Озон/Сумки"},
        ]}
        path.write_text(json.dumps(saved))
        job, folder = self.supply("Сумки")
        original = self.workflow.accept_articles_folder(job.job_id, str(folder))
        upgraded = load_workspace_settings(path)
        local, bags = upgraded.directions
        self.assertEqual(local.processing_stages, ("resize", "print"))
        self.assertFalse(local.enabled)
        self.assertEqual(local.name, "Раскладка принтов · с ресайзом")
        self.assertEqual(local.shop, ("Никита",))
        self.assertEqual(bags.name, "Сумки")
        self.assertTrue(bags.print_to_ready)
        self.workflow.settings = upgraded
        self.assertEqual(self.workflow.direction_preview(self.repo.get_job(job.job_id)), original.direction_runs)
        new, _ = self.supply("Сумки")
        run, = self.workflow.direction_preview(new)
        self.assertEqual(run.stages, ["print_layout_review", "final_review"])
        self.assertEqual(Path(run.final_path).parent, self.settings.working_root / "!READY/Озон/Сумки")
        save_workspace_settings(upgraded, path)
        self.assertEqual(load_workspace_settings(path), upgraded)
        self.assertNotIn("manual_inbox", path.read_text())

    def test_stage_buttons_prevent_duplicate_layouts_and_preserve_the_destination(self):
        board = self.board()
        line = board.lines[0]
        QTest.mouseClick(line.steps["stages"], Qt.MouseButton.LeftButton)
        picker = line.editor.stage_picker
        QTest.mouseClick(picker.add_buttons["resize"], Qt.MouseButton.LeftButton)
        self.assertEqual(line.rule.processing_stages, ("resize",))
        self.assertFalse(picker.add_buttons["resize"].isVisible())
        QTest.mouseClick(picker.add_buttons["print"], Qt.MouseButton.LeftButton)
        self.assertTrue(line.rule.print_to_ready)
        self.assertEqual(line.rule.processing_stages, ("resize", "print"))
        self.assertFalse(picker.add_buttons["mug"].isVisible())
        self.assertTrue(picker.remove_buttons["print"].isVisible())
        picker.remove_buttons["resize"].click()
        self.assertEqual(line.rule.processing_stages, ("print",))
        picker.add_buttons["resize"].click()
        self.assertEqual(line.rule.processing_stages, ("resize", "print"))
        picker.remove_buttons["print"].click()
        picker.add_buttons["mug"].click()
        self.assertEqual(line.rule.processing_stages, ("resize", "mug"))
        self.assertEqual(line.rule.final_folder, "Озон/Никита")
        self.app.processEvents()
        self.assertEqual(board.area.horizontalScrollBar().maximum(), 0)

    def test_compact_filter_opens_with_all_selected_shops(self):
        board = self.board()
        shops = tuple(f"Магазин номер {n}" for n in range(12))
        board.set_settings(replace(self.settings, directions=(replace(self.settings.directions[0], shop=shops),)))
        line, = board.lines
        self.assertIn("12", line.steps["filters"].value.text())
        line.steps["filters"].click()
        summaries = {field.accessibleName(): field.toPlainText() for field in line.editor.findChildren(QTextEdit)}
        self.assertCountEqual(summaries["Выбрано · Магазины"].splitlines(), shops)

    def test_line_actions_and_rejected_path(self):
        board = self.board()
        board.add.click()
        line = board.lines[-1]
        line.steps["path"].click()
        line.editor.final_folder.setText("../Вне папки")
        with patch.object(QMessageBox, "warning") as warning:
            board.save.click()
            warning.assert_called_once()
        board.remove_line(line)
        board.duplicate_line(board.lines[0])
        copy = board.lines[1]
        self.assertFalse(copy.rule.enabled)
        self.assertNotEqual(copy.rule.key, board.lines[0].rule.key)
        board.move_line(copy, -1)
        self.assertIs(board.lines[0], copy)
        board.discard.click()
        self.assertEqual(board.rules(), self.settings.directions)

    def test_confirmed_outputs_are_grouped_by_supply_and_filtered(self):
        job, folder = self.supply("Сумки", "Кружки")
        accepted = self.workflow.accept_articles_folder(job.job_id, str(folder))
        cups, shop = accepted.direction_runs
        self.workflow.confirm_direction_final(job.job_id, cups.key)
        partial = self.repo.get_job(job.job_id)
        self.assertEqual(len(list(ready_branches(partial))), 1)
        self.workflow.confirm_direction_final(job.job_id, shop.key)
        job2, folder2 = self.supply("Кружки", "Кружки")
        self.workflow.accept_articles_folder(job2.job_id, str(folder2))
        self.workflow.confirm_direction_final(job2.job_id, cups.key)
        self.assertEqual(len(list(Path(cups.final_path).glob("*.png"))), 3)
        self.assertEqual(len(list(Path(shop.final_path).glob("*.png"))), 1)
        (Path(cups.final_path) / "Чужой.png").write_bytes(b"unrelated")
        dialog = ReadyResultsDialog(self.workflow)
        self.addCleanup(dialog.close)
        dialog.show()
        self.assertEqual(dialog.tree.topLevelItemCount(), 2)
        row = next(dialog.tree.topLevelItem(i) for i in range(2) if dialog.tree.topLevelItem(i).childCount() == 2)
        dialog.tree.setCurrentItem(row)
        urls = dialog.files.mime_for_selection().urls()
        self.assertEqual({Path(url.toLocalFile()).read_bytes() for url in urls}, {"Сумки 0".encode(), "Кружки 1".encode()})
        dialog.files.setCurrentRow(0)
        with patch.object(QApplication, "clipboard") as clipboard:
            dialog.copy.click()
            copied, = clipboard.return_value.setMimeData.call_args.args
            self.assertEqual(len(copied.urls()), 1)
        dialog.search.setText("Озон/Никита")
        self.assertEqual(dialog.files.count(), 1)
        dialog.search.setText("ничего")
        self.assertFalse(dialog.open_folder.isEnabled())
        self.assertFalse(dialog.copy.isEnabled())

    def test_loose_retry_does_not_overwrite_or_duplicate(self):
        job, folder = self.supply("Кружки", "Кружки")
        accepted = self.workflow.accept_articles_folder(job.job_id, str(folder))
        run, = accepted.direction_runs
        target = Path(run.final_path)
        target.mkdir(parents=True)
        collision = target / self.workflow._loose_name(accepted, run, Path(run.files[1]), 2)
        collision.write_bytes(b"existing")
        with self.assertRaises(RouteConflictError):
            self.workflow.confirm_direction_final(job.job_id, run.key)
        self.assertEqual(collision.read_bytes(), b"existing")
        collision.unlink()
        self.workflow.confirm_direction_final(job.job_id, run.key)
        self.assertEqual(len(list(target.iterdir())), 2)
        self.assertTrue(all(path.name.startswith("23.10 ozon") for path in target.iterdir()))

    def test_ready_results_include_fixed_paths_without_collecting_unrelated_files(self):
        rules = (
            Direction("bags", "Сумки", category="Сумки"),
            Direction("print", "Листы", layout="print"),
        )
        self.workflow.settings = replace(self.settings, directions=rules)
        job, folder = self.supply("Сумки", "Кепки")
        accepted = self.workflow.accept_articles_folder(job.job_id, str(folder))
        manual, sheets = accepted.direction_runs
        # Already-confirmed local routes keep their original destination.
        manual.final_path = str(folder / "!НАДО РАССТАВИТЬ ВРУЧНУЮ")
        self.repo.save_job(accepted)
        self.workflow.confirm_direction_final(job.job_id, manual.key)
        sheet = Path(sheets.final_path) / "лист.png"
        sheet.parent.mkdir(parents=True)
        sheet.write_bytes(b"sheet")
        (sheet.parent / "чужой.png").write_bytes(b"other")
        self.workflow.record_tool_outputs(job.job_id, sheets.key, sheets.stage, [sheet])
        self.workflow.confirm_tool(job.job_id, sheets.key, sheets.stage)
        branches = list(ready_branches(self.repo.get_job(job.job_id)))
        self.assertEqual(branches[0].paths(), (folder / "!НАДО РАССТАВИТЬ ВРУЧНУЮ" / "0. PNG.png",))
        self.assertEqual(branches[1].paths(), (sheet,))

    def test_routed_print_layout_uses_configured_ready_folder(self):
        self.workflow.settings = replace(self.settings, directions=(
            Direction("print", "Принты", layout="print", print_to_ready=True, final_folder="ВБ/Листы"),
        ))
        job, folder = self.supply("Сумки")
        accepted = self.workflow.accept_articles_folder(job.job_id, str(folder))
        run, = accepted.direction_runs
        self.assertEqual(run.stage, WorkflowStage.PRINT_LAYOUT_REVIEW)
        self.assertEqual(Path(run.final_path).parent, self.settings.working_root / "!READY/ВБ/Листы")
        sheet = self.workflow.tool_directory(accepted, run, run.stage) / "лист.pdf"
        sheet.parent.mkdir(parents=True)
        sheet.write_bytes(b"sheet")
        self.workflow.record_tool_outputs(job.job_id, run.key, run.stage, [sheet])
        self.workflow.confirm_tool(job.job_id, run.key, run.stage)
        self.assertFalse(Path(run.final_path).exists())
        self.workflow.confirm_direction_final(job.job_id, run.key)
        self.assertEqual((Path(run.final_path) / sheet.name).read_bytes(), b"sheet")
