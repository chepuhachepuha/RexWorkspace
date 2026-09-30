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
from PySide6.QtWidgets import QComboBox, QGraphicsView, QGroupBox, QLineEdit, QPushButton, QTabWidget, QTableWidget, QTreeWidgetItemIterator

from rex_workspace.app import DeliveryReviewDialog, MainWindow, PrintDatabaseDialog, ResizerPreviewDialog, RexResizerSettingsWidget, RoutePreviewDialog, collect_pdf_paths, create_application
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


class WorkspaceSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_application(["rex-workspace-test"])

    def setUp(self):
        self.window = MainWindow()

    def tearDown(self):
        self.window.close()

    def test_all_primary_pages_exist(self):
        self.assertEqual(self.window.pages.count(), 7)
        self.assertEqual(len(self.window.sidebar.buttons), 7)

    def test_default_page_is_pdf_distribution(self):
        supplies = self.window.pages.widget(0)
        self.assertEqual(self.window.pages.currentIndex(), 0)
        self.assertEqual(len(supplies.queue_rows), len(DEMO_DELIVERIES))
        self.assertEqual(supplies.folder_tree.topLevelItemCount(), 2)
        self.assertEqual(supplies.current_index, 0)

    def test_navigation_switches_page(self):
        self.window.sidebar.buttons[2].click()
        self.assertEqual(self.window.pages.currentIndex(), 2)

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

    def test_selected_pdf_has_multiple_destinations(self):
        supplies = self.window.pages.widget(0)
        supplies.select_delivery(0)
        self.assertEqual(len(DEMO_DELIVERIES[0].selected_paths), 2)
        item = self._folder_item(supplies, "/Архив/WB/28.09")
        self.assertIsNotNone(item)
        original = list(DEMO_DELIVERIES[0].selected_paths)
        try:
            item.setSelected(False)
            self.app.processEvents()
            self.assertNotIn("/Архив/WB/28.09", DEMO_DELIVERIES[0].selected_paths)
        finally:
            DEMO_DELIVERIES[0].selected_paths[:] = original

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
            original_count = len(DEMO_DELIVERIES)
            try:
                added = supplies.add_pdf_paths((str(first), str(second)))
                self.assertEqual(added, 2)
                self.assertEqual(len(DEMO_DELIVERIES), original_count + 2)
                self.assertEqual(DEMO_DELIVERIES[-1].status, "Разбор PDF")
                self.assertEqual(DEMO_DELIVERIES[-1].selected_paths, [])
            finally:
                del DEMO_DELIVERIES[original_count:]
                supplies.rebuild_queue()

    def test_existing_subfolder_is_reused(self):
        supplies = self.window.pages.widget(0)
        parent = self._folder_item(supplies, "/Поставки/Ручная")
        self.assertIsNotNone(parent)
        initial_count = parent.childCount()
        supplies.create_subfolder(parent, "Новая 28.09")
        self.assertEqual(parent.childCount(), initial_count + 1)
        supplies.create_subfolder(parent, "новая 28.09")
        self.assertEqual(parent.childCount(), initial_count + 1)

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
        dialog.close()

    def test_settings_contains_yandex_folder_section(self):
        settings = self.window.pages.widget(6)
        tabs = settings.findChild(QTabWidget)
        self.assertIsNotNone(tabs)
        self.assertEqual(tabs.count(), 5)
        self.assertEqual(tabs.tabText(1), "Папки Яндекс Диска")
        self.assertEqual(tabs.tabText(2), "Общее")
        self.assertEqual(tabs.tabText(3), "RexArticles")
        self.assertEqual(tabs.tabText(4), "RexResizer")

    def test_general_settings_contains_shared_working_path(self):
        settings = self.window.pages.widget(6)
        settings.tabs.setCurrentIndex(2)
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
        self.assertEqual(articles.tree.columnCount(), 5)

    def test_rexresizer_uses_articles_toolbar_without_output_path(self):
        resizer = self.window.pages.widget(2)
        buttons = resizer.findChildren(QPushButton)
        texts = [widget.text() for widget in buttons]
        self.assertTrue(any("База принтов" in text for text in texts))
        self.assertTrue(any("Загрузить файлы" in text for text in texts))
        self.assertTrue(any("Обработать пачку" in text for text in texts))
        self.assertTrue(all(widget.objectName() == "articlesToolButton" for widget in buttons[:3]))
        self.assertNotIn("Выбрать папку", texts)
        self.assertFalse(any("Настройки" in text for text in texts))
        self.assertEqual(resizer.table.columnCount(), 8)
        self.assertTrue(resizer.table.alternatingRowColors())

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

    def test_rexresizer_preview_shows_all_database_information(self):
        data = {"name": "ART.png", "path": "/missing.png", "base": "ART"}
        rows = [{"size": "XL", "width": 28, "height": 36, "store": "Store", "type": "Обычные", "placement": "Грудь"}]
        with patch("rex_workspace.app.print_sizes", return_value=rows):
            dialog = ResizerPreviewDialog(data, self.window)
            table = dialog.findChild(QTableWidget, "previewDatabaseTable")
            self.assertIsNotNone(table)
            self.assertEqual(table.columnCount(), 7)
            self.assertEqual(table.item(0, 3).text(), "Store")
            dialog.close()

    def test_rexresizer_settings_hide_result_organization(self):
        settings = self.window.pages.widget(6)
        settings.tabs.setCurrentIndex(4)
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
        settings.tabs.setCurrentIndex(3)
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
        size_rows = [{"size": "XL", "width": 28, "height": 36, "store": "Store", "type": "Обычные", "placement": "Грудь"}]
        with patch("rex_workspace.app.print_names", return_value=["ART-001", "ART-002"]), patch("rex_workspace.app.print_sizes", return_value=size_rows), patch("rex_workspace.app.print_preview", return_value=None):
            dialog = PrintDatabaseDialog(self.window)
            self.assertEqual(dialog.names.objectName(), "printArticleList")
            self.assertEqual(dialog.sizes.objectName(), "printSizesTable")
            self.assertEqual(dialog.sizes.columnCount(), 7)
            self.assertEqual(dialog.names.count(), 2)
            dialog.names.setCurrentRow(0)
            self.app.processEvents()
            self.assertEqual(dialog.title.text(), "ART-001")
            self.assertEqual(dialog.sizes.item(0, 0).text(), "XL")
            self.assertIsInstance(dialog.sizes.cellWidget(0, 0), QLineEdit)
            self.assertIsInstance(dialog.sizes.cellWidget(0, 3), QComboBox)
            self.assertEqual(dialog.preview.objectName(), "printDatabasePreview")
            updated_row = {**size_rows[0], "width": 29, "reference_type": ""}
            with patch("rex_workspace.app.update_print_size", return_value=updated_row) as update:
                width = dialog.sizes.cellWidget(0, 1)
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
        layout_page = self.window.pages.widget(5)
        canvas = layout_page.findChild(QGraphicsView, "pipelineCanvas")
        self.assertIsNotNone(canvas)
        self.assertGreaterEqual(len(canvas.scene().items()), 6)

    def test_route_preview_requires_explicit_action(self):
        dialog = RoutePreviewDialog(self.window)
        buttons = [button.text() for button in dialog.findChildren(QPushButton)]
        self.assertIn("Подтвердить и отправить", buttons)
        dialog.close()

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

    @staticmethod
    def _folder_item(supplies, path):
        iterator = QTreeWidgetItemIterator(supplies.folder_tree)
        while iterator.value():
            item = iterator.value()
            if item.data(0, Qt.ItemDataRole.UserRole) == path:
                return item
            iterator += 1
        return None


if __name__ == "__main__":
    unittest.main()
