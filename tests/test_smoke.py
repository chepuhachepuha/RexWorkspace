import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import fitz
from PIL import Image
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QComboBox, QGroupBox, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QTabWidget, QTableWidget

from rex_workspace import design_tokens as tokens
from rex_workspace.app import (
    DeliveryReviewDialog,
    MainWindow,
    MugLayoutPage,
    MugPresetDialog,
    RoutePreviewDialog,
    collect_pdf_paths,
    create_application,
    describe_articles_next_step,
)
from rex_workspace.mug_layout_canvas import MugLayoutCanvas
from rex_workspace.mug_layout_engine import CanvasPreset, LayoutResult, LayoutSheet, Placement, PrintItem, analyze_prints, pack_prints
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
from rex_workspace.workflow import ExecutionPlan, PlannedAction, WorkflowJob, WorkflowRepository, WorkflowStage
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
        self.assertEqual(self.window.pages.count(), 9)
        self.assertEqual(len(self.window.sidebar.buttons), 9)
        self.assertEqual(self.window.sidebar.NAVIGATION[4][1], "Автораскладка принтов кружек")
        self.assertEqual(len(self.window.sidebar.navigation_dividers), 2)
        sidebar = self.window.sidebar
        self.assertEqual(sidebar.layout().indexOf(sidebar.buttons[8]), sidebar.layout().indexOf(sidebar.buttons[2]) + 1)
        self.assertEqual(sidebar.buttons[8].toolTip(), "Финальная обработка")
        self.assertTrue(sidebar.menu.actions()[3].text().startswith("Финальная обработка"))
        sidebar.buttons[8].click()
        self.assertIs(self.window.pages.currentWidget(), self.window.final_processing_page)
        self.assertEqual(sidebar.layout().indexOf(sidebar.buttons[7]), sidebar.layout().indexOf(sidebar.buttons[4]) + 1)
        sidebar.buttons[7].click()
        self.assertIs(self.window.pages.currentWidget(), self.window.print_layout_page)
        self.assertEqual(sidebar.buttons[7].toolTip(), "Раскладка принтов")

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
        for page in (self.window.pages.widget(0), self.window.final_processing_page):
            with self.subTest(page=page):
                self.window.pages.setCurrentWidget(page)
                self.app.processEvents()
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
        animated = tree.isAnimated()
        for expanded in (True, False):
            QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=point)
            if animated:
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
        self._check_contrast()

    def _check_contrast(self):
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
            (tokens.CONTROL_MARK, tokens.SURFACE, 3), (tokens.ACCENT, tokens.SELECTED, 3),
            (tokens.TEXT, tokens.INSET_SURFACE, 4.5), (tokens.TEXT, tokens.KEYBOARD_FOCUS, 4.5),
            (tokens.TEXT, tokens.HOVER, 4.5), (tokens.TEXT, tokens.PRESSED, 4.5),
        ):
            with self.subTest(foreground=foreground, background=background):
                low, high = sorted((luminance(foreground), luminance(background)))
                self.assertGreaterEqual((high + 0.05) / (low + 0.05), minimum)

    def test_00_theme_changes_live_without_replacing_the_current_page(self):
        from rex_workspace import theme

        self.window.show()
        self.window.sidebar.buttons[6].click()
        settings = self.window.settings_page
        try:
            with patch.object(theme, "APP_DIR", Path(self.state_directory.name)):
                choice = settings.theme_choice
                modes = ("dark", "light") if choice.currentData() == "light" else ("light", "dark")
                for mode in modes:
                    choice.setCurrentIndex(choice.findData(mode))
                    self.app.processEvents()
                    self.assertEqual(theme.appearance_settings().value("theme"), mode)
                    self.assertIs(self.window.pages.currentWidget(), settings)
                    self.assertEqual(self.app.property("darkTheme"), mode == "dark")
                    self._check_contrast()
        finally:
            theme.apply_theme(self.app)

    def test_queue_search_blocks_actions_on_a_hidden_selection(self):
        page = self.window.pages.widget(0)
        self.window.show()
        page.items = list(DEMO_DELIVERIES)
        page.rebuild_queue()
        self.app.processEvents()
        page.queue_search.setText(page.items[1].file_name)
        self.assertFalse(page.remove_supply_button.isEnabled())
        self.assertFalse(page.detail_panel.isEnabled())
        QTest.keyClick(page.queue_search, Qt.Key.Key_Return)
        self.assertEqual(page.current_index, 1)
        self.assertTrue(page.remove_supply_button.isEnabled())
        page.queue_search.clear()
        self.assertEqual(page.current_index, 1)

    def test_history_search_survives_navigation_and_refresh(self):
        job = WorkflowJob.create("Тест.pdf", "WB", "Печать", [])
        job.stage = WorkflowStage.COMPLETED
        self.window.workflow_repository.save_job(job)
        self.window.show()
        self.window.sidebar.buttons[5].click()
        page = self.window.pages.currentWidget()
        page.search.setText("нет совпадений")
        self.assertTrue(page.empty_message.isVisible())
        self.window.sidebar.buttons[0].click()
        self.window.sidebar.buttons[5].click()
        self.assertEqual(page.model.rowCount(), 0)
        page.search.setText("ПЕЧАТЬ")
        self.assertEqual(page.model.rowCount(), 1)
        self.assertEqual(page.model.index(0, 0).data(), "Тест.pdf")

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
            page.canvas.remove_requested.emit(removable)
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

    def test_mug_layout_canvas_fits_and_zooms(self):
        canvas = MugLayoutCanvas()
        preset = CanvasPreset("test", "Test", 21.0, 29.7)
        item = PrintItem("print.png", "print.png", content_bbox=(0, 0, 300, 200))
        sheet = LayoutSheet((Placement(item, 100, 120, 0),))
        canvas.resize(600, 320)
        canvas.set_result(LayoutResult(preset, (sheet,)), "test", 0)
        for size in ((600, 320), (220, 520)):
            canvas.resize(*size)
            canvas._fit()
            page = canvas.mapFromScene(canvas.pages[0].sceneBoundingRect()).boundingRect()
            self.assertTrue(canvas.viewport().rect().contains(page))
        anchor = canvas.viewport().rect().center() + QPoint(20, 20)
        original = canvas.mapToScene(anchor)
        scale = canvas.transform().m11()
        canvas._zoom(anchor, 2)
        self.assertAlmostEqual(canvas.transform().m11(), scale * 2)
        self.assertLess((canvas.mapToScene(anchor) - original).manhattanLength() * scale, 3)
        canvas.close()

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

    def test_mug_canvas_moves_print_between_sheets_and_undoes(self):
        page = self.window.pages.widget(4)
        with TemporaryDirectory() as directory:
            paths = [Path(directory) / f"{i}.png" for i in range(2)]
            for path in paths:
                Image.new("RGBA", (80, 40), (240, 80, 30, 255)).save(path)
            with patch.object(page, "schedule_layout") as repack:
                page.add_paths([directory])
                group = page.current_group()
                a, b = (PrintItem(path, Path(path).name, content_bbox=(1200, 500, 1300, 600)) for path in group.paths)
                first = Placement(a, 0, 160, 0)
                other = Placement(b, 0, 2300, 0)
                group.result = LayoutResult(page.current_preset(), (LayoutSheet((first,)), LayoutSheet((other,))))
                page._update_preview()
                page.set_preview_mode("tiles")
                viewport = page.canvas.viewport()
                start = page.canvas.mapFromScene(page.canvas.prints[a.path].pos())
                target = page.canvas.mapFromScene(page.canvas.pages[1].pos() + page.canvas.prints[a.path].pos())
                QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=start)
                QTest.mouseMove(viewport, target)
                QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=target)
                self.assertEqual(len(group.result.sheets), 1)
                self.assertEqual(group.result.print_count, 2)
                page.rotation_buttons[1].click()
                rotated = next(p for p in group.result.sheets[0].placements if p.item.path == a.path)
                self.assertEqual(rotated.rotation, 90)
                with patch("rex_workspace.app.QApplication.focusWidget", return_value=None):
                    page.undo_print_edit()
                    page.undo_print_edit()
                    self.assertEqual(len(group.result.sheets), 2)
                    page.redo_print_edit()
                    page.redo_print_edit()
                    self.assertTrue(group.manually_edited)
                self.assertEqual(repack.call_count, 1)
                self.assertFalse(page.rotation_buttons[0].icon().isNull())
                self.assertIn("90°", page.rotation_buttons[0].toolTip())
                page.canvas._select(page.canvas.prints[a.path])
                page.rotation_buttons[0].click()
                self.assertEqual(page.canvas.prints[a.path].placement.rotation, 0)

    def test_mug_canvas_snaps_independently_to_sheet_center_and_draws_guides(self):
        canvas = MugLayoutCanvas()
        canvas.resize(700, 540)
        canvas.show()
        preset = CanvasPreset("test", "Test", 30, 30)
        item = PrintItem("print.png", "print.png", content_bbox=(1100, 500, 1400, 600))
        original = Placement(item, 0, 0, 0)
        result = LayoutResult(preset, (LayoutSheet((original,)),))
        canvas.set_result(result, "test", 0)
        center = canvas.pages[0].rect().center()
        for _ in range(2):
            unit = 1 / canvas.transform().m11()
            for dx, dy, axes in ((4, 32, (True, False)), (32, 4, (False, True)), (-4, 4, (True, True)),
                                 (12, 12, (False, False))):
                point = center + QPointF(dx * unit, dy * unit)
                pose, error, snapped = canvas._drop_at_center(original, 0, point)
                self.assertFalse(error)
                self.assertEqual(snapped, axes)
                self.assertEqual(pose.center, (center.x() if axes[0] else point.x(),
                                               center.y() if axes[1] else point.y()))
            canvas._zoom(canvas.viewport().rect().center(), 1.5)
        canvas.focus_sheet(0, "single")
        viewport = canvas.viewport()
        start = canvas.mapFromScene(canvas.prints[item.path].pos())
        target = canvas.mapFromScene(center) + QPoint(4, 4)
        QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(viewport, target)
        self.assertEqual(canvas.snap_guides, (0, True, True))
        outputs = []
        canvas.pose_requested.connect(lambda _source, _target, pose: outputs.append(pose))
        QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=target)
        self.assertIsNone(canvas.snap_guides)
        self.assertEqual(outputs[0].center, (center.x(), center.y()))
        canvas.close()

    def test_mug_canvas_skips_center_snap_if_it_would_overlap(self):
        canvas = MugLayoutCanvas()
        canvas.resize(700, 540)
        preset = CanvasPreset("test", "Test", 42, 42)
        item = PrintItem("moving.png", "moving.png", content_bbox=(1000, 400, 1500, 700))
        moving = Placement(item, 0, 0, 0)
        center_x = preset.width_px / 2
        blocker = Placement(
            PrintItem("fixed.png", "fixed.png", content_bbox=item.content_bbox),
            center_x + moving.frame_size[0] / 2 - 10, 0, 0,
        )
        result = LayoutResult(preset, (LayoutSheet((moving, blocker)),))
        canvas.set_result(result, "test", 0)
        point = QPointF(center_x - 4 / canvas.transform().m11(), moving.center[1])
        placement, error, axes = canvas._drop_at_center(moving, 0, point)
        self.assertFalse(error)
        self.assertEqual(axes, (False, False))
        self.assertEqual(placement.center[0], point.x())
        canvas.close()

    def test_mug_canvas_repack_requires_confirmation_for_manual_positions(self):
        page = self.window.pages.widget(4)
        with TemporaryDirectory() as directory, patch.object(page, "schedule_layout") as repack:
            root = Path(directory)
            existing, added = root / "existing.png", root / "added.png"
            Image.new("RGBA", (80, 40)).save(existing)
            page.add_paths([directory])
            group = page.current_group()
            group.manually_edited = True
            gap = page.current_gap_mm()
            Image.new("RGBA", (80, 40)).save(added)
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel):
                page.canvas_settings.gap.setValue(gap + 1)
                self.assertEqual(page.current_gap_mm(), gap)
                self.assertEqual(page.add_paths([directory]), 0)
                self.assertEqual(group.paths, [str(existing.resolve())])
                self.assertEqual(repack.call_count, 1)
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                page.canvas_settings.gap.setValue(gap + 1)
                self.assertEqual(page.current_gap_mm(), gap + 1)
                self.assertEqual(page.add_paths([directory]), 1)
                self.assertEqual(repack.call_count, 3)

    def test_mug_canvas_preview_cache_has_byte_limit_and_rejects_stale_results(self):
        canvas = MugLayoutCanvas()
        canvas.token = ("active", 2)
        canvas.CACHE_LIMIT = 800
        image = QImage(10, 10, QImage.Format.Format_RGBA8888)
        for index in range(3):
            canvas._preview_ready(canvas.token, (str(index), None, 256), image)
        canvas._preview_ready(("active", 1), ("old", None, 256), image)
        self.assertEqual(canvas.cache_bytes, 800)
        self.assertEqual(list(canvas.cache), [("1", None, 256), ("2", None, 256)])
        canvas.close()

    def test_mug_canvas_large_overview_reuses_scene_and_queues_only_visible_prints(self):
        canvas = MugLayoutCanvas()
        canvas.resize(750, 550)
        canvas.show()
        preset = CanvasPreset("test", "Test", 21, 29.7)
        sheets = tuple(
            LayoutSheet((Placement(PrintItem(f"{i}.png", str(i), content_bbox=(400, 300, 600, 700)), 0, 0, 0),))
            for i in range(120)
        )
        result = LayoutResult(preset, sheets)
        canvas.set_result(result, ("batch", 1), 0)
        canvas.focus_sheet(0, "tiles")
        self.assertTrue(canvas.viewport().rect().contains(canvas.mapFromScene(canvas.page_bounds).boundingRect()))
        first = canvas.prints["0.png"]
        canvas.focus_sheet(0, "single")
        canvas._zoom(canvas.viewport().rect().center(), 2)
        with patch.object(canvas.pool, "start") as start:
            canvas._queue_visible()
            self.assertEqual(start.call_count, 1)
            self.assertEqual({key[0] for key in canvas.pending}, {"0.png"})
        canvas._zoom(canvas.viewport().rect().center(), 2)
        original = canvas.mapToScene(canvas.viewport().rect().center())
        canvas._pan(QPoint(-30, -30))
        self.assertNotEqual(canvas.mapToScene(canvas.viewport().rect().center()), original)
        self.assertIs(canvas.prints["0.png"], first)
        canvas.close()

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
        parsed = ParsedDelivery("/tmp/test.pdf", "WB", "Store", (), "Готово")
        job = self.window.workflow.create_job(parsed)
        supplies.refresh_workflow_jobs()
        supplies.delete_destination(0)
        self.assertFalse(supplies.confirm_button.isEnabled())
        target = Path(self.window.workflow.settings.working_parent) / "Поставки" / "Проверка"
        destination = workspace_data.RouteDestination("Локально", "Копировать", str(target), "Ручная правка", True)
        supplies.add_destination(destination)
        self.assertTrue(supplies.confirm_button.isEnabled())
        self.assertEqual(self.window.workflow_repository.get_job(job.job_id).destinations[0]["path"], destination.path)

    def test_supplies_page_has_only_distribution_actions(self):
        supplies = self.window.pages.widget(0)
        button_texts = [widget.text() for widget in supplies.findChildren(QPushButton)]
        self.assertIn("Проверить и отправить", button_texts)
        self.assertNotIn("＋  Новая поставка", button_texts)
        self.assertNotIn("Распределить найденные принты", button_texts)

    def test_route_import_sends_pdf_straight_to_articles(self):
        supplies = self.window.pages.widget(0)
        articles = self.window.articles_page
        with patch.object(articles, "add_pdf_paths") as add:
            self.window.open_pdf_import(["/tmp/Поставка.pdf"])
        add.assert_called_once_with(["/tmp/Поставка.pdf"])
        self.assertEqual(supplies.load_button.text(), "Загрузить")
        self.assertTrue(articles.load_button.isHidden())
        self.assertEqual(self.window.workflow_repository.jobs(), [])

    def test_delivery_review_requires_confirmation(self):
        dialog = DeliveryReviewDialog(DEMO_DELIVERIES, self.window)
        buttons = [button.text() for button in dialog.findChildren(QPushButton)]
        self.assertIn("Подтвердить отправку", buttons)
        table = dialog.findChild(QTableWidget)
        self.assertEqual(table.columnCount(), 2)
        self.assertIn("→", table.item(0, 1).text())
        dialog.close()

    def test_final_processing_reviews_only_terminal_results(self):
        final_page = self.window.final_processing_page
        self.assertEqual(len(final_page.queue_rows), 0)
        labels = [widget.text() for widget in final_page.findChildren(QLabel)]
        self.assertNotIn("Слова выбранной папки", labels)
        self.assertEqual(final_page.destination_list.count(), 0)

    def test_counts_are_independent_of_completed_routes(self):
        job = WorkflowJob.create("Поставка.pdf", "WB", "Магазин", [("ART", "M", "")])
        job.stage = WorkflowStage.COMPLETED
        self.window.workflow_repository.save_job(job)
        self.window.sidebar.buttons[3].click()
        page = self.window.order_counts_page
        self.assertIs(self.window.pages.currentWidget(), page)
        self.assertEqual(self.window.sidebar.buttons[3].toolTip(), "Подсчет")
        self.assertFalse(page.add.isEnabled())
        self.assertFalse(page.save.isEnabled())
        self.assertFalse(page.cards)

    def test_counts_preconfigure_and_reassign_from_fixed_controls(self):
        from rex_workspace.counts_page import Form, RuleDialog

        self.window.show()
        self.window.sidebar.buttons[3].click()
        page = self.window.order_counts_page
        props = dict(title="17.12", sheetId=0, gridProperties=dict(rowCount=40, columnCount=20))
        data = [{"rowData": [{"values": [{"userEnteredValue": {"stringValue": "Утро"}}]}]}]
        page.loaded(None, ([props], None, dict(properties=props, data=data), {}))

        def configure(dialog):
            dialog.shop.setCurrentText("Магазин")
            dialog.category.select(["Кружки"])
            dialog.keyword.setText("термо, хамелеон, , ТЕРМО" if dialog.point == (2, 3) else "")
            dialog.accept()
            return True

        with patch.object(page, "persist"), patch.object(RuleDialog, "run", configure):
            for col in (2, 3):
                page.grid.focus_cell(2, col)
                page.setup_cell.click()
            self.assertEqual(page.model.rules[1]["keyword"], "термо, хамелеон")
            page.imported({str(i): dict(shop="Магазин", market="WB", shift="Утро",
                                        name="Кружки хамелеон" if i == 0 else f"Кружки {i}",
                                        counts={"Кружки": 2}) for i in range(40)})
            self.app.processEvents()
            self.assertGreater(page.scroll.verticalScrollBar().maximum(), 0)
            self.assertFalse(page.scroll.isAncestorOf(page.attach))
            self.assertEqual(page.model.preview.values["D3"], 2)
            page.cards["1"].click()
            page.detach.click()
            self.assertEqual(page.model.preview.display["C3"], "76")
            self.assertTrue(page.attach.isEnabled())
            page.attach.click()
            with patch.object(Form, "run", return_value=True):
                page.grid.focus_cell(2, 4)
            self.assertEqual(page.model.preview.values["E3"], 2)
            self.assertEqual(len(page.model.rules), 2)
            page.undo()
            self.assertIn("1", page.model.preview.issues)
            page.undo()
            self.assertEqual(page.model.preview.display["C3"], "78")

    def test_template_preview_select_move_undo_and_hide_on_date(self):
        from rex_workspace.order_counts import entered
        page = self.window.order_counts_page
        props = dict(title="Пустышка без дня", sheetId=15, gridProperties=dict(rowCount=40, columnCount=20))
        sheet = dict(properties=props, data=[{"rowData": [{"values": [{"userEnteredValue": entered("Утро")}]}]}])
        page.loaded(None, ([props], None, sheet, {}))
        for col in (2, 3):
            page.model.rules.append(page.model.bind(
                2, col, id=str(col), shop="Никита", market="WB", shift="Утро", total=False,
                keyword="", category="Кружки", kind="Обычные", label="Дети" if col == 3 else ""))
        page.checkpoint = page.snapshot()
        page.preview_bindings.click()
        self.assertEqual(page.grid.binding_labels[2, 2][0], "Кружки")
        self.assertEqual(page.grid.binding_labels[2, 3][0], "Дети")
        self.assertTrue(page.formula.isReadOnly())
        self.assertFalse(page.dirty)
        with patch.object(page, "persist"):
            page.select_all_bindings.click()
            page.move_buttons[1, 0].click()
            self.assertEqual(set(page.grid.binding_labels), {(3, 2), (3, 3)})
            page.undo()
            self.assertEqual(set(page.grid.binding_labels), {(2, 2), (2, 3)})
            page.redo()
            page.loaded("20.12", ([props], None, sheet, page.model.state))
        self.assertTrue(page.template_tools.isHidden())
        self.assertIsNone(page.grid.binding_labels)
        self.assertFalse(page.formula.isReadOnly())

    def test_counts_sync_and_selective_template_delete(self):
        from rex_workspace.counts_page import Form, QListWidget
        from rex_workspace.order_counts import entered

        page = self.window.order_counts_page
        props = dict(title="Пустышка без дня", sheetId=15, gridProperties=dict(rowCount=40, columnCount=20))
        headers = [{"userEnteredValue": entered("Утро")}] + [{}]*5 + [{"userEnteredValue": entered("Вечер")}]
        page.loaded(None, ([props], None, dict(properties=props, data=[{"rowData": [{"values": headers}]}]), {}))
        model = page.model
        source = model.bind(2, 1, id="a", market="OZON", shop="Кристабелл Озон", shift="Утро",
                            category="Футболки", total=False, kind="Обычные", keyword="дети, детские", label="Дети")
        evening = dict(source, id="b", col=7, shift="Вечер")
        wb = dict(evening, id="wb", market="WB", shop="KRISTABELL")
        model.rules.extend([source, evening, dict(evening, id="c", keyword="дети, детские, дет"), wb])
        model.set_color((2, 1), "#ff0000", source)
        page.checkpoint = page.snapshot()
        page.preview_bindings.click()
        def choose(dialog):
            items = dialog.findChild(QListWidget)
            if items:
                for i in range(items.count()):
                    if items.item(i).data(Qt.UserRole) == "wb":
                        items.item(i).setCheckState(Qt.Unchecked)
            return True
        with patch.object(page, "persist"), patch.object(Form, "run", choose):
            page.offer_shift_copies(source)
            self.assertEqual(len(model.rules), 3)
            self.assertEqual(model.color_at((2, 7)), "#ff0000")
            self.assertIn(wb, model.rules)
            page.grid.focus_cell(2, 7)
            page.delete_bindings.click()
            self.assertEqual(model.rules, [source, wb])
            self.assertEqual(model.color_at((2, 7)), "#ff0000")
            page.undo()
            self.assertEqual(len(model.rules), 3)
            page.grid.focus_cell(2, 1)
            QTest.keyClick(page.grid, Qt.Key_Delete)
            self.assertFalse(model.color_at((2, 1)))
            self.assertEqual(len(model.rules), 2)

    def test_counts_copy_to_custom_shift_by_click(self):
        from rex_workspace.counts_page import Form
        from rex_workspace.order_counts import entered

        page = self.window.order_counts_page
        props = dict(title="Пустышка без дня", sheetId=15, gridProperties=dict(rowCount=40, columnCount=20))
        data = [{"rowData": [{"values": [{"userEnteredValue": entered("Утро")}]}]}]
        page.loaded(None, ([props], None, dict(properties=props, data=data), {}))
        model = page.model
        model.add_shift("Резерв")
        source = model.bind(2, 2, id="a", market="WB", shop="Никита", shift="Утро",
                            category="Кружки", total=False, kind="Обычные", keyword="", label="Кружки")
        model.rules.append(source)
        model.set_color((2, 2), "#ff0000", source)
        page.checkpoint = page.snapshot()
        with patch.object(page, "persist"), patch.object(Form, "run", return_value=True):
            page.offer_shift_copies(source)
            self.assertTrue(page.bind_mode.isChecked())
            page.grid.focus_cell(2, 2)
            self.assertEqual(len(model.rules), 1)
            page.grid.focus_cell(2, 9)
            self.assertEqual(model.rules[1]["shift"], "Резерв")
            self.assertEqual(model.target(model.rules[1]), "J3")
            self.assertEqual(model.color_at((2, 9)), "#ff0000")
            page.undo()
            self.assertEqual(model.rules, [source])

    def test_counts_assign_custom_area_and_undo(self):
        from rex_workspace.counts_page import RuleDialog, Form

        page = self.window.order_counts_page
        props = dict(title="17.12", sheetId=0, gridProperties=dict(rowCount=40, columnCount=20))
        page.loaded(None, ([props], None, dict(properties=props), {}))
        page.grid.start, page.grid.end = (4, 4), (2, 2)

        def assign(dialog):
            dialog.findChild(QComboBox).setCurrentText("Резерв")
            dialog.accept()
            return True

        with patch.object(page, "persist"), patch.object(Form, "run", assign):
            page.setup_shifts.click()
            self.assertEqual(page.model.marked_shift(3, 3), "Резерв")
            self.assertEqual(page.shift.currentText(), "Резерв")
            self.assertTrue(page.setup_cell.isEnabled())
            editor = RuleDialog(page, (3, 3))
            self.assertEqual(editor.shift.currentText(), "Резерв")
            self.assertFalse(editor.shift.isEnabled())
            page.undo()
            self.assertFalse(page.model.shifts)
            page.redo()
            self.assertEqual(page.model.marked_shift(2, 2), "Резерв")

    def test_counts_template_editor_and_wrong_market_exception(self):
        from rex_workspace.counts_page import RuleDialog, Form
        from rex_workspace.order_counts import entered

        page = self.window.order_counts_page
        props = dict(title="Пустышка без дня", sheetId=15, gridProperties=dict(rowCount=40, columnCount=24))
        headers = [{} for _ in range(24)]
        for col, shift in ((6, "Утро"), (12, "Вечер")):
            headers[col] = {"userEnteredValue": entered(shift)}
        sheet = dict(properties=props, data=[{"rowData": [{"values": headers}]}])
        page.loaded(None, ([props], None, sheet, {}))
        self.assertTrue(page.model.template)
        self.assertTrue(page.setup_cell.isEnabled())
        self.assertFalse(page.add.isEnabled())
        page.shop_markets["никита озон"] = {"OZON"}
        dialog = RuleDialog(page, (1, 6), standalone=True)
        dialog.shop.setCurrentText("Никита Озон")
        self.assertEqual(dialog.market.currentText(), "OZON")
        for col, shift in ((6, "Утро"), (12, "Вечер"), (9, "Утро")):
            warm = col != 9
            page.model.rules.append(page.model.bind(
                1, col, id=str(col), shop="Никита Озон", market="WB" if warm else "OZON",
                shift=shift, total=False, keyword="тепл, зим, не дтф" if warm else "",
                category="Балаклава", kind="Обычные", label="Балаклавы тепл" if warm else "Балаклавы"))
        page.grid.focus_cell(1, 6)
        with patch.object(RuleDialog, "run", autospec=True, return_value=False) as run:
            page.configure_cell()
            editor = run.call_args.args[0]
            self.assertEqual(editor.keyword.text(), "тепл, зим, не дтф")
            editor.binding.setCurrentIndex(1)
            self.assertIsNone(editor.existing)
            editor.binding.setCurrentIndex(0)
            self.assertEqual(editor.category.selected(), ["Балаклава"])
        with patch.object(page, "persist"), patch.object(Form, "run", return_value=False):
            page.loaded("19.12", ([props], None, sheet, page.model.state))
            page.imported({"a": dict(name="Никита Озон утро Балаклавы (тепл) 1 19.12",
                                     market="OZON", shop="Никита Озон", shift="Утро", counts={"Балаклава": 2})})
            self.assertIn(("a", "Балаклава"), page.model.preview.market_conflicts)
            self.assertFalse(page.model.preview.values)
            with patch.object(Form, "run", return_value=True):
                page.resolve()
            self.assertEqual(page.model.preview.values, {"G2": "Балаклавы тепл 2"})
            self.assertEqual(page.model.rules[1]["market"], "OZON")
            page.undo()
            self.assertFalse(page.model.preview.values)

    def test_counts_multiple_categories_filter_edit_and_move_one(self):
        from rex_workspace.counts_page import RuleDialog, QMessageBox
        from rex_workspace.order_counts import rule_categories

        page = self.window.order_counts_page
        props = dict(title="17.12", sheetId=0, gridProperties=dict(rowCount=40, columnCount=20))
        data = [{"rowData": [{"values": [{"userEnteredValue": {"stringValue": "Утро"}}]}]}]
        page.loaded(None, ([props], None, dict(properties=props, data=data), {}))
        page.categories.update(["Футболки", "Лонги"])

        def configure(dialog):
            dialog.shop.setCurrentText("Магазин")
            for name in (["Лонги", "Футболки"] if dialog.point == (2, 2) else ["Лонги"]):
                dialog.category.search.setText(name)
                dialog.category.options[name.casefold()].setCheckState(Qt.CheckState.Checked)
            dialog.accept()
            return True

        with patch.object(page, "persist"), patch.object(RuleDialog, "run", configure):
            page.edit_rule((2, 2))
            reopened = RuleDialog(page, (2, 2), page.model.rules[0])
            self.assertEqual(set(reopened.category.selected()), {"Футболки", "Лонги"})
            page.imported({"a": dict(shop="Магазин", market="WB", name="Заказ", shift="Утро",
                                     counts={"Футболки": 2, "Лонги": 3})})
            self.assertEqual(page.model.preview.values, {"C3": "=2+3"})
            with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
                page.edit_rule((2, 3))
            self.assertEqual(rule_categories(page.model.rules[0]), ["Футболки"])
            self.assertEqual(page.model.preview.values, {"C3": 2, "D3": 3})

    def test_counts_formula_focus_out_keeps_clicked_card_and_undo_history(self):
        self.window.show()
        self.window.sidebar.buttons[3].click()
        page = self.window.order_counts_page
        props = dict(title="17.12", sheetId=0, gridProperties=dict(rowCount=40, columnCount=20))
        data = [{"rowData": [{"values": [{"userEnteredValue": {"stringValue": "Утро"}}]}]}]
        page.loaded(None, ([props], None, dict(properties=props, data=data), {}))
        with patch.object(page, "persist"):
            page.imported({"a": dict(shop="Магазин", market="WB", name="Кружки", shift="Утро",
                                     counts={"Кружки": 2})})
            page.grid.focus_cell(2, 3)
            self.window.activateWindow()
            page.formula.setFocus()
            self.app.processEvents()
            card = page.cards["a"]
            QTest.keyClicks(page.formula, "123")
            QTest.mouseClick(card, Qt.MouseButton.LeftButton)
            self.app.processEvents()
            self.assertIs(page.cards["a"], card)
            self.assertEqual(page.model.manual, {"D3": 123})
            page.grid.setFocus()
            QTest.keyClick(page.grid, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
            self.assertFalse(page.model.manual)
            QTest.keyClick(page.grid, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
            self.assertEqual(page.model.manual, {"D3": 123})

    def test_sidebar_settings_exposes_api_alongside_tool_settings(self):
        settings = self.window.pages.widget(6)
        self.window.sidebar.buttons[6].click()
        self.assertIs(self.window.pages.currentWidget(), settings)
        tabs = settings.findChild(QTabWidget)
        self.assertIsNotNone(tabs)
        self.assertEqual([tabs.tabText(index) for index in range(tabs.count())], [
            "Общее", "RexArticles", "RexResizer", "API", "Направления",
        ])
        self.assertEqual(settings.articles_settings.tabs.indexOf(settings.api_settings), -1)
        tabs.setCurrentWidget(settings.api_settings)
        api_key = settings.api_settings.findChild(QLineEdit)
        self.assertEqual(api_key.echoMode(), QLineEdit.EchoMode.Password)
        save_key = next(button for button in settings.api_settings.findChildren(QPushButton)
                        if button.text() == "Сохранить ключ")
        with patch("rex_workspace.articles.gui.settings_window.save_api_key") as save:
            api_key.setText("trg_test")
            save_key.click()
        save.assert_called_once_with("trg_test")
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
        self.assertEqual(Path(working_path.text()).name, "Найденные_принты_все")
        self.assertIsNotNone(choose)

    def test_supply_import_fits_inside_articles_at_minimum_size(self):
        self.window.resize(*tokens.WINDOW_MINIMUM)
        self.window.show()
        self.window.sidebar.buttons[1].click()
        articles = self.window.articles_page
        with patch("rex_workspace.articles.gui.dialogs.load_supplies_dialog.LoadSuppliesDialog._load_trigu"):
            articles.load_button.click()
            self.app.processEvents()
        screen = articles.supply_pages.currentWidget()
        self.assertFalse(screen.isWindow())
        self.assertEqual(self.window.size().toTuple(), tokens.WINDOW_MINIMUM)
        refresh = next(button for button in screen.findChildren(QPushButton) if button.text() == "Обновить")
        self.assertTrue(screen.rect().contains(refresh.mapTo(screen, refresh.rect().bottomRight())))
        self.assertFalse(articles.tree_view.isVisible())
        back_position = screen.back_button.mapTo(self.window, QPoint())
        self.assertEqual(
            screen.back_button.mapTo(screen, QPoint()),
            QPoint(tokens.SECTION_GAP, tokens.SECTION_GAP),
        )
        screen.back_button.click()
        self.assertTrue(articles.tree_view.isVisible())

        self.window.sidebar.buttons[2].click()
        resizer = self.window.resizer_page
        history_path = Path(self.state_directory.name) / "resizer-history.db"
        with patch("rex_workspace.resizer.database.DB_PATH", history_path):
            resizer.database_button.click()
        self.app.processEvents()
        database = resizer.views.currentWidget()
        self.assertEqual(database.back_button.mapTo(self.window, QPoint()), back_position)
        database.back_button.click()
        self.assertTrue(resizer.table.isVisible())

    def test_rexarticles_keeps_original_work_layout(self):
        articles = self.window.pages.widget(1)
        self.assertIn("Загрузить", articles.load_action.text())
        self.assertIn("Запустить", articles.run_action.text())
        self.assertIn("Очистить", articles.clear_action.text())
        self.assertFalse(hasattr(articles, "settings_action"))
        self.assertFalse(articles.path_button.isHidden())
        self.assertEqual(articles.path_button.text(), "Папка результатов")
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
            page.insert_font(fontname="arialu", fontbuffer=fitz.Font("cjk").buffer)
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
            page.insert_font(fontname="arialu", fontbuffer=fitz.Font("cjk").buffer)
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
            with closing(sqlite3.connect(database)) as connection, connection:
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
            with closing(sqlite3.connect(database)) as connection, connection:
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
