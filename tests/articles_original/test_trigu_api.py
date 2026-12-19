import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from rex_workspace.articles.core import trigu_api
from rex_workspace.articles.core import trigu_product_images
from rex_workspace.articles.core.trigu_api import TriguApiError, TriguSupply
from rex_workspace.articles.core.ozon_sizes import strip_matching_article_size_suffix
from rex_workspace import design_tokens as tokens
from rex_workspace.articles.gui.dialogs.load_supplies_dialog import (
    FILTER_COMBO_WIDTH, SUPPLY_SEARCH_WIDTH, LoadSuppliesDialog,
)
from rex_workspace.articles.gui.dialogs import product_image_dialog
from rex_workspace.articles.gui.dialogs.product_image_dialog import ProductImageDialog
from rex_workspace.articles.gui.main_window import MainWindow
from rex_workspace.articles.gui.widgets.supply_tree import SupplyTreeModel
from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtNetwork import QNetworkReply
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QHeaderView


class _Response:
    def __init__(self, value):
        self.value = value

    def read(self):
        return json.dumps(self.value).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class _BinaryResponse:
    def __init__(self, content):
        self.content = content

    def read(self, _limit=None):
        return self.content

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class TriguClientTests(unittest.TestCase):
    def test_request_uses_verified_ssl_context(self):
        context = object()
        response = {"data": [], "pagination": {"has_more": False}}
        with patch.object(trigu_api, "urlopen", return_value=_Response(response)) as request:
            trigu_api.TriguClient("trg_test", ssl_context=context).list_active_supplies()
        self.assertIs(request.call_args.kwargs["context"], context)

    def test_lists_all_pages_of_active_supplies(self):
        responses = [
            {"data": [{"number": "WB-1", "name": "One", "shop": "Shop", "marketplace": "wb", "status": "forming", "status_label": "Формируется", "items_count": 1}], "pagination": {"has_more": True}},
            {"data": [], "pagination": {"has_more": False}},
            {"data": [
                {"number": "OZ-2", "name": "Two", "shop": "Ozon Shop", "marketplace": "ozon", "status": "production", "status_label": "В производстве", "items_count": 2},
                {"number": "WB-1", "name": "Duplicate", "shop": "Shop", "marketplace": "wb", "status": "forming", "status_label": "Формируется", "items_count": 1},
            ], "pagination": {"has_more": False}},
        ]
        with patch.object(trigu_api, "urlopen", side_effect=[_Response(value) for value in responses]) as request:
            supplies = trigu_api.TriguClient("trg_test").list_active_supplies()
        self.assertEqual([s.number for s in supplies], ["WB-1", "OZ-2"])
        self.assertEqual(supplies[1].marketplace, "OZON")
        urls = [call.args[0].full_url for call in request.call_args_list]
        self.assertIn("marketplace=wb", urls[0])
        self.assertIn("page=2", urls[1])
        self.assertIn("marketplace=ozon", urls[2])

    def test_list_with_categories_uses_embedded_items(self):
        response = {
            "data": [{
                "number": "WB-1", "name": "One", "shop": "Shop",
                "marketplace": "wb", "status": "forming", "items_count": 2,
                "items": [
                    {"category": "Футболки"}, {"category": "Кружки"},
                    {"category": "Футболки"},
                ],
            }],
            "pagination": {"has_more": False},
        }
        with patch.object(
            trigu_api, "urlopen", return_value=_Response(response),
        ) as request:
            supplies = trigu_api.TriguClient("trg_test").list_active_supplies(
                include_categories=True,
            )
        self.assertEqual(supplies[0].categories, ("Кружки", "Футболки"))
        self.assertIn("include=items", request.call_args.args[0].full_url)

    def test_items_follow_pagination(self):
        responses = [
            {"data": {"items": [{"article": "A"}]}, "pagination": {"has_more": True}},
            {"data": {"items": [{"article": "B"}]}, "pagination": {"has_more": False}},
        ]
        with patch.object(trigu_api, "urlopen", side_effect=[_Response(value) for value in responses]):
            items = trigu_api.TriguClient("trg_test").get_supply_items("WB-1")
        self.assertEqual([item["article"] for item in items], ["A", "B"])

    def test_get_supply_loads_legacy_supply_metadata(self):
        response = {
            "data": [{
                "number": "OZ-1", "name": "Поставка", "shop": "Магазин",
                "marketplace": "ozon", "status": "production",
                "status_label": "В производстве", "items_count": 3,
            }],
        }
        with patch.object(trigu_api, "urlopen", return_value=_Response(response)):
            supply = trigu_api.TriguClient("trg_test").get_supply("OZ-1")
        self.assertEqual(supply.shop, "Магазин")
        self.assertEqual(supply.marketplace, "OZON")

    def test_key_is_saved_in_config(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            with patch.object(trigu_api, "get_data_path", return_value=str(path)):
                trigu_api.save_api_key("trg_secret")
                self.assertEqual(trigu_api.load_api_key(), "trg_secret")

    def test_preferences_are_persisted_without_losing_api_key(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps({"trigu_api_key": "secret"}), encoding="utf-8")
            with patch.object(trigu_api, "get_data_path", return_value=str(path)):
                trigu_api.save_trigu_preferences(
                    marketplace_order=["OZON", "WB"],
                    category_order=["Кружки", " кружки ", "Лонгсливы"],
                )
                self.assertEqual(trigu_api.load_marketplace_order(), ["OZON", "WB"])
                self.assertEqual(trigu_api.load_category_order(), ["Кружки", "Лонгсливы"])
                self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["trigu_api_key"], "secret")

    def test_processed_supply_numbers_are_persisted_case_insensitively(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            with patch.object(trigu_api, "get_data_path", return_value=str(path)):
                self.assertEqual(
                    trigu_api.mark_supply_processed(" wb-1 "), {"WB-1"}
                )
                self.assertEqual(
                    trigu_api.mark_supply_processed("WB-1"), {"WB-1"}
                )
                self.assertEqual(trigu_api.load_processed_supply_numbers(), {"WB-1"})

    def test_new_categories_are_appended_alphabetically(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps({"trigu_category_order": ["Футболки"]}), encoding="utf-8")
            with patch.object(trigu_api, "get_data_path", return_value=str(path)):
                result = trigu_api.register_categories([
                    "Лонгсливы", "кружки", "Кружки", "",
                ])
            self.assertEqual(result, ["Футболки", "кружки", "Лонгсливы"])

    def test_product_image_preferences_and_one_file_per_article(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            ssl_context = object()
            with patch.object(trigu_product_images, "get_data_path", return_value=str(config_path)), patch.object(
                trigu_product_images, "get_data_dir", return_value=directory,
            ), patch.object(
                trigu_product_images, "urlopen", return_value=_BinaryResponse(b"image"),
            ) as request, patch.object(
                trigu_product_images, "_build_ssl_context", return_value=ssl_context,
            ):
                trigu_product_images.save_product_image_preferences(
                    enabled=True, stores={"Никита"},
                )
                self.assertTrue(trigu_product_images.should_download_product_images("Никита"))
                result = trigu_product_images.download_supply_product_images(
                    SimpleNamespace(name="Вечер", number="OZ-1"), "Никита", "OZON",
                    [
                        {"article": "ART/1", "photo_big": "https://example.test/a.webp"},
                        {"article": "ART/1", "photo_big": "https://example.test/b.webp"},
                    ],
                )
            files = [
                path for path in (Path(directory) / "Trigu изображения").rglob("*")
                if path.is_file()
            ]
            self.assertEqual(result.downloaded, 1)
            self.assertEqual(len(files), 1)
            self.assertTrue(files[0].name.startswith("ART_1"))
            self.assertEqual(files[0].parent.name, "Никита")
            self.assertNotIn("Authorization", request.call_args.args[0].headers)
            self.assertIs(request.call_args.kwargs["context"], ssl_context)

    def test_product_image_download_uses_system_ssl_after_python_ssl_error(self):
        context = object()
        with patch.object(
            trigu_product_images, "urlopen", side_effect=OSError("certificate"),
        ), patch.object(
            trigu_product_images, "_download_image_with_system_ssl", return_value=b"image",
        ) as system_download:
            self.assertEqual(
                trigu_product_images._download_image_bytes("https://example.test/image.webp", context),
                b"image",
            )
        system_download.assert_called_once_with("https://example.test/image.webp")

    def test_daily_export_writes_active_supplies_once_per_day(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            client = Mock()
            client.list_active_supplies.return_value = [
                TriguSupply(
                    "WB-1", "Пушкино 25.11 - 1", "WB Shop", "WB",
                    "forming", "Формируется", 1,
                ),
                TriguSupply(
                    "OZ-2", "Ozon поставка", "Ozon Shop", "OZON",
                    "production", "В работе", 2,
                ),
            ]
            with patch.object(
                trigu_api, "get_data_path", return_value=str(config_path),
            ), patch.object(
                trigu_api, "get_settings_dir", return_value=directory,
            ):
                self.assertTrue(
                    trigu_api.export_daily_active_supplies(
                        client, "2026-12-02",
                    )
                )
                export_path = Path(
                    trigu_api.get_daily_supply_export_path()
                )
                self.assertEqual(
                    export_path.read_text(encoding="utf-8"),
                    "Пушкино 25.11 - 1 - WB Shop\n"
                    "Ozon поставка - Ozon Shop\n",
                )
                self.assertFalse(
                    trigu_api.export_daily_active_supplies(
                        client, "2026-12-02",
                    )
                )
            client.list_active_supplies.assert_called_once()
            self.assertEqual(
                json.loads(config_path.read_text(encoding="utf-8"))[
                    trigu_api.DAILY_SUPPLY_EXPORT_DATE_CONFIG_KEY
                ],
                "2026-12-02",
            )

    def test_failed_daily_export_preserves_previous_file_and_retries(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            export_path = Path(directory) / trigu_api.DAILY_SUPPLY_EXPORT_FILENAME
            export_path.write_text("Вчерашняя поставка - Магазин\n", encoding="utf-8")
            client = Mock()
            client.list_active_supplies.side_effect = TriguApiError("offline")
            with patch.object(
                trigu_api, "get_data_path", return_value=str(config_path),
            ), patch.object(
                trigu_api, "get_settings_dir", return_value=directory,
            ):
                with self.assertRaises(TriguApiError):
                    trigu_api.export_daily_active_supplies(
                        client, "2026-12-02",
                    )
                self.assertEqual(
                    export_path.read_text(encoding="utf-8"),
                    "Вчерашняя поставка - Магазин\n",
                )
                self.assertTrue(
                    trigu_api.is_daily_supply_export_due("2026-12-02")
                )


class LoadSuppliesDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @staticmethod
    def _supplies():
        return [
            TriguSupply("WB-1", "Короткое имя", "WB Shop", "WB", "forming", "Формируется", 1),
            TriguSupply("OZ-2", "Очень длинное название поставки Ozon", "Ozon Shop", "OZON", "production", "В производстве", 25),
        ]

    def _dialog(self):
        dialog = LoadSuppliesDialog(auto_load=False)
        dialog._supplies = self._supplies()
        dialog._populate_filters()
        dialog._resize_columns_to_all_contents()
        dialog._apply_filters()
        return dialog

    @staticmethod
    def _row_for(dialog, number):
        return next(
            row for row in range(dialog.table.rowCount())
            if dialog.table.item(row, 0).data(Qt.ItemDataRole.UserRole) == number
        )

    def test_excluded_shop_is_hidden_and_unchecked_without_reloading(self):
        dialog = self._dialog()
        dialog._selected_numbers.add("WB-1")
        with patch("rex_workspace.articles.gui.dialogs.load_supplies_dialog.load_excluded_shops",
                   return_value={"WB Shop"}):
            dialog._apply_filters()
            self.assertEqual(dialog.table.rowCount(), 1)
            self.assertEqual(dialog._visible_number(0), "OZ-2")
            self.assertNotIn("WB-1", dialog._selected_numbers)
        dialog._apply_filters()
        self.assertEqual(dialog.table.rowCount(), 2)

    def test_statuses_are_fixed_and_production_is_shown_as_in_work(self):
        dialog = self._dialog()
        self.assertEqual(
            [dialog.status_filter.itemText(index) for index in range(3)],
            ["Все", "Формируется", "В работе"],
        )
        ozon_row = self._row_for(dialog, "OZ-2")
        self.assertEqual(dialog.table.item(ozon_row, 5).text(), "В работе")

    def test_status_filter_adds_new_status_from_api_response(self):
        dialog = self._dialog()
        dialog._supplies.append(
            TriguSupply(
                "WB-3", "Догрузка", "WB Shop", "WB", "dogruzka",
                "Догрузка", 1,
            )
        )
        dialog._populate_filters()
        self.assertEqual(
            dialog.status_filter.itemData(
                dialog.status_filter.findData("dogruzka")
            ),
            "dogruzka",
        )

    def test_processed_supply_is_highlighted_green(self):
        with patch(
            "rex_workspace.articles.gui.dialogs.load_supplies_dialog.load_processed_supply_numbers",
            return_value={"WB-1"},
        ):
            dialog = self._dialog()
        wb_row = self._row_for(dialog, "WB-1")
        self.assertEqual(dialog.table.item(wb_row, 2).background().color().name(), tokens.SUCCESS_SURFACE.lower())
        self.assertEqual(dialog.table.item(wb_row, 2).toolTip(), "Поставка уже была обработана")

    def test_checkbox_survives_filter_and_right_list_can_remove_it(self):
        dialog = self._dialog()
        wb_row = self._row_for(dialog, "WB-1")
        dialog.table.item(wb_row, 0).setCheckState(Qt.CheckState.Checked)
        self.app.processEvents()
        self.assertEqual(dialog.selected_list.count(), 1)
        self.assertEqual(dialog.selected_list.item(0).text(), "Короткое имя")
        dialog.status_filter.setCurrentIndex(2)
        self.app.processEvents()
        self.assertIn("WB-1", dialog._selected_numbers)
        dialog._remove_from_selected(dialog.selected_list.item(0))
        self.assertNotIn("WB-1", dialog._selected_numbers)

    def test_header_checkbox_selects_only_visible_supplies(self):
        dialog = self._dialog()
        dialog.marketplace_filter.setCurrentIndex(2)
        dialog._toggle_visible_selection()
        self.assertEqual(dialog._selected_numbers, {"OZ-2"})
        self.assertEqual(
            dialog.table.horizontalHeader()._check_state,
            Qt.CheckState.Checked,
        )
        dialog.marketplace_filter.setCurrentIndex(0)
        self.assertEqual(
            dialog.table.horizontalHeader()._check_state,
            Qt.CheckState.PartiallyChecked,
        )
        dialog._toggle_visible_selection()
        self.assertEqual(dialog._selected_numbers, {"WB-1", "OZ-2"})

    def test_clicking_another_cell_does_not_change_checked_supplies(self):
        dialog = self._dialog()
        wb_row = self._row_for(dialog, "WB-1")
        ozon_row = self._row_for(dialog, "OZ-2")
        dialog.table.item(wb_row, 0).setCheckState(Qt.CheckState.Checked)
        dialog.table.setCurrentCell(ozon_row, 2)
        self.app.processEvents()
        self.assertEqual(dialog._selected_numbers, {"WB-1"})

    def test_name_column_absorbs_spare_width_without_resizing_status_columns(self):
        dialog = self._dialog()
        dialog.resize(1000, 640)
        dialog.show()
        self.app.processEvents()
        header = dialog.table.horizontalHeader()
        self.assertEqual(header.sectionResizeMode(2), QHeaderView.ResizeMode.Stretch)
        previous_name = header.sectionSize(2)
        previous_status = header.sectionSize(5)
        dialog.resize(1488, 800)
        self.app.processEvents()
        self.assertGreater(header.sectionSize(2), previous_name)
        self.assertEqual(header.sectionSize(5), previous_status)
        dialog.close()

    def test_filter_controls_have_compact_search_and_wider_combos(self):
        dialog = self._dialog()
        self.assertEqual(dialog.name_search.width(), SUPPLY_SEARCH_WIDTH)
        self.assertEqual(dialog.shop_filter.width(), FILTER_COMBO_WIDTH)
        self.assertEqual(dialog.status_filter.width(), FILTER_COMBO_WIDTH)
        self.assertEqual(dialog.category_filter.width(), FILTER_COMBO_WIDTH)
        self.assertEqual(
            dialog.marketplace_filter.width(), FILTER_COMBO_WIDTH,
        )

    def test_marketplaces_remain_grouped_when_secondary_sort_changes(self):
        dialog = self._dialog()
        dialog._supplies.extend([
            TriguSupply("WB-3", "Я WB", "WB Shop", "WB", "forming", "Формируется", 3),
            TriguSupply("OZ-4", "А Ozon", "Ozon Shop", "OZON", "production", "В производстве", 4),
        ])
        dialog.marketplace_order = ["OZON", "WB"]
        dialog._sort_column = 1
        dialog._sort_order = Qt.SortOrder.DescendingOrder
        dialog._apply_filters()
        marketplaces = [dialog.table.item(row, 4).text() for row in range(4)]
        self.assertEqual(marketplaces, ["OZON", "OZON", "WB", "WB"])

    def test_marketplace_filter_and_name_search_combine(self):
        dialog = self._dialog()
        dialog.marketplace_filter.setCurrentIndex(2)
        self.assertEqual(dialog.table.rowCount(), 1)
        self.assertEqual(dialog._visible_number(0), "OZ-2")
        dialog.name_search.setText("длинное")
        self.assertEqual(dialog.table.rowCount(), 1)
        dialog.name_search.setText("wb shop")
        self.assertEqual(dialog.table.rowCount(), 0)

    def test_category_filter_shows_supplies_with_selected_category(self):
        dialog = self._dialog()
        dialog._supplies = [
            TriguSupply(
                "WB-1", "Футболки", "WB Shop", "WB", "forming",
                "Формируется", 1, ("Футболки",),
            ),
            TriguSupply(
                "OZ-2", "Кружки", "Ozon Shop", "OZON", "production",
                "В производстве", 1, ("Кружки",),
            ),
        ]
        dialog._populate_filters()
        dialog.category_filter.set_category_checked("кружки")
        self.assertEqual(dialog.table.rowCount(), 1)
        self.assertEqual(dialog._visible_number(0), "OZ-2")

    def test_category_filter_accepts_multiple_checked_categories(self):
        dialog = self._dialog()
        dialog._supplies = [
            TriguSupply("WB-1", "Футболки", "WB Shop", "WB", "forming", "Формируется", 1, ("Футболки",)),
            TriguSupply("OZ-2", "Кружки", "Ozon Shop", "OZON", "production", "В производстве", 1, ("Кружки",)),
            TriguSupply("WB-3", "Худи", "WB Shop", "WB", "forming", "Формируется", 1, ("Худи",)),
        ]
        dialog._populate_filters()
        dialog.category_filter.set_category_checked("кружки")
        dialog.category_filter.set_category_checked("футболки")
        self.assertEqual(dialog.category_filter.selected_categories(), {"кружки", "футболки"})
        self.assertEqual(dialog.category_filter.currentText(), "Выбрано: 2")
        self.assertEqual(dialog.table.rowCount(), 2)

    def test_category_filter_opens_when_clicking_summary_text(self):
        dialog = self._dialog()
        dialog.category_filter.set_categories(["Кружки", "Футболки"])
        dialog.show()
        self.app.processEvents()
        QTest.mouseClick(dialog.category_filter, Qt.MouseButton.LeftButton)
        QTest.qWait(50)
        self.assertTrue(dialog.category_filter.view().isVisible())
        dialog.category_filter.hidePopup()
        QTest.mouseClick(dialog.category_filter.lineEdit(), Qt.MouseButton.LeftButton)
        QTest.qWait(50)
        view = dialog.category_filter.view()
        self.assertTrue(view.isVisible())
        index = dialog.category_filter.model().index(0, 0)
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton,
                         pos=view.visualRect(index).center())
        QTest.qWait(50)
        self.assertEqual(dialog.category_filter.selected_categories(), {"кружки"})
        self.assertTrue(view.isVisible())
        dialog.category_filter.hidePopup()
        dialog.close()

    def test_name_search_matches_all_words_in_any_order(self):
        dialog = self._dialog()
        dialog.name_search.setText("Ozon название")
        self.assertEqual(dialog.table.rowCount(), 1)
        self.assertEqual(dialog._visible_number(0), "OZ-2")
        dialog.name_search.setText("название+Ozon")
        self.assertEqual(dialog.table.rowCount(), 1)

    def test_prioritize_pages_with_new_and_changed_supplies(self):
        from dataclasses import replace
        from rex_workspace.articles.core.trigu_catalog import _category_pages

        wb, ozon = self._supplies()
        cached = [replace(wb, number=str(i), categories=("Кружки",)) for i in range(51)]
        fresh = cached.copy()
        fresh[50] = replace(fresh[50], items_count=2)
        fresh.append(ozon)
        self.assertEqual(_category_pages(fresh, cached),
                         [("OZON", 1), ("WB", 3), ("WB", 1), ("WB", 2)])

    def test_list_is_usable_before_categories_and_cached_across_sessions(self):
        from threading import Event
        from dataclasses import replace
        from rex_workspace.articles.core import trigu_catalog

        release = Event()
        rows = self._supplies()

        def fetch_page(market, page):
            if market == "OZON":
                release.wait(3)
            return [replace(row, categories=("Кружки" if market == "WB" else "Худи",))
                    for row in rows if row.marketplace == market]

        def wait_for(predicate):
            for _ in range(200):
                if predicate():
                    return
                QTest.qWait(10)
            self.fail("Trigu response timed out")

        with tempfile.TemporaryDirectory() as folder, patch.object(
            trigu_catalog, "get_data_path", side_effect=lambda name: str(Path(folder) / name)
        ), patch.object(trigu_catalog, "load_api_key", return_value="test"), patch.object(
            trigu_catalog, "remember_supply_shops"
        ), patch.object(trigu_api.TriguClient, "list_active_supplies", return_value=rows) as request, patch.object(
            trigu_api.TriguClient, "category_page", side_effect=fetch_page
        ) as pages:
            dialog = LoadSuppliesDialog()
            try:
                wait_for(lambda: dialog.category_filter.count() == 1)
                self.assertEqual(dialog.table.rowCount(), 2)
                dialog.category_filter.set_category_checked("Кружки")
                self.assertEqual(dialog.table.rowCount(), 1)
                dialog.shop_filter.setCurrentText("WB Shop")
                dialog._toggle_visible_selection()
                dialog.show()
                dialog.reject()
                dialog.show()
                self.assertEqual(dialog.table.rowCount(), 1)
            finally:
                release.set()
            wait_for(dialog.refresh_button.isEnabled)
            self.assertEqual(request.call_count, 1)
            self.assertEqual(pages.call_count, 2)
            self.assertEqual(dialog.category_filter.selected_categories(), {"кружки"})
            self.assertEqual(dialog._selected_numbers, {"WB-1"})
            self.assertEqual(dialog.shop_filter.currentText(), "WB Shop")
            self.assertEqual(dialog.category_filter.count(), 2)
            dialog.close()
            request.side_effect = TriguApiError("offline")
            restored = LoadSuppliesDialog()
            self.assertEqual(restored.table.rowCount(), 2)
            wait_for(restored.refresh_button.isEnabled)
            self.assertEqual(restored.category_filter.count(), 2)
            self.assertIn("offline", restored.trigu_status.text())
            self.assertIsNone(trigu_catalog._read_cache("different-key"))


class TriguOrderingTests(unittest.TestCase):
    def test_trigu_article_removes_only_its_matching_size_suffix(self):
        self.assertEqual(
            strip_matching_article_size_suffix("ART, XL", "XL"), "ART"
        )
        self.assertIsNone(
            strip_matching_article_size_suffix("ART, L", "XL")
        )
        self.assertIsNone(
            strip_matching_article_size_suffix("ART, XL", "0")
        )

    def test_products_follow_category_order_and_keep_order_inside_group(self):
        items = [
            {"article": "L1", "category": "Лонгсливы"},
            {"article": "M1", "category": "Кружки"},
            {"article": "M2", "category": " кружки "},
            {"article": "X", "category": ""},
        ]
        result = MainWindow._sort_trigu_items(items, ["Кружки", "Лонгсливы"])
        self.assertEqual([item["article"] for item in result], ["M1", "M2", "L1", "X"])

    def test_root_deliveries_follow_marketplace_order_stably(self):
        model = SupplyTreeModel()
        model.add_delivery("wb-1", "S", "WB", "/p")
        model.add_delivery("oz-1", "S", "OZON", "/p")
        model.add_delivery("wb-2", "S", "WB", "/p")
        model.reorder_deliveries(["OZON", "WB"])
        self.assertEqual(
            [item.pdf_path for item in model.root_item.child_items],
            ["oz-1", "wb-1", "wb-2"],
        )

    def test_article_photo_urls_are_kept_only_for_trigu_rows(self):
        model = SupplyTreeModel()
        trigu_delivery = model.add_delivery("API", "Shop", "WB", "/prints")
        model.add_articles(
            trigu_delivery, ["A", "B"], ["S", "M"], ["", ""],
            photo_urls=["https://example.test/photo.webp", ""],
        )
        local_delivery = model.add_delivery("local.pdf", "Shop", "WB", "/prints")
        model.add_articles(local_delivery, ["C"], ["L"], [""])
        self.assertEqual(trigu_delivery.child(0).photo_url, "https://example.test/photo.webp")
        self.assertEqual(trigu_delivery.child(1).photo_url, "")
        self.assertEqual(local_delivery.child(0).photo_url, "")

    def test_image_preview_accepts_qt_no_error_response(self):
        QApplication.instance() or QApplication([])
        image = QImage(1, 1, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.red)
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        photo_url = "https://cached.example.test/photo.png"
        product_image_dialog._IMAGE_CACHE[photo_url] = QPixmap(1, 1)
        dialog = ProductImageDialog(photo_url, "ART")

        class Reply:
            def error(self):
                return QNetworkReply.NetworkError.NoError

            def readAll(self):
                return buffer.data()

            def deleteLater(self):
                pass

        dialog._photo_url = "https://example.test/photo.png"
        dialog._reply = Reply()
        dialog._on_finished()
        self.assertFalse(dialog.image_label.pixmap().isNull())
        dialog.close()
