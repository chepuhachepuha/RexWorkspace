import os
import json
import tempfile
import unittest
import unicodedata
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog
from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest

from rex_workspace.articles.core.cancellation import CancellationToken, OperationCancelled
from rex_workspace.articles.gui.main_window import (
    ArticleCorrectionDialog,
    MainWindow,
    SearchWorker,
    _delivery_output_folder_name,
    _matching_article_indices,
    _override_dialog_directory,
    _rename_trigu_pick_list_pdf,
    _sync_not_found_file,
)
from rex_workspace.articles.matcher import (
    AlekseevMatcher,
    KristabellMatcher,
    SellerMatcher,
    SimpleMatcher,
    get_matcher_options,
    resolve_matcher_name,
)
from rex_workspace.articles.indexer import _index_from_files
from rex_workspace.articles.ozon_parser import (
    _join_pick_list_cell_lines, _parse_trigu_ozon_pick_list,
    parse_article_and_size, parse_ozon_supply,
)
from rex_workspace.articles.core.ozon_sizes import clean_custom_sizes, validate_custom_size
from rex_workspace.articles.supply_detector import detect_supply_type
from rex_workspace.articles.core.personalization import (
    normalise_store_suffix_exclusions,
    should_append_store_suffix,
)
import rex_workspace.articles.article_corrections as article_corrections
from rex_workspace.articles.gui.widgets.supply_tree import SupplyTreeModel


class OzonParserTests(unittest.TestCase):
    @staticmethod
    def _pdf_with_tables(tables):
        page = Mock()
        page.extract_tables.return_value = tables
        pdf = Mock()
        pdf.pages = [page]
        pdf.__enter__ = Mock(return_value=pdf)
        pdf.__exit__ = Mock(return_value=False)
        return pdf

    def test_detects_new_ozon_task_format_and_quoted_store(self):
        lines = [
            "Задание EE-SW-1 · Магазин «ANIREX» · 24.10.2026",
            "№", "Фото", "Товар", "Артикул", "Цвет", "Характеристики", "Кол.",
        ]
        with patch("rex_workspace.articles.supply_detector.get_first_page_lines", return_value=lines):
            self.assertEqual(
                detect_supply_type("task.pdf"),
                {"store_name": "ANIREX", "supply_type": "OZON"},
            )

    def test_detects_trigu_ozon_pick_list_metadata(self):
        lines = [
            "OZON", "Никита Озон вечер", "25.11 - 4", "OZ-WH-002 9456",
            "МАГАЗИН", "Никита Озон", "№", "ФОТО", "НАЗВАНИЕ",
            "ЦВЕТ", "РАЗМЕР", "АРТИКУЛ", "СТИКЕР-ЗАКАЗ",
        ]
        with patch("rex_workspace.articles.supply_detector.get_first_page_lines", return_value=lines):
            self.assertEqual(
                detect_supply_type("pick-list.pdf"),
                {
                    "format": "trigu_ozon_pick_list",
                    "supply_name": "Никита Озон вечер 25.11 - 4",
                    "supply_number": "OZ-WH-0029456",
                    "store_name": "Никита Озон",
                    "supply_type": "OZON",
                },
            )

    def test_detects_trigu_pick_list_without_size_column(self):
        lines = [
            "OZON", "АниРекс Озон вечер Шопперы 25.11", "OZ-WH-002 9423",
            "МАГАЗИН", "АниРекс Озон", "№", "ФОТО", "НАЗВАНИЕ",
            "ЦВЕТ", "АРТИКУЛ", "СТИКЕР-ЗАКАЗ",
        ]
        with patch("rex_workspace.articles.supply_detector.get_first_page_lines", return_value=lines):
            detected = detect_supply_type("pick-list.pdf")
        self.assertEqual(detected["store_name"], "АниРекс Озон")
        self.assertEqual(detected["format"], "trigu_ozon_pick_list")

    def test_trigu_pick_list_wrapped_articles_are_joined(self):
        self.assertEqual(
            _join_pick_list_cell_lines("f_t_snegurochka_\nb_006"),
            "f_t_snegurochka_b_006",
        )
        self.assertEqual(
            _join_pick_list_cell_lines("Атака титанов\n5"),
            "Атака титанов 5",
        )
        self.assertEqual(
            _join_pick_list_cell_lines("F_d_FireGoat_\nb_014,4XL"),
            "F_d_FireGoat_b_014,4XL",
        )

    def test_trigu_pick_list_parser_uses_top_size_and_product_location(self):
        class FakePage:
            def get_textbox(self, rectangle):
                return {
                    0: "1",
                    20: "Футболка с принтом на спине",
                    40: "XL\n52",
                    50: "f_code_001, XL",
                }.get(round(rectangle.x0), "")

        document = Mock()
        document.__enter__ = Mock(return_value=document)
        document.__exit__ = Mock(return_value=False)
        document.__iter__ = Mock(return_value=iter([FakePage()]))
        with patch("rex_workspace.articles.ozon_parser.fitz.open", return_value=document), patch(
            "rex_workspace.articles.ozon_parser._trigu_pick_list_page_layout",
            return_value=(
                [0, 10, 20, 30, 40, 50, 60, 70],
                [0, 10, 20],
                {"name": (20, 30), "size": (40, 50), "article": (50, 60)},
            ),
        ), patch("rex_workspace.articles.ozon_parser._draw_trigu_pick_list_grid"):
            self.assertEqual(
                _parse_trigu_ozon_pick_list("pick-list.pdf"),
                (["f_code_001"], ["XL"], ["СПИНА"]),
            )

    def test_trigu_pick_list_without_size_uses_zero(self):
        class FakePage:
            def get_textbox(self, rectangle):
                return {
                    0: "1",
                    20: "Кружка",
                    40: "Кружка НГ 17",
                }.get(round(rectangle.x0), "")

        document = Mock()
        document.__enter__ = Mock(return_value=document)
        document.__exit__ = Mock(return_value=False)
        document.__iter__ = Mock(return_value=iter([FakePage()]))
        with patch("rex_workspace.articles.ozon_parser.fitz.open", return_value=document), patch(
            "rex_workspace.articles.ozon_parser._trigu_pick_list_page_layout",
            return_value=(
                [0, 10, 20, 30, 40, 50, 60],
                [0, 10, 20],
                {"name": (20, 30), "size": None, "article": (40, 50)},
            ),
        ), patch("rex_workspace.articles.ozon_parser._draw_trigu_pick_list_grid"):
            self.assertEqual(
                _parse_trigu_ozon_pick_list("pick-list.pdf"),
                (["Кружка НГ 17"], ["0"], [""]),
            )

    def test_trigu_pick_list_pdf_rename_uses_safe_collision_suffixes(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.pdf"
            source.write_bytes(b"new")
            target = Path(directory) / "Никита Озон вечер 25.11 - 4.pdf"
            target.write_bytes(b"old")
            renamed = _rename_trigu_pick_list_pdf(
                str(source), "Никита Озон вечер 25.11 - 4", "OZ-WH-0029456"
            )
            self.assertEqual(
                Path(renamed).name,
                "Никита Озон вечер 25.11 - 4 [OZ-WH-0029456].pdf",
            )
            self.assertEqual(Path(renamed).read_bytes(), b"new")
            self.assertEqual(target.read_bytes(), b"old")


class ArticleCorrectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def tearDown(self):
        article_corrections.invalidate_cache()

    def test_dialog_focuses_and_selects_article_on_each_open(self):
        dialog = ArticleCorrectionDialog("DETECTED", "ART-123")
        try:
            for expected, replacement in (("ART-123", "NEW-456"), ("NEW-456", "OTHER")):
                initial = {}

                def type_article():
                    initial["focused"] = dialog.focusWidget() is dialog.article_input
                    initial["selection"] = dialog.article_input.selectedText()
                    QTest.keyClicks(dialog.focusWidget(), replacement)
                    dialog.accept()

                QTimer.singleShot(20, type_article)
                dialog.exec()
                self.assertTrue(initial["focused"])
                self.assertEqual(initial["selection"], expected)
                self.assertEqual(dialog.factual_article(), replacement)
        finally:
            dialog.close()

    @staticmethod
    def _pdf_with_tables(tables):
        page = Mock()
        page.extract_tables.return_value = tables
        pdf = Mock()
        pdf.pages = [page]
        pdf.__enter__ = Mock(return_value=pdf)
        pdf.__exit__ = Mock(return_value=False)
        return pdf

    def test_correction_persists_by_store_and_type_and_can_be_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "rex_workspace.articles.article_corrections.json")
            with patch.object(article_corrections, "CORRECTIONS_FILE", path):
                article_corrections.invalidate_cache()
                self.assertEqual(
                    article_corrections.set_article_correction(
                        "Shop", "WB", "АРТ 123", "ФАКТ 456"
                    ),
                    "ФАКТ 456",
                )
                article_corrections.invalidate_cache()
                self.assertEqual(
                    article_corrections.get_corrected_article(
                        "Shop", "WB", "арт123"
                    ),
                    "ФАКТ 456",
                )
                self.assertEqual(
                    article_corrections.get_corrected_article(
                        "Shop", "OZON", "АРТ 123"
                    ),
                    "АРТ 123",
                )
                article_corrections.set_article_correction(
                    "Shop", "WB", "АРТ 123", "арт123"
                )
                article_corrections.invalidate_cache()
                self.assertEqual(
                    article_corrections.get_corrected_article(
                        "Shop", "WB", "АРТ 123"
                    ),
                    "АРТ 123",
                )
                self.assertEqual(json.loads(Path(path).read_text(encoding="utf-8")), {})

    def test_current_and_future_rows_use_factual_article(self):
        model = SupplyTreeModel()
        delivery = model.add_delivery("supply.pdf", "Shop", "WB", "/prints")
        model.add_articles(
            delivery,
            ["АРТ 123", "арт123", "OTHER"],
            ["S", "XL", "M"],
            ["", "", ""],
            article_transform=lambda article: (
                "ФАКТ 456" if article.casefold().replace(" ", "") == "арт123" else article
            ),
        )
        self.assertEqual(
            [delivery.child(index).article for index in range(3)],
            ["ФАКТ 456", "ФАКТ 456", "OTHER"],
        )
        self.assertEqual(delivery.child(0).detected_article, "АРТ 123")
        changed = model.update_articles_by_detected_article(
            delivery, "АРТ 123", "ИСПРАВЛЕН"
        )
        self.assertEqual(changed, [0, 1])
        self.assertEqual(delivery.articles, ["ИСПРАВЛЕН", "ИСПРАВЛЕН", "OTHER"])

    def test_empty_factual_article_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "rex_workspace.articles.article_corrections.json")
            with patch.object(article_corrections, "CORRECTIONS_FILE", path):
                with self.assertRaises(ValueError):
                    article_corrections.set_article_correction("Shop", "WB", "ART", " ")

    def test_parse_finished_applies_saved_correction_before_search(self):
        import rex_workspace.articles.gui.main_window as main_module

        model = SupplyTreeModel()
        delivery = model.add_delivery("supply.pdf", "Shop", "WB", "/prints")
        fake_window = SimpleNamespace(
            cancel_flag=SimpleNamespace(is_canceled=lambda: False),
            tree_model=model,
            _display_store_name=lambda name: name,
            tree_view=Mock(),
            auto_expand_delivery=True,
            parse_dialog=None,
        )
        with patch.object(
            main_module, "get_corrected_article", return_value="ФАКТ"
        ) as corrected:
            MainWindow._on_parse_finished(
                fake_window, delivery, ["РАСПОЗНАН"], ["M"], [""], "UNKNOWN"
            )
        corrected.assert_called_once_with("Shop", "WB", "РАСПОЗНАН")
        self.assertEqual(delivery.child(0).detected_article, "РАСПОЗНАН")
        self.assertEqual(delivery.child(0).article, "ФАКТ")

    def test_click_correction_updates_all_matching_rows(self):
        import rex_workspace.articles.gui.main_window as main_module

        model = SupplyTreeModel()
        delivery = model.add_delivery("supply.pdf", "Shop", "WB", "/prints")
        model.add_articles(delivery, ["RAW", "RAW"], ["S", "XL"], ["", ""])
        dialog = Mock()
        dialog.exec.return_value = QDialog.DialogCode.Accepted
        dialog.factual_article.return_value = "ACTUAL"
        fake_window = SimpleNamespace(is_searching=False, tree_model=model)
        with patch.object(main_module, "ArticleCorrectionDialog", return_value=dialog), patch.object(
            main_module, "set_article_correction", return_value="ACTUAL"
        ) as save:
            MainWindow.on_article_clicked(fake_window, delivery.child(0))
        save.assert_called_once_with("Shop", "WB", "RAW", "ACTUAL")
        self.assertEqual([delivery.child(0).article, delivery.child(1).article], ["ACTUAL", "ACTUAL"])

    def test_new_ozon_task_format_uses_characteristic_size_and_location(self):
        table = [[
            "№", "Фото", "Товар", "Артикул", "Цвет", "Характеристики", "Кол.",
        ], [
            "1", "", "OZON КИЗ\nФутболка принт на\nспине",
            "Артикул 2, XL", "чёрный", "Размер: XL · 52", "1",
        ], [
            "2", "", "OZON\nКружка", "Кружка 4, 0", "белый",
            "Количество предметов:\n1", "1",
        ], [
            "3", "", "OZON\nФутболка", "Артикул, L", "белый",
            "Размер: XL · 52", "1",
        ]]
        pdf = self._pdf_with_tables([table])
        with patch("rex_workspace.articles.ozon_parser.pdfplumber.open", side_effect=[pdf, pdf]), patch(
            "rex_workspace.articles.ozon_parser.mark_ozon_pdf_in_memory"
        ) as marker:
            self.assertEqual(
                parse_ozon_supply("task.pdf"),
                (
                    ["Артикул 2", "Кружка 4", "Артикул, L"],
                    ["XL", "0", "XL"],
                    ["СПИНА", "", ""],
                ),
            )
        marker.assert_not_called()

    def test_new_builtin_sizes_keep_xxl_distinct_and_require_comma_for_one(self):
        self.assertEqual(parse_article_and_size("ART, XXL", ()), ("ART", "XXL"))
        self.assertEqual(parse_article_and_size("ART, 1", ()), ("ART", "1"))
        self.assertEqual(parse_article_and_size("ART-1", ()), ("ART-1", "0"))
        self.assertEqual(parse_article_and_size("ART 1", ()), ("ART 1", "0"))

    def test_custom_sizes_and_numeric_separator_rule(self):
        self.assertEqual(parse_article_and_size("ART, one size", ("One Size",)), ("ART", "ONESIZE"))
        self.assertEqual(parse_article_and_size("ART-42", ("42",)), ("ART-42", "0"))
        self.assertEqual(parse_article_and_size("ART, 42", ("42",)), ("ART", "42"))
        self.assertEqual(parse_article_and_size("ART-Z(1)", ("Z(1)",)), ("ART", "Z(1)"))

    def test_custom_size_validation(self):
        self.assertEqual(clean_custom_sizes(["one size", " ONESIZE ", "", "XXL", "42"]), ["one size", "42"])
        with self.assertRaises(ValueError):
            validate_custom_size("X S", ["XS"])
        with self.assertRaises(ValueError):
            validate_custom_size("XS(M)")

    def test_supported_size_separators(self):
        self.assertEqual(parse_article_and_size("ART-XL"), ("ART", "XL"))
        self.assertEqual(parse_article_and_size("ART XL"), ("ART", "XL"))
        self.assertEqual(parse_article_and_size("ART, 2xl"), ("ART", "2XL"))

    def test_grouped_sizes_are_split_and_normalised(self):
        self.assertEqual(
            parse_article_and_size("Лонг Ellesse 5, XS(M)"),
            ("Лонг Ellesse 5", "XS(M)"),
        )
        self.assertEqual(
            parse_article_and_size("Лонг Margiela 6,\nXL ( 3xl )"),
            ("Лонг Margiela 6", "XL(3XL)"),
        )

    def test_unknown_grouped_size_remains_part_of_article(self):
        self.assertEqual(
            parse_article_and_size("ART, CUSTOM(XL)"),
            ("ART, CUSTOM(XL)", "0"),
        )

    def test_missing_or_unknown_size_uses_zero(self):
        self.assertEqual(parse_article_and_size("S_m_autumn_w_002"), ("S_m_autumn_w_002", "0"))
        self.assertEqual(parse_article_and_size("ART, 42"), ("ART, 42", "0"))

    def test_wrapped_code_article_is_reassembled_before_parsing(self):
        self.assertEqual(
            parse_article_and_size("s_n_harrypotter_w_1\n7,0"),
            ("s_n_harrypotter_w_17", "0"),
        )

    def test_regular_multiline_article_keeps_word_separator(self):
        self.assertEqual(
            parse_article_and_size("Король и Шут черн,\nXS"),
            ("Король и Шут черн", "XS"),
        )

    def test_empty_value_has_zero_size(self):
        self.assertEqual(parse_article_and_size(""), ("", "0"))

    def test_article_is_kept_when_product_name_is_empty(self):
        page = Mock()
        page.extract_tables.return_value = [[['', 'ART-XL']]]
        pdf = Mock()
        pdf.pages = [page]
        pdf.__enter__ = Mock(return_value=pdf)
        pdf.__exit__ = Mock(return_value=False)

        with patch("rex_workspace.articles.ozon_parser.mark_ozon_pdf_in_memory", return_value=b"pdf"), patch(
            "rex_workspace.articles.ozon_parser.pdfplumber.open", return_value=pdf
        ):
            self.assertEqual(
                parse_ozon_supply("supply.pdf"),
                (["ART"], ["XL"], [""]),
            )


class NotFoundFileTests(unittest.TestCase):
    def test_file_is_atomically_created_and_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            _sync_not_found_file(
                str(output),
                [(1, "A-1", "M", "СПИНА"), (2, "B-2", "", "")],
            )
            result = output / "ненайденные.txt"
            self.assertEqual(
                result.read_text(encoding="utf-8"),
                "1.A-1[M СПИНА]\n2.B-2\n",
            )
            self.assertFalse((output / "ненайденные.txt.part").exists())

            _sync_not_found_file(str(output), [(3, "C-3", "XL", "")])
            self.assertEqual(result.read_text(encoding="utf-8"), "3.C-3[XL]\n")
            self.assertFalse((output / "ненайденные.txt.part").exists())

    def test_empty_result_removes_stale_file_idempotently(self):
        with tempfile.TemporaryDirectory() as directory:
            result = Path(directory) / "ненайденные.txt"
            result.write_text("stale", encoding="utf-8")
            _sync_not_found_file(directory, [])
            _sync_not_found_file(directory, [])
            self.assertFalse(result.exists())

    def test_cancellation_preserves_previous_file(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            result = output / "ненайденные.txt"
            result.write_text("previous", encoding="utf-8")
            token = CancellationToken()
            token.cancel()
            with self.assertRaises(OperationCancelled):
                _sync_not_found_file(
                    directory, [(1, "NEW", "", "")], cancel_token=token
                )
            self.assertEqual(result.read_text(encoding="utf-8"), "previous")
            self.assertFalse((output / "ненайденные.txt.part").exists())


class OverrideInteractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_store_folder_and_fallback_order(self):
        import rex_workspace.articles.gui.main_window as main_module

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = root / "store"
            delivery = root / "delivery"
            documents = root / "documents"
            store.mkdir()
            delivery.mkdir()
            documents.mkdir()

            with patch.dict(os.environ, {"REX_STORE_TEST": str(store)}):
                self.assertEqual(
                    _override_dialog_directory("%REX_STORE_TEST%", str(delivery)),
                    os.path.normpath(str(store)),
                )
            self.assertEqual(
                _override_dialog_directory(str(root / "missing"), str(delivery)),
                os.path.normpath(str(delivery)),
            )
            with patch.object(
                main_module.QStandardPaths, "writableLocation", return_value=str(documents)
            ):
                self.assertEqual(
                    _override_dialog_directory("missing", "also-missing"),
                    os.path.normpath(str(documents)),
                )

    def test_home_is_final_fallback(self):
        import rex_workspace.articles.gui.main_window as main_module

        home = os.path.normpath(os.path.expanduser("~"))
        with patch.object(
            main_module.QStandardPaths, "writableLocation", return_value=""
        ), patch.object(
            main_module.os.path, "isdir", side_effect=lambda path: path == home
        ):
            self.assertEqual(
                _override_dialog_directory("missing", "also-missing"), home
            )

    def test_matching_article_ignores_size_location_and_edge_spaces(self):
        children = [
            SimpleNamespace(article=" ART-1 ", size="S", location=""),
            SimpleNamespace(article="ART-1", size="XL", location="СПИНА"),
            SimpleNamespace(article="ART-2", size="S", location=""),
        ]
        delivery = SimpleNamespace(
            child_count=lambda: len(children),
            child=lambda index: children[index],
        )
        self.assertEqual(_matching_article_indices(delivery, "ART-1"), [0, 1])

    def test_one_dialog_saves_all_sizes_and_updates_all_duplicate_rows(self):
        import rex_workspace.articles.gui.main_window as main_module

        children = [
            SimpleNamespace(article=" ART-1 ", size="S", location=""),
            SimpleNamespace(article="ART-1", size="XL", location="СПИНА"),
            SimpleNamespace(article="ART-1", size="S", location=""),
            SimpleNamespace(article="ART-2", size="S", location=""),
        ]
        delivery = SimpleNamespace(
            store_name="Shop",
            supply_type="WB",
            folder="",
            child_count=lambda: len(children),
            child=lambda index: children[index],
        )
        fake_window = SimpleNamespace(tree_model=SimpleNamespace(
            update_article_status=Mock()
        ))
        fake_window._remember_override_for_article = MethodType(
            MainWindow._remember_override_for_article, fake_window
        )
        clipboard = Mock()

        with tempfile.TemporaryDirectory() as directory:
            selected = str(Path(directory) / "selected.tif")
            Path(selected).write_bytes(b"selected")
            with patch.object(
                main_module, "get_type_data",
                return_value={
                    "source": "local",
                    "path": directory,
                    "copy_on_override": False,
                },
            ), patch.object(
                main_module.QFileDialog, "getOpenFileName",
                return_value=(selected, ""),
            ) as dialog, patch.object(
                main_module.QApplication, "clipboard", return_value=clipboard,
            ), patch.object(
                main_module.QApplication, "processEvents",
            ) as process_events, patch.object(
                main_module, "set_overrides"
            ) as batch_save, patch.object(
                main_module.QMessageBox, "information"
            ):
                MainWindow.on_override_clicked(fake_window, delivery, 0)

            self.assertEqual(dialog.call_count, 1)
            self.assertEqual(dialog.call_args.args[2], os.path.normpath(directory))
            self.assertEqual(dialog.call_args.args[1], "Укажите путь артикула  ART-1 ")
            clipboard.setText.assert_called_once_with(" ART-1 ")
            process_events.assert_called_once_with()
            batch_save.assert_called_once_with(
                "Shop", "WB",
                [(" ART-1 ", "S"), ("ART-1", "XL"), ("ART-1", "S")],
                selected,
            )
            updated_indices = [
                call.args[1]
                for call in fake_window.tree_model.update_article_status.call_args_list
            ]
            self.assertEqual(updated_indices, [0, 1, 2])


class ManualOverrideBatchTests(unittest.TestCase):
    def test_batch_save_writes_all_sizes_once_without_schema_change(self):
        import json
        import rex_workspace.articles.manual_overrides as overrides_module

        with tempfile.TemporaryDirectory() as directory:
            overrides_file = str(Path(directory) / "rex_workspace.articles.manual_overrides.json")
            overrides_module.invalidate_cache()
            try:
                with patch.object(
                    overrides_module, "OVERRIDES_FILE", overrides_file
                ), patch.object(
                    overrides_module, "atomic_write_json",
                    wraps=overrides_module.atomic_write_json,
                ) as atomic_write:
                    overrides_module.set_overrides(
                        "Shop", "WB",
                        [("ART-1", "S"), ("ART-1", "XL"), ("ART-1", "S")],
                        r"C:\prints\ART-1.tif",
                    )
                    self.assertEqual(atomic_write.call_count, 1)

                data = json.loads(Path(overrides_file).read_text(encoding="utf-8"))
                self.assertEqual(
                    data["Shop_WB"],
                    {
                        "ART-1_S": r"C:\prints\ART-1.tif",
                        "ART-1_XL": r"C:\prints\ART-1.tif",
                    },
                )
            finally:
                overrides_module.invalidate_cache()

class MatcherExtensionFilterTests(unittest.TestCase):
    def test_cyrillic_short_i_matches_both_unicode_forms(self):
        composed = "МАЙКА"
        decomposed = unicodedata.normalize("NFD", composed)
        self.assertNotEqual(composed, decomposed)
        index = _index_from_files({
            "/prints/decomposed.png": {
                "article": decomposed,
                "priority": 1,
            }
        })
        with patch("rex_workspace.articles.matcher.get_index_for_store", return_value=index), patch(
            "rex_workspace.articles.matcher.get_override", return_value=None
        ):
            result = SimpleMatcher().find_file_by_article_and_size(
                composed, "", "Shop_WB"
            )
        self.assertEqual(result, ["/prints/decomposed.png"])

    def test_existing_sqlite_index_with_decomposed_short_i_is_read_normally(self):
        import rex_workspace.articles.indexer as indexer_module

        composed = "МАЙКА"
        decomposed = unicodedata.normalize("NFD", composed)
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "indexes.sqlite3")
            with patch.object(indexer_module, "INDEX_DIR", directory), patch.object(
                indexer_module, "_get_db_path", return_value=database
            ):
                with indexer_module._open_connection() as connection:
                    connection.execute(
                        """
                        INSERT INTO store_state(store, schema_version, last_scan_ns)
                        VALUES (?, ?, ?)
                        """,
                        ("Shop_WB", 2, 1),
                    )
                    connection.execute(
                        """
                        INSERT INTO files(store, path, article, mtime_ns, size, priority)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        ("Shop_WB", "/prints/майка.png", decomposed, 1, 1, 1),
                    )
                indexer_module.INDEX_CACHE.pop("Shop_WB", None)
                index = indexer_module.get_index_for_store("Shop_WB")
                self.assertEqual(index["майка"], ["/prints/майка.png"])
                indexer_module.INDEX_CACHE.pop("Shop_WB", None)


class KristabellMatcherRangeTests(unittest.TestCase):
    def _find(self, article, size, index):
        with patch("rex_workspace.articles.matcher.get_index_for_store", return_value=index), patch(
            "rex_workspace.articles.matcher.get_override", return_value=None
        ):
            return KristabellMatcher().find_file_by_article_and_size(
                article, size, "KRISTABELL_WB"
            )

    def test_small_size_prefers_narrow_range(self):
        index = {
            "ART (XS_XL)": ["/prints/narrow-small.png"],
            "ART (XS_6XL)": ["/prints/combined.png"],
        }
        self.assertEqual(
            self._find("ART", "S", index),
            ["/prints/narrow-small.png"],
        )

    def test_small_size_falls_back_to_combined_range(self):
        index = {"ART (XS_6XL)": ["/prints/combined.png"]}
        self.assertEqual(
            self._find("ART", "S", index),
            ["/prints/combined.png"],
        )

    def test_large_size_prefers_narrow_range(self):
        index = {
            "ART (2XL_6XL)": ["/prints/narrow-large.png"],
            "ART (XS_6XL)": ["/prints/combined.png"],
        }
        self.assertEqual(
            self._find("ART", "4XL", index),
            ["/prints/narrow-large.png"],
        )

    def test_large_size_falls_back_to_combined_range(self):
        index = {"ART (XS_6XL)": ["/prints/combined.png"]}
        self.assertEqual(
            self._find("ART", "4XL", index),
            ["/prints/combined.png"],
        )

    def test_unknown_size_keeps_plain_article_behavior(self):
        index = {
            "ART": ["/prints/plain.png"],
            "ART (XS_6XL)": ["/prints/combined.png"],
        }
        self.assertEqual(
            self._find("ART", "7XL", index),
            ["/prints/plain.png"],
        )

    def test_combined_range_supports_cyrillic_short_i_unicode_forms(self):
        composed = "МАЙКА"
        decomposed_key = unicodedata.normalize("NFD", f"{composed} (XS_6XL)")
        index = _index_from_files({
            "/prints/майка.png": {
                "article": decomposed_key,
                "priority": 1,
            }
        })
        self.assertEqual(
            self._find(composed, "M", index),
            ["/prints/майка.png"],
        )


class SellerMatcherTests(unittest.TestCase):
    def _find(self, article, index, *, size="", allowed=None):
        with patch("rex_workspace.articles.matcher.get_index_for_store", return_value=index), patch(
            "rex_workspace.articles.matcher.get_override", return_value=None,
        ):
            return SellerMatcher().find_file_by_article_and_size(
                article, size, "Seller_WB", allowed_extensions=allowed,
            )

    def test_uses_print_name_and_small_range_for_numeric_size(self):
        self.assertEqual(
            self._find(
                "Футболка1000/HarryPotter/132",
                {"harrypotter(128-140)": ["/prints/small.png"]},
            ),
            ["/prints/small.png"],
        )

    def test_letter_size_uses_large_range(self):
        self.assertEqual(
            self._find(
                "Футболка1000/HarryPotter/4XS",
                {"harrypotter(146-158)": ["/prints/large.png"]},
            ),
            ["/prints/large.png"],
        )

    def test_costume_and_shorts_categories_always_use_small_range(self):
        index = {"harrypotter(128-140)": ["/prints/small.png"]}
        self.assertEqual(
            self._find("Костюм100/HarryPotter/4XS", index),
            ["/prints/small.png"],
        )
        self.assertEqual(
            self._find("шорты1000/HarryPotter/152", index),
            ["/prints/small.png"],
        )

    def test_two_part_article_uses_delivery_size_when_embedded_size_is_missing(self):
        self.assertEqual(
            self._find(
                "Футболка1000/LiloAndStitch",
                {"liloandstitch(146-158)": ["/prints/large.png"]},
                size="4XS",
            ),
            ["/prints/large.png"],
        )

    def test_numeric_size_between_ranges_uses_small_range(self):
        self.assertEqual(
            self._find(
                "Футболка1000/HarryPotter/142",
                {"harrypotter(128-140)": ["/prints/small.png"]},
            ),
            ["/prints/small.png"],
        )

    def test_missing_range_file_is_not_replaced_by_another_range(self):
        self.assertEqual(
            self._find(
                "Футболка1000/HarryPotter/132",
                {"harrypotter(146-158)": ["/prints/large.png"]},
            ),
            [],
        )

    def test_respects_extension_filter(self):
        self.assertEqual(
            self._find(
                "Футболка1000/HarryPotter/132",
                {"harrypotter(128-140)": ["/prints/small.pdf", "/prints/small.PNG"]},
                allowed={".png"},
            ),
            ["/prints/small.PNG"],
        )


class NormalizedArticleAndCustomRangeTests(unittest.TestCase):
    def test_article_keys_ignore_case_spaces_and_unicode_form(self):
        composed = "Й АРТ 123"
        decomposed = unicodedata.normalize("NFD", composed.lower().replace(" ", ""))
        index = {decomposed: ["/prints/source.png"]}
        with patch("rex_workspace.articles.matcher.get_index_for_store", return_value=index), patch(
            "rex_workspace.articles.matcher.get_override", return_value=None
        ):
            result = SimpleMatcher().find_file_by_article_and_size(
                composed, "", "Shop_WB"
            )
        self.assertEqual(result, ["/prints/source.png"])

    def test_overlapping_ranges_follow_order_then_fallback(self):
        ranges = [
            {"pattern": "(FIRST)", "sizes": [" S "]},
            {"pattern": "(SECOND)", "sizes": ["s"]},
        ]
        index = {
            "art(second)": ["/prints/second.png"],
            "art": ["/prints/plain.png"],
        }
        with patch("rex_workspace.articles.matcher.get_index_for_store", return_value=index), patch(
            "rex_workspace.articles.matcher.get_override", return_value=None
        ):
            result = SimpleMatcher().find_file_by_article_and_size(
                "ART", "S", "Shop_WB", size_ranges=ranges
            )
        self.assertEqual(result, ["/prints/second.png"])

    def test_explicit_empty_ranges_disables_kristabell_defaults(self):
        index = {
            "art(xs_xl)": ["/prints/range.png"],
            "art": ["/prints/plain.png"],
        }
        with patch("rex_workspace.articles.matcher.get_index_for_store", return_value=index), patch(
            "rex_workspace.articles.matcher.get_override", return_value=None
        ):
            result = KristabellMatcher().find_file_by_article_and_size(
                "ART", "S", "Shop_WB", size_ranges=[]
            )
        self.assertEqual(result, ["/prints/plain.png"])


class MatcherExtensionBehaviorTests(unittest.TestCase):
    def test_png_filter_is_case_insensitive_and_filters_before_selection(self):
        index = {"A": [r"C:\prints\A.pdf", r"C:\prints\A.PNG", r"C:\prints\A.png"]}
        with patch("rex_workspace.articles.matcher.get_index_for_store", return_value=index), patch(
            "rex_workspace.articles.matcher.get_override", return_value=None
        ):
            result = SimpleMatcher().find_file_by_article_and_size(
                "A", "", "Shop_WB", allowed_extensions={".png"}
            )
        self.assertEqual(
            result, [r"C:\prints\A.PNG", r"C:\prints\A.png"]
        )

    def test_non_png_manual_override_is_allowed(self):
        with tempfile.TemporaryDirectory() as directory:
            override = Path(directory) / "manual.tif"
            override.write_bytes(b"manual")
            index = {"A": [r"C:\prints\A.pdf"]}
            with patch("rex_workspace.articles.matcher.get_index_for_store", return_value=index), patch(
                "rex_workspace.articles.matcher.get_override", return_value=str(override)
            ):
                result = SimpleMatcher().find_file_by_article_and_size(
                    "A", "", "Shop_WB", allowed_extensions={"png"}
                )
            self.assertEqual(result, [str(override)])

    def test_omitted_filter_preserves_existing_behavior(self):
        index = {"A": [r"C:\prints\A.pdf", r"C:\prints\A.png"]}
        with patch("rex_workspace.articles.matcher.get_index_for_store", return_value=index), patch(
            "rex_workspace.articles.matcher.get_override", return_value=None
        ):
            result = SimpleMatcher().find_file_by_article_and_size(
                "A", "", "Shop_WB"
            )
        self.assertEqual(result, index["A"])



class MatcherSelectionTests(unittest.TestCase):
    def test_available_matchers_match_implemented_classes(self):
        names = [name for name, _label in get_matcher_options()]
        self.assertEqual(
            names,
            ["Simple", "Rozenberg", "Alekseev", "PdfOnly", "Kristabell", "Seller"],
        )

    def test_explicit_matcher_wins_and_legacy_yaml_remains_fallback(self):
        legacy = {
            "matcher_map": {"Legacy_WB": "Alekseev"},
            "default_matcher": "PdfOnly",
        }
        with patch("rex_workspace.articles.matcher.load_matcher_config", return_value=legacy):
            self.assertEqual(
                resolve_matcher_name("Legacy_WB", "Kristabell"),
                "Kristabell",
            )
            self.assertEqual(
                resolve_matcher_name("Legacy_WB", None),
                "Alekseev",
            )
            self.assertEqual(
                resolve_matcher_name("Unknown_WB", "Invalid"),
                "PdfOnly",
            )

    def test_explicit_matcher_class_is_used(self):
        from rex_workspace.articles.matcher import get_matcher_for_store

        self.assertIsInstance(
            get_matcher_for_store("Any_WB", "Alekseev"),
            AlekseevMatcher,
        )
    def test_search_worker_uses_matcher_saved_for_store_type(self):
        import rex_workspace.articles.gui.main_window as main_module

        with tempfile.TemporaryDirectory() as directory:
            delivery = SimpleNamespace(
                store_name="Shop",
                supply_type="WB",
                pdf_path=str(Path(directory) / "Delivery.pdf"),
                display_store_name="Shop",
                child_count=lambda: 0,
            )
            fake_matcher = Mock()
            with patch.object(
                main_module,
                "get_type_data",
                return_value={"matcher": "Alekseev", "png_only": False},
            ), patch.object(
                main_module,
                "get_matcher_for_store",
                return_value=fake_matcher,
            ) as matcher_factory:
                worker = SearchWorker([delivery], directory, {})
                worker._process_delivery(delivery)

            matcher_factory.assert_called_once_with("Shop_WB", "Alekseev")


class SearchCopyStatusTests(unittest.TestCase):
    @staticmethod
    def _delivery(directory):
        child = SimpleNamespace(article="ART", size="M", location="")
        return SimpleNamespace(
            store_name="Shop",
            supply_type="WB",
            pdf_path=str(Path(directory) / "Delivery.pdf"),
            display_store_name="Shop",
            child_count=lambda: 1,
            child=lambda _index: child,
        )

    def test_stale_first_match_is_removed_and_next_match_is_copied(self):
        import rex_workspace.articles.gui.main_window as main_module

        with tempfile.TemporaryDirectory() as directory:
            missing = str(Path(directory) / "missing.png")
            available = Path(directory) / "available.png"
            available.write_bytes(b"print")
            matcher = Mock()
            matcher.find_file_by_article_and_size.return_value = [
                missing, str(available),
            ]
            statuses = []
            copied = []
            worker = SearchWorker([self._delivery(directory)], directory, {})
            worker.signals.article_status.connect(
                lambda _delivery, _row, status: statuses.append(status)
            )
            worker.signals.article_copied.connect(
                lambda _delivery, _row, path: copied.append(path)
            )
            with patch.object(
                main_module, "get_type_data",
                return_value={"matcher": "Simple", "png_only": False},
            ), patch.object(
                main_module, "get_matcher_for_store", return_value=matcher,
            ), patch.object(
                main_module, "remove_missing_path_from_index"
            ) as remove_stale:
                worker._process_delivery(worker.delivery_items[0])

            self.assertEqual(statuses, ["Найден"])
            self.assertEqual(len(copied), 1)
            self.assertEqual(Path(copied[0]).read_bytes(), b"print")
            remove_stale.assert_called_once_with("Shop_WB", missing)

    def test_slash_in_size_stays_in_one_result_filename(self):
        import rex_workspace.articles.gui.main_window as main_module

        with tempfile.TemporaryDirectory() as directory:
            candidate = Path(directory) / "print.png"
            candidate.write_bytes(b"print")
            child = SimpleNamespace(article="ART", size="XS/S", location="")
            delivery = SimpleNamespace(
                store_name="Shop", supply_type="WB",
                pdf_path=str(Path(directory) / "Delivery.pdf"),
                display_store_name="Shop", child_count=lambda: 1,
                child=lambda _index: child,
            )
            matcher = Mock()
            matcher.find_file_by_article_and_size.return_value = [str(candidate)]
            copied = []
            worker = SearchWorker([delivery], directory, {})
            worker.signals.article_copied.connect(
                lambda _delivery, _row, path: copied.append(path)
            )
            with patch.object(
                main_module, "get_type_data",
                return_value={"matcher": "Simple", "png_only": False},
            ), patch.object(
                main_module, "get_matcher_for_store", return_value=matcher,
            ):
                worker._process_delivery(delivery)

            self.assertEqual(len(copied), 1)
            self.assertEqual(Path(copied[0]).parent.name, "Delivery")
            self.assertIn("[XS_S]", Path(copied[0]).name)

    def test_copy_failure_is_reported_and_written_to_not_found(self):
        import rex_workspace.articles.gui.main_window as main_module

        with tempfile.TemporaryDirectory() as directory:
            candidate = str(Path(directory) / "blocked.png")
            matcher = Mock()
            matcher.find_file_by_article_and_size.return_value = [candidate]
            statuses = []
            worker = SearchWorker([self._delivery(directory)], directory, {})
            worker.signals.article_status.connect(
                lambda _delivery, _row, status: statuses.append(status)
            )
            with patch.object(
                main_module, "get_type_data",
                return_value={"matcher": "Simple", "png_only": False},
            ), patch.object(
                main_module, "get_matcher_for_store", return_value=matcher,
            ), patch.object(
                main_module, "copy_resource",
                side_effect=PermissionError("blocked"),
            ), patch.object(main_module, "log_event") as log_event:
                worker._process_delivery(worker.delivery_items[0])

            self.assertEqual(statuses, ["Ошибка копирования"])
            not_found = next(Path(directory).rglob("ненайденные.txt"))
            self.assertEqual(not_found.read_text(encoding="utf-8"), "1.ART[M]\n")
            self.assertIn(
                "Ошибка копирования принта",
                [call.args[1] for call in log_event.call_args_list],
            )
            self.assertIn(
                "Принт не добавлен в результат",
                [call.args[1] for call in log_event.call_args_list],
            )

    def test_missing_print_is_written_to_structured_log(self):
        import rex_workspace.articles.gui.main_window as main_module

        with tempfile.TemporaryDirectory() as directory:
            matcher = Mock()
            matcher.find_file_by_article_and_size.return_value = []
            worker = SearchWorker([self._delivery(directory)], directory, {})
            with patch.object(
                main_module, "get_type_data",
                return_value={"matcher": "Simple", "png_only": False},
            ), patch.object(
                main_module, "get_matcher_for_store", return_value=matcher,
            ), patch.object(main_module, "log_event") as log_event:
                worker._process_delivery(worker.delivery_items[0])

            missing_call = next(
                call for call in log_event.call_args_list
                if call.args[1] == "Принт не найден"
            )
            self.assertEqual(missing_call.kwargs["article"], "ART")
            self.assertEqual(missing_call.kwargs["size"], "M")
            self.assertEqual(
                missing_call.kwargs["reason"], "совпадений нет",
            )

    def test_exhausted_webdav_copy_has_distinct_status(self):
        import rex_workspace.articles.gui.main_window as main_module

        with tempfile.TemporaryDirectory() as directory:
            matcher = Mock()
            matcher.find_file_by_article_and_size.return_value = [
                "/Volumes/cloud/ART.png"
            ]
            statuses = []
            worker = SearchWorker([self._delivery(directory)], directory, {})
            worker.signals.article_status.connect(
                lambda _delivery, _row, status: statuses.append(status)
            )
            with patch.object(
                main_module, "get_type_data",
                return_value={"matcher": "Simple", "png_only": False},
            ), patch.object(
                main_module, "get_matcher_for_store", return_value=matcher,
            ), patch.object(
                main_module, "copy_resource",
                side_effect=main_module.NetworkReadError("offline"),
            ):
                worker._process_delivery(worker.delivery_items[0])

            self.assertEqual(statuses, ["Ошибка WebDAV"])


class StaleIndexPathTests(unittest.TestCase):
    def test_cloud_path_is_not_removed_after_transient_download_error(self):
        import rex_workspace.articles.indexer as indexer_module

        self.assertFalse(
            indexer_module.remove_missing_path_from_index(
                "Shop_WB", "yadisk:/Prints/ART.png"
            )
        )

    def test_missing_local_path_is_removed_from_sqlite_and_cache(self):
        import rex_workspace.articles.indexer as indexer_module

        with tempfile.TemporaryDirectory() as directory, patch.object(
            indexer_module, "INDEX_DIR", directory
        ):
            store = "Shop_WB"
            stale = str(Path(directory) / "missing.png")
            with indexer_module._open_connection() as connection:
                with connection:
                    connection.execute(
                        "INSERT INTO store_state(store, schema_version, last_scan_ns) "
                        "VALUES (?, ?, 0)",
                        (store, indexer_module._SCHEMA_VERSION),
                    )
                    connection.execute(
                        "INSERT INTO files(store, path, article, mtime_ns, size, priority) "
                        "VALUES (?, ?, 'art', 0, 0, 1)",
                        (store, stale),
                    )
            indexer_module.INDEX_CACHE[store] = {"art": [stale]}

            self.assertTrue(
                indexer_module.remove_missing_path_from_index(store, stale)
            )
            self.assertEqual(indexer_module.get_index_for_store(store), {})


class NetworkPathDetectionTests(unittest.TestCase):
    def test_yandex_folder_on_physical_volume_is_local(self):
        import rex_workspace.articles.indexer as indexer_module

        path = "/Volumes/Transcend/Rex files/YandexDisk/Prints"
        with patch.object(indexer_module.sys, "platform", "darwin"):
            self.assertFalse(indexer_module._is_network_path(path))

    def test_webdav_named_volume_is_network(self):
        import rex_workspace.articles.indexer as indexer_module

        with patch.object(indexer_module.sys, "platform", "darwin"):
            self.assertTrue(
                indexer_module._is_network_path(
                    "/Volumes/webdav.yandex.ru/Prints"
                )
            )

class SettingsWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _stores(self, count=30):
        return {
            f"Store {number:02d}": {
                "WB": {
                    "path": "",
                    "matcher": "Simple",
                    "copy_on_override": False,
                    "override_path": "",
                    "source": "local",
                    "png_only": False,
                },
                "OZON": {
                    "path": "",
                    "matcher": "Simple",
                    "copy_on_override": False,
                    "override_path": "",
                    "source": "local",
                    "png_only": False,
                },
            }
            for number in range(count)
        }

    def test_ozon_size_dictionary_add_edit_delete_persists_and_reloads(self):
        import rex_workspace.articles.gui.settings_window as settings_module
        import rex_workspace.articles.core.ozon_sizes as sizes_module

        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            config_path.write_text(json.dumps({"other_setting": 7}), encoding="utf-8")
            with patch.object(settings_module, "load_stores", return_value=self._stores(0)), patch.object(
                settings_module, "get_data_path", side_effect=lambda name: str(Path(directory) / name)
            ), patch.object(sizes_module, "get_data_path", side_effect=lambda name: str(Path(directory) / name)):
                window = settings_module.SettingsWindow()
                try:
                    self.assertGreaterEqual(window.tabs.count(), 4)
                    self.assertIn("Словарь размеров Ozon", [window.tabs.tabText(i) for i in range(window.tabs.count())])
                    window.ozon_size_input.setText("One Size")
                    window._add_ozon_size()
                    self.assertEqual(json.loads(config_path.read_text(encoding="utf-8")), {
                        "other_setting": 7, "ozon_custom_sizes": ["One Size"]
                    })
                    self.assertEqual(parse_article_and_size("ART, one size"), ("ART", "ONESIZE"))
                    with patch.object(settings_module.QInputDialog, "getText", return_value=("Custom Size", True)):
                        window._edit_ozon_size()
                    self.assertEqual(parse_article_and_size("ART, custom size"), ("ART", "CUSTOMSIZE"))
                    window._delete_ozon_size()
                    self.assertEqual(json.loads(config_path.read_text(encoding="utf-8"))["ozon_custom_sizes"], [])
                finally:
                    window.close()
                    self.app.processEvents()
                reopened = settings_module.SettingsWindow()
                try:
                    self.assertEqual(reopened.ozon_custom_sizes, [])
                finally:
                    reopened.close()
                    self.app.processEvents()

    def test_selecting_store_keeps_sidebar_scroll_and_button_instances(self):
        import rex_workspace.articles.gui.settings_window as settings_module

        stores = self._stores()
        with tempfile.TemporaryDirectory() as directory, patch.object(
            settings_module, "load_stores", return_value=stores
        ), patch.object(
            settings_module, "get_data_path",
            side_effect=lambda name: str(Path(directory) / name),
        ), patch.object(
            settings_module, "OVERRIDES_FILE", str(Path(directory) / "overrides.json")
        ), patch.object(settings_module, "save_stores"):
            window = settings_module.SettingsWindow()
            try:
                window.resize(760, 380)
                window.show()
                self.app.processEvents()
                scroll_bar = window.stores_scroll_area.verticalScrollBar()
                self.assertGreater(scroll_bar.maximum(), 0)
                scroll_bar.setValue(scroll_bar.maximum() // 2)
                self.app.processEvents()
                expected_scroll = scroll_bar.value()
                previous_buttons = dict(window.store_buttons)

                window.select_store("Store 25")
                self.app.processEvents()

                self.assertEqual(scroll_bar.value(), expected_scroll)
                self.assertEqual(set(window.store_buttons), set(previous_buttons))
                for name, button in previous_buttons.items():
                    self.assertIs(window.store_buttons[name], button)
            finally:
                window.close()
                self.app.processEvents()

    def test_png_only_is_saved_independently_for_wb_and_ozon(self):
        import rex_workspace.articles.gui.settings_window as settings_module

        stores = self._stores(count=1)
        with tempfile.TemporaryDirectory() as directory, patch.object(
            settings_module, "load_stores", return_value=stores
        ), patch.object(
            settings_module, "get_data_path",
            side_effect=lambda name: str(Path(directory) / name),
        ), patch.object(
            settings_module, "OVERRIDES_FILE", str(Path(directory) / "overrides.json")
        ), patch.object(settings_module, "save_stores") as save_mock:
            window = settings_module.SettingsWindow()
            try:
                window._on_png_only_toggled("WB", True)
                self.assertTrue(window.stores["Store 00"]["WB"]["png_only"])
                self.assertFalse(window.stores["Store 00"]["OZON"]["png_only"])
                self.assertTrue(save_mock.called)
            finally:
                window.close()
                self.app.processEvents()

    def test_additional_sources_are_saved_in_order_for_selected_type(self):
        import rex_workspace.articles.gui.settings_window as settings_module

        stores = self._stores(count=1)
        stores["Store 00"]["WB"]["path"] = "/main"
        selected = [
            {"source": "local", "path": "/extra-b"},
            {"source": "yandex", "path": "disk:/extra-a"},
        ]
        with tempfile.TemporaryDirectory() as directory, patch.object(
            settings_module, "load_stores", return_value=stores
        ), patch.object(
            settings_module, "get_data_path",
            side_effect=lambda name: str(Path(directory) / name),
        ), patch.object(
            settings_module, "OVERRIDES_FILE", str(Path(directory) / "overrides.json")
        ), patch.object(settings_module, "save_stores") as save_mock, patch.object(
            settings_module, "AdditionalSourcesDialog",
            return_value=SimpleNamespace(
                sources=selected,
                exec=lambda: settings_module.QDialog.Accepted,
            ),
        ):
            window = settings_module.SettingsWindow()
            try:
                window._edit_additional_sources("WB")
                self.assertEqual(
                    window.stores["Store 00"]["WB"]["additional_sources"],
                    selected,
                )
                self.assertEqual(
                    window.stores["Store 00"]["OZON"].get("additional_sources", []),
                    [],
                )
                self.assertTrue(save_mock.called)
            finally:
                window.close()
                self.app.processEvents()


    def test_matcher_is_saved_independently_and_resets_runtime_cache(self):
        import rex_workspace.articles.gui.settings_window as settings_module

        stores = self._stores(count=1)
        with tempfile.TemporaryDirectory() as directory, patch.object(
            settings_module, "load_stores", return_value=stores
        ), patch.object(
            settings_module, "get_data_path",
            side_effect=lambda name: str(Path(directory) / name),
        ), patch.object(
            settings_module, "OVERRIDES_FILE", str(Path(directory) / "overrides.json")
        ), patch.object(settings_module, "save_stores") as save_mock:
            window = settings_module.SettingsWindow()
            try:
                window._on_matcher_changed("WB", "PdfOnly")
                self.assertEqual(
                    window.stores["Store 00"]["WB"]["matcher"], "PdfOnly"
                )
                self.assertEqual(
                    window.stores["Store 00"]["OZON"]["matcher"], "Simple"
                )
                self.assertTrue(window.needs_reset_cache)
                self.assertTrue(save_mock.called)
            finally:
                window.close()
                self.app.processEvents()

class RestartSearchTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_cleanup_failure_blocks_restart_before_state_changes(self):
        from types import SimpleNamespace
        import rex_workspace.articles.gui.main_window as main_module

        window = main_module.MainWindow()
        delivery = SimpleNamespace(
            output_folder=r"C:\locked\delivery",
            pdf_path=r"C:\pdf\delivery.pdf",
        )
        try:
            with patch.object(
                main_module.QMessageBox,
                "question",
                return_value=main_module.QMessageBox.Yes,
            ), patch.object(
                main_module.QMessageBox, "critical"
            ) as critical, patch.object(
                main_module.os.path, "exists", return_value=True
            ), patch.object(
                main_module.shutil, "rmtree", side_effect=PermissionError("locked")
            ):
                window.on_restart_clicked(delivery)

            critical.assert_called_once()
            self.assertFalse(window.is_searching)
            self.assertIsNone(window._pending_restart_item)
        finally:
            window.cloud_auto_timer.stop()
            window.deleteLater()
            self.app.processEvents()

class StoreSuffixPersonalizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_old_and_invalid_config_values_default_to_no_exclusions(self):
        self.assertEqual(normalise_store_suffix_exclusions(None), set())
        self.assertEqual(normalise_store_suffix_exclusions("Store"), set())
        self.assertEqual(normalise_store_suffix_exclusions({"Store": True}), set())
        self.assertEqual(
            normalise_store_suffix_exclusions(["Store", 1, "", "Other"]),
            {"Store", "Other"},
        )

    def test_suffix_uses_internal_store_name_and_display_alias(self):
        self.assertFalse(
            should_append_store_suffix("Internal", True, {"Internal"})
        )
        excluded_name = _delivery_output_folder_name(
            r"C:\input\delivery.pdf",
            "Visible alias",
            should_append_store_suffix("Internal", True, {"Internal"}),
        )
        included_name = _delivery_output_folder_name(
            r"C:\input\delivery.pdf",
            "Visible alias",
            should_append_store_suffix("Internal", True, {"Other"}),
        )
        globally_disabled = _delivery_output_folder_name(
            r"C:\input\delivery.pdf",
            "Visible alias",
            should_append_store_suffix("Internal", False, set()),
        )
        self.assertEqual(excluded_name, "delivery")
        self.assertEqual(globally_disabled, "delivery")
        self.assertEqual(included_name, "delivery [Visible alias]")
        self.assertTrue(
            should_append_store_suffix("Unknown", True, {"Internal"})
        )

    def test_delivery_folder_keeps_dots_and_number_suffix_in_supply_name(self):
        self.assertEqual(
            _delivery_output_folder_name(
                r"C:\input\Пушкино 25.11 футболки - 1.pdf", "", False,
            ),
            "Пушкино 25.11 футболки - 1",
        )
        self.assertEqual(
            _delivery_output_folder_name(
                r"C:\input\Пушкино 25.11 футболки - 1.PDF", "", False,
            ),
            "Пушкино 25.11 футболки - 1",
        )

    def _open_settings(self, directory, config):
        import rex_workspace.articles.gui.settings_window as settings_module

        config_path = Path(directory) / "config.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        stores = {
            "Store 00": {"WB": {"path": "", "source": "local"}},
            "Store 01": {"WB": {"path": "", "source": "local"}},
        }
        patches = (
            patch.object(settings_module, "load_stores", return_value=stores),
            patch.object(
                settings_module,
                "get_data_path",
                side_effect=lambda name: str(Path(directory) / name),
            ),
            patch.object(
                settings_module,
                "OVERRIDES_FILE",
                str(Path(directory) / "rex_workspace.articles.manual_overrides.json"),
            ),
            patch.object(settings_module, "save_stores"),
        )
        for active_patch in patches:
            active_patch.start()
            self.addCleanup(active_patch.stop)
        return settings_module, settings_module.SettingsWindow()

    def test_button_count_and_enabled_state_follow_global_setting(self):
        with tempfile.TemporaryDirectory() as directory:
            _, window = self._open_settings(
                directory,
                {
                    "personalization_append_store_to_delivery_folder": True,
                    "personalization_store_suffix_exclusions": [
                        "Store 00", "Deleted Store"
                    ],
                },
            )
            try:
                self.assertTrue(window.store_suffix_exclusions_button.isEnabled())
                self.assertEqual(
                    window.store_suffix_exclusions_button.text(), "Кроме… (1)"
                )
                window.append_store_name_checkbox.setChecked(False)
                self.app.processEvents()
                self.assertFalse(window.store_suffix_exclusions_button.isEnabled())
                self.assertIn("Deleted Store", window.store_suffix_exclusions)
            finally:
                window.close()
                self.app.processEvents()

    def test_cancel_does_not_write_exclusions(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_module, window = self._open_settings(
                directory,
                {"personalization_append_store_to_delivery_folder": True},
            )
            fake_dialog = Mock()
            fake_dialog.exec.return_value = QDialog.DialogCode.Rejected
            try:
                with patch.object(
                    settings_module,
                    "StoreSuffixExclusionsDialog",
                    return_value=fake_dialog,
                ), patch.object(settings_module, "atomic_write_json") as writer:
                    window._edit_store_suffix_exclusions()
                writer.assert_not_called()
            finally:
                window.close()
                self.app.processEvents()

    def test_accept_saves_once_and_prunes_deleted_stores(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_module, window = self._open_settings(
                directory,
                {
                    "personalization_append_store_to_delivery_folder": True,
                    "personalization_store_suffix_exclusions": ["Deleted Store"],
                },
            )
            fake_dialog = Mock()
            fake_dialog.exec.return_value = QDialog.DialogCode.Accepted
            fake_dialog.selected_store_names.return_value = {
                "Store 01", "Deleted Store"
            }
            try:
                with patch.object(
                    settings_module,
                    "StoreSuffixExclusionsDialog",
                    return_value=fake_dialog,
                ), patch.object(settings_module, "atomic_write_json") as writer:
                    window._edit_store_suffix_exclusions()
                writer.assert_called_once()
                saved_config = writer.call_args.args[1]
                self.assertEqual(
                    saved_config["personalization_store_suffix_exclusions"],
                    ["Store 01"],
                )
                self.assertEqual(window.store_suffix_exclusions, {"Store 01"})
                self.assertEqual(
                    window.store_suffix_exclusions_button.text(), "Кроме… (1)"
                )
            finally:
                window.close()
                self.app.processEvents()

    def test_dialog_shows_alias_and_internal_name(self):
        import rex_workspace.articles.gui.settings_window as settings_module

        dialog = settings_module.StoreSuffixExclusionsDialog(
            ["Internal"],
            lambda _: "Visible alias",
            {"Internal"},
        )
        try:
            checkbox = dialog._checkboxes["Internal"]
            self.assertEqual(checkbox.text(), "Visible alias (Internal)")
            self.assertTrue(checkbox.isChecked())
            self.assertEqual(dialog.selected_store_names(), {"Internal"})
        finally:
            dialog.close()
            self.app.processEvents()

if __name__ == "__main__":
    unittest.main()
