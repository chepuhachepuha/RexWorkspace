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
from PySide6.QtWidgets import QComboBox, QGroupBox, QHeaderView, QLabel, QLineEdit, QMenu, QPushButton, QSplitter, QTabWidget, QTableWidget

from rex_workspace import design_tokens as tokens
from rex_workspace.app import (
    DeliveryReviewDialog,
    MainWindow,
    MugLayoutPage,
    MugPresetDialog,
    MugLayoutPreview,
    PrintDatabaseDialog,
    ResizerPreviewDialog,
    RexResizerSettingsWidget,
    RoutePreviewDialog,
    collect_pdf_paths,
    create_application,
    describe_articles_next_step,
)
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
from rex_workspace.workflow import ExecutionPlan, PlannedAction, WorkflowRepository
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
            mug_preset_store=MugLayoutPresetStore(root / "mug_presets.json"),
            mug_preferences_store=MugLayoutPreferencesStore(root / "mug_settings.json"),
        )

    def tearDown(self):
        self.window.close()
        self.state_directory.cleanup()

    def test_all_primary_pages_exist(self):
        self.assertEqual(self.window.pages.count(), 7)
        self.assertEqual(len(self.window.sidebar.buttons), 7)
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

    def test_route_columns_and_confirmation_fit_at_minimum_width(self):
        self.window.resize(*tokens.WINDOW_MINIMUM)
        self.window.show()
        for index in (0, 3):
            with self.subTest(page=index):
                self.window.pages.setCurrentIndex(index)
                self.app.processEvents()
                page = self.window.pages.widget(index)
                self.assertEqual(page.queue_panel.width(), tokens.ROUTE_COLUMNS_COMPACT[0])
                self.assertEqual(page.detail_panel.width(), tokens.ROUTE_COLUMNS_COMPACT[1])
                self.assertTrue(page.rect().contains(page.detail_panel.geometry()))
                confirm = page.confirm_button
                self.assertTrue(page.rect().contains(confirm.mapTo(page, confirm.rect().bottomRight())))
                self.assertEqual(confirm.property("uiRole"), "primary")

                self.window.resize(tokens.COMPACT_BREAKPOINT + tokens.NAV_WIDTH, tokens.WINDOW_MINIMUM[1])
                self.app.processEvents()
                self.assertEqual(page.queue_panel.width(), tokens.ROUTE_COLUMNS[0])
                self.assertEqual(page.detail_panel.width(), tokens.ROUTE_COLUMNS[1])
                self.window.resize(*tokens.WINDOW_MINIMUM)

    def test_supply_row_click_animates_expand_and_collapse(self):
        page = self.window.articles_page
        tree = page.tree_view
        model = page.tree_model
        delivery = model.add_delivery("/tmp/test.pdf", "Магазин", "WB", "/tmp")
        model.add_articles(delivery, ["АРТ-001"], ["M"], ["Грудь"])
        self.window.pages.setCurrentIndex(1)
        self.window.show()
        self.app.processEvents()
        parent = model.index(delivery.row(), 0)
        point = tree.visualRect(parent).center()
        self.assertTrue(tree.isAnimated())
        for expanded in (True, False):
            QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=point)
            self.assertEqual(tree.state(), tree.State.AnimatingState)
            for _ in range(100):
                if tree.state() != tree.State.AnimatingState:
                    break
                QTest.qWait(10)
            self.assertNotEqual(tree.state(), tree.State.AnimatingState)
            self.assertEqual(tree.isExpanded(parent), expanded)

    def test_rexarticles_row_actions_open_and_run_from_keyboard(self):
        page = self.window.articles_page
        model = page.tree_model
        delivery = model.add_delivery("/tmp/test.pdf", "Магазин", "WB", "/tmp")
        model.add_articles(delivery, ["АРТ-001"], ["M"], ["Грудь"], photo_urls=["https://example.invalid/photo"])
        view = page.tree_view
        self.window.pages.setCurrentIndex(1)
        self.window.show()
        view.expandAll()
        view.setCurrentIndex(model.index(0, 0, model.index(0, 0)))
        view.setFocus()
        self.app.processEvents()

        with patch.object(page.override_delegate, "photo_clicked") as photo_clicked:
            QTest.keyClick(view, Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
            self.app.processEvents()
            menu = self.app.activePopupWidget()
            self.assertIsInstance(menu, QMenu)
            self.assertEqual([action.text() for action in menu.actions()], [
                "Фото товара", "Выбрать принт вручную", "Уточнить артикул",
            ])
            menu.setActiveAction(menu.actions()[0])
            QTest.keyClick(menu, Qt.Key.Key_Return)
            photo_clicked.emit.assert_called_once_with(delivery, 0)

        view.setFocus()
        self.app.processEvents()
        QTest.keyClick(view, Qt.Key.Key_Menu)
        self.app.processEvents()
        menu = self.app.activePopupWidget()
        self.assertIsInstance(menu, QMenu)
        QTest.keyClick(menu, Qt.Key.Key_Escape)
        self.assertFalse(menu.isVisible())

    def test_route_dialog_keyboard_order_and_escape(self):
        from rex_workspace.app import DestinationEditorDialog
        dialog = DestinationEditorDialog(parent=self.window)
        dialog.show()
        dialog.path.setFocus()
        self.app.processEvents()
        QTest.keyClick(dialog.path, Qt.Key.Key_Tab)
        self.assertEqual(dialog.focusWidget().accessibleName(), "Выбрать папку")
        QTest.keyClick(dialog.focusWidget(), Qt.Key.Key_Backtab)
        self.assertIs(dialog.focusWidget(), dialog.path)
        QTest.keyClick(dialog.path, Qt.Key.Key_Escape)
        self.assertFalse(dialog.isVisible())
        self.assertEqual(dialog.result(), dialog.DialogCode.Rejected)

    def test_long_progress_path_keeps_progress_bar_below_the_text(self):
        from rex_workspace.articles.gui.settings_window import IndexProgressDialog
        dialog = IndexProgressDialog(2, self.window)
        dialog.store_started(1, 2, "Магазин печати и персонализированных изделий")
        dialog.folder_scanned("/tmp/" + "ДлинныйПуть" * 24, 1, 17)
        dialog.show()
        for _ in range(4):
            self.app.processEvents()
        self.assertLess(dialog.folder_label.geometry().bottom(), dialog.progress_bar.geometry().top())
        self.assertTrue(dialog.rect().contains(dialog.status_label.geometry()))
        self.assertEqual(dialog.width(), 560)
        dialog.hide()

    def test_design_token_contrasts_for_text_and_controls(self):
        def luminance(color):
            channels = [int(color[offset:offset + 2], 16) / 255 for offset in (1, 3, 5)]
            linear = [channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4
                      for channel in channels]
            return sum(channel * weight for channel, weight in zip(linear, (0.2126, 0.7152, 0.0722)))

        for foreground, background, minimum in (
            (tokens.TEXT, tokens.WINDOW, 4.5), (tokens.TEXT, tokens.SELECTED, 4.5),
            (tokens.MUTED, tokens.SURFACE_ALT, 4.5),
            (tokens.ON_ACCENT, tokens.ACCENT, 4.5), (tokens.ON_ACCENT, tokens.ACCENT_HOVER, 4.5),
            (tokens.ON_ACCENT, tokens.ACCENT_ACTIVE, 4.5),
            (tokens.DANGER, tokens.DANGER_SURFACE, 4.5), (tokens.WARNING, tokens.WARNING_SURFACE, 4.5),
            (tokens.SUCCESS, tokens.SUCCESS_SURFACE, 4.5), (tokens.INFO, tokens.INFO_SURFACE, 4.5),
            (tokens.CONTROL_BORDER, tokens.SURFACE_ALT, 3), (tokens.ACCENT, tokens.SELECTED, 3),
        ):
            with self.subTest(foreground=foreground, background=background):
                low, high = sorted((luminance(foreground), luminance(background)))
                self.assertGreaterEqual((high + 0.05) / (low + 0.05), minimum)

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

    def test_selected_pdf_destinations_can_be_changed_for_one_delivery(self):
        supplies = self.window.pages.widget(0)
        delivery = workspace_data.DeliveryPdf("test.pdf", "/tmp/test.pdf", "WB", "Store", (), [], status="Готово", route="Маршрут", destinations=[workspace_data.RouteDestination("Локальная папка", "Копировать", "/tmp/source", "node")])
        supplies.items.append(delivery)
        supplies.rebuild_queue()
        supplies.select_delivery(0)
        original_route = delivery.route
        original_destinations = list(delivery.destinations)
        replacement = workspace_data.RouteDestination("Локальная папка", "Переместить", "/tmp/manual", "Ручная правка", True)
        try:
            supplies.edit_destination(0, replacement)
            self.assertEqual(delivery.destinations[0].path, "/tmp/manual")
            self.assertEqual(delivery.status, "Изменено вручную")
            self.assertEqual(delivery.route, original_route)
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
        delivery = workspace_data.DeliveryPdf("test.pdf", "/tmp/test.pdf", "WB", "Store", (), [], status="Требует проверки", route="Маршрут")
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
        settings = self.window.pages.widget(6)
        tabs = settings.findChild(QTabWidget)
        self.assertIsNotNone(tabs)
        self.assertEqual(tabs.count(), 3)
        self.assertEqual([tabs.tabText(index) for index in range(tabs.count())], [
            "Общее", "RexArticles", "RexResizer",
        ])
        self.assertIsNone(settings.findChild(QLineEdit, "yandexToken"))
        self.assertIsNone(self.window.sidebar.findChild(QLabel, "cloudTitle"))

    def test_general_settings_contains_shared_working_path(self):
        settings = self.window.pages.widget(6)
        settings.tabs.setCurrentIndex(0)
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
        self.assertIn("Загрузить", articles.load_action.text())
        self.assertIn("Запустить", articles.run_action.text())
        self.assertIn("Очистить", articles.clear_action.text())
        self.assertIn("Настройки", articles.settings_action.text())
        self.assertTrue(articles.path_button.isHidden())
        self.assertEqual(articles.tree_model.columnCount(), 6)
        self.assertEqual(
            articles.tree_model.HEADERS,
            ["Поставка / Артикул", "Магазин / Размер", "Папка", "Далее", "Прогресс", "Действия"],
        )

    def test_rexarticles_next_step_uses_saved_execution_plan(self):
        final = ExecutionPlan(final_actions=[
            PlannedAction("final", "prints", "Локально", "Копировать", "/ready/Store 16.10", "ready")
        ])
        self.assertEqual(describe_articles_next_step(final), ("Финальная обработка", "Финальная обработка"))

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

    def test_rexresizer_toolbar_wraps_groups_and_fits_action_text(self):
        resizer = self.window.pages.widget(2)
        self.window.pages.setCurrentIndex(2)
        self.window.resize(*tokens.WINDOW_MINIMUM)
        self.window.show()
        self.app.processEvents()
        actions = (resizer.process_action, resizer.process_all_action, resizer.continue_action)
        leading_resizer_action = resizer.toolbar.leading.itemAt(0).widget()
        leading_y = leading_resizer_action.mapTo(resizer.toolbar, leading_resizer_action.rect().center()).y()
        trailing_y = actions[0].mapTo(resizer.toolbar, actions[0].rect().center()).y()
        groups_width = resizer.toolbar.leading.sizeHint().width() + resizer.toolbar.trailing.sizeHint().width()
        if resizer.toolbar.width() < groups_width + 2 * tokens.TOOLBAR_INSET + tokens.ACTION_GAP:
            self.assertLess(leading_y, trailing_y)
        else:
            self.assertEqual(leading_y, trailing_y)
        for action in actions:
            self.assertGreaterEqual(action.height(), tokens.ACTION_HEIGHT)
            self.assertGreaterEqual(action.width(), action.sizeHint().width())
            self.assertTrue(resizer.toolbar.rect().contains(action.mapTo(resizer.toolbar, action.rect().bottomRight())))
        self.assertEqual(resizer.process_all_action.property("uiRole"), "primary")
        self.assertGreaterEqual(resizer.table.columnWidth(1), tokens.RESIZER_FILE_MINIMUM)
        self.assertEqual(len({action.geometry().center().y() for action in actions}), 1)

        self.window.resize(*tokens.WINDOW_DEFAULT)
        self.app.processEvents()
        self.assertEqual(
            actions[0].mapTo(resizer.toolbar, actions[0].rect().center()).y(),
            leading_resizer_action.mapTo(resizer.toolbar, leading_resizer_action.rect().center()).y(),
        )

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
            editor_colours = {tokens.SURFACE_ALT.lower(), tokens.CONTROL_BORDER.lower()}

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
                self.assertAlmostEqual(gap, tokens.RESIZER_EDITOR_GAP, delta=1, msg=f"Неодинаковые отступы: {gaps}; границы: {spans}")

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
        settings = self.window.pages.widget(6)
        settings.tabs.setCurrentIndex(2)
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
        settings = self.window.pages.widget(6)
        settings.tabs.setCurrentIndex(1)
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
            # Test the shared adapter with a known extraction result. Detailed
            # Ozon table formats are covered by the ported original tests.
            with patch("rex_workspace.parsing.parse_ozon_supply", return_value=(["OZ001"], ["L"], ["СПИНА"])):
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
            self.assertEqual(size_editor.focusPolicy(), Qt.FocusPolicy.StrongFocus)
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
