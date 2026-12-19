"""Shop/group editing and Trigu catalog integration for the Directions tab."""

import json
import sqlite3
from contextlib import closing
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QPushButton, QStyle, QStyleOptionViewItem

from rex_workspace.app import SettingsPage, create_application
from rex_workspace.articles.core import trigu_catalog, trigu_statistics
from rex_workspace.articles.core.trigu_api import TriguSupply
from rex_workspace.directions import Direction, ShopDestination, shop_identity
from rex_workspace.directions_settings import DirectionsSettings
from rex_workspace.workflow import WorkflowJob, WorkflowRepository, WorkflowStage
from rex_workspace.workflow_service import WorkflowCoordinator
from rex_workspace.workspace_settings import (
    WorkspaceSettings, load_direction_config, load_workspace_settings, save_direction_config, save_workspace_settings,
)


OZON = ("OZON", "Никита")
WB = ("WB", "Никита")
OTHER = ("WB", "Мария")
PAIRS = (OZON, WB, OTHER)
CATEGORIES = ("Кружка", "Кружки", "Шопперы", "Худи")


class RouteTableTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_application([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path = self.root / "workspace.json"
        self.settings = WorkspaceSettings(str(self.root), (
            Direction("cups", "Кружки", category=("Кружка", "Кружки"), layout="mug", final_folder="Кружки"),
        ))
        self.workflow = WorkflowCoordinator(WorkflowRepository(self.root / "workflow.db"), self.settings)
        self.board = DirectionsSettings(self.settings, lambda: (CATEGORIES, {}, ()), workflow=self.workflow)
        self.addCleanup(self.board.close)
        self.table = self.board.table
        self.table.set_catalog(PAIRS, PAIRS, CATEGORIES, ())
        self.board.resize(960, 600)
        self.board.show()
        self.app.processEvents()
        self.board.changed.connect(self.save_rules)

    def save_rules(self, rules):
        save_workspace_settings(replace(self.settings, directions=rules), self.path)
        self.workflow.settings = load_workspace_settings(self.path)
        self.board.set_settings(self.workflow.settings)

    def shop(self, pair):
        return self.table.shop_items[shop_identity(pair)]

    def add_category(self, pair):
        parent = self.shop(pair)
        parent.setExpanded(True)
        self.app.processEvents()
        button = self.table.tree.itemWidget(parent.child(parent.childCount() - 1), 0).findChild(QPushButton)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        row = list(self.table.category_rows.values())[-1]
        self.assertIs(row.item.parent(), parent)
        return row

    def preview(self, pair, categories):
        job = WorkflowJob.create("Новая поставка", "WB", "локальное имя", ())
        job.stage = WorkflowStage.ARTICLES_REVIEW
        job.articles_state = {
            "trigu_marketplace": pair[0], "trigu_shop": pair[1],
            "positions": [{"category": c} for c in categories],
        }
        return {cat: run for run in self.workflow.direction_preview(job) for cat in run.categories}

    def test_expand_checkbox_multiselect_save_priority_and_marketplace(self):
        self.assertFalse(self.board.save.isEnabled())
        shop = self.shop(OZON)
        tree = self.table.tree
        index = tree.indexFromItem(shop)
        option = QStyleOptionViewItem()
        option.rect = tree.visualRect(index)
        tree.itemDelegateForColumn(0).initStyleOption(option, index)
        check = tree.style().subElementRect(QStyle.SubElement.SE_ItemViewItemCheckIndicator, option, tree)
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=check.center())
        self.assertEqual(shop.checkState(0), Qt.CheckState.Checked)
        self.assertFalse(shop.isExpanded())
        text = tree.style().subElementRect(QStyle.SubElement.SE_ItemViewItemText, option, tree)
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(text.left() + 20, text.center().y()))
        self.assertTrue(shop.isExpanded())
        base = next(row for row in self.table.rows if row.item is shop)
        base.fields.stages.setCurrentText("Resizer")
        base.fields.folder.setText("!READY/Озон/Никита")
        row = self.add_category(OZON)
        combo = row.category
        QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        for category in ("Кружка", "Кружки"):
            model_index = combo.model().index(combo.findText(category), 0)
            QTest.mouseClick(combo.view().viewport(), Qt.MouseButton.LeftButton,
                             pos=combo.view().visualRect(model_index).center())
        combo.hidePopup()
        self.assertEqual(combo.checked_values(), ["Кружка", "Кружки"])
        row.fields.stages.setCurrentText("Сразу в !READY")
        row.fields.folder.setText("Озон/Посуда")
        row.fields.mode.setCurrentIndex(1)
        other = self.add_category(OZON)
        other.category.set_category_checked("Шопперы")
        other.fields.stages.setCurrentText("Resizer → Раскладка принтов")
        other.fields.folder.setText("Сумки")
        self.board.save.click()
        self.assertFalse(self.board.save.isEnabled())
        self.assertFalse(self.settings.working_root.exists())
        self.assertEqual(len(self.table.category_rows), 2)
        self.assertTrue(self.shop(OZON).isExpanded())
        self.assertEqual(self.board.rules(), load_workspace_settings(self.path).directions)
        runs = self.preview(OZON, CATEGORIES)
        self.assertIs(runs["Кружки"], runs["Кружка"])
        self.assertEqual(runs["Кружки"].stages, ["final_review"])
        self.assertEqual(Path(runs["Кружки"].final_path), self.settings.working_root / "!READY/Озон/Посуда")
        self.assertEqual(runs["Шопперы"].stages, ["resizer_review", "print_layout_review", "final_review"])
        self.assertEqual(runs["Худи"].stages, ["resizer_review", "final_review"])
        self.assertEqual(Path(runs["Худи"].final_path).parent, self.settings.working_root / "!READY/Озон/Никита")
        wb = self.preview(WB, CATEGORIES)
        self.assertEqual(wb["Кружки"].stages, ["mug_layout_review", "final_review"])
        self.assertEqual(wb["Худи"].key, "default")

    def test_group_exact_pairs_preserve_category_paths_join_detach_and_ungroup(self):
        table = self.table
        for pair in (OZON, OTHER):
            self.shop(pair).setCheckState(0, Qt.CheckState.Checked)
        self.assertTrue(table.group.isEnabled())

        def group():
            dialog = QApplication.activeModalWidget()
            dialog.name.setText("Общий цех")
            dialog.fields.stages.setCurrentText("Resizer")
            dialog.fields.folder.setText("Цех/Принты")
            dialog.apply.click()

        QTimer.singleShot(0, group)
        QTest.mouseClick(table.group, Qt.MouseButton.LeftButton)
        parent = self.shop(OTHER).parent()
        self.assertIs(parent, self.shop(OZON).parent())
        self.assertIsNone(self.shop(WB).parent())
        parent.setExpanded(True)
        row = self.add_category(OTHER)
        row.category.set_category_checked("Худи")
        row.fields.stages.setCurrentText("Раскладка принтов")
        row.fields.mode.setCurrentIndex(2)
        self.assertTrue(row.fields.folder.isEnabled())
        self.assertEqual(row.fields.mode.currentText(), "Подпапка !РУЧНАЯ")
        self.assertEqual(row.fields.folder.toolTip(), "!READY/Цех/Принты/!РУЧНАЯ")
        row.fields.mode.setCurrentIndex(0)
        self.assertEqual(row.fields.folder.text(), "Цех/Принты")
        row.fields.mode.setCurrentIndex(2)
        row.fields.folder.setText("Озон")
        self.board.save.click()
        sheets = self.preview(OTHER, ["Худи"])["Худи"]
        self.assertEqual(sheets.stages, ["print_layout_review"])
        self.assertEqual(Path(sheets.final_path), self.settings.working_root / "!READY/Озон/!РУЧНАЯ")
        self.assertEqual(next(iter(table.category_rows.values())).fields.folder.text(), "Озон")
        self.assertEqual(self.preview(WB, ["Худи"])["Худи"].key, "default")
        self.assertEqual(self.preview(("OZON", "Мария"), ["Худи"])["Худи"].key, "default")
        self.assertEqual(self.preview(OZON, ["Худи"])["Худи"].stages[0], "resizer_review")
        self.assertEqual(self.preview(OTHER, ["Кружки"])["Кружки"].key, "cups")
        self.shop(WB).setCheckState(0, Qt.CheckState.Checked)
        table.join_group(table.rule_for(OZON))
        self.assertEqual(len(table.rule_for(WB).shop_pairs), 3)
        table.detach(OTHER)
        self.assertIsNone(self.shop(OTHER).parent())
        self.assertEqual(table.rule_for(OTHER).final_folder, "Цех/Принты")
        self.assertIs(next(iter(table.category_rows.values())).item.parent(), self.shop(OTHER))
        table.ungroup(table.rule_for(WB))
        self.assertTrue(all(self.shop(pair).parent() is None for pair in PAIRS))
        self.board.save.click()
        self.assertEqual(self.preview(OTHER, ["Худи"])["Худи"].stages, ["print_layout_review"])
        self.assertEqual(self.preview(WB, ["Худи"])["Худи"].stages[0], "resizer_review")

    def test_invalid_or_duplicate_category_is_never_a_store_default(self):
        first = self.add_category(OZON)
        first.fields.folder.setText("Посуда")
        with patch.object(QMessageBox, "warning") as warn:
            self.board.save.click()
            self.assertIn("категорию", warn.call_args.args[-1])
            first.category.set_category_checked("Кружки")
            second = self.add_category(OZON)
            second.fields.folder.setText("Другое")
            second.category.set_category_checked("Кружки")
            self.shop(OZON).setExpanded(False)
            self.board.save.click()
            self.assertIn("уже есть", warn.call_args.args[-1])
            self.assertTrue(self.shop(OZON).isExpanded())
            self.table.remove_category(second)
            first.fields.folder.setText("../Вне")
            self.board.save.click()
            self.assertIn("подпапку", warn.call_args.args[-1])
        self.assertFalse(self.path.exists())
        self.board.discard.click()
        self.assertFalse(self.table.category_rows)
        self.assertEqual(self.board.rules(), self.settings.directions)

    def test_progressive_refresh_keeps_checked_shops_and_draft(self):
        table = self.table
        row = self.add_category(OZON)
        row.category.set_category_checked("Худи")
        row.fields.folder.setText("Цех")
        row.fields.folder.setFocus()
        self.shop(OZON).setCheckState(0, Qt.CheckState.Checked)
        new = ("WB", "Новый")
        table.set_catalog((WB, new), (WB, new), ("Сумки",), ("Новый",))
        self.assertEqual(len(table.shop_items), 4)
        self.assertEqual(self.shop(OZON).checkState(0), Qt.CheckState.Checked)
        self.assertIn("история", self.shop(OZON).text(0))
        self.assertIn("скрыт", self.shop(new).text(0))
        self.assertTrue(row.fields.folder.hasFocus())
        self.assertEqual(row.fields.folder.text(), "Цех")
        self.assertGreaterEqual(row.category.findText("Сумки"), 0)
        self.assertEqual(row.category.checked_values(), ["Худи"])
        table.search.setText("Новый")
        table.select_all.click()
        self.assertCountEqual(table.selected_keys(), [shop_identity(OZON), shop_identity(new)])
        table.search.setText("худи")
        self.assertTrue(self.shop(new).isHidden())
        self.assertFalse(self.shop(OZON).isHidden())
        self.board.discard.click()
        self.assertEqual(len(table.shop_items), 4)
        self.assertFalse(self.board.save.isEnabled())

    def test_transfer_config_as_draft_and_apply_on_another_machine(self):
        path = self.root / "направления.json"
        rules = (
            Direction("general", "Общее", shop_destinations=(ShopDestination(("ИП",), "Отдел", ("WB",)),)),
            Direction("draft", "Черновик", enabled=False),
            Direction("group", "Принты", shop_pairs=(WB, OTHER), resize=True, final_folder="ВБ/Принты"),
            Direction("print", "Листы", shop_pairs=(WB,), category=("Худи",), layout="print", final_folder="ВБ"),
        )
        self.board._replace_rules(rules)
        self.board.update_actions()
        actions = self.board.config.menu().actions()
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path.with_suffix("")), "")):
            actions[0].trigger()
        self.assertNotIn(str(self.root), path.read_text(encoding="utf-8"))
        self.assertEqual(set(json.loads(path.read_text(encoding="utf-8"))), {"format", "version", "directions"})
        self.assertEqual(load_direction_config(path, self.root / "Другая папка"), rules)
        self.assertFalse(self.path.exists())
        self.board.discard.click()
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
            actions[1].trigger()
            self.assertTrue(self.board.save.isEnabled())
            self.assertEqual(self.board.rules(), rules)
            self.assertEqual(self.workflow.settings, self.settings)
            self.assertIs(self.shop(WB).parent(), self.shop(OTHER).parent())
            self.board.discard.click()
            self.assertEqual(self.board.rules(), self.settings.directions)
            actions[1].trigger()
            self.board.save.click()
        self.assertEqual(load_workspace_settings(self.path), replace(self.settings, directions=rules))
        self.assertEqual(Path(self.preview(WB, ["Худи"])["Худи"].final_path),
                         self.settings.working_root / "!READY/ВБ/!РУЧНАЯ")

    def test_rejected_file_and_cancel_preserve_edits(self):
        path = self.root / "bad.json"
        save_direction_config(path, self.settings.directions)
        self.add_category(WB)
        draft = self.board.rules()
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
                self.board._import_config()
            self.assertEqual(self.board.rules(), draft)
            payload = json.loads(path.read_text(encoding="utf-8"))
            rule = payload["directions"][0]
            for invalid in ({}, dict(payload, version=2), dict(payload, directions=[rule, rule]),
                            dict(payload, directions=[rule, dict(rule, key="other", final_folder="../bad")]),
                            dict(payload, directions=[dict(rule, shop_pairs=[["WB"]])])):
                path.write_text(json.dumps(invalid), encoding="utf-8")
                with patch.object(QMessageBox, "warning") as warn:
                    self.board._import_config()
                    warn.assert_called_once()
                self.assertEqual(self.board.rules(), draft)
                self.assertFalse(self.path.exists())

    def test_old_rule_still_applies_after_shop_reset_and_batch_edit(self):
        legacy = Direction("legacy", "Все WB", marketplace="WB", final_folder="ВБ/Общие", resize=True)
        self.board.set_settings(replace(self.settings, directions=(legacy,)))
        table = self.table
        table.market.setCurrentText("WB")
        table.select_all.click()
        self.assertCountEqual(table.selected_keys(), [shop_identity(WB), shop_identity(OTHER)])

        def batch():
            dialog = QApplication.activeModalWidget()
            dialog.fields.folder.setText("ВБ/Мелочь")
            dialog.fields.mode.setCurrentIndex(1)
            dialog.apply.click()

        QTimer.singleShot(0, batch)
        table.batch.click()
        self.assertNotEqual(table.rule_for(WB).key, table.rule_for(OTHER).key)
        self.assertIsNone(table.rule_for(OZON))
        row = next(r for r in table.rows if r.item is self.shop(WB))
        row.fields.stages.setCurrentIndex(0)
        self.assertIsNone(table.rule_for(WB))
        self.board.save.click()
        self.assertEqual(self.preview(WB, ["Худи"])["Худи"].key, "legacy")
        self.assertTrue(self.preview(OTHER, ["Худи"])["Худи"].loose_files)
        self.assertEqual(self.preview(OZON, ["Худи"])["Худи"].key, "default")


class RouteCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_application([])

    def test_window_catalog_appends_new_stores_persists_history_and_resets_by_account(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(trigu_catalog, "get_data_path", side_effect=lambda f: str(root / f)))
        self.enterContext(patch.object(trigu_statistics, "statistics_root", return_value=root / "history"))
        key = self.enterContext(patch.object(trigu_catalog, "load_api_key", return_value="test-key"))
        self.enterContext(patch.object(trigu_catalog, "remember_supply_shops"))
        self.enterContext(patch.object(trigu_catalog, "load_excluded_shops", return_value=set()))
        self.enterContext(patch("rex_workspace.app.load_excluded_shops", return_value=set()))
        self.enterContext(patch("rex_workspace.app.load_category_order", return_value=[]))
        for market, name in [OZON, OTHER]:
            path = Path(trigu_statistics.store_database_path(name))
            path.parent.mkdir(parents=True)
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("CREATE TABLE orders (marketplace TEXT)")
                conn.execute("INSERT INTO orders VALUES (?)", (market,))
                conn.commit()
        old = TriguSupply("1", "Поставка", OZON[1], OZON[0], "", "", 1, ("Худи",))
        new = replace(old, number="2", marketplace="WB", categories=("Сумки",))
        trigu_catalog.atomic_write_json(str(trigu_catalog._cache_path(key.return_value)), [vars(old)])
        request = self.enterContext(patch.object(trigu_catalog.TriguClient, "list_active_supplies", return_value=[new]))
        self.enterContext(patch.object(trigu_catalog.TriguClient, "category_page", return_value=[new]))
        page = SettingsPage(WorkspaceSettings(str(root)))
        self.addCleanup(page.close)
        catalog = trigu_catalog.TriguCatalog.for_window(page)
        page.bind_trigu_catalog(catalog)
        catalog.ensure_loaded()
        page.tabs.setCurrentWidget(page.directions_settings)
        page.resize(1160, 720)
        page.show()
        table = page.directions_settings.table

        def wait():
            for _ in range(200):
                if catalog.worker is None:
                    break
                QTest.qWait(10)
            self.assertIsNone(catalog.worker)
            self.assertEqual(catalog.message, "")

        wait()
        self.assertEqual(request.call_count, 1)
        self.assertCountEqual(table.shop_items, list(map(shop_identity, PAIRS)))
        self.assertEqual(table.active_pairs, {shop_identity(WB)})
        self.assertIn("Сумки", table.categories)
        self.assertEqual(trigu_catalog._read_shops("test-key"), set(PAIRS))
        self.assertFalse(page.directions_settings.save.isEnabled())
        request.return_value = [replace(new, shop="Ещё магазин")]
        table.refresh.click()
        wait()
        self.assertEqual(len(table.shop_items), 4)
        self.assertEqual(len(trigu_catalog._read_shops("test-key")), 4)
        key.return_value = "other-key"
        request.return_value = [replace(new, shop="Новая запись")]
        catalog.ensure_loaded()
        wait()
        self.assertEqual(set(table.shop_items), {("WB", "новая запись")})
        self.assertEqual(trigu_catalog._read_shops("other-key"), {("WB", "Новая запись")})
        self.assertFalse(any("test-key" in f.name for f in root.iterdir()))
