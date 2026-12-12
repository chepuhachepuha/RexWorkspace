import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from rex_workspace.app import create_application
from rex_workspace.articles_page import ArticlesPage
from rex_workspace.articles import indexer
from rex_workspace.articles.core import store_manager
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

    def add_job(self, articles):
        job = self.coordinator.create_job(ParsedDelivery(str(self.root / "Shop утро 25.09.pdf"), "WB", "Shop", tuple(articles), "Готово"))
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
        self.assertEqual((result / "ненайденные.txt").read_text(), "1.MISSING[S]\n")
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
