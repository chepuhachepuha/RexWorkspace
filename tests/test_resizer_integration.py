import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QHeaderView, QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton, QTableWidget

from rex_workspace.app import MainWindow, create_application
from rex_workspace import design_tokens as tokens
from rex_workspace.resizer import config_manager, database, image_core
from rex_workspace.resizer.database_window import DatabaseWindow
from rex_workspace.resizer.main_window import ImagePreviewDialog, OUTPUT_FOLDER_NAME
from rex_workspace.resizer.personalization_dialogs import TriguPresetsDialog
from rex_workspace.resizer.settings_window import ResizerSettingsWidget
from rex_workspace.resizer.special_sizes import Anchor, calculate_sizes, closest_references
from rex_workspace.resizer.storage import prepare_data
from rex_workspace.theme import ActionBar
from rex_workspace.workflow import WorkflowJob, WorkflowRepository, WorkflowStage
from rex_workspace.workspace_settings import WorkspaceSettings


class ResizerIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_application(["rex-workspace-test"])

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.enterContext(patch.object(config_manager, "CONFIG_PATH", self.root / "settings.json"))
        self.enterContext(patch.object(database, "DB_PATH", self.root / "history.db"))
        self.enterContext(patch.object(database, "LEGACY_HISTORY_PATH", self.root / "history.json"))
        self.enterContext(patch.object(database, "LEGACY_BACKUP_PATH", self.root / "history.json.backup"))
        self.window = MainWindow(WorkflowRepository(self.root / "workflow.db"), WorkspaceSettings(temporary.name))
        self.addCleanup(self.window.close)
        self.page = self.window.resizer_page
        self.window.pages.setCurrentWidget(self.page)
        self.addCleanup(self.app.processEvents)

    def make_print(self, folder, name="1. ART [M].png"):
        path = self.root / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGBA", (100, 50), (255, 0, 0, 128)).save(path, dpi=(150, 150))
        return path

    def add_store(self, store="Магазин"):
        config_manager.add_store(store)
        config_manager.save_sizes_for(store, "Обычные", "Грудь", {"M": [2.54, None], "L": [3, None]})
        self.page.refresh_settings()

    def test_preset_management_from_settings(self):
        self.add_store("Оригинал")
        config_manager.save_sizes_for("Оригинал", "Обычные", "Грудь", {"M": [4, None], "L": [6, None]})
        config_manager.remember_folder_store_alias("метка", "Оригинал")
        config_manager.save_store_output_routes("Оригинал", "Готовые", {})
        dialog = TriguPresetsDialog({"Первый", "Второй"}, self.page)
        for combo in dialog.assignments.values():
            combo.setCurrentText("Оригинал")
        dialog.accept()

        settings = ResizerSettingsWidget()
        settings.select_store("Оригинал")
        with patch.object(QInputDialog, "getText", return_value=("Копия", True)):
            settings.btn_copy_preset.click()
        self.assertEqual(config_manager.get_sizes_for("Копия", "Обычные", "Грудь"), {"M": [4, None], "L": [6, None]})
        with patch.object(QInputDialog, "getText", return_value=("Переименован", True)):
            settings.btn_rename_preset.click()
        self.assertEqual(config_manager.get_folder_store_alias("метка"), "Переименован")
        self.assertEqual(config_manager.get_store_output_route("Переименован", "Обычные"), "Готовые")
        self.assertEqual(config_manager.get_trigu_preset_links(), {"Первый": "Переименован", "Второй": "Переименован"})

        table = settings.tbl_sizes
        table.setCurrentCell(1, 0)
        settings.btn_move_size_up.click()
        self.assertEqual([table.item(row, 0).text() for row in range(2)], ["L", "M"])
        self.assertEqual(table.item(1, 3).text(), "-2")
        with patch.object(QMessageBox, "information"):
            settings.btn_save.click()
        self.assertEqual(list(config_manager.get_sizes_for("Переименован", "Обычные", "Грудь")), ["L", "M"])
        self.assertEqual(list(config_manager.get_sizes_for("Копия", "Обычные", "Грудь")), ["M", "L"])
        database.save_override("ART", "M", 8, None, "Оригинал", "Грудь", "Обычные")
        source = self.make_print("Поставка")
        self.assertEqual(self.page._make_data(source, "Переименован")["width"], "8.0")
        self.assertEqual(self.page._make_data(source, "Копия")["width"], "4")

    def test_print_columns_fit_after_resizing_with_long_preset(self):
        store = "Магазин с очень длинным названием пресета для печати"
        self.add_store(store)
        self.page.add_paths([str(self.make_print("Поставка"))])
        self.window.show()
        table = self.page.table
        for size in (tokens.WINDOW_MINIMUM, tokens.WINDOW_DEFAULT, tokens.WINDOW_MINIMUM):
            self.window.resize(*size)
            self.app.processEvents()
            self.assertGreaterEqual(table.columnWidth(1), tokens.RESIZER_FILE_MINIMUM)
            self.assertLessEqual(table.columnWidth(3), tokens.RESIZER_TOOLBAR_STORE_WIDTH)
            self.assertLessEqual(table.cellWidget(0, 3).height(), table.rowHeight(0))
            # Windows Qt can round the final section by one physical pixel.
            self.assertLessEqual(table.horizontalScrollBar().maximum(), 1)

    def test_store_popup_fits_names_and_scrolls_only_for_tall_lists(self):
        stores = {
            f"Магазин {row} с длинным названием пресета для печати": {}
            for row in range(5)
        }
        config_manager.save_config({"stores": stores})
        self.page.refresh_settings()
        self.page.add_paths([str(self.make_print("Поставка"))])
        self.window.resize(*tokens.WINDOW_MINIMUM)
        self.window.show()
        table = self.page.table
        table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        table.setColumnWidth(3, 144)
        self.app.processEvents()
        combo = table.cellWidget(0, 3)
        width = combo.width()
        combo.showPopup()
        self.app.processEvents()
        view = combo.view()
        last = combo.model().index(combo.count() - 1, 0)
        name = last.data()
        self.assertEqual(combo.width(), width)
        self.assertGreater(view.viewport().width(), width)
        self.assertGreaterEqual(view.viewport().width(), view.fontMetrics().horizontalAdvance(name))
        self.assertLessEqual(view.visualRect(last).bottom(), view.viewport().rect().bottom())
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=view.visualRect(last).center())
        self.assertEqual(table.cellWidget(0, 3).currentText(), name)

        config_manager.save_config({"stores": {f"Магазин {row}": {} for row in range(150)}})
        self.page.refresh_settings()
        combo = table.cellWidget(0, 3)
        combo.showPopup()
        self.app.processEvents()
        view = combo.view()
        self.assertGreater(view.verticalScrollBar().maximum(), 0)
        available = combo.screen().availableGeometry()
        self.assertTrue(available.contains(view.window().geometry()), (available, view.window().geometry()))
        QTest.keyClick(view, Qt.Key.Key_End)
        QTest.keyClick(view, Qt.Key.Key_Return)
        self.assertEqual(table.cellWidget(0, 3).currentText(), "Магазин 149")

    def test_embedded_toolbar_settings_and_compact_geometry(self):
        self.window.resize(1040, 680)
        self.window.show()
        self.app.processEvents()
        self.assertEqual(self.page.table.columnCount(), 9)
        for action in self.page.findChildren(QPushButton):
            if action.isVisible():
                self.assertTrue(self.page.rect().contains(action.mapTo(self.page, action.rect().bottomRight())))
        button_texts = [button.text() for button in self.page.findChildren(QPushButton)]
        self.assertNotIn("Загрузить файлы", button_texts)
        self.assertNotIn("Выбрать папку", button_texts)
        self.assertNotIn("Настройки", button_texts)
        database_button = self.page.database_button
        row_y = database_button.mapTo(self.page, database_button.rect().center()).y()
        for combo, width in (
            (self.page.global_store, tokens.RESIZER_TOOLBAR_STORE_WIDTH),
            (self.page.global_type, tokens.RESIZER_TOOLBAR_TYPE_WIDTH),
        ):
            self.assertEqual(combo.width(), width)
            self.assertLessEqual(abs(combo.mapTo(self.page, combo.rect().center()).y() - row_y), 1)
        database_button.click()
        editor = self.page.views.currentWidget()
        self.assertIsInstance(editor, DatabaseWindow)
        self.assertFalse(editor.isWindow())
        self.assertFalse(self.page.table.isVisible())
        self.app.processEvents()
        self.assertEqual(self.window.size().toTuple(), (1040, 680))
        self.assertTrue(editor.rect().contains(editor.back_button.mapTo(editor, editor.back_button.rect().bottomRight())))
        editor.back_button.click()
        self.assertTrue(self.page.table.isVisible())

        self.window.sidebar.buttons[6].click()
        self.assertEqual(self.window.pages.currentWidget(), self.window.settings_page)
        tabs = self.window.settings_page.tabs
        tabs.setCurrentIndex(2)
        self.assertEqual(self.window.settings_page.tabs.tabText(self.window.settings_page.tabs.currentIndex()), "RexResizer")
        self.assertIn("Найденные_принты_все", self.window.settings_page.resizer_settings.chk_auto_found_prints.text())

    def test_table_gets_extra_height_instead_of_toolbar(self):
        self.window.show()
        toolbar = self.page.findChild(ActionBar)
        table_heights = []
        for width, height in ((1040, 680), (1488, 948), (1040, 680)):
            with self.subTest(width=width, height=height):
                self.window.resize(width, height)
                self.app.processEvents()
                self.assertEqual(toolbar.height(), toolbar.sizeHint().height())
                self.assertGreaterEqual(self.page.table.height(), self.page.height() * 2 // 3)
                table_heights.append(self.page.table.height())

        compact, wide, compact_again = table_heights
        self.assertGreaterEqual(wide - compact, (948 - 680) * 9 // 10)
        self.assertEqual(compact_again, compact)

    def test_autoscan_exclusions_and_new_folders(self):
        self.add_store()
        first = self.make_print("inbox/Первый [метка]")
        self.make_print("inbox/Исключён [скрыть]")
        config_manager.set_personalization(True, True, True)
        config_manager.remember_folder_store_alias("метка", "Магазин")
        config_manager.exclude_folder_tag("СКРЫТЬ")
        config_manager.set_found_prints_folder(str(first.parent.parent))
        self.page.refresh_settings()
        self.assertEqual([group["name"] for group in self.page.folder_groups], ["Первый [метка]"])
        self.assertEqual(self.page.folder_groups[0]["files"][0]["width"], "2.54")
        second = self.make_print("inbox/Второй [метка]")
        self.page._scan_auto_root()
        self.assertIn(str(second.parent), self.page.watcher.directories())
        self.assertEqual(len(self.page.folder_groups), 2)

    def test_autoscan_skips_workflow_sources_and_ready_folder(self):
        managed = self.make_print("Найденные_принты_все/Поставка")
        standalone = self.make_print("Найденные_принты_все/Отдельные принты")
        self.make_print("Найденные_принты_все/!READY")
        config_manager.set_personalization(False, True, True)
        config_manager.set_found_prints_folder(str(managed.parent.parent))
        self.page.refresh_settings()
        job = WorkflowJob.create("123.pdf", "WB", "Магазин", ())
        job.stage = WorkflowStage.ARTICLES_REVIEW
        job.print_folder = str(managed.parent)
        self.window.workflow.repository.save_job(job)
        self.page._scan_auto_root()
        self.assertEqual([group["path"] for group in self.page.folder_groups], [str(standalone.parent)])

    def test_folder_alias_learning_and_route_priorities(self):
        self.add_store()
        config_manager.set_personalization(True, True)
        config_manager.save_store_output_routes("Магазин", "Все", {"Особенные": "Ручные"})
        first = self.make_print("Поставка [WB] [TAG]")
        second = self.make_print("Поставка [WB] [TAG]", "2. OTHER [L].png")
        self.assertTrue(self.page.add_paths([str(first.parent)]))
        self.page.apply_global_store("Магазин")
        self.assertEqual(config_manager.get_folder_store_alias(" tag "), "Магазин")
        self.assertEqual([row["store"] for row in self.page._shown_files()], ["Магазин"] * 2)
        self.page.table.item(0, 6).setText("4")
        tasks = self.page._make_tasks(self.page._shown_files())
        self.assertEqual([task["width"] for task in tasks], [4, 3])
        self.assertEqual([task["type"] for task in tasks], ["Особенные", "Обычные"])
        self.assertEqual([Path(task["output"]).parent for task in tasks], [
            self.root / OUTPUT_FOLDER_NAME / "Ручные" / "Поставка [WB]",
            self.root / OUTPUT_FOLDER_NAME / "Все" / "Поставка [WB]",
        ])
        output_folder = self.root / "Ручное назначение"
        settings = self.window.settings_page.resizer_settings
        with patch("rex_workspace.resizer.settings_window.QFileDialog.getExistingDirectory", return_value=str(output_folder)):
            settings.btn_output_folder.click()
        self.assertEqual(ResizerSettingsWidget().txt_output_folder.text(), str(output_folder))
        with patch("rex_workspace.resizer.settings_window.QFileDialog.getExistingDirectory", return_value=""):
            settings.btn_output_folder.click()
        tasks = self.page._make_tasks(self.page._shown_files())
        self.assertEqual([Path(task["output"]).parent for task in tasks], [output_folder] * 2)
        settings.btn_reset_output.click()
        self.assertEqual(config_manager.get_output_folder(), "")
        tasks = self.page._make_tasks(self.page._shown_files())
        self.assertEqual(Path(tasks[0]["output"]).parent,
                         self.root / OUTPUT_FOLDER_NAME / "Ручные" / "Поставка [WB]")
        self.assertTrue(second.is_file())

    def test_tiff_and_pdf_in_folder_resize_and_preview(self):
        import fitz
        import numpy as np
        import tifffile

        source = self.make_print("Поставка")
        tiff = source.with_suffix(".tiff")
        data = np.zeros((50, 100, 5), dtype=np.uint8)
        data[:, 20:80] = [20, 30, 40, 50, 255]
        tifffile.imwrite(tiff, data, photometric="separated", extrasamples=["unassalpha"], compression="lzw")
        pdf = source.with_suffix(".pdf")
        with fitz.open() as doc:
            page = doc.new_page(width=100, height=50)
            page.insert_image(page.rect, filename=str(source))
            doc.save(pdf)
        self.page.add_paths([str(source.parent)])
        self.assertEqual(self.page.table.rowCount(), 3)
        for row in range(3):
            self.page.table.item(row, 6).setText("2.54")
        with patch.object(QMessageBox, "information"), patch.object(QMessageBox, "warning") as warning:
            self.page.process_current.click()
            self.assertTrue(self.page.worker.wait(5000))
            self.app.processEvents()
            warning.assert_not_called()
        for path in (pdf, tiff):
            output = path.parent / OUTPUT_FOLDER_NAME / f"{path.stem}_print_300dpi{path.suffix}"
            dialog = ImagePreviewDialog(str(output), "ART", parent=self.page)
            self.assertTrue(any(not label.pixmap().isNull() for label in dialog.findChildren(QLabel, "imagePreview")))
            if path == pdf:
                with fitz.open(output) as result:
                    self.assertAlmostEqual(result[0].rect.width, 72)
                    self.assertTrue(result[0].get_images()[0][1])
                    self.assertEqual(result[0].get_pixmap(alpha=True).samples[3], 128)
            else:
                with tifffile.TiffFile(output) as result:
                    frame = result.pages[0]
                    self.assertEqual(frame.shape, (150, 300, 5))
                    self.assertEqual(frame.tags[282].value, (300, 1))
                    self.assertEqual(frame.extrasamples, (2,))
                    self.assertEqual(frame.asarray()[70, 140].tolist(), [20, 30, 40, 50, 255])
                    self.assertEqual(frame.asarray()[0, 0, 4], 0)

    def test_document_pages_and_failed_overwrite(self):
        import fitz

        source, target = self.root / "pages.pdf", self.root / "output.pdf"
        with fitz.open() as doc:
            for width in (100, 200):
                page = doc.new_page(width=width, height=100)
                page.insert_text((10, 30), "Vector")
            doc.save(source)
        image_core.resize_to_cm(source, 2.54, None, target)
        with fitz.open(target) as doc:
            self.assertEqual([page.rect.height for page in doc], [72, 36])
            self.assertTrue(all("Vector" in page.get_text() for page in doc))
        previous = target.read_bytes()
        source.write_bytes(b"invalid")
        with self.assertRaises(Exception):
            image_core.resize_to_cm(source, 2.54, None, target)
        self.assertEqual(target.read_bytes(), previous)

    def test_print_edges_are_solid_after_enlarging_and_reducing(self):
        import cv2
        import fitz
        import numpy as np
        import tifffile

        pixels = np.zeros((100, 100, 4), np.uint8)
        cv2.circle(pixels, (50, 50), 40, (190, 25, 60, 255), -1)
        pixels[40:60, 40:60, 3] = 90
        png = self.root / "print.png"
        webp = png.with_suffix(".webp")
        pdf = png.with_suffix(".pdf")
        Image.fromarray(pixels).save(png)
        Image.fromarray(pixels).save(webp, lossless=True)
        with fitz.open() as doc:
            page = doc.new_page(width=100, height=100)
            page.insert_image(page.rect, filename=str(png))
            doc.save(pdf, deflate=True)
        for source in (png, webp, pdf):
            for width in (0.508, 2.54):
                with self.subTest(source=source.name, width=width):
                    output = self.root / f"result{source.suffix}"
                    image_core.resize_to_cm(source, width, None, output)
                    if source == pdf:
                        with fitz.open(output) as doc:
                            _, mask, w, h = doc[0].get_images()[0][:4]
                            self.assertEqual(doc.xref_stream(mask)[(h // 2) * w + w // 2], 90)
                            pix = doc[0].get_pixmap(dpi=300, alpha=True)
                            alpha = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 4)[:, :, 3]
                    else:
                        with Image.open(output) as result:
                            alpha = np.asarray(result.getchannel("A"))
                    edge = (alpha > 0) & (cv2.erode(alpha, None) == 0)
                    self.assertTrue(edge.any())
                    self.assertTrue(np.all(alpha[edge] == 255))
                    self.assertEqual(alpha[0, 0], 0)
                    self.assertAlmostEqual(int(alpha[alpha.shape[0] // 2, alpha.shape[1] // 2]), 90, delta=1)

        for depth in (np.uint8, np.uint16):
            for extra in ("unassalpha", "assocalpha"):
                with self.subTest(depth=depth, extra=extra):
                    ink = np.zeros((100, 100, 5), depth)
                    maximum = np.iinfo(depth).max
                    ink[:, :, 4] = (pixels[:, :, 3] > 0).astype(depth) * maximum
                    ink[ink[:, :, 4] > 0, 0] = maximum // 2
                    source = self.root / "print.tif"
                    output = self.root / "result.tif"
                    tifffile.imwrite(source, ink, photometric="separated", extrasamples=[extra])
                    image_core.resize_to_cm(source, 2.54, None, output)
                    result = tifffile.imread(output)
                    self.assertEqual(set(np.unique(result[:, :, 4])), {0, maximum})
                    self.assertTrue(np.allclose(result[result[:, :, 4] > 0, 0], maximum // 2, atol=1))

    def test_scope_and_repeat_use_original_sidebar_behavior(self):
        first = self.make_print("Первый")
        second = self.make_print("Второй")
        self.page.add_paths([str(first.parent), str(second.parent)])
        group = next(group for group in self.page.folder_groups if group["path"] == str(first.parent))
        self.page._select_group(group)
        self.assertEqual(self.page._shown_files()[0]["path"], str(first))
        group["processed"] = True
        self.page._refresh_sidebar()
        item = self.page.folder_list.currentItem()
        self.assertEqual(item.checkState(), Qt.CheckState.Unchecked)
        item.setCheckState(Qt.CheckState.Checked)
        self.assertTrue(group["force_reprocess"])
        self.assertFalse(group["processed"])

    def test_rapid_switch_reuses_visible_editors_and_targets_current_supply(self):
        self.add_store()
        paths = [self.make_print(f"Поставка {i}", f"1. ART{i} [M].png") for i in range(3)]
        self.page.add_paths([str(path.parent) for path in paths])
        table = self.page.table
        preview = table.cellWidget(0, 0)
        with patch.object(database, "get_special_state", wraps=database.get_special_state) as reads:
            for row in [0, 1, 2] * 8 + [1]:
                self.page.folder_list.setCurrentRow(row)
                self.assertIs(table.cellWidget(0, 0), preview)
                self.assertEqual(table.item(0, 1).text(), paths[row].name)
            reads.assert_not_called()
        with patch.object(self.page, "show_image_preview") as show:
            preview.click()
            self.assertEqual(show.call_args.args[0], str(paths[1]))
        table.cellWidget(0, 3).setCurrentText("Магазин")
        table.item(0, 6).setText("8")
        self.page.folder_list.setCurrentRow(0)
        self.assertEqual(table.item(0, 6).text(), "")
        self.page.folder_list.setCurrentRow(1)
        self.assertEqual(table.item(0, 6).text(), "8")
        table.cellWidget(0, 8).click()
        self.assertEqual(table.rowCount(), 0)
        self.assertTrue(all(path.exists() for path in paths))

    def test_automatic_defaults_write_output_without_article_history(self):
        source = self.make_print("Поставка")
        self.add_store()
        self.page.add_paths([str(source.parent)])
        self.page.apply_global_store("Магазин")
        with patch.object(QMessageBox, "information") as complete:
            self.page.process_current.click()
            self.assertTrue(self.page.worker.wait(5000))
            self.app.processEvents()
        complete.assert_called_once()
        destination = source.parent / OUTPUT_FOLDER_NAME / f"{source.stem}_print_300dpi.png"
        with Image.open(destination) as result:
            self.assertEqual(result.size, (300, 150))
            self.assertEqual(result.mode, "RGBA")
            self.assertAlmostEqual(result.info["dpi"][0], 300, places=1)
        self.assertIsNone(database.get_override("ART", "M", "Магазин"))
        self.assertTrue(self.page.folder_groups[0]["processed"])

    def test_only_edited_fields_survive_reimport_and_stay_within_store(self):
        first = self.make_print("Первая поставка")
        second = self.make_print("Вторая поставка")
        self.add_store("Первый")
        self.add_store("Второй")
        for store in ("Первый", "Второй"):
            config_manager.save_sizes_for(store, "Обычные", "Грудь", {"M": [4, 9]})

        for source, store, width in ((first, "Первый", 5), (second, "Второй", 7)):
            self.page.add_paths([str(source.parent)])
            self.page.apply_global_store(store)
            self.assertEqual(self.page.table.cellWidget(0, 3).currentText(), store)
            self.page.table.item(0, 6).setText(str(width))
            with patch.object(QMessageBox, "information"):
                self.page.process_current.click()
                self.assertTrue(self.page.worker.wait(5000))
                self.app.processEvents()
            saved = database.get_override("ART", "M", store)
            self.assertEqual(saved["width"], width)
            self.assertEqual(saved["fields"], {"width"})

        for store in ("Первый", "Второй"):
            config_manager.save_sizes_for(store, "Обычные", "Грудь", {"M": [30, 40]})
        data = self.page._make_data(first, "Первый")
        self.assertEqual((data["width"], data["height"]), ("5.0", "40"))
        self.page._set_store(data, "Второй")
        self.assertEqual((data["width"], data["height"]), ("7.0", "40"))
        self.assertEqual(self.page._make_data(first)["width"], "")
        self.assertIsNone(database.get_override("ART", "M"))

        editor = DatabaseWindow(self.page, store="Второй")
        editor.list_prints.setCurrentCell(0, 0)
        editor.tbl_sizes.item(0, 4).setText("8")
        editor.save_current_print()
        self.assertEqual(database.get_override("ART", "M", "Второй")["width"], 8)
        self.assertEqual(database.get_override("ART", "M", "Второй")["fields"], {"width"})
        self.assertEqual(database.get_override("ART", "M", "Первый")["width"], 5)

    def test_special_grading_saves_only_the_manual_anchor_and_reloads_current_preset(self):
        first = self.make_print("Первая поставка")
        second = self.make_print("Первая поставка", "2. ART [L].png")
        back = self.make_print("Первая поставка", "3. ART [L СПИНА].png")
        self.add_store()
        config_manager.save_sizes_for("Магазин", "Обычные", "Грудь", {"M": [5, 6], "L": [7, 9]})
        config_manager.save_sizes_for("Магазин", "Дети", "Грудь", {"M": [3, 4], "L": [4, 8]})
        config_manager.save_sizes_for("Магазин", "Дети", "Спина", {"L": [15, 16]})
        self.page.add_paths([str(first), str(second), str(back)])
        self.page.apply_global_store("Магазин")
        self.page.table.cellWidget(2, 4).setCurrentText("Дети")
        self.window.show()
        self.app.processEvents()
        self.page.table.setCurrentCell(0, 6)
        self.page.table.setFocus()
        self.page.table.editItem(self.page.table.item(0, 6))
        editor = self.page.table.focusWidget()
        self.assertIsInstance(editor, QLineEdit)
        self.assertEqual(editor.text(), "5")
        editor.selectAll()
        QTest.keyClicks(editor, "3.5")
        QTest.keyClick(editor, Qt.Key.Key_Return)
        self.app.processEvents()
        self.assertEqual(self.page.table.cellWidget(1, 4).currentText(), "Особенные")
        self.assertEqual(self.page.table.item(1, 6).text(), "4.5")
        self.assertEqual(self.page.table.item(1, 7).text(), "")
        self.assertEqual(self.page.table.item(2, 6).text(), "15")
        with patch.object(QMessageBox, "information"):
            self.page.process_current.click()
            self.assertTrue(self.page.worker.wait(5000))
            self.app.processEvents()
        with Image.open(first.parent / OUTPUT_FOLDER_NAME / f"{second.stem}_print_300dpi.png") as result:
            self.assertEqual(result.width, round(4.5 / 2.54 * 300))
        scope = ("Магазин", "ART", "Грудь")
        state = database.get_special_state([scope])
        self.assertEqual(state[scope][0], {"m": Anchor("m", 3.5, None, "Дети")})
        self.assertIsNone(database.get_override("ART", "L", "Магазин")["width"])

        config_manager.save_sizes_for("Магазин", "Дети", "Грудь", {"M": [2, 4], "L": [6, 8], "XL": [9, 9]})
        self.page.single_files.clear()
        third = self.make_print("Вторая поставка", "3. ART [XL].png")
        self.page.add_paths([str(third)])
        self.page.apply_global_store("Магазин")
        self.assertEqual(self.page.table.item(0, 6).text(), "10.5")
        self.add_store("Второй")
        self.page.apply_global_store("Второй")
        self.assertEqual(self.page.table.item(0, 6).text(), "")

    def test_special_conflict_keeps_manual_sizes_until_a_source_is_chosen(self):
        first = self.make_print("Поставка")
        second = self.make_print("Поставка", "2. ART [L].png")
        third = self.make_print("Поставка", "3. ART [XL].png")
        self.add_store()
        config_manager.save_sizes_for("Магазин", "Обычные", "Грудь", {"M": [4, 8], "L": [6, 9], "XL": [9, 10]})
        self.page.add_paths([str(first), str(second), str(third)])
        self.page.apply_global_store("Магазин")
        self.page.table.item(0, 6).setText("5")
        self.page.table.item(1, 6).setText("8")
        self.assertEqual([self.page.table.item(row, 6).text() for row in range(3)], ["5", "8", ""])
        self.assertIn("выбора", self.page.table.item(2, 6).toolTip())
        with patch.object(QInputDialog, "getItem", return_value=("M · 5 см", True)):
            self.page.choose_special_anchor.click()
        self.assertEqual([self.page.table.item(row, 6).text() for row in range(3)], ["5", "8", "10.0"])
        with patch.object(QMessageBox, "information"):
            self.page.process_current.click()
            self.assertTrue(self.page.worker.wait(5000))
            self.app.processEvents()
        self.page.single_files.clear()
        self.page.add_paths([str(third)])
        self.page.apply_global_store("Магазин")
        self.assertEqual(self.page.table.item(0, 6).text(), "10.0")

    def test_special_deltas_and_ambiguous_or_incomplete_references(self):
        self.add_store()
        settings = ResizerSettingsWidget()
        settings.select_store("Магазин")
        settings.cmb_type.setCurrentText("Обычные")
        settings.cmb_place.setCurrentText("Грудь")
        table = settings.tbl_sizes
        self.assertEqual(table.horizontalHeaderItem(0).text(), "Размер футболки")
        self.assertEqual(table.item(1, 3).text(), "+0.46")
        self.assertEqual(table.item(1, 4).text(), "—")
        self.assertFalse(table.item(1, 3).flags() & Qt.ItemFlag.ItemIsEditable)
        table.item(0, 1).setText("4")
        self.assertEqual(table.item(1, 3).text(), "-1")

        references = {
            "Обычные": {"m": (5, 6), "s": (2, None), "l": (8, 7), "xl": (10, 10)},
            "Дети": {"m": (3, 6), "l": (5, 8)},
            "Тот же шаг": {"m": (3, 6), "l": (5, 8)},
        }
        self.assertEqual(closest_references(references, "M", {"width": 4}), ["Обычные", "Дети"])
        self.assertEqual(closest_references(references, "M", {"width": 4, "height": 6}), ["Обычные", "Дети"])
        sizes = calculate_sizes(references, [Anchor("M", 2, 5, "Обычные")], {})
        self.assertEqual(sizes.for_size("S"), (None, None))
        self.assertEqual(sizes.invalid_sizes["width"], {"s"})
        self.assertEqual(sizes.for_size("L"), (5, 6))
        self.assertEqual(calculate_sizes({}, [Anchor("M", 2, None, "Дети")], {}).for_size("M"), (2, None))

    def test_store_type_placement_select_size_table(self):
        source = self.make_print("Поставка")
        self.add_store("Первый")
        self.add_store("Второй")
        config_manager.save_sizes_for("Второй", "Обычные", "Грудь", {"M": [11, None]})
        config_manager.save_sizes_for("Второй", "Дети", "Грудь", {"M": [9, None]})
        config_manager.save_sizes_for("Второй", "Дети", "Спина", {"M": [7, None], "L": [10, 15]})
        config_manager.save_sizes_for("Первый", "Дети", "Спина", {"L": [12, 20]})
        database.save_override("ART", "L", 22, 24, "Первый", "Спина", "Дети")
        self.page.add_paths([str(source)])
        self.assertEqual([self.page.table.horizontalHeaderItem(index).text() for index in (3, 4, 5)],
                         ["Магазин", "Тип", "Расположение"])
        self.page.table.cellWidget(0, 3).setCurrentText("Первый")
        self.assertEqual(float(self.page.table.item(0, 6).text()), 2.54)
        self.page.table.cellWidget(0, 3).setCurrentText("Второй")
        self.assertEqual(self.page.table.item(0, 6).text(), "11")
        self.page.table.cellWidget(0, 4).setCurrentText("Дети")
        self.assertEqual(self.page.table.item(0, 6).text(), "9")
        self.page.table.item(0, 6).setText("50")
        self.page.table.cellWidget(0, 5).setCurrentText("Спина")
        self.assertEqual(self.page.table.item(0, 6).text(), "7")
        self.page.table.item(0, 2).setText("L")
        self.assertEqual([self.page.table.cellWidget(0, col).currentText() for col in (4, 5)], ["Дети", "Спина"])
        self.assertEqual([self.page.table.item(0, col).text() for col in (6, 7)], ["10", "15"])
        self.page.table.cellWidget(0, 3).setCurrentText("Первый")
        self.assertEqual([self.page.table.cellWidget(0, col).currentText() for col in (4, 5)], ["Дети", "Спина"])
        self.assertEqual([self.page.table.item(0, col).text() for col in (6, 7)], ["12", "20"])
        self.page.table.item(0, 2).setText("XS")
        self.assertEqual([self.page.table.item(0, col).text() for col in (6, 7)], ["", ""])
        self.assertEqual(database.get_override("ART", "L", "Первый")["width"], 22)

        editor = ResizerSettingsWidget()
        editor.select_store("Второй")
        editor.cmb_type.setCurrentText("Дети")
        editor.cmb_place.setCurrentText("Спина")
        self.assertEqual(editor.tbl_sizes.item(0, 1).text(), "7")
        editor.tbl_sizes.item(0, 1).setText("8")
        with patch.object(QMessageBox, "information"):
            editor.save_current_preset()
        self.assertEqual(config_manager.get_sizes_for("Второй", "Дети", "Спина")["M"], [8, None])
        self.assertEqual(config_manager.get_sizes_for("Второй", "Дети", "Грудь")["M"], [9, None])

    def test_restores_store_tables_once_and_preserves_named_preset_data(self):
        original = {
            "stores": {"Первый": {}, "Второй": {"presets": {"Обычные": {"Грудь": {"M": [5, None]}}}}},
            "print_presets": {
                "shared": {"name": "Одежда", "type": "Обычные", "placement": "Грудь",
                           "stores": ["Первый", "Второй"], "sizes": {"M": [4, None], "L": [7, None]}},
                "original": {"name": "Обычные · Грудь", "type": "Обычные", "placement": "Грудь",
                             "stores": ["Первый"], "legacy_store": "Первый", "sizes": {"M": [3, None]}},
            },
            "preset_bindings": {"Первый": {"": "shared"}},
        }
        config_manager.save_config(original)
        prepare_data(self.root, self.root / "empty")
        self.assertEqual(config_manager.get_sizes_for("Первый", "Обычные", "Грудь"),
                         {"M": [3, None], "L": [7, None]})
        self.assertEqual(config_manager.get_sizes_for("Второй", "Обычные", "Грудь")["M"], [5, None])
        self.assertEqual(config_manager.load_config()["print_presets"], original["print_presets"])
        config_manager.save_sizes_for("Первый", "Обычные", "Грудь", {})
        prepare_data(self.root, self.root / "empty")
        self.assertEqual(config_manager.get_sizes_for("Первый", "Обычные", "Грудь"), {})

    def test_manual_no_store_resizes_without_history(self):
        source = self.make_print("Без магазина")
        self.page.add_paths([str(source)])
        self.page.table.item(0, 6).setText("5")
        with patch.object(QMessageBox, "information"):
            self.page.process_current.click()
            self.assertTrue(self.page.worker.wait(5000))
            self.app.processEvents()
        self.assertTrue((source.parent / OUTPUT_FOLDER_NAME / f"{source.stem}_print_300dpi.png").is_file())
        self.assertEqual(database.get_history_stores(), [])

    def test_migration_keeps_scoped_records_and_archives_global_history(self):
        with closing(sqlite3.connect(database.DB_PATH)) as connection, connection:
            connection.execute("""
                CREATE TABLE print_sizes (
                    store_scope TEXT NOT NULL, base_name TEXT NOT NULL, size_code TEXT NOT NULL,
                    width REAL, height REAL, store TEXT NOT NULL, placement TEXT NOT NULL, image_type TEXT NOT NULL,
                    PRIMARY KEY (store_scope, base_name, size_code)
                )
            """)
            connection.executemany("INSERT INTO print_sizes VALUES (?,?,?,?,?,?,?,?)", [
                ("Первый", "ART", "M", 4, None, "Первый", "Грудь", "Обычные"),
                ("", "ART", "M", 9, None, "Первый", "Грудь", "Обычные"),
                ("", "ART", "L", 7, None, "Второй", "Грудь", "Обычные"),
                ("", "UNKNOWN", "M", 8, None, "", "Грудь", "Обычные"),
            ])
        for _ in range(2):
            with patch.object(database, "_initialized_path", None):
                database.initialize_history()
        self.assertEqual(database.get_override("ART", "M", "Первый")["width"], 4)
        self.assertEqual(database.get_override("ART", "L", "Второй")["width"], 7)
        self.assertIsNone(database.get_override("UNKNOWN", "M", "Первый"))
        with closing(sqlite3.connect(database.DB_PATH)) as connection, connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM print_sizes_legacy_archive").fetchone()[0], 3)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM print_sizes").fetchone()[0], 2)

    def test_batch_invalid_input_stops_whole_batch(self):
        a = self.make_print("Поставка")
        b = self.make_print("Поставка", "2. OTHER [M].png")
        self.page.add_paths([str(a.parent)])
        self.page.table.item(0, 6).setText("2")
        self.page.table.item(1, 6).setText("ошибка")
        with patch.object(QMessageBox, "warning") as warning:
            self.page.start_processing()
        self.assertIn(b.name, warning.call_args.args[2])
        self.assertIsNone(self.page.worker)
        self.assertFalse(list(a.parent.rglob("*_print_300dpi.png")))

    def test_preview_reports_dpi_and_reads_its_store_scope(self):
        path = self.make_print("Поставка")
        database.save_override("ART", "M", 5, None, "Один", "Грудь", "Обычные", "Один")
        database.save_override("ART", "M", 8, None, "Два", "Грудь", "Обычные", "Два")
        dialog = ImagePreviewDialog(str(path), "ART", "Один", self.page)
        self.assertEqual([label.width() for label in dialog.findChildren(QLabel, "imagePreview")], [422, 422])
        with patch.object(tokens, "RESIZER_PREVIEW_HEIGHT_SCALE", 1.0):
            baseline = ImagePreviewDialog(str(path), "ART", "Один", self.page)
        self.assertEqual(dialog.height(), min(round(baseline.height() * 1.2), dialog.screen().availableGeometry().height()))
        self.assertTrue(any(label.text() == "DPI: 150.0 × 150.0" for label in dialog.findChildren(QLabel)))
        table = dialog.findChild(QTableWidget)
        self.assertEqual(table.item(0, 3).text(), "Один")
        self.assertEqual(table.item(0, 1).text(), "5.0")
        editor = DatabaseWindow(self.page, store="Один")
        editor.list_prints.setCurrentCell(0, 0)
        self.assertEqual(editor.tbl_sizes.item(0, 0).text(), "M")
        self.page.views.addWidget(editor)
        self.page.views.setCurrentWidget(editor)
        self.window.resize(*tokens.WINDOW_MINIMUM)
        self.window.show()
        self.app.processEvents()
        sizes = editor.tbl_sizes
        for column in (2, 3, 6):
            self.assertLessEqual(sizes.cellWidget(0, column).height(), sizes.rowHeight(0))
        self.assertEqual(sizes.horizontalScrollBar().maximum(), 0)
        dialog.show()
        self.addCleanup(dialog.close)
        self.app.processEvents()
        self.assertLessEqual(dialog.width(), dialog.screen().availableGeometry().width())
        history = table.rect().translated(table.mapTo(dialog, table.rect().topLeft()))
        for label in dialog.findChildren(QLabel, "imagePreview"):
            preview = label.rect().translated(label.mapTo(dialog, label.rect().topLeft()))
            self.assertFalse(preview.intersects(history))

    def test_parser_and_resize_edges_match_original(self):
        self.assertEqual(image_core.parse_filename("1. ART.png", ["Грудь"]), {
            "base": "1. ART.png", "size": None, "placement": None,
        })
        self.assertEqual(image_core.parse_filename("1. ART [Спина].png", ["Грудь", "Спина"])["size"], "")
        source = self.make_print("Поставка")
        destination = self.root / "size.png"
        image_core.resize_to_cm(str(source), -1, 2.54, str(destination))
        with Image.open(destination) as result:
            self.assertEqual(result.size, (600, 300))
        with self.assertRaises(ValueError):
            image_core.resize_to_cm(str(source), -1, None, str(destination))
        webp = destination.with_suffix(".webp")
        image_core.resize_to_cm(str(source), 2.54, None, str(webp))
        with Image.open(webp) as result:
            self.assertEqual(result.size, (300, 150))
            self.assertEqual(result.mode, "RGBA")

    def test_import_preserves_original_database_and_expands_workspace_ranges(self):
        config_manager.add_store("Магазин")
        database.save_override("ART", "M–L", 12, None, "Магазин", "Грудь", "Обычные")
        with closing(sqlite3.connect(database.DB_PATH)) as connection, connection:
            connection.execute("ALTER TABLE print_sizes ADD COLUMN range_id TEXT NOT NULL DEFAULT 'range'")
        configuration = config_manager.load_config()
        values = configuration["stores"]["Магазин"]
        values["presets"] = {"Обычные": {"Грудь": {"M": [2.54, None]}}}
        values["size_ranges"] = [{"id": "range", "name": "M–L", "sizes": ["M", "L", "XL"]}]
        values["range_presets"] = {"Обычные": {"Грудь": {"range": [12, None]}}}
        config_manager.save_config(configuration)
        target = self.root / "imported"
        prepare_data(target, self.root)
        prepare_data(target, self.root)
        settings = config_manager.load_config(target / "settings.json")
        sizes = config_manager.get_sizes_for("Магазин", "Обычные", "Грудь", settings)
        self.assertEqual(sizes["M"], [2.54, None])
        self.assertEqual(sizes["XL"], [12, None])
        with patch.object(database, "DB_PATH", target / "history.db"):
            self.assertEqual(database.get_override("ART", "XL", "Магазин")["width"], 12)
        self.assertIsNone(database.get_override("ART", "XL", "Магазин"))

    def test_imported_back_preset_does_not_change_front_placement(self):
        config_manager.save_config({
            "stores": {"Магазин": {"presets": {"Обычные": {"Спина": {"M": [12, None]}}}}},
        })
        front = self.page._make_data(self.make_print("Поставка"), "Магазин")
        back = self.page._make_data(self.make_print("Поставка", "2. ART [M СПИНА].png"), "Магазин")
        self.assertEqual((front["placement"], front["width"]), ("Грудь", ""))
        self.assertEqual((back["placement"], back["width"]), ("Спина", "12"))
