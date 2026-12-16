import os
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from PySide6.QtWidgets import QDialogButtonBox

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from rex_workspace.app import create_application
from rex_workspace.articles_page import ArticlesPage
from rex_workspace.articles import indexer
from rex_workspace.articles.core import store_manager
from rex_workspace.articles.core.trigu_api import TriguSupply
from rex_workspace.articles.gui import main_window as articles_window
from rex_workspace.directions import Direction
from rex_workspace.parsing import ParsedArticle, ParsedDelivery
from rex_workspace.workflow import WorkflowRepository, WorkflowStage
from rex_workspace.workflow_service import WorkflowCoordinator
from rex_workspace.workspace_settings import WorkspaceSettings


class ArticlesIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_application([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.library = self.root / "library"
        self.library.mkdir()
        (self.library / "ART.png").write_bytes(b"print")
        self.patches = [
            patch.object(store_manager, "STORES_FILE", str(self.root / "stores.json")),
            patch.object(indexer, "INDEX_DIR", str(self.root / "index")),
            patch("rex_workspace.articles.gui.main_window.get_data_path", side_effect=lambda name: str(self.root / name)),
            patch("rex_workspace.articles.gui.main_window.QMessageBox.information"),
        ]
        for value in self.patches:
            value.start()
        store_manager.invalidate_cache()
        indexer.INDEX_CACHE.clear()
        indexer.SOURCE_INDEX_CACHE.clear()
        store_manager.save_stores({"Shop": {"WB": {"path": str(self.library), "matcher": "Simple", "source": "local", "additional_sources": [], "size_ranges": []}}})
        self.repository = WorkflowRepository(self.root / "workflow.db")
        self.coordinator = WorkflowCoordinator(self.repository, WorkspaceSettings(str(self.root)))
        self.page = ArticlesPage(workflow=self.coordinator)

    def tearDown(self):
        self.page.close()
        self.app.processEvents()
        for value in reversed(self.patches):
            value.stop()
        store_manager.invalidate_cache()
        indexer.INDEX_CACHE.clear()
        indexer.SOURCE_INDEX_CACHE.clear()
        self.temp.cleanup()

    def add_job(self, articles, name="Shop утро 25.09"):
        job = self.coordinator.create_job(ParsedDelivery(str(self.root / f"{name}.pdf"), "WB", "Shop", tuple(articles), "Готово"))
        job.stage = WorkflowStage.ARTICLES_REVIEW
        self.repository.save_job(job)
        self.page.refresh_workflow_jobs()
        return job

    def finish_search(self):
        self.page.run_all()
        deadline = time.monotonic() + 10
        while self.page.is_searching and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)
        self.assertFalse(self.page.is_searching)

    def test_launch_copies_each_position_and_transfer_reuses_result(self):
        job = self.add_job([ParsedArticle("ART", "M", ""), ParsedArticle("ART", "XL", "СПИНА")])
        self.finish_search()
        result = self.coordinator.settings.working_root / "Shop утро 25.09"
        self.assertEqual(sorted(path.name for path in result.iterdir()), ["1. ART [M].png", "2. ART [XL СПИНА].png"])
        self.assertFalse((self.coordinator.settings.working_root / "jobs").exists())
        self.assertEqual(self.repository.get_job(job.job_id).stage, WorkflowStage.ARTICLES_REVIEW)
        self.page.confirm_workflow_results()
        restored = self.repository.get_job(job.job_id)
        self.assertEqual(restored.stage, WorkflowStage.FINAL_REVIEW)
        self.assertEqual(restored.print_folder, str(result))
        self.assertEqual(len(list(result.iterdir())), 2)

    def test_partial_result_preserves_position_numbers_and_blocks_transfer(self):
        self.add_job([ParsedArticle("MISSING", "S", ""), ParsedArticle("ART", "M", "СПИНА")])
        self.finish_search()
        result = self.coordinator.settings.working_root / "Shop утро 25.09"
        self.assertTrue((result / "2. ART [M СПИНА].png").is_file())
        self.assertEqual((result / "ненайденные.txt").read_text(encoding="utf-8"), "1.MISSING[S]\n")
        self.assertFalse(self.page.continue_action.isEnabled())

    def test_successful_search_restores_after_restart(self):
        self.add_job([ParsedArticle("ART", "M", "")])
        self.finish_search()
        restored = ArticlesPage(workflow=self.coordinator)
        try:
            self.assertEqual(len(restored.delivery_items), 1)
            self.assertTrue(restored.continue_action.isEnabled())
            self.assertEqual(restored.delivery_items[0].child(0).status, "Найден")
        finally:
            restored.close()

    def test_selected_output_folder_survives_restart_and_final_transfer(self):
        selected = self.root / "custom output"
        selected.mkdir()
        with patch.object(articles_window.QFileDialog, "getExistingDirectory", return_value=str(selected)):
            self.page.path_button.click()
        job = self.add_job([ParsedArticle("ART", "M", "")])
        self.finish_search()

        restored = ArticlesPage(workflow=self.coordinator)
        try:
            result = selected / "Найденные_принты_все" / "Shop утро 25.09"
            self.assertEqual(restored.output_folder, str(selected))
            self.assertTrue((result / "1. ART [M].png").is_file())
            self.assertFalse(self.coordinator.settings.working_root.exists())
            restored.confirm_workflow_results()
            self.assertEqual(self.repository.get_job(job.job_id).print_folder, str(result))
            self.assertEqual(self.repository.get_job(job.job_id).stage, WorkflowStage.FINAL_REVIEW)
        finally:
            restored.close()

    def test_reopening_import_uses_a_fresh_selection(self):
        with patch.object(articles_window.LoadSuppliesDialog, "_load_trigu"):
            self.page.load_button.click()
            first = self.page.supply_pages.currentWidget()
            self.assertFalse(first.isWindow())
            first.local_files = [str(self.root / "Selected.pdf")]
            first.back_button.click()
            self.assertIs(self.page.supply_pages.currentWidget(), self.page.work_area)

            self.page.load_button.click()
            second = self.page.supply_pages.currentWidget()
            self.assertIsNot(second, first)
            self.assertEqual(second.local_files, [])
            second.local_files = [str(self.root / "Accepted.pdf")]
            with patch.object(self.page, "add_pdfs_to_table") as add_pdfs:
                second.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()
            add_pdfs.assert_called_once_with([str(self.root / "Accepted.pdf")])
            self.assertIs(self.page.supply_pages.currentWidget(), self.page.work_area)

    def test_index_refresh_failure_still_uses_cached_index_and_other_sources(self):
        indexer.update_index_for_store("Shop_WB", str(self.library))
        fallback = self.root / "fallback"
        fallback.mkdir()
        (fallback / "SECOND.png").write_bytes(b"fallback")
        profile = store_manager.get_type_data("Shop", "WB")
        profile["additional_sources"] = [
            {"source": "local", "path": str(self.root / "missing")},
            {"source": "local", "path": str(fallback)},
        ]
        store_manager.save_stores({"Shop": {"WB": profile}})
        self.add_job([ParsedArticle("ART", "M", ""), ParsedArticle("SECOND", "M", "")])
        update = indexer.update_source_index

        def update_source(source_type, path, **kwargs):
            if Path(path) == self.library:
                raise PermissionError("refresh failed")
            return update(source_type, path, **kwargs)

        with patch.object(indexer, "update_source_index", side_effect=update_source):
            self.finish_search()
        item = self.page.delivery_items[0]
        self.assertEqual(item.status, "Готово с предупреждением")
        self.assertEqual([child.status for child in item.child_items], ["Найден", "Найден"])
        self.assertTrue(self.page.continue_action.isEnabled())

    def test_match_error_and_report_error_leave_remaining_work_running(self):
        first = self.add_job([ParsedArticle("BROKEN", "M", ""), ParsedArticle("ART", "M", "")])
        second = self.add_job([ParsedArticle("ART", "M", "")], "Ошибка отчёта")
        third = self.add_job([ParsedArticle("ART", "M", "")], "Следующая поставка")
        matcher = articles_window.get_matcher_for_store("Shop_WB", "Simple")
        find = matcher.find_file_by_article_and_size
        sync = articles_window._sync_not_found_file

        def find_print(article, *args, **kwargs):
            if article == "BROKEN":
                raise ValueError("search failed")
            return find(article, *args, **kwargs)

        def sync_report(folder, *args, **kwargs):
            if Path(folder).name == "Ошибка отчёта":
                raise PermissionError("report failed")
            return sync(folder, *args, **kwargs)

        with patch.object(matcher, "find_file_by_article_and_size", side_effect=find_print), \
             patch.object(articles_window, "get_matcher_for_store", return_value=matcher), \
             patch.object(articles_window, "_sync_not_found_file", side_effect=sync_report):
            self.finish_search()
        first, second, third = [self.repository.get_job(job.job_id) for job in (first, second, third)]
        self.assertEqual((Path(first.print_folder) / "ненайденные.txt").read_text(encoding="utf-8"), "1.BROKEN[M]\n")
        self.assertTrue((Path(first.print_folder) / "2. ART [M].png").is_file())
        self.assertEqual(second.status, "Ошибка поиска")
        self.assertTrue((Path(second.print_folder) / "1. ART [M].png").is_file())
        self.assertEqual(third.status, "Готово")
        self.assertTrue(self.page.continue_action.isEnabled())
        restored = ArticlesPage(workflow=self.coordinator)
        try:
            items = {item.workflow_id: item for item in restored.delivery_items}
            self.assertEqual(items[second.job_id].status, "Ошибка поиска")
            self.assertEqual(items[second.job_id].child(0).status, "Найден")
            self.assertTrue(restored.continue_action.isEnabled())
            restored.confirm_workflow_results()
            self.assertEqual(self.repository.get_job(third.job_id).stage, WorkflowStage.FINAL_REVIEW)
            self.assertEqual(self.repository.get_job(second.job_id).stage, WorkflowStage.ARTICLES_REVIEW)
            self.assertEqual(self.repository.get_job(first.job_id).stage, WorkflowStage.ARTICLES_REVIEW)
        finally:
            restored.close()

    def test_trigu_categories_follow_each_quantity_through_search_and_restart(self):
        self.coordinator.settings = replace(self.coordinator.settings, directions=(
            Direction("mugs", "Кружки", category="Кружки", layout="mug"),
            Direction("shop", "Магазин", shop="Shop", marketplace="WB", final_folder="Без ресайза"),
        ))
        supply = TriguSupply("42", "Shop вечер 25.09", "Shop", "WB", "production", "", 2)
        positions = [
            {"article": "ART", "category": "Кружки", "quantity": 2, "size": "M"},
            {"article": "ART", "category": "Одежда", "quantity": 1, "size": "XL"},
        ]
        with patch.object(articles_window.TriguClient, "get_supply_items", return_value=positions), \
             patch.object(articles_window, "register_categories", return_value=["Одежда", "Кружки"]), \
             patch.object(articles_window, "mark_supply_processed"):
            self.page.add_trigu_supplies([supply])
            self.finish_search()
        job = self.repository.jobs()[0]
        self.assertEqual(job.articles_state["trigu_number"], "42")
        self.assertEqual([item["category"] for item in job.articles_state["positions"]], ["Одежда", "Кружки", "Кружки"])
        restored = ArticlesPage(workflow=self.coordinator)
        try:
            restored.confirm_workflow_results()
            runs = self.repository.get_job(job.job_id).direction_runs
            self.assertEqual([run.key for run in runs], ["mugs", "shop"])
            self.assertEqual([Path(path).name for path in runs[0].files], ["2. ART [M].png", "3. ART [M].png"])
            self.assertEqual([Path(path).name for path in runs[1].files], ["1. ART [XL].png"])
        finally:
            restored.close()

    def test_cancel_stops_before_next_delivery(self):
        token = articles_window.CancellationToken()
        worker = articles_window.SearchWorker(["first", "second"], self.root, {}, cancel_token=token)
        finished = []
        worker.signals.all_finished.connect(lambda: finished.append(True))
        with patch.object(worker, "_process_delivery", side_effect=lambda _item: token.cancel()) as process:
            worker.run()
        process.assert_called_once_with("first")
        self.assertEqual(finished, [])
