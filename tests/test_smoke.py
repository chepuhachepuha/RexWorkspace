import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import fitz
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QGraphicsView, QGroupBox, QLineEdit, QPushButton, QTabWidget, QTableWidget, QTreeWidgetItemIterator

from rex_workspace.app import DeliveryReviewDialog, MainWindow, PrintDatabaseDialog, ResizerPreviewDialog, RoutePreviewDialog, collect_pdf_paths, create_application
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
from rex_workspace.rexresizer_engine import parse_filename as parse_resizer_filename, resize_to_cm
from rex_workspace.rexresizer_settings import migrate_legacy_data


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
        self.assertEqual(tabs.tabText(3), "RexArticles")
        self.assertEqual(tabs.tabText(4), "RexResizer")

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
            resizer.add_paths([str(source)])
            self.assertEqual(resizer.table.cellWidget(0, 0).objectName(), "thumbnailButton")
            self.assertIsInstance(resizer.table.cellWidget(0, 3), QComboBox)
            self.assertIsInstance(resizer.table.cellWidget(0, 4), QComboBox)
            self.assertIsInstance(resizer.table.cellWidget(0, 5), QComboBox)
            self.assertIsInstance(resizer.table.cellWidget(0, 2), QLineEdit)
            self.assertIsInstance(resizer.table.cellWidget(0, 6), QLineEdit)
            self.assertIsInstance(resizer.table.cellWidget(0, 7), QLineEdit)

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
        settings.tabs.setCurrentIndex(4)
        rex_page = settings.tabs.currentWidget()
        groups = [group.title() for group in rex_page.findChildren(QGroupBox)]
        self.assertNotIn("Организация результатов", groups)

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
        with patch("rex_workspace.app.print_names", return_value=["ART-001", "ART-002"]), patch("rex_workspace.app.print_sizes", return_value=size_rows):
            dialog = PrintDatabaseDialog(self.window)
            self.assertEqual(dialog.names.objectName(), "printArticleList")
            self.assertEqual(dialog.sizes.objectName(), "printSizesTable")
            self.assertEqual(dialog.sizes.columnCount(), 6)
            self.assertEqual(dialog.names.count(), 2)
            dialog.names.setCurrentRow(0)
            self.app.processEvents()
            self.assertEqual(dialog.title.text(), "ART-001")
            self.assertEqual(dialog.sizes.item(0, 0).text(), "XL")
            dialog.close()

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
