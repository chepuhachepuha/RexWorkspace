import os
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import fitz
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QComboBox, QGraphicsView, QGroupBox, QHeaderView, QLabel, QLineEdit, QPushButton, QSplitter, QTabWidget, QTableWidget

from rex_workspace.app import (
    DeliveryReviewDialog,
    MainWindow,
    MugLayoutPage,
    MugPresetDialog,
    MugLayoutPreview,
    PIPELINE_PROFILES,
    PipelineCanvas,
    PipelineTemplateEditor,
    PrintDatabaseDialog,
    ResizerPreviewDialog,
    RexResizerSettingsWidget,
    RoutePreviewDialog,
    collect_pdf_paths,
    create_application,
    describe_articles_next_step,
    evaluate_pipeline_rule,
    pipeline_period,
    render_pipeline_segments,
)
from rex_workspace.pipeline_engine import ExecutionPlan, PlannedAction
from rex_workspace.mug_layout_engine import CanvasPreset, LayoutSheet, Placement, PrintItem, analyze_prints, pack_prints
from rex_workspace.mug_layout_settings import MugLayoutPreferences, MugLayoutPreferencesStore, MugLayoutPresetStore
from rex_workspace import data as workspace_data
from rex_workspace.data import DEMO_DELIVERIES, DEMO_SUPPLIES
from rex_workspace.parsing import ParsedArticle, ParsedDelivery, PdfIngestionService, parse_delivery
from rex_workspace.rexarticles_settings import migrate_legacy_settings
from rex_workspace.rexarticles_engine import (
    AlekseevMatcher,
    KristabellMatcher,
    PdfOnlyMatcher,
    RozenbergMatcher,
    SimpleMatcher,
    search_delivery,
)
from rex_workspace.rexresizer_engine import (
    calculate_special_sizes,
    create_print_preview,
    parse_filename as parse_resizer_filename,
    print_sizes as resizer_print_sizes,
    print_preview as resizer_print_preview,
    range_deltas,
    reference_candidates,
    resize_to_cm,
    save_history,
    update_print_size,
)
from rex_workspace.rexresizer_settings import migrate_legacy_data, range_preset_info, store_ranges, validate_ranges
from rex_workspace.pipeline_profiles import PipelineProfileStore
from rex_workspace.workflow import WorkflowRepository
from rex_workspace.workspace_settings import WorkspaceSettings


class WorkspaceSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_application(["rex-workspace-test"])

    def setUp(self):
        self.state_directory = TemporaryDirectory()
        root = Path(self.state_directory.name)
        self.window = MainWindow(
            workflow_repository=WorkflowRepository(root / "workflow.db"),
            workspace_settings=WorkspaceSettings(str(root)),
            profile_store=PipelineProfileStore(root / "profiles.json", PIPELINE_PROFILES),
            mug_preset_store=MugLayoutPresetStore(root / "mug_presets.json"),
            mug_preferences_store=MugLayoutPreferencesStore(root / "mug_settings.json"),
        )

    def tearDown(self):
        self.window.close()
        self.state_directory.cleanup()

    def test_all_primary_pages_exist(self):
        self.assertEqual(self.window.pages.count(), 8)
        self.assertEqual(len(self.window.sidebar.buttons), 8)
        self.assertEqual(self.window.sidebar.NAVIGATION[4][1], "Автораскладка принтов кружек")
        self.assertEqual(len(self.window.sidebar.navigation_dividers), 2)

    def test_default_page_is_pdf_route_review(self):
        supplies = self.window.pages.widget(0)
        self.assertEqual(self.window.pages.currentIndex(), 0)
        self.assertEqual(len(supplies.queue_rows), 0)
        self.assertEqual(self.window.sidebar.NAVIGATION[0][1], "Маршруты поставок")
        self.assertTrue(any(widget.text() == "Маршруты поставок" for widget in supplies.findChildren(QLabel)))
        self.assertFalse(hasattr(supplies, "folder_tree"))
        self.assertEqual(supplies.destination_list.count(), 0)

    def test_navigation_switches_page(self):
        self.window.sidebar.buttons[2].click()
        self.assertEqual(self.window.pages.currentIndex(), 2)

    def test_mug_layout_page_recursively_adds_supported_files_once(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            nested = root / "nested"
            nested.mkdir()
            first = root / "first.png"
            second = nested / "second.jpg"
            ignored = nested / "notes.txt"
            Image.new("RGBA", (40, 20), (255, 0, 0, 255)).save(first)
            Image.new("RGB", (40, 20), (0, 0, 255)).save(second)
            ignored.write_text("ignore", encoding="utf-8")
            page = self.window.pages.widget(4)
            page.schedule_layout = lambda _group_key="": None
            self.assertEqual(page.add_paths((str(root), str(first))), 3)
            self.assertEqual(page.group_list.count(), 2)
            self.assertEqual(page.print_list.count(), 1)
            self.assertEqual(page.current_group().title, "Отдельные файлы")
            page.group_list.setCurrentRow(0)
            self.assertEqual(page.print_list.count(), 2)
            self.assertEqual(page.current_preset().name, "A4 · книжный")
            self.assertEqual(page.current_margins().left_cm, 0.5)
            folder_group = page.current_group()
            loose_group = page.groups[1]
            removable = str(first.resolve())
            page.preview_image.remove_requested.emit(removable)
            self.assertNotIn(removable, folder_group.paths)
            self.assertIn(removable, loose_group.paths)
            self.assertTrue(first.exists())
            page.base_name.setText("Папка один")
            page.group_list.setCurrentRow(1)
            page.base_name.setText("Отдельные")
            page.group_list.setCurrentRow(0)
            self.assertEqual(page.base_name.text(), "Папка один")
            page.groups[0].title = "Одинаково"
            page.groups[1].title = "Одинаково"
            self.assertEqual(page._export_folder_names(page.groups), ["Одинаково", "Одинаково (2)"])

    def test_mug_layout_canvas_settings_are_reused_and_live(self):
        page = self.window.pages.widget(4)
        page_title = next(widget for widget in page.findChildren(QLabel) if widget.text() == "Автораскладка принтов кружек")
        self.assertFalse(page_title.wordWrap())
        self.assertEqual(page.load_button.text(), "Загрузить")
        self.assertEqual(page.remove_group_button.text(), "Удалить")
        button_texts = {widget.text() for widget in page.findChildren(QPushButton)}
        self.assertNotIn("Очистить", button_texts)
        self.assertNotIn("Удалить выбранные принты", button_texts)
        dialog = page.canvas_settings
        changes = []
        dialog.settings_changed.connect(lambda: changes.append(dialog.current_margins()))
        with TemporaryDirectory() as directory:
            page.add_paths([directory])
            generation = page.groups[0].generation
            dialog.margin_fields["left"].setValue(0.7)
            self.assertGreater(page.groups[0].generation, generation)
        page.show_canvas_settings()
        page.show_canvas_settings()
        self.assertIs(page.canvas_settings, dialog)
        self.assertFalse(dialog.isHidden())
        self.assertEqual(page.current_preset().name, "A4 · книжный")
        self.assertEqual(page.current_margins().left_cm, 0.7)
        dialog.gap.setValue(4.0)
        self.assertEqual(page.current_gap_mm(), 4.0)
        output_path = str(Path(self.state_directory.name) / "exports")
        page.output_path.setText(output_path)
        page._save_preferences()
        restored = MugLayoutPage(page.preset_store, preferences_store=page.preferences_store)
        self.assertEqual(restored.current_preset().key, page.current_preset().key)
        self.assertEqual(restored.current_margins().left_cm, 0.7)
        self.assertEqual(restored.current_gap_mm(), 4.0)
        self.assertEqual(restored.output_path.text(), output_path)
        restored.close()
        page.preferences_store.save(MugLayoutPreferences("missing-preset", 4.0, page.current_margins(), output_path))
        fallback = MugLayoutPage(page.preset_store, preferences_store=page.preferences_store)
        self.assertEqual(fallback.current_preset().key, "a4-portrait")
        self.assertEqual(page.preferences_store.load().preset_key, "a4-portrait")
        fallback.close()
        preset_dialog = MugPresetDialog()
        self.assertFalse(hasattr(preset_dialog, "gap"))
        preset_dialog.close()
        self.assertTrue(changes)
        self.assertGreater(page.group_list.maximumHeight(), 100)
        self.assertGreater(page.print_list.maximumHeight(), 70)
        dialog.close()

    def test_mug_layout_preview_fits_available_space(self):
        preview = MugLayoutPreview()
        preset = CanvasPreset("test", "Test", 21.0, 29.7)
        item = PrintItem("print.png", "print.png", content_bbox=(0, 0, 300, 200))
        sheet = LayoutSheet((Placement(item, 100, 120, 0),))
        image = Image.new("RGBA", (420, 594), (255, 255, 255, 255))

        preview.resize(600, 320)
        preview.set_sheet(image, sheet, preset)
        first_size = preview.pixmap().size()
        first_region = preview._hit_regions[0][0]
        self.assertLessEqual(first_size.width(), preview.width() - 24)
        self.assertLessEqual(first_size.height(), preview.height() - 24)

        preview.resize(220, 520)
        self.app.processEvents()
        preview._fit_sheet()
        second_size = preview.pixmap().size()
        second_region = preview._hit_regions[0][0]
        self.assertLessEqual(second_size.width(), preview.width() - 24)
        self.assertLessEqual(second_size.height(), preview.height() - 24)
        self.assertNotEqual(first_size, second_size)
        self.assertNotEqual(first_region, second_region)

    def test_mug_layout_print_edits_have_group_history(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            paths = []
            for index in range(3):
                path = root / f"print-{index}.png"
                Image.new("RGBA", (80, 40), (255, 100, 20, 255)).save(path)
                paths.append(str(path.resolve()))
            page = self.window.pages.widget(4)
            page.schedule_layout = lambda _group_key="": None
            page.add_paths([str(root)])
            group = page.current_group()

            page.move_path_to_separate_sheet(paths[0])
            self.assertIn(paths[0], group.forced_solo_paths)
            with patch("rex_workspace.app.QApplication.focusWidget", return_value=None):
                page.undo_print_edit()
                self.assertNotIn(paths[0], group.forced_solo_paths)
                page.redo_print_edit()
                self.assertIn(paths[0], group.forced_solo_paths)

            page.remove_path_from_current_group(paths[0])
            self.assertNotIn(paths[0], group.paths)
            with patch("rex_workspace.app.QApplication.focusWidget", return_value=None):
                page.undo_print_edit()
                self.assertEqual(group.paths[0], paths[0])
                self.assertIn(paths[0], group.forced_solo_paths)
                page.redo_print_edit()
                self.assertNotIn(paths[0], group.paths)

            first_history_size = len(group.undo_stack)
            with TemporaryDirectory() as second_directory:
                Image.new("RGBA", (80, 40), (20, 120, 255, 255)).save(Path(second_directory) / "other.png")
                page.add_paths([second_directory])
                self.assertEqual(page.current_group().undo_stack, [])
                page.group_list.setCurrentRow(0)
                self.assertEqual(len(page.current_group().undo_stack), first_history_size)

    def test_mug_layout_tiles_hover_open_and_back(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            paths = []
            for index in range(3):
                path = root / f"print-{index}.png"
                image = Image.new("RGBA", (2551, 1146), (0, 0, 0, 0))
                image.paste((240, 80 + index * 30, 30, 255), (297, 105, 2253, 1041))
                image.save(path)
                paths.append(str(path.resolve()))
            page = self.window.pages.widget(4)
            page.schedule_layout = lambda _group_key="": None
            page.add_paths([str(root)])
            group = page.current_group()
            group.forced_solo_paths.add(paths[1])
            group.result = pack_prints(
                analyze_prints(group.paths), page.current_preset(), page.current_margins(),
                gap_mm=page.current_gap_mm(), forced_solo_paths=group.forced_solo_paths,
            )
            page.preview_tiles.resize(620, 420)

            page.set_preview_mode("tiles")
            self.assertEqual(page.preview_stack.currentWidget(), page.preview_tiles)
            self.assertEqual(len(page.preview_tiles._tiles), 2)
            self.assertEqual(page.single_view_button.text(), "")
            self.assertEqual(page.tiles_view_button.text(), "")
            self.assertFalse(page.single_view_button.icon().isNull())
            self.assertFalse(page.tiles_view_button.icon().isNull())
            self.assertEqual(page.single_view_button.toolTip(), "По одной")
            self.assertEqual(page.tiles_view_button.toolTip(), "Плитки")

            page.preview_tiles._tile_hovered(0, True)
            self.assertFalse(page.preview_tiles._hover_preview.isHidden())
            page.preview_tiles._tile_hovered(0, False)
            self.assertTrue(page.preview_tiles._hover_preview.isHidden())
            page.preview_tiles.sheet_clicked.emit(1)
            self.assertEqual(page.preview_stack.currentWidget(), page.preview_image)
            self.assertFalse(page.back_to_tiles_button.isHidden())
            page.back_to_tiles()
            self.assertEqual(page.preview_stack.currentWidget(), page.preview_tiles)
            self.assertTrue(page.back_to_tiles_button.isHidden())

            page.set_preview_mode("single")
            cached_count = len(group.preview_cache)
            page.set_preview_mode("tiles")
            self.assertEqual(len(group.preview_cache), cached_count)

            group.preview_index = 0
            page.next_shortcut.activated.emit()
            self.assertEqual(group.preview_index, 1)

    def test_sidebar_stays_compact(self):
        sidebar = self.window.sidebar
        self.assertEqual(sidebar.maximumWidth(), 56)
        sidebar.set_expanded(True, animate=False)
        self.assertEqual(sidebar.maximumWidth(), 56)
        self.assertFalse(sidebar.buttons[0].title_label.isVisible())

    def test_sidebar_icons_use_consistent_geometry(self):
        sidebar = self.window.sidebar
        self.assertTrue(all(button.icon_label.size().width() == 40 for button in sidebar.buttons))
        self.assertTrue(all(button.icon_label.size().height() == 40 for button in sidebar.buttons))
        self.assertFalse(sidebar.buttons[0].icon_label.pixmap().isNull())

    def test_route_review_models_cover_pdf_and_terminal_results(self):
        self.assertTrue(hasattr(workspace_data, "RouteDestination"))
        self.assertTrue(hasattr(workspace_data, "FinalRouteReview"))
        results = workspace_data.DEMO_FINAL_RESULTS
        self.assertTrue(any(item.result_type == "Папка принтов" for item in results))
        self.assertTrue(any(item.result_type == "Файл раскладки" for item in results))
        grouped = [item for item in results if item.source_delivery == results[0].source_delivery]
        self.assertGreaterEqual(len(grouped), 2)

    def test_selected_pdf_destinations_can_be_changed_without_pipeline_profile(self):
        supplies = self.window.pages.widget(0)
        delivery = workspace_data.DeliveryPdf("test.pdf", "/tmp/test.pdf", "WB", "Store", (), [], status="Готово", profile="Профиль", destinations=[workspace_data.RouteDestination("Локальная папка", "Копировать", "/tmp/source", "node")])
        supplies.items.append(delivery)
        supplies.rebuild_queue()
        supplies.select_delivery(0)
        original_profile = delivery.profile
        original_destinations = list(delivery.destinations)
        replacement = workspace_data.RouteDestination("Локальная папка", "Переместить", "/tmp/manual", "Ручная правка", True)
        try:
            supplies.edit_destination(0, replacement)
            self.assertEqual(delivery.destinations[0].path, "/tmp/manual")
            self.assertEqual(delivery.status, "Изменено вручную")
            self.assertEqual(delivery.profile, original_profile)
        finally:
            delivery.destinations[:] = original_destinations

    def test_each_supply_is_one_pdf_with_articles_inside(self):
        for supply in DEMO_SUPPLIES:
            self.assertTrue(supply.file_name.lower().endswith(".pdf"))
            self.assertEqual(supply.article_count, sum(count for _store, count in supply.parsed_stores))

    def test_batch_import_collects_pdf_files_and_folders(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            nested = root / "nested"
            nested.mkdir()
            first = root / "first.pdf"
            second = nested / "second.PDF"
            ignored = root / "notes.txt"
            first.write_bytes(b"pdf")
            second.write_bytes(b"pdf")
            ignored.write_text("ignore", encoding="utf-8")
            paths = collect_pdf_paths((root, first))
            self.assertEqual(paths, [str(first.resolve()), str(second.resolve())])

    def test_dropped_pdfs_appear_directly_in_queue(self):
        with TemporaryDirectory() as directory:
            first = Path(directory) / "first.pdf"
            second = Path(directory) / "second.pdf"
            first.write_bytes(b"pdf")
            second.write_bytes(b"pdf")
            supplies = self.window.pages.widget(0)
            added = supplies.add_pdf_paths((str(first), str(second)))
            self.assertEqual(added, 2)
            self.assertEqual(len(supplies.items), 2)
            self.assertEqual(supplies.items[-1].status, "Разбор PDF")
            self.assertEqual(supplies.items[-1].destinations, [])

    def test_missing_route_blocks_batch_confirmation(self):
        supplies = self.window.pages.widget(0)
        delivery = workspace_data.DeliveryPdf("test.pdf", "/tmp/test.pdf", "WB", "Store", (), [], status="Требует проверки", profile="Профиль")
        supplies.items.append(delivery)
        supplies.rebuild_queue()
        self.assertFalse(supplies.confirm_button.isEnabled())
        missing = 0
        supplies.select_delivery(missing)
        destination = workspace_data.RouteDestination("Локально", "Копировать", "/tmp/Поставки/Проверка", "Ручная правка", True)
        try:
            supplies.add_destination(destination)
            self.assertTrue(supplies.confirm_button.isEnabled())
        finally:
            delivery.destinations.clear()

    def test_supplies_page_has_only_distribution_actions(self):
        supplies = self.window.pages.widget(0)
        button_texts = [widget.text() for widget in supplies.findChildren(QPushButton)]
        self.assertIn("Проверить и отправить", button_texts)
        self.assertNotIn("＋  Новая поставка", button_texts)
        self.assertNotIn("Распределить найденные принты", button_texts)

    def test_delivery_review_requires_confirmation(self):
        dialog = DeliveryReviewDialog(DEMO_DELIVERIES, self.window)
        buttons = [button.text() for button in dialog.findChildren(QPushButton)]
        self.assertIn("Подтвердить отправку", buttons)
        table = dialog.findChild(QTableWidget)
        self.assertEqual(table.columnCount(), 2)
        self.assertIn("→", table.item(0, 1).text())
        dialog.close()

    def test_final_processing_reviews_only_terminal_results(self):
        final_page = self.window.pages.widget(3)
        self.assertEqual(len(final_page.queue_rows), 0)
        labels = [widget.text() for widget in final_page.findChildren(QLabel)]
        self.assertNotIn("Слова выбранной папки", labels)
        self.assertEqual(final_page.destination_list.count(), 0)

    def test_settings_are_local_only(self):
        settings = self.window.pages.widget(7)
        tabs = settings.findChild(QTabWidget)
        self.assertIsNotNone(tabs)
        self.assertEqual(tabs.count(), 4)
        self.assertEqual([tabs.tabText(index) for index in range(tabs.count())], [
            "Подтипы и ключевые слова", "Общее", "RexArticles", "RexResizer",
        ])
        self.assertIsNone(settings.findChild(QLineEdit, "yandexToken"))
        self.assertIsNone(self.window.sidebar.findChild(QLabel, "cloudTitle"))

    def test_general_settings_contains_shared_working_path(self):
        settings = self.window.pages.widget(7)
        settings.tabs.setCurrentIndex(1)
        general = settings.tabs.currentWidget()
        parent_path = general.findChild(QLineEdit, "workingParentPath")
        working_path = general.findChild(QLineEdit, "workingFolderPath")
        choose = next((widget for widget in general.findChildren(QPushButton) if widget.text() == "Выбрать папку"), None)
        self.assertIsNotNone(parent_path)
        self.assertTrue(parent_path.isReadOnly())
        self.assertIsNotNone(working_path)
        self.assertTrue(working_path.text().endswith("/Найденные_принты_все"))
        self.assertIsNotNone(choose)
        self.assertNotIn("Магазины", [settings.tabs.tabText(index) for index in range(settings.tabs.count())])

    def test_rexarticles_keeps_original_work_layout(self):
        articles = self.window.pages.widget(1)
        buttons = [widget.text() for widget in articles.findChildren(QPushButton)]
        self.assertIn("📂  Загрузить", buttons)
        self.assertIn("▶  Запустить", buttons)
        self.assertIn("⌫  Очистить", buttons)
        self.assertIn("⚙  Настройки", buttons)
        self.assertFalse(any("Рабочий стол" in text for text in buttons))
        self.assertFalse(any("Перетащите PDF" in widget.text() for widget in articles.findChildren(QLabel)))
        self.assertEqual(articles.tree.columnCount(), 6)
        self.assertEqual(
            [articles.tree.headerItem().text(index) for index in range(articles.tree.columnCount())],
            ["Поставка / Артикул", "Магазин / Размер", "Папка", "Далее", "Прогресс", "Действия"],
        )

    def test_rexarticles_next_step_uses_saved_execution_plan(self):
        manual = ExecutionPlan(manual_inputs=("/layouts/Store 16.10",))
        final = ExecutionPlan(final_actions=[
            PlannedAction("final", "prints", "Локально", "Копировать", "/ready/Store 16.10", "ready")
        ])
        multiple = ExecutionPlan(final_actions=[
            PlannedAction("final", "prints", "Локально", "Копировать", "/ready/one", "one"),
            PlannedAction("final", "prints", "Локально", "Копировать", "/archive/two", "two"),
        ])
        self.assertEqual(describe_articles_next_step(ExecutionPlan(requires_mug_layout=True))[0], "Автораскладка кружек")
        self.assertEqual(describe_articles_next_step(ExecutionPlan(requires_resizer=True))[0], "RexResizer")
        self.assertEqual(describe_articles_next_step(manual), ("Ручная · Store 16.10", "/layouts/Store 16.10"))
        self.assertEqual(describe_articles_next_step(final), ("Папка · Store 16.10", "/ready/Store 16.10"))
        self.assertEqual(describe_articles_next_step(multiple)[0], "2 папок")
        self.assertEqual(describe_articles_next_step(ExecutionPlan(errors=["Некорректный профиль"]))[0], "Требует настройки")

    def test_rexresizer_uses_articles_toolbar_without_output_path(self):
        resizer = self.window.pages.widget(2)
        buttons = resizer.findChildren(QPushButton)
        texts = [widget.text() for widget in buttons]
        self.assertTrue(any("База принтов" in text for text in texts))
        self.assertTrue(any("Загрузить файлы" in text for text in texts))
        self.assertTrue(any("Обработать пачку" in text for text in texts))
        self.assertTrue(any("Обработать все" in text for text in texts))
        self.assertTrue(all(widget.objectName() == "articlesToolButton" for widget in buttons[:3]))
        self.assertNotIn("Выбрать папку", texts)
        self.assertFalse(any("Перетащите изображения" in widget.text() for widget in resizer.findChildren(QLabel)))
        self.assertFalse(any("Настройки" in text for text in texts))
        self.assertEqual(resizer.table.columnCount(), 9)
        self.assertTrue(resizer.table.alternatingRowColors())

    def test_rexresizer_folder_panel_is_resizable_and_only_file_column_absorbs_width(self):
        self.window.resize(1400, 800)
        self.window.pages.setCurrentIndex(2)
        self.window.show()
        self.app.processEvents()
        resizer = self.window.pages.widget(2)
        self.assertIsInstance(resizer.body_splitter, QSplitter)
        self.assertAlmostEqual(resizer.body_splitter.sizes()[0], 247, delta=2)
        before = [resizer.table.columnWidth(column) for column in range(resizer.table.columnCount())]
        available = sum(resizer.body_splitter.sizes())
        resizer.body_splitter.setSizes([327, available - 327])
        self.app.processEvents()
        after = [resizer.table.columnWidth(column) for column in range(resizer.table.columnCount())]
        self.assertGreater(resizer.body_splitter.sizes()[0], 247)
        self.assertLess(after[1], before[1])
        self.assertEqual(after[:1] + after[2:], before[:1] + before[2:])

    def test_rexresizer_workflow_folders_show_supply_names_without_changing_paths(self):
        from rex_workspace.workflow import WorkflowJob, WorkflowStage

        resizer = self.window.pages.widget(2)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            current_folder = root / "Никита озон сорт лист 16.10"
            legacy_folder = root / "jobs" / "legacy-id" / "Принты"
            manual_folder = root / "Ручная папка"
            for folder, file_name in (
                (current_folder, "current.png"),
                (legacy_folder, "legacy.png"),
                (manual_folder, "manual.png"),
            ):
                folder.mkdir(parents=True)
                Image.new("RGBA", (40, 30), (255, 0, 0, 255)).save(folder / file_name)

            current = WorkflowJob.create(
                str(root / "Никита озон сорт лист 16.10.pdf"), "Ozon", "Никита", (), "default", {},
            )
            current.stage = WorkflowStage.RESIZER_REVIEW
            current.print_folder = str(current_folder)
            legacy = WorkflowJob.create(str(root / "Поставка 2.pdf"), "WB", "Store", (), "default", {})
            legacy.stage = WorkflowStage.RESIZER_REVIEW
            legacy.print_folder = str(legacy_folder)
            self.window.workflow_repository.save_job(current)
            self.window.workflow_repository.save_job(legacy)

            with patch("rex_workspace.rexresizer_engine.history_entry", return_value=None):
                resizer.refresh_workflow_jobs()

            current_scope = ("folder", str(current_folder.resolve()))
            legacy_scope = ("folder", str(legacy_folder.resolve()))
            current_item = self._resizer_scope_item(resizer, current_scope)
            legacy_item = self._resizer_scope_item(resizer, legacy_scope)
            self.assertEqual(current_item.text(), "Никита озон сорт лист 16.10 · 1")
            self.assertEqual(legacy_item.text(), "Поставка 2 · 1")
            self.assertEqual(legacy_item.data(Qt.ItemDataRole.UserRole), legacy_scope)
            resizer.folder_list.setCurrentItem(legacy_item)
            self.assertEqual(Path(resizer.visible_files[0]["path"]).parent, legacy_folder.resolve())

            with patch("rex_workspace.rexresizer_engine.history_entry", return_value=None):
                resizer.add_paths((str(manual_folder),))
            manual_item = self._resizer_scope_item(resizer, ("folder", str(manual_folder.resolve())))
            self.assertEqual(manual_item.text(), "Ручная папка · 1")

    def test_rexresizer_folder_selection_filters_rows_and_preserves_values(self):
        resizer = self.window.pages.widget(2)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first_folder = root / "Папка 2"
            second_folder = root / "Папка 10"
            first_folder.mkdir()
            second_folder.mkdir()
            first = first_folder / "first [M].png"
            second = second_folder / "second [L].png"
            loose = root / "loose [XL].png"
            for path in (first, second, loose):
                Image.new("RGBA", (40, 30), (255, 0, 0, 255)).save(path)
            with patch("rex_workspace.rexresizer_engine.history_entry", return_value=None):
                resizer.add_paths([str(first_folder), str(second_folder), str(loose)])

            self.assertEqual(resizer.folder_list.count(), 4)
            folder_scopes = [
                resizer.folder_list.item(index).data(Qt.ItemDataRole.UserRole)
                for index in range(1, 3)
            ]
            self.assertEqual(folder_scopes, [
                ("folder", str(first_folder.resolve())),
                ("folder", str(second_folder.resolve())),
            ])
            first_item = self._resizer_scope_item(resizer, ("folder", str(first_folder.resolve())))
            all_item = self._resizer_scope_item(resizer, resizer.ALL_SCOPE)
            single_item = self._resizer_scope_item(resizer, resizer.SINGLE_SCOPE)
            resizer.folder_list.setCurrentItem(first_item)
            self.assertEqual(resizer.table.rowCount(), 1)
            self.assertEqual(resizer.table.item(0, 1).text(), first.name)
            resizer.files[0]["width"] = "17"
            resizer.folder_list.setCurrentItem(single_item)
            self.assertEqual(resizer.table.item(0, 1).text(), loose.name)
            resizer.folder_list.setCurrentItem(first_item)
            self.assertEqual(resizer.table.cellWidget(0, 6).text(), "17")
            resizer.folder_list.setCurrentItem(all_item)
            self.assertEqual(resizer.table.rowCount(), 3)
            self.assertFalse(resizer.process_action.isEnabled())

    def test_rexresizer_batch_and_all_processing_use_expected_groups(self):
        resizer = self.window.pages.widget(2)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first_folder = root / "first"
            second_folder = root / "second"
            first_folder.mkdir()
            second_folder.mkdir()
            first = first_folder / "first.png"
            second = second_folder / "second.png"
            loose = root / "loose.png"
            for path in (first, second, loose):
                Image.new("RGBA", (40, 30), (255, 0, 0, 255)).save(path)
            with patch("rex_workspace.rexresizer_engine.history_entry", return_value=None):
                resizer.add_paths([str(first_folder), str(second_folder), str(loose)])
            for data in resizer.files:
                data["width"] = "10"

            first_item = self._resizer_scope_item(resizer, ("folder", str(first_folder.resolve())))
            second_item = self._resizer_scope_item(resizer, ("folder", str(second_folder.resolve())))
            resizer.folder_list.setCurrentItem(first_item)
            captured = []
            with patch.object(resizer.resize_service, "process", side_effect=lambda tasks: captured.append(tasks)):
                resizer.process()
            self.assertEqual([Path(task["path"]).name for task in captured[-1]], [first.name])
            resizer._batch_finished()

            second_item = self._resizer_scope_item(resizer, ("folder", str(second_folder.resolve())))
            second_item.setCheckState(Qt.CheckState.Unchecked)
            with patch.object(resizer.resize_service, "process", side_effect=lambda tasks: captured.append(tasks)):
                resizer.process_all()
            self.assertEqual({Path(task["path"]).name for task in captured[-1]}, {first.name, loose.name})
            resizer._batch_finished()

    def test_rexresizer_processed_folder_requires_explicit_reprocessing(self):
        resizer = self.window.pages.widget(2)
        with TemporaryDirectory() as directory:
            folder = Path(directory) / "processed"
            folder.mkdir()
            source = folder / "ready.png"
            Image.new("RGBA", (40, 30), (255, 0, 0, 255)).save(source)
            with patch("rex_workspace.rexresizer_engine.history_entry", return_value=None):
                resizer.add_paths([str(folder)])
            data = resizer.files[0]
            data["width"] = "10"
            output = resizer._output_for(data)
            output.parent.mkdir()
            Image.new("RGBA", (40, 30), (255, 0, 0, 255)).save(output)
            resizer._refresh_folders()
            folder_item = self._resizer_scope_item(resizer, ("folder", str(folder.resolve())))
            self.assertEqual(folder_item.checkState(), Qt.CheckState.Unchecked)
            self.assertEqual(resizer._eligible_all_files(), [])
            folder_item.setCheckState(Qt.CheckState.Checked)
            self.assertEqual(resizer._eligible_all_files(), [data])

    def test_rexresizer_global_values_and_row_removal_are_scope_local(self):
        resizer = self.window.pages.widget(2)
        config = self._range_config()
        config["stores"]["Другой"] = {"types": ["Новый тип"], "placements": ["Грудь"], "presets": {}}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first_folder = root / "first"
            second_folder = root / "second"
            first_folder.mkdir()
            second_folder.mkdir()
            first = first_folder / "first.png"
            second = second_folder / "second.png"
            for path in (first, second):
                Image.new("RGBA", (40, 30), (255, 0, 0, 255)).save(path)
            with patch("rex_workspace.app.load_resizer_config", return_value=config), patch("rex_workspace.rexresizer_engine.history_entry", return_value=None):
                resizer.add_paths([str(first_folder), str(second_folder)])
                first_item = self._resizer_scope_item(resizer, ("folder", str(first_folder.resolve())))
                resizer.folder_list.setCurrentItem(first_item)
                resizer.global_store.setCurrentText("Другой")
                resizer.global_type.setCurrentText("Новый тип")
            first_data = next(data for data in resizer.files if Path(data["path"]).name == first.name)
            second_data = next(data for data in resizer.files if Path(data["path"]).name == second.name)
            self.assertEqual((first_data["store"], first_data["type"]), ("Другой", "Новый тип"))
            self.assertNotEqual(second_data["store"], "Другой")
            resizer.remove_file(first_data)
            self.assertTrue(first.exists())
            self.assertNotIn(first_data, resizer.files)

    def test_rexresizer_async_result_tracks_file_across_folder_switch(self):
        resizer = self.window.pages.widget(2)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first_folder = root / "first"
            second_folder = root / "second"
            first_folder.mkdir()
            second_folder.mkdir()
            first = first_folder / "first.png"
            second = second_folder / "second.png"
            for path in (first, second):
                Image.new("RGBA", (40, 30), (255, 0, 0, 255)).save(path)
            with patch("rex_workspace.rexresizer_engine.history_entry", return_value=None):
                resizer.add_paths([str(first_folder), str(second_folder)])
            first_data = next(data for data in resizer.files if Path(data["path"]).name == first.name)
            first_data["width"] = "10"
            resizer.folder_list.setCurrentItem(self._resizer_scope_item(resizer, ("folder", str(first_folder.resolve()))))
            with patch.object(resizer.resize_service, "process"):
                resizer.process()
            resizer.folder_list.setCurrentItem(self._resizer_scope_item(resizer, ("folder", str(second_folder.resolve()))))
            with patch("rex_workspace.app.save_history"):
                resizer._item_finished(0, True, "")
            self.assertEqual(first_data["status"], "Готово")
            self.assertEqual(resizer.table.item(0, 1).text(), second.name)
            resizer._batch_finished()

    def test_rexresizer_choice_columns_fit_longest_available_value(self):
        resizer = self.window.pages.widget(2)
        config = self._range_config()
        store = "Никита озон"
        image_type = "Особый тип принта с длинным названием"
        placement = "Очень длинное расположение принта"
        config["stores"][store] = {"types": [image_type], "placements": [placement], "presets": {}}
        with TemporaryDirectory() as directory:
            source = Path(directory) / "adaptive.png"
            Image.new("RGBA", (40, 30), (255, 0, 0, 255)).save(source)
            with patch("rex_workspace.app.load_resizer_config", return_value=config), patch("rex_workspace.rexresizer_engine.history_entry", return_value=None):
                resizer.add_paths([str(source)])
                resizer.files[0].update(store=store, type=image_type, placement=placement)
                resizer._render()
            resizer.show()
            self.app.processEvents()
            for column, value in ((3, store), (4, image_type), (5, placement)):
                combo = resizer.table.cellWidget(0, column)
                self.assertEqual(resizer.table.horizontalHeader().sectionResizeMode(column), QHeaderView.ResizeMode.ResizeToContents)
                self.assertEqual(combo.currentText(), value)
                self.assertGreaterEqual(combo.width(), combo.sizeHint().width())

    def test_rexresizer_action_buttons_share_size_and_vertical_alignment(self):
        resizer = self.window.pages.widget(2)
        self.window.pages.setCurrentIndex(2)
        self.window.show()
        self.app.processEvents()
        self.assertEqual(resizer.process_action.size().width(), 95)
        self.assertEqual(resizer.process_action.size().height(), 40)
        self.assertEqual(resizer.process_all_action.size(), resizer.continue_action.size())
        self.assertEqual(resizer.process_all_action.size().width(), 190)
        self.assertEqual(resizer.process_all_action.size().height(), 40)
        toolbar_layout = resizer.process_action.parentWidget().layout()
        actions = resizer.toolbar.findChildren(QPushButton, options=Qt.FindChildOption.FindDirectChildrenOnly)
        self.assertEqual(len(actions), 6)
        for action in actions:
            alignment = toolbar_layout.itemAt(toolbar_layout.indexOf(action)).alignment()
            self.assertTrue(alignment & Qt.AlignmentFlag.AlignVCenter)
            self.assertEqual(action.geometry().center().y(), resizer.toolbar.rect().center().y())
        self.assertTrue(resizer.process_action.property("resizerAction"))
        self.assertTrue(resizer.process_all_action.property("resizerAction"))
        self.assertTrue(resizer.continue_action.property("resizerAction"))

    def test_rexresizer_rows_have_preview_and_setting_dropdowns(self):
        resizer = self.window.pages.widget(2)
        with TemporaryDirectory() as directory:
            source = Path(directory) / "new-print [XL Спина].png"
            Image.new("RGBA", (40, 30), (255, 0, 0, 255)).save(source)
            with patch("rex_workspace.rexresizer_engine.history_entry", return_value=None):
                resizer.add_paths([str(source)])
            self.assertEqual(resizer.table.cellWidget(0, 0).objectName(), "thumbnailButton")
            self.assertIsInstance(resizer.table.cellWidget(0, 3), QComboBox)
            self.assertIsInstance(resizer.table.cellWidget(0, 4), QComboBox)
            self.assertIsInstance(resizer.table.cellWidget(0, 5), QComboBox)
            self.assertIsInstance(resizer.table.cellWidget(0, 2), QLineEdit)
            self.assertIsInstance(resizer.table.cellWidget(0, 6), QLineEdit)
            self.assertIsInstance(resizer.table.cellWidget(0, 7), QLineEdit)
            self.assertEqual(resizer.table.cellWidget(0, 8).text(), "×")
            resizer.show()
            self.app.processEvents()
            for column in (3, 4, 5):
                combo = resizer.table.cellWidget(0, column)
                self.assertTrue(combo.property("resizerMainCell"))
                self.assertGreaterEqual(combo.width(), combo.sizeHint().width())
            for column in (2, 6, 7):
                self.assertTrue(resizer.table.cellWidget(0, column).property("resizerMainCell"))

    def test_rexresizer_parameter_editors_have_uniform_six_pixel_gaps(self):
        resizer = self.window.pages.widget(2)
        self.window.pages.setCurrentIndex(2)
        with TemporaryDirectory() as directory:
            source = Path(directory) / "spacing.png"
            Image.new("RGBA", (40, 30), (255, 0, 0, 255)).save(source)
            with patch("rex_workspace.rexresizer_engine.history_entry", return_value=None):
                resizer.add_paths([str(source)])
            self.window.resize(1600, 800)
            self.window.show()
            self.app.processEvents()

            image = resizer.table.viewport().grab().toImage()
            editor_colours = {"#202833", "#2b3543"}

            def painted_span(column):
                editor = resizer.table.cellWidget(0, column)
                geometry = editor.geometry()
                y = geometry.center().y()
                painted = [
                    x for x in range(geometry.left(), geometry.right() + 1)
                    if image.pixelColor(x, y).name() in editor_colours
                ]
                self.assertTrue(painted, f"Редактор столбца {column} не отрисован")
                return min(painted), max(painted)

            spans = [painted_span(column) for column in range(2, 8)]
            gaps = [right_span[0] - left_span[1] - 1 for left_span, right_span in zip(spans, spans[1:])]
            for gap in gaps:
                self.assertAlmostEqual(gap, 6, delta=1, msg=f"Неодинаковые отступы: {gaps}; границы: {spans}")

    def test_rexresizer_parameter_change_keeps_existing_row_widgets(self):
        resizer = self.window.pages.widget(2)
        with TemporaryDirectory() as directory:
            source = Path(directory) / "new-print [XL Спина].png"
            Image.new("RGBA", (40, 30), (255, 0, 0, 255)).save(source)
            with patch("rex_workspace.rexresizer_engine.history_entry", return_value=None):
                resizer.add_paths([str(source)])
            preview = resizer.table.cellWidget(0, 0)
            placement = resizer.table.cellWidget(0, 5)
            placement.setCurrentText("Грудь")
            self.app.processEvents()
            self.assertIs(resizer.table.cellWidget(0, 0), preview)
            self.assertIs(resizer.table.cellWidget(0, 5), placement)
            self.assertEqual(resizer.files[0]["placement"], "Грудь")

    def test_rexresizer_parameter_switch_batches_table_repaint(self):
        resizer = self.window.pages.widget(2)
        with TemporaryDirectory() as directory:
            source = Path(directory) / "switch.png"
            Image.new("RGBA", (40, 30), (255, 0, 0, 255)).save(source)
            with patch("rex_workspace.rexresizer_engine.history_entry", return_value=None):
                resizer.add_paths([str(source)])
            config = self._range_config()
            resizer.files[0]["store"] = "Настя"
            with patch("rex_workspace.app.load_resizer_config", return_value=config):
                resizer._render()
                placement = resizer.table.cellWidget(0, 5)
                update_states = []
                resize_columns = resizer._resize_choice_columns

                def record_resize(current_config=None):
                    update_states.append(resizer.table.updatesEnabled())
                    resize_columns(current_config)

                with patch.object(resizer, "_resize_choice_columns", side_effect=record_resize):
                    changed_value = "" if placement.currentText() else "Грудь"
                    resizer._combo_changed(0, "placement", changed_value)

            self.assertEqual(update_states, [False])
            self.assertTrue(resizer.table.updatesEnabled())

    def test_rexresizer_preview_shows_all_database_information(self):
        data = {"name": "ART.png", "path": "/missing.png", "base": "ART"}
        rows = [{"size": "XL", "width": 28, "height": 36, "store": "Store", "type": "Обычные", "placement": "Грудь"}]
        with patch("rex_workspace.app.print_sizes", return_value=rows):
            dialog = ResizerPreviewDialog(data, self.window)
            table = dialog.findChild(QTableWidget, "previewDatabaseTable")
            self.assertIsNotNone(table)
            self.assertEqual(table.columnCount(), 6)
            self.assertEqual(table.item(0, 3).text(), "Store")
            dialog.close()

    def test_rexresizer_settings_hide_result_organization(self):
        settings = self.window.pages.widget(7)
        settings.tabs.setCurrentIndex(3)
        rex_page = settings.tabs.currentWidget()
        groups = [group.title() for group in rex_page.findChildren(QGroupBox)]
        self.assertNotIn("Организация результатов", groups)
        texts = [widget.text() for widget in rex_page.findChildren(QPushButton)]
        self.assertIn("Диапазоны размеров", texts)
        preset_tables = [table for table in rex_page.findChildren(QTableWidget) if table.columnCount() == 5]
        self.assertTrue(preset_tables)
        self.assertEqual(preset_tables[0].horizontalHeaderItem(3).text(), "Δ ширины")

    def test_rexresizer_preset_target_can_be_range_or_custom_size(self):
        config = self._range_config()
        store = config["stores"]["Настя"]
        store["range_presets"] = {"Обычные": {"Грудь": {"r2": [28, 36]}}}
        store["presets"] = {"Обычные": {"Грудь": {"7XL особый": [31, 39]}}}
        with (
            patch("rex_workspace.app.load_resizer_config", return_value=config),
            patch("rex_workspace.app.resizer_store_types", return_value=store["types"]),
            patch("rex_workspace.app.resizer_store_placements", return_value=store["placements"]),
            patch("rex_workspace.app.resizer_store_ranges", return_value=store["size_ranges"]),
        ):
            widget = RexResizerSettingsWidget(self.window)
            self.assertEqual(widget.sizes.rowCount(), 2)
            range_selector = widget.sizes.cellWidget(0, 0)
            custom_selector = widget.sizes.cellWidget(1, 0)
            self.assertIsInstance(range_selector, QComboBox)
            self.assertTrue(range_selector.isEditable())
            self.assertEqual(range_selector.currentText(), "XL-4XL")
            self.assertEqual(custom_selector.currentText(), "7XL особый")
            self.assertGreater(range_selector.count(), 3)
            with (
                patch("rex_workspace.app.save_range_presets") as save_ranges,
                patch("rex_workspace.app.save_resizer_preset") as save_sizes,
                patch("rex_workspace.app.QMessageBox.information"),
            ):
                widget.save_sizes()
            save_ranges.assert_called_once_with("Настя", "Обычные", "Грудь", {"r2": [28.0, 36.0]})
            save_sizes.assert_called_once_with("Настя", "Обычные", "Грудь", {"7XL особый": [31.0, 39.0]})
            widget.close()

    def test_rexresizer_unselected_ranges_are_not_inserted_or_applied(self):
        config = self._range_config()
        config["stores"]["Настя"]["range_presets"] = {}
        config["stores"]["Настя"]["presets"] = {
            "Обычные": {"Грудь": {size: [25, 33] for size in ("XS", "S", "M", "L")}}
        }
        deltas = range_deltas("Настя", "Обычные", "Грудь", config)
        self.assertTrue(all(item["width"] is None and item["height"] is None for item in deltas))

    def test_rexarticles_settings_keeps_original_sections(self):
        settings = self.window.pages.widget(7)
        settings.tabs.setCurrentIndex(2)
        rex_page = settings.tabs.currentWidget()
        self.assertIsNone(rex_page.findChild(QTabWidget, "rexArticlesSettingsTabs"))
        labels = [widget.text() for widget in rex_page.findChildren(type(settings.tabs.tabBar())) if hasattr(widget, "text")]
        self.assertNotIn("Персонализация", labels)

    def test_shared_parser_cache_is_reused_across_targets(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "supply.pdf"
            path.write_bytes(b"pdf")
            calls = []

            def parser(value):
                calls.append(value)
                return ParsedDelivery(value, "WB", "Store", (ParsedArticle("A1", "M", ""),), "Готово")

            service = PdfIngestionService(parser)
            results = []
            service.result_ready.connect(lambda path, target, result: results.append((target, result)))
            service.enqueue((str(path),), "supplies")
            service._pool.waitForDone()
            self.app.processEvents()
            service.enqueue((str(path),), "articles")
            self.app.processEvents()
            self.assertEqual(len(calls), 1)
            self.assertEqual([target for target, _result in results], ["supplies", "articles"])
            path.write_bytes(b"pdf changed")
            service.enqueue((str(path),), "supplies")
            service._pool.waitForDone()
            self.app.processEvents()
            self.assertEqual(len(calls), 2)

    def test_legacy_settings_import_is_idempotent_and_removes_cloud(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "old"
            destination = Path(directory) / "new"
            source.mkdir()
            (source / "stores.json").write_text('{"Store":{"WB":{"source":"yandex","path":"disk:/prints","matcher":"Simple"}}}', encoding="utf-8")
            (source / "manual_overrides.json").write_text('{"a":"b"}', encoding="utf-8")
            (source / "config.json").write_text('{"yandex_oauth_token":"secret","store_display_names":{"Store":"Visible"}}', encoding="utf-8")
            warnings = migrate_legacy_settings(destination, source)
            stores = __import__("json").loads((destination / "stores.json").read_text(encoding="utf-8"))
            config = __import__("json").loads((destination / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(warnings, ["Store · WB"])
            self.assertEqual(stores["Store"]["WB"]["source"], "local")
            self.assertEqual(stores["Store"]["WB"]["path"], "")
            self.assertNotIn("yandex_oauth_token", config)
            (destination / "stores.json").write_text('{"kept":{}}', encoding="utf-8")
            migrate_legacy_settings(destination, source)
            self.assertEqual((destination / "stores.json").read_text(encoding="utf-8"), '{"kept":{}}')

    def test_parser_failure_becomes_review_state(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "broken.pdf"
            path.write_bytes(b"broken")

            def parser(_value):
                raise RuntimeError("broken parser")

            service = PdfIngestionService(parser)
            results = []
            service.result_ready.connect(lambda _path, _target, result: results.append(result))
            service.enqueue((str(path),), "supplies")
            service._pool.waitForDone()
            self.app.processEvents()
            self.assertEqual(results[0].status, "Требует проверки")
            self.assertEqual(results[0].error, "broken parser")

    def test_wb_parser_extracts_store_article_size_and_location(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "wb.pdf"
            document = fitz.open()
            page = document.new_page()
            font = "/System/Library/Fonts/Supplemental/Arial Unicode.ttf"
            page.insert_font(fontname="arialu", fontfile=font)
            page.insert_text((50, 50), "Магазин: Test Store\nФутболка принт на спине\nM\nчерный\nART001\nWB", fontsize=12, fontname="arialu")
            document.save(path)
            document.close()
            result = parse_delivery(str(path))
            self.assertEqual((result.marketplace, result.store, result.status), ("WB", "Test Store", "Готово"))
            self.assertEqual(result.articles[0], ParsedArticle("ART001", "M", "СПИНА"))

    def test_ozon_parser_extracts_store_article_size_and_location(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "ozon.pdf"
            document = fitz.open()
            page = document.new_page()
            font = "/System/Library/Fonts/Supplemental/Arial Unicode.ttf"
            page.insert_font(fontname="arialu", fontfile=font)
            page.insert_text((50, 30), "Склад: Ozon Store", fontsize=10, fontname="arialu")
            xs, ys = (40, 260, 500), (50, 90, 130)
            shape = page.new_shape()
            for x in xs:
                shape.draw_line(fitz.Point(x, ys[0]), fitz.Point(x, ys[-1]))
            for y in ys:
                shape.draw_line(fitz.Point(xs[0], y), fitz.Point(xs[-1], y))
            shape.finish(color=(0, 0, 0), width=1)
            shape.commit()
            page.insert_text((50, 75), "Товар", fontsize=10, fontname="arialu")
            page.insert_text((270, 75), "Артикул", fontsize=10, fontname="arialu")
            page.insert_text((50, 115), "Футболка спина", fontsize=10, fontname="arialu")
            page.insert_text((270, 115), "OZ001, L", fontsize=10, fontname="arialu")
            document.save(path)
            document.close()
            result = parse_delivery(str(path))
            self.assertEqual((result.marketplace, result.store, result.status), ("Ozon", "Ozon Store", "Готово"))
            self.assertEqual(result.articles[0], ParsedArticle("OZ001", "L", "СПИНА"))

    def test_rexarticles_matchers_keep_original_rules(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            paths = {
                "simple_png": root / "ART-1.png",
                "simple_jpg": root / "ART-1.jpg",
                "rozenberg": root / "RB100.pdf",
                "alekseev": root / "A200.png",
                "pdf": root / "PDF300.pdf",
                "not_pdf": root / "PDF300.png",
                "krista_small": root / "K 1 (XS_XL).png",
                "krista_all": root / "K 2 (XS_6XL).png",
            }
            for path in paths.values():
                path.write_bytes(b"print")
            index = {
                "ART-1": [str(paths["simple_png"]), str(paths["simple_jpg"])],
                "RB100": [str(paths["rozenberg"])],
                "A200": [str(paths["alekseev"])],
                "PDF300": [str(paths["pdf"]), str(paths["not_pdf"])],
                "K 1 (XS_XL)": [str(paths["krista_small"])],
                "K 2 (XS_6XL)": [str(paths["krista_all"])],
            }
            self.assertEqual(SimpleMatcher(index, "S", "WB").find("ART-1", "M"), [str(paths["simple_png"])])
            self.assertEqual(RozenbergMatcher(index, "S", "WB").find("RB100-red", "M"), [str(paths["rozenberg"])])
            self.assertEqual(AlekseevMatcher(index, "S", "WB").find("A200Black", "M"), [str(paths["alekseev"])])
            self.assertEqual(PdfOnlyMatcher(index, "S", "WB").find("PDF300", "M"), [str(paths["pdf"])])
            krista = KristabellMatcher(index, "S", "WB")
            self.assertEqual(krista.find("K/1", "S"), [str(paths["krista_small"])])
            self.assertEqual(krista.find("K/2", "5XL"), [str(paths["krista_all"])])

    def test_rexarticles_searches_configured_local_folder(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            matched = root / "ART001.png"
            matched.write_bytes(b"print")
            delivery = ParsedDelivery(
                str(root / "supply.pdf"),
                "WB",
                "Test Store",
                (ParsedArticle("ART001", "M", "СПИНА"), ParsedArticle("MISSING", "L", "ПЕРЕД")),
                "Готово",
            )
            settings = {
                "Test Store": {
                    "WB": {
                        "source": "local",
                        "path": str(root),
                        "matcher": "Simple",
                        "png_only": True,
                    }
                }
            }
            with patch("rex_workspace.rexarticles_engine.load_stores", return_value=settings):
                result = search_delivery(delivery)
            self.assertEqual(result.error, "")
            self.assertEqual([item.status for item in result.articles], ["Найден", "Не найден"])
            self.assertEqual(result.articles[0].matched_path, str(matched))

    def test_rexresizer_migrates_settings_and_database_once(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "old"
            destination = root / "new"
            source.mkdir()
            (source / "settings.json").write_text('{"stores":{"Store":{"types":["Обычные"],"placements":["Грудь"],"presets":{}}}}', encoding="utf-8")
            (source / "history.db").write_bytes(b"database")
            self.assertTrue(migrate_legacy_data(destination, source))
            self.assertEqual((destination / "history.db").read_bytes(), b"database")
            (destination / "settings.json").write_text('{"kept":true}', encoding="utf-8")
            self.assertFalse(migrate_legacy_data(destination, source))
            self.assertEqual((destination / "settings.json").read_text(encoding="utf-8"), '{"kept":true}')

    def test_rexresizer_ranges_reject_duplicates_and_overlaps(self):
        with self.assertRaisesRegex(ValueError, "указан повторно"):
            validate_ranges([
                {"id": "a", "name": "XS-XL", "sizes": ["XS", "S"]},
                {"id": "b", "name": " xs-xl ", "sizes": ["M", "L"]},
            ])
        with self.assertRaisesRegex(ValueError, "уже входит"):
            validate_ranges([
                {"id": "a", "name": "XS-XL", "sizes": ["XS", " S "]},
                {"id": "b", "name": "2XL-6XL", "sizes": ["s", "2XL"]},
            ])

    def test_rexresizer_ranges_are_isolated_by_store(self):
        config = self._range_config()
        config["stores"]["Другой"] = {
            "types": ["Обычные", "Особенные"], "placements": ["Грудь"],
            "presets": {}, "size_ranges": [], "range_presets": {},
        }
        self.assertEqual(len(store_ranges("Настя", config)), 3)
        self.assertEqual(store_ranges("Другой", config), [])
        self.assertEqual(reference_candidates("Другой", "Грудь", "XL", 28, 36, config), [])

    def test_rexresizer_keeps_each_adjacent_range_delta(self):
        deltas = range_deltas("Настя", "Обычные", "Грудь", self._range_config())
        self.assertEqual([(item["width"], item["height"]) for item in deltas], [(3.0, 3.0), (2.0, 2.0)])

    def test_rexresizer_calculates_special_ranges_forward_and_backward(self):
        config = self._range_config()
        plan = calculate_special_sizes("Настя", "Грудь", "XL", 27, 35, "Обычные", config)
        for size in ("XS", "S", "M", "L"):
            self.assertEqual(plan.sizes[size], (24.0, 32.0))
        for size in ("XL", "2XL", "3XL", "4XL"):
            self.assertEqual(plan.sizes[size], (27.0, 35.0))
        for size in ("5XL", "6XL"):
            self.assertEqual(plan.sizes[size], (29.0, 37.0))
        self.assertEqual(plan.warnings, ())

    def test_rexresizer_calculates_width_and_height_independently(self):
        config = self._range_config()
        width_only = calculate_special_sizes("Настя", "Грудь", "XL", 30, None, "Обычные", config)
        self.assertEqual(width_only.sizes["XS"], (27.0, None))
        self.assertEqual(width_only.sizes["5XL"], (32.0, None))
        height_only = calculate_special_sizes("Настя", "Грудь", "XL", None, 40, "Обычные", config)
        self.assertEqual(height_only.sizes["XS"], (None, 37.0))
        self.assertEqual(height_only.sizes["5XL"], (None, 42.0))

    def test_rexresizer_reference_match_prefers_exact_and_reports_tie(self):
        config = self._range_config()
        exact = reference_candidates("Настя", "Грудь", "XL", 28, 36, config)
        self.assertEqual(exact[0], ("Обычные", 0.0))
        tied = reference_candidates("Настя", "Грудь", "XL", 19.5, None, config)
        self.assertEqual(tied[:2], [("Бок", 8.5), ("Обычные", 8.5)])
        self.assertNotIn("Особенные", [name for name, _distance in exact])

    def test_rexresizer_legacy_range_suggestion_requires_consistent_members(self):
        config = self._range_config()
        store = config["stores"]["Настя"]
        store["range_presets"] = {}
        store["presets"] = {"Обычные": {"Грудь": {size: [25, 33] for size in ("XS", "S", "M", "L")}}}
        suggestion = range_preset_info("Настя", "Обычные", "Грудь", "r1", config)
        self.assertEqual(suggestion, {"value": (25, 33), "source": "legacy", "conflict": False})
        store["presets"]["Обычные"]["Грудь"]["L"] = [26, 33]
        conflict = range_preset_info("Настя", "Обычные", "Грудь", "r1", config)
        self.assertIsNone(conflict["value"])
        self.assertTrue(conflict["conflict"])

    def test_rexresizer_database_migrates_and_saves_reference_type(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "history.db"
            with sqlite3.connect(database) as connection:
                connection.execute("""
                    CREATE TABLE print_sizes (
                        store_scope TEXT NOT NULL DEFAULT '', base_name TEXT NOT NULL,
                        size_code TEXT NOT NULL, width REAL, height REAL, store TEXT NOT NULL DEFAULT '',
                        placement TEXT NOT NULL DEFAULT '', image_type TEXT NOT NULL DEFAULT '',
                        PRIMARY KEY (store_scope, base_name, size_code)
                    )
                """)
            save_history([("Настя", "ART-1", "XL", 27, 35, "Настя", "Грудь", "Особенные", "Обычные")], database)
            rows = resizer_print_sizes("ART-1", database)
            self.assertEqual(rows[0]["type"], "Особенные")
            self.assertEqual(rows[0]["reference_type"], "Обычные")
            with sqlite3.connect(database) as connection:
                columns = {row[1] for row in connection.execute("PRAGMA table_info(print_sizes)")}
            self.assertIn("reference_type", columns)

    def test_rexresizer_parses_name_and_resizes_at_300_ppi(self):
        parsed = parse_resizer_filename("01. Print [XL Спина].png", ["Грудь", "Спина"])
        self.assertEqual(parsed, {"base": "Print", "size": "XL", "placement": "Спина"})
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.png"
            destination = Path(directory) / "result.png"
            Image.new("RGBA", (100, 50), (255, 0, 0, 128)).save(source)
            resize_to_cm(str(source), 2.54, None, str(destination))
            with Image.open(destination) as result:
                self.assertEqual(result.size, (300, 150))
                self.assertEqual(result.mode, "RGBA")
                self.assertAlmostEqual(result.info["dpi"][0], 300, delta=1)

    def test_rexresizer_database_uses_article_sidebar_and_size_details(self):
        size_rows = [{
            "size": "XL", "width": 28, "height": 36,
            "store": "Store with a long name", "type": "Надписи/аниме принты", "placement": "Большой принт на спине",
        }]
        with patch("rex_workspace.app.print_names", return_value=["ART-001", "ART-002"]), patch("rex_workspace.app.print_sizes", return_value=size_rows), patch("rex_workspace.app.print_preview", return_value=None):
            dialog = PrintDatabaseDialog(self.window)
            self.assertEqual(dialog.names.objectName(), "printArticleList")
            self.assertEqual(dialog.sizes.objectName(), "printSizesTable")
            self.assertEqual(dialog.sizes.columnCount(), 6)
            self.assertTrue(dialog.sizes.alternatingRowColors())
            self.assertFalse(dialog.sizes.showGrid())
            self.assertTrue(all(dialog.sizes.horizontalHeader().sectionResizeMode(column) == QHeaderView.ResizeMode.Stretch for column in (0, 1, 2)))
            self.assertTrue(all(dialog.sizes.horizontalHeader().sectionResizeMode(column) == QHeaderView.ResizeMode.ResizeToContents for column in (3, 4, 5)))
            dialog.show()
            self.app.processEvents()
            self.assertGreaterEqual(dialog.sizes.horizontalHeader().length(), dialog.sizes.viewport().width())
            self.assertEqual(dialog.names.count(), 2)
            dialog.names.setCurrentRow(0)
            self.app.processEvents()
            self.assertEqual(dialog.names.item(0).text(), "ART-001")
            self.assertEqual(dialog.title.text(), "ART-001")
            self.assertEqual(dialog.sizes.item(0, 0).text(), "XL")
            size_editor = dialog.sizes.cellWidget(0, 0).findChild(QLineEdit)
            self.assertIsInstance(size_editor, QLineEdit)
            self.assertEqual(size_editor.focusPolicy(), Qt.FocusPolicy.ClickFocus)
            self.assertEqual(dialog.sizes.rowHeight(0), 36)
            self.assertIsInstance(dialog.sizes.cellWidget(0, 3).findChild(QComboBox), QComboBox)
            for column, value in ((3, size_rows[0]["store"]), (4, size_rows[0]["type"]), (5, size_rows[0]["placement"])):
                container = dialog.sizes.cellWidget(0, column)
                editor = container.findChild(QComboBox)
                self.assertEqual(editor.currentText(), value)
                self.assertGreaterEqual(editor.width(), editor.sizeHint().width())
                self.assertGreater(editor.geometry().top(), 0)
                self.assertLess(editor.geometry().bottom(), container.rect().bottom())
            store_container = dialog.sizes.cellWidget(0, 3)
            type_container = dialog.sizes.cellWidget(0, 4)
            store_editor = store_container.findChild(QComboBox)
            type_editor = type_container.findChild(QComboBox)
            store_right = store_container.geometry().left() + store_editor.geometry().right()
            type_left = type_container.geometry().left() + type_editor.geometry().left()
            self.assertGreater(type_left - store_right - 1, 0)
            self.assertLessEqual(type_left - store_right - 1, 6)
            self.assertNotIn("Источник", [dialog.sizes.horizontalHeaderItem(index).text() for index in range(dialog.sizes.columnCount())])
            self.assertEqual(dialog.preview.objectName(), "printDatabasePreview")
            updated_row = {**size_rows[0], "width": 29, "reference_type": ""}
            with patch("rex_workspace.app.update_print_size", return_value=updated_row) as update:
                width = dialog.sizes.cellWidget(0, 1).findChild(QLineEdit)
                width.setText("29")
                width.editingFinished.emit()
            update.assert_called_once()
            self.assertEqual(dialog.rows[0]["width"], 29)
            dialog.close()

    def test_rexresizer_preview_is_compact_and_replaces_same_store_article(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "history.db"
            previews = root / "previews"
            first = root / "first.png"
            second = root / "second.png"
            Image.new("RGBA", (1200, 800), (255, 0, 0, 120)).save(first)
            Image.new("RGBA", (800, 1200), (0, 0, 255, 180)).save(second)
            first_result = create_print_preview(str(first), "Store", "ART", database, previews)
            second_result = create_print_preview(str(second), "Store", "ART", database, previews)
            self.assertEqual(first_result["path"], second_result["path"])
            self.assertEqual(len(list(previews.glob("*.webp"))), 1)
            other_store = create_print_preview(str(first), "Other", "ART", database, previews)
            self.assertNotEqual(second_result["path"], other_store["path"])
            self.assertEqual(len(list(previews.glob("*.webp"))), 2)
            with Image.open(second_result["path"]) as preview:
                self.assertLessEqual(max(preview.size), 640)
                self.assertEqual(preview.format, "WEBP")
            stored = resizer_print_preview("ART", "Store", database, previews)
            self.assertEqual(stored["source_name"], "second.png")

    def test_rexresizer_database_edit_updates_scopes_and_preview_store(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "history.db"
            previews = root / "previews"
            source = root / "source.png"
            Image.new("RGBA", (100, 80), (0, 255, 0, 255)).save(source)
            save_history([("Old", "ART", "XL", 28, 36, "Old", "Грудь", "Обычные", "")], database)
            create_print_preview(str(source), "Old", "ART", database, previews)
            updated = update_print_size("ART", "XL", {
                "size": "2XL", "width": "29", "height": "37", "store": "New",
                "type": "Особенные", "reference_type": "Обычные", "placement": "Спина",
            }, database, previews)
            self.assertEqual(updated["size"], "2XL")
            rows = resizer_print_sizes("ART", database)
            self.assertEqual(rows[0]["store"], "New")
            self.assertEqual(rows[0]["reference_type"], "Обычные")
            self.assertIsNone(resizer_print_preview("ART", "Old", database, previews))
            self.assertTrue(Path(resizer_print_preview("ART", "New", database, previews)["path"]).is_file())

    def test_rexresizer_database_edit_rejects_duplicate_size(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "history.db"
            save_history([
                ("Store", "ART", "XL", 28, 36, "Store", "Грудь", "Обычные", ""),
                ("Store", "ART", "2XL", 30, 38, "Store", "Грудь", "Обычные", ""),
            ], database)
            with self.assertRaisesRegex(ValueError, "уже существует"):
                update_print_size("ART", "XL", {
                    "size": " 2xl ", "width": "29", "height": "37", "store": "Store",
                    "type": "Обычные", "reference_type": "", "placement": "Грудь",
                }, database, Path(directory) / "previews")
            self.assertEqual({row["size"] for row in resizer_print_sizes("ART", database)}, {"XL", "2XL"})

    def test_pipeline_layout_page_has_node_canvas(self):
        layout_page = self.window.pages.widget(6)
        canvas = layout_page.current_canvas()
        self.assertIsNotNone(canvas)
        self.assertGreaterEqual(len(canvas.scene().items()), 6)

    def test_pipeline_profiles_have_fixed_entry_and_marketplace_outputs(self):
        layout_page = self.window.pages.widget(6)
        self.assertEqual(layout_page.profile_list.count(), len(PIPELINE_PROFILES))
        canvas = layout_page.current_canvas()
        self.assertTrue(canvas.nodes["entry"].locked)
        marketplace = next(node for node in canvas.nodes.values() if node.node_type == "marketplace")
        self.assertEqual(marketplace.outputs, ("WB", "Ozon", "Не определено"))
        sorting = layout_page.canvases["sorting"]
        classifier = next(node for node in sorting.nodes.values() if node.node_type == "classifier")
        self.assertEqual(classifier.outputs, ("orders", "stickers", "Не определено"))

    def test_pipeline_folder_can_continue_branch(self):
        layout_page = self.window.pages.widget(6)
        canvas = layout_page.current_canvas()
        added = canvas.add_node("articles")
        self.assertTrue(canvas.connect_nodes("result", "Далее", added.key))
        self.assertEqual(canvas.nodes["result"].outputs, ("Далее",))

    def test_pipeline_folder_defaults_to_live_workspace_path_and_allows_custom_override(self):
        layout_page = self.window.pages.widget(6)
        canvas = layout_page.current_canvas()
        node = canvas.add_node("folder")
        self.assertEqual(node.config["path_mode"], "working")
        self.assertEqual(node.config["path"], "{working}")

        layout_page.show_node_properties(node)
        mode = layout_page.folder_path_mode_combo
        path_field = layout_page.folder_base_field
        self.assertEqual(mode.currentData(), "working")
        self.assertTrue(path_field.isReadOnly())
        self.assertEqual(path_field.text(), str(self.window.workspace_settings.working_root))

        updated = WorkspaceSettings(str(Path(self.state_directory.name) / "changed"))
        self.window._workspace_settings_changed(updated)
        path_field = layout_page.folder_base_field
        self.assertEqual(path_field.text(), str(updated.working_root))

        with TemporaryDirectory() as directory:
            with patch("rex_workspace.app.QFileDialog.getExistingDirectory", return_value=directory):
                mode = layout_page.folder_path_mode_combo
                mode.setCurrentIndex(mode.findData("custom"))
            self.assertEqual(node.config["path_mode"], "custom")
            self.assertEqual(node.config["path"], directory)
            path_field = layout_page.folder_base_field
            self.assertFalse(path_field.isReadOnly())

    def test_pipeline_folder_cancelled_custom_picker_keeps_working_mode(self):
        layout_page = self.window.pages.widget(6)
        node = layout_page.current_canvas().add_node("folder")
        layout_page.show_node_properties(node)
        mode = layout_page.folder_path_mode_combo

        with patch("rex_workspace.app.QFileDialog.getExistingDirectory", return_value=""):
            mode.setCurrentIndex(mode.findData("custom"))

        self.assertEqual(node.config["path_mode"], "working")
        self.assertEqual(node.config["path"], "{working}")

    def test_pipeline_legacy_folder_uses_system_local_picker(self):
        layout_page = self.window.pages.widget(6)
        node = layout_page.current_canvas().nodes["result"]
        self.assertEqual(node.config["storage"], "Требует настройки")
        with TemporaryDirectory() as directory:
            field = QLineEdit()
            with patch("rex_workspace.app.QFileDialog.getExistingDirectory", return_value=directory):
                layout_page._browse_node_path(node, "path", field)
            self.assertEqual(node.config["storage"], "Локально")
            self.assertEqual(node.config["path"], directory)
            self.assertNotIn("legacy_path", node.config)

    def test_pipeline_parallel_move_is_marked_invalid(self):
        layout_page = self.window.pages.widget(6)
        canvas = layout_page.current_canvas()
        moving = canvas.add_node("folder", config={"storage": "Локально", "action": "Переместить", "path": "{working}"})
        self.assertTrue(canvas.connect_nodes("entry", "PDF", moving.key))
        self.assertTrue(moving.invalid)

    def test_pipeline_undo_redo_restores_added_node(self):
        layout_page = self.window.pages.widget(6)
        canvas = layout_page.current_canvas()
        initial = len(canvas.nodes)
        added = canvas.add_node("manual")
        self.assertIn(added.key, canvas.nodes)
        canvas.undo()
        self.assertEqual(len(canvas.nodes), initial)
        canvas.redo()
        self.assertIn(added.key, canvas.nodes)

    def test_pipeline_live_connection_and_test_path(self):
        layout_page = self.window.pages.widget(6)
        canvas = layout_page.current_canvas()
        added = canvas.add_node("manual", (300, 560))
        before = len(canvas.edges)
        canvas.begin_connection(canvas.nodes["entry"], "PDF")
        canvas.update_pending_connection(added.input_scene_position())
        canvas.finish_connection_at(added.input_scene_position())
        self.assertEqual(len(canvas.edges), before + 1)
        path = canvas.edges[-1].path()
        self.assertGreaterEqual(path.elementCount(), 4)
        points = [(path.elementAt(index).x, path.elementAt(index).y) for index in range(path.elementCount())]
        self.assertTrue(all(first[0] == second[0] or first[1] == second[1] for first, second in zip(points, points[1:])))
        canvas.set_test_mode(True)
        canvas.test_select_node(canvas.nodes["market"])
        self.assertEqual(canvas.nodes["entry"].test_state, "visited")
        self.assertEqual(canvas.nodes["market"].test_state, "current")

    def test_pipeline_nodes_snap_to_small_grid(self):
        canvas = self.window.pages.widget(6).current_canvas()
        node = canvas.add_node("manual", (317, 559))
        self.assertEqual((node.pos().x(), node.pos().y()), (320, 560))
        node.setPos(333, 571)
        self.assertEqual((node.pos().x(), node.pos().y()), (336, 576))

    def test_pipeline_except_groups_create_dynamic_outputs(self):
        layout_page = self.window.pages.widget(6)
        layout_page.profile_list.setCurrentRow(1)
        canvas = layout_page.current_canvas()
        node = canvas.nodes["except"]
        layout_page._add_except_group(node)
        self.assertEqual(node.outputs, ("group-1", "group-2", "Остальное"))
        canvas.undo()
        self.assertEqual(canvas.nodes["except"].outputs, ("group-1", "Остальное"))

    def test_pipeline_test_mode_parses_pdf_without_file_operations(self):
        with TemporaryDirectory() as directory:
            pdf = Path(directory) / "test-delivery.pdf"
            document = fitz.open()
            page = document.new_page()
            page.insert_font(fontname="arialu", fontfile="/System/Library/Fonts/Supplemental/Arial Unicode.ttf")
            page.insert_text((50, 50), "Магазин: Test Store\nФутболка\nM\nчерный\nART001\nWB", fontsize=12, fontname="arialu")
            document.save(pdf)
            document.close()
            canvas = self.window.pages.widget(6).current_canvas()
            results = []
            canvas.test_result_ready.connect(results.append)
            canvas.set_test_mode(True)
            canvas.run_test_pdf(str(pdf))
            self.assertEqual(results[-1]["parsed"].store, "Test Store")
            self.assertEqual(results[-1]["parsed"].marketplace, "WB")
            self.assertTrue(results[-1]["steps"])
            self.assertTrue(results[-1]["context"]["working"])
            self.assertEqual(
                set(results[-1]["execution_plan"]["visited_nodes"]),
                {key for key, node in canvas.nodes.items() if node.test_state == "visited"},
            )
            self.assertTrue(pdf.is_file())

    def test_pipeline_palette_contains_universal_sorting_nodes(self):
        layout_page = self.window.pages.widget(6)
        labels = {
            layout_page.node_palette.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(layout_page.node_palette.count())
        }
        self.assertTrue({"classifier", "condition", "tag", "batch", "mug_layout"}.issubset(labels))
        palette = layout_page.node_palette
        palette.resize(1000, 36)
        self.app.processEvents()
        self.assertEqual(palette.count(), 11)
        self.assertFalse(palette.isWrapping())
        self.assertGreaterEqual(palette.gridSize().width() * palette.count(), palette.viewport().width() - 10)
        self.assertTrue(all(palette.item(index).toolTip() for index in range(palette.count())))

    def test_pipeline_classifier_has_editable_outputs(self):
        canvas = self.window.pages.widget(6).current_canvas()
        node = canvas.add_node("classifier", config=PipelineCanvas.default_config("classifier"))
        self.assertEqual(node.outputs, ("orders", "stickers", "Не определено"))
        node.config["categories"].append({"id": "custom", "name": "Особый формат", "mode": "all", "rules": []})
        node.refresh()
        self.assertEqual(node.output_label("custom"), "Особый формат")

    def test_pipeline_rules_support_fields_operators_and_boolean_modes(self):
        context = {
            "extension": ".pdf",
            "file_name": "Настя Кружки день стики 05.10.pdf",
            "page_width_mm": 58.0,
            "page_height_mm": 40.0,
            "marketplace": "WB",
            "tags": ["Кардсон"],
        }
        any_group = {
            "mode": "any",
            "rules": [
                {"field": "file_name", "operator": "contains", "value": "стики"},
                {"field": "marketplace", "operator": "equals", "value": "Ozon"},
            ],
        }
        all_group = {
            "mode": "all",
            "rules": [
                {"field": "extension", "operator": "equals", "value": ".pdf"},
                {"field": "tags", "operator": "contains", "value": "Кардсон"},
                {"field": "page_width_mm", "operator": "less_than", "value": "100"},
            ],
        }
        self.assertTrue(evaluate_pipeline_rule(any_group, context))
        self.assertTrue(evaluate_pipeline_rule(all_group, context))
        self.assertFalse(evaluate_pipeline_rule({"mode": "all", "rules": [{"field": "file_name", "operator": "contains", "value": ""}]}, context))

    def test_pipeline_period_ranges_are_profile_configurable(self):
        periods = [
            {"name": "Ночь", "start": "00:00", "end": "06:00"},
            {"name": "Первая смена", "start": "06:00", "end": "14:30"},
            {"name": "Вторая смена", "start": "14:30", "end": "24:00"},
        ]
        self.assertEqual(pipeline_period(5, 59, periods), "Ночь")
        self.assertEqual(pipeline_period(6, 0, periods), "Первая смена")
        self.assertEqual(pipeline_period(20, 0, periods), "Вторая смена")
        self.assertEqual(pipeline_period(8, 0, [{"name": "Пусто", "start": "08:00", "end": "08:00"}]), "")

    def test_pipeline_template_editor_uses_visual_variable_tokens(self):
        editor = PipelineTemplateEditor([
            {"type": "variable", "value": "month"},
            {"type": "text", "value": "/"},
            {"type": "variable", "value": "date"},
        ])
        try:
            self.assertEqual(editor.segments()[0], {"type": "variable", "value": "month"})
            self.assertIn("Месяц", editor.visible_text())
            self.assertNotIn("{", editor.visible_text())
            rendered, unresolved = render_pipeline_segments(editor.segments(), {"month": "Октябрь", "date": "05.10"})
            self.assertEqual(rendered, "Октябрь/05.10")
            self.assertEqual(unresolved, [])
            editor.segment_list.setCurrentRow(0)
            self.assertEqual(editor.remove_button.text(), "Удалить")
            editor.remove_button.click()
            self.assertEqual(len(editor.segments()), 2)
        finally:
            editor.deleteLater()

    def test_pipeline_test_mode_accepts_a_batch(self):
        with TemporaryDirectory() as directory:
            paths = []
            for index in range(2):
                path = Path(directory) / f"delivery-{index}.pdf"
                document = fitz.open()
                page = document.new_page()
                page.insert_text((50, 50), f"Store {index} WB ART{index}")
                document.save(path)
                document.close()
                paths.append(str(path))
            text_path = Path(directory) / "notes.txt"
            text_path.write_text("custom workflow", encoding="utf-8")
            canvas = self.window.pages.widget(6).current_canvas()
            results = []
            canvas.test_result_ready.connect(results.append)
            canvas.set_test_mode(True)
            canvas.run_test_paths([directory])
            self.assertEqual(results[-1]["kind"], "batch")
            self.assertEqual(len(results[-1]["results"]), 3)
            self.assertEqual(results[-1]["results"][-1]["context"]["extension"], ".txt")
            visible = " ".join(widget.text() for widget in self.window.pages.widget(6).properties_content.findChildren(QLabel))
            self.assertIn("delivery-0.pdf", visible)
            self.assertIn("delivery-1.pdf", visible)
            self.assertIn("notes.txt", visible)

    def test_pipeline_test_mode_uses_injected_workspace_path(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "supply.txt"
            source.write_text("test", encoding="utf-8")
            settings = WorkspaceSettings(str(Path(directory) / "workspace"))
            profile = {
                "key": "working-test",
                "nodes": (
                    ("entry", "entry", 0, 0, {}),
                    ("folder", "folder", 220, 0, {
                        "storage": "Локально", "action": "Копировать",
                        "path_mode": "working", "path": "{working}", "template_segments": [],
                    }),
                ),
                "edges": (("entry", "PDF", "folder"),),
            }
            canvas = PipelineCanvas(profile, workspace_settings=settings)
            try:
                result = canvas.run_test_pdf(str(source), emit_result=False)
                self.assertTrue(any(str(settings.working_root) in endpoint for endpoint in result["endpoints"]))
            finally:
                canvas.deleteLater()

    def test_pipeline_allows_multiple_copy_destinations(self):
        canvas = self.window.pages.widget(6).current_canvas()
        first = canvas.add_node("folder", config={"storage": "Локально", "action": "Копировать", "path": "/one"})
        second = canvas.add_node("folder", config={"storage": "Локально", "action": "Копировать", "path": "/two"})
        self.assertTrue(canvas.connect_nodes("entry", "PDF", first.key))
        self.assertTrue(canvas.connect_nodes("entry", "PDF", second.key))
        self.assertFalse(first.invalid)
        self.assertFalse(second.invalid)

    def test_pipeline_classifier_routes_a4_and_sticker_pages(self):
        profile = {
            "nodes": (
                ("entry", "entry", 0, 0, {}),
                ("classifier", "classifier", 220, 0, PipelineCanvas.default_config("classifier")),
                ("orders", "folder", 440, 0, {"storage": "Локально", "action": "Копировать", "path": "/orders"}),
                ("stickers", "folder", 440, 180, {"storage": "Локально", "action": "Копировать", "path": "/stickers"}),
                ("review", "folder", 440, 360, {"storage": "Локально", "action": "Копировать", "path": "/review"}),
            ),
            "edges": (
                ("entry", "PDF", "classifier"),
                ("classifier", "orders", "orders"),
                ("classifier", "stickers", "stickers"),
                ("classifier", "Не определено", "review"),
            ),
        }
        canvas = PipelineCanvas(profile)
        try:
            with TemporaryDirectory() as directory:
                results = []
                for name, width, height in (
                    ("orders.pdf", 595, 842),
                    ("orders-landscape.pdf", 842, 595),
                    ("stickers.pdf", 164, 113),
                ):
                    path = Path(directory) / name
                    document = fitz.open()
                    document.new_page(width=width, height=height).insert_text((20, 20), name)
                    document.save(path)
                    document.close()
                    results.append(canvas.run_test_pdf(str(path), emit_result=False))
            destinations = [item["endpoints"] for item in results]
            self.assertTrue(any("/orders" in item for item in destinations[0]))
            self.assertTrue(any("/orders" in item for item in destinations[1]))
            self.assertTrue(any("/stickers" in item for item in destinations[2]))
            self.assertTrue(all(any("Копировать" in item for item in endpoint) for endpoint in destinations))
            self.assertEqual(results[0]["context"]["category"], "Лист заказов")
            self.assertEqual(results[1]["context"]["category"], "Лист заказов")
            self.assertEqual(results[2]["context"]["category"], "Стикеры")
        finally:
            canvas.deleteLater()

    def test_workflow_rule_profiles_cover_resize_direct_manual_and_external_routes(self):
        from rex_workspace.pipeline_engine import PipelineExecutor

        profiles = {profile["key"]: profile for profile in PIPELINE_PROFILES}
        self.assertTrue({
            "rules-resize", "rules-direct-png", "rules-manual", "rules-external-shulpinchik",
        }.issubset(profiles))
        base = {
            "working": "/work",
            "date": "15.10",
            "period": "День",
            "store": "Никита",
            "marketplace": "Ozon",
            "file_name": "Никита Озон день лист.pdf",
            "delivery": "Никита Озон день лист",
            "manual_input": "/work/Ручная работа/Никита",
            "manual_ready": "/work/Ручные раскладки/Никита",
            "page_format": "A4",
            "text": "",
            "tags": [],
        }
        executor = PipelineExecutor()

        resize = executor.plan(profiles["rules-resize"], dict(base))
        self.assertTrue(resize.requires_articles)
        self.assertTrue(resize.requires_resizer)
        self.assertEqual([item.path for item in resize.pdf_actions], ["/work/15.10/День/Озон"])
        self.assertEqual([item.path for item in resize.final_actions], ["/work/15.10/День/Озон"])

        direct = executor.plan(profiles["rules-direct-png"], dict(base))
        self.assertTrue(direct.requires_articles)
        self.assertFalse(direct.requires_resizer)

        manual = executor.plan(profiles["rules-manual"], dict(base))
        self.assertTrue(manual.requires_articles)
        self.assertTrue(manual.manual_inputs)
        self.assertEqual(manual.errors, [])

        external = executor.plan(profiles["rules-external-shulpinchik"], dict(base))
        self.assertFalse(external.requires_articles)
        self.assertEqual([item.path for item in external.pdf_actions], ["/work/Сторонее/Шульпинчик"])

    def test_workflow_rule_profiles_keep_mug_stickers_and_mug_orders_in_cardson(self):
        from rex_workspace.pipeline_engine import PipelineExecutor

        profile = next(item for item in PIPELINE_PROFILES if item["key"] == "rules-resize")
        common = {
            "working": "/work", "date": "15.10", "period": "Утро", "store": "Никита",
            "marketplace": "WB", "delivery": "delivery", "page_format": "A4", "text": "", "tags": [],
        }
        executor = PipelineExecutor()

        stickers = executor.plan(profile, {**common, "file_name": "Кружки стики 15.10.pdf"})
        self.assertEqual([item.path for item in stickers.pdf_actions], ["/work/15.10/Утро/Кардсон"])
        self.assertFalse(stickers.requires_articles)

        mugs = executor.plan(profile, {**common, "file_name": "Кружки лист 15.10.pdf"})
        self.assertEqual([item.path for item in mugs.pdf_actions], ["/work/15.10/Утро/Кардсон"])
        self.assertTrue(mugs.requires_articles)
        self.assertTrue(mugs.requires_mug_layout)
        self.assertFalse(mugs.requires_resizer)
        self.assertIn("mug_layout", mugs.visited_nodes)
        self.assertEqual([item.artifact_kind for item in mugs.final_actions], ["mug_layout"])
        self.assertEqual([item.path for item in mugs.final_actions], ["/work/15.10/Утро/Кардсон"])

    def test_pipeline_profile_can_be_duplicated_in_memory(self):
        layout_page = self.window.pages.widget(6)
        initial = layout_page.profile_list.count()
        layout_page.duplicate_current_profile()
        self.assertEqual(layout_page.profile_list.count(), initial + 1)
        self.assertIn("копия", layout_page.profile_list.currentItem().text().lower())

    def test_pipeline_profiles_can_be_created_and_renamed(self):
        layout_page = self.window.pages.widget(6)
        layout_page.rename_current_profile("Основной маршрут")
        current_key = layout_page.profile_list.currentItem().data(Qt.ItemDataRole.UserRole)
        current_profile = next(item for item in layout_page.profiles if item["key"] == current_key)
        self.assertEqual(current_profile["title"], "Основной маршрут")
        self.assertTrue(layout_page.profile_list.currentItem().text().startswith("Основной маршрут"))
        layout_page.create_empty_profile("Кружки и стикеры")
        self.assertTrue(layout_page.profile_list.currentItem().text().startswith("Кружки и стикеры"))

    def test_pipeline_user_guide_documents_profiles_and_nodes(self):
        guide = Path(__file__).resolve().parents[1] / "docs" / "pipeline-editor-guide.md"
        text = guide.read_text(encoding="utf-8")
        self.assertIn("Создание профиля", text)
        self.assertIn("Добавление и соединение узлов", text)
        self.assertIn("Тест пути", text)

    def test_pipeline_profile_accepts_multiple_custom_assignments(self):
        layout_page = self.window.pages.widget(6)
        initial = layout_page.assignment_list.count()
        layout_page.add_assignment("Новый магазин · Кружки")
        layout_page.add_assignment("Другой магазин · Стикеры")
        self.assertEqual(layout_page.assignment_list.count(), initial + 2)
        profile = next(item for item in layout_page.profiles if item["key"] == layout_page.profile_list.currentItem().data(Qt.ItemDataRole.UserRole))
        self.assertIn("Новый магазин · Кружки", profile["assignments"])
        self.assertIn("Другой магазин · Стикеры", profile["assignments"])

    def test_route_preview_requires_explicit_action(self):
        dialog = RoutePreviewDialog(self.window)
        buttons = [button.text() for button in dialog.findChildren(QPushButton)]
        self.assertIn("Подтвердить отправку", buttons)
        dialog.close()

    @staticmethod
    def _resizer_scope_item(resizer, scope):
        for index in range(resizer.folder_list.count()):
            item = resizer.folder_list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == scope:
                return item
        raise AssertionError(f"Область RexResizer не найдена: {scope}")

    @staticmethod
    def _range_config():
        return {
            "stores": {
                "Настя": {
                    "types": ["Обычные", "Бок", "Особенные"],
                    "placements": ["Грудь"],
                    "presets": {},
                    "size_ranges": [
                        {"id": "r1", "name": "XS-L", "sizes": ["XS", "S", "M", "L"]},
                        {"id": "r2", "name": "XL-4XL", "sizes": ["XL", "2XL", "3XL", "4XL"]},
                        {"id": "r3", "name": "5XL-6XL", "sizes": ["5XL", "6XL"]},
                    ],
                    "range_presets": {
                        "Обычные": {"Грудь": {"r1": [25, 33], "r2": [28, 36], "r3": [30, 38]}},
                        "Бок": {"Грудь": {"r1": [9, 14], "r2": [11, 16], "r3": [12, 17]}},
                    },
                }
            }
        }

if __name__ == "__main__":
    unittest.main()
