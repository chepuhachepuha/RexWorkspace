import csv
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from rex_workspace.articles.core import trigu_statistics as statistics


class TriguStatisticsTests(unittest.TestCase):
    def _paths(self, directory):
        root = Path(directory)
        return patch.object(statistics, "get_settings_dir", return_value=str(root)), patch.object(
            statistics, "get_data_path", return_value=str(root / "config.json"),
        )

    def test_same_position_is_not_counted_twice_and_exports_daily_csv(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_patch, config_patch = self._paths(directory)
            with settings_patch, config_patch:
                first = statistics.update_store_statistics("Shop A", "WB-1", "WB", [{
                    "id": "order-1", "category": "Футболки", "article": "ART",
                    "article_full": "ART", "size": "M", "quantity": 2,
                }], "2026-12-05")
                repeated = statistics.update_store_statistics("Shop A", "WB-1", "WB", [{
                    "id": "order-1", "category": "Футболки", "article": "ART",
                    "article_full": "ART", "size": "M", "quantity": 2,
                }], "2026-12-06")
                rating_path, daily_path = statistics.export_store_csv("Shop A")

            self.assertEqual((first.inserted_orders, first.updated_orders), (1, 0))
            self.assertEqual((repeated.inserted_orders, repeated.updated_orders), (0, 1))
            with open(rating_path, encoding="utf-8-sig", newline="") as file:
                rows = list(csv.DictReader(file, delimiter=";"))
            self.assertEqual(rows[0]["Заказов"], "1")
            self.assertEqual(rows[0]["Единиц"], "2")
            with open(daily_path, encoding="utf-8-sig", newline="") as file:
                daily_rows = list(csv.DictReader(file, delimiter=";"))
            self.assertEqual(daily_rows[0]["Дата"], "2026-12-05")

    def test_shops_use_separate_databases_and_statistics_due_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_patch, config_patch = self._paths(directory)
            with settings_patch, config_patch:
                statistics.update_store_statistics("Shop A", "WB-1", "WB", [{
                    "id": "1", "article": "A", "article_full": "A", "quantity": 1,
                }], "2026-12-05")
                statistics.update_store_statistics("Shop B", "OZ-1", "OZON", [{
                    "id": "1", "article": "B", "article_full": "B", "quantity": 1,
                }], "2026-12-05")
                self.assertNotEqual(
                    statistics.store_database_path("Shop A"),
                    statistics.store_database_path("Shop B"),
                )
                shop_a_database = statistics.store_database_path("Shop A")
                statistics.mark_statistics_completed("2026-12-05")
                self.assertFalse(statistics.is_statistics_due("2026-12-05"))
                self.assertTrue(statistics.is_statistics_due("2026-12-06"))

            config = json.loads((Path(directory) / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(config[statistics.LAST_SUCCESS_DATE_CONFIG_KEY], "2026-12-05")
            connection = sqlite3.connect(shop_a_database)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 1)
            connection.close()

    def test_update_closes_database_connection(self):
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = None
        with patch.object(statistics, "_connection", return_value=connection):
            statistics.update_store_statistics("Shop A", "WB-1", "WB", [{
                "id": "1", "article": "A", "article_full": "A", "quantity": 1,
            }], "2026-12-05")
        connection.close.assert_called_once()
