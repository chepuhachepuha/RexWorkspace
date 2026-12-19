import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import fitz
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest

from rex_workspace.app import MainWindow, create_application
from rex_workspace.directions import Direction
from rex_workspace.final_comparison import comparison_rows
from rex_workspace.print_preview import read_print
from rex_workspace.workflow import WorkflowJob, WorkflowRepository, WorkflowStage
from rex_workspace.workspace_settings import WorkspaceSettings


class FinalComparisonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_application(["rex-final-comparison"])

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repository = WorkflowRepository(self.root / "workflow.db")
        self.folder = self.root / "Найденные"
        self.folder.mkdir()
        job = WorkflowJob.create("Поставка", "WB", "Магазин", [("ART", "M", "")] * 3)
        job.stage = WorkflowStage.ARTICLES_REVIEW
        positions = []
        for number, category in enumerate(("Кружки", "Сумки", "Кружки"), 1):
            path = self.folder / f"{number}. ART [M].png"
            Image.new("RGBA", (120, 60), (number, 0, 0, 255)).save(path)
            positions.append(dict(
                category=category, status="Найден", copied_file=str(path),
                photo_url=f"https://example.invalid/{number}" if number != 2 else "",
            ))
        job.articles_state = {"positions": positions}
        self.repository.save_job(job)
        self.job = job

    def open_window(self, rules=()):
        window = MainWindow(self.repository, WorkspaceSettings(str(self.root), rules))
        self.addCleanup(window.close)
        self.accepted = window.workflow.accept_articles_folder(self.job.job_id, str(self.folder))
        window.resize(1040, 680)
        window.show()
        QTest.mouseClick(window.sidebar.buttons[8], Qt.MouseButton.LeftButton)
        self.page = window.final_processing_page
        self.view = self.page.comparison
        self.assertTrue(self.page.isVisible())
        self.assertEqual(self.page.destination_tabs.currentIndex(), 0)
        self.assertEqual([self.page.destination_tabs.tabText(i) for i in (0, 1)],
                         ["Рассчитанные назначения", "Проверка"])
        return window

    def click_tab(self, index):
        bar = self.page.destination_tabs.tabBar()
        QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=bar.tabRect(index).center())
        self.app.processEvents()
        self.assertEqual(bar.currentIndex(), index)

    def wait_for_prints(self, count):
        deadline = time.monotonic() + 5
        while len(self.view.prints) < count and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertGreaterEqual(len(self.view.prints), count)

    def test_simple_delivery_pairs_files_lazily_and_keeps_destinations(self):
        self.open_window()
        self.assertTrue(self.page.add_button.isVisible())
        self.assertFalse(self.view.prints)
        self.assertEqual(self.page.destination_list.count(), 1)
        self.assertTrue(self.page.confirm_button.isEnabled())
        first, second, third = self.view.rows
        Path(second.print_path).unlink()
        with patch.object(self.view.photos, "get", return_value=QPixmap(30, 50)) as get:
            self.app.processEvents()
            get.assert_not_called()
            self.click_tab(1)
            self.assertFalse(self.page.add_button.isVisible())
            self.wait_for_prints(2)
            self.assertEqual(get.call_args_list[0].args[0][2], first.photo_url)
            self.assertEqual(self.view.prints[first].toImage().pixelColor(0, 0).red(), 1)
            self.assertTrue(self.view.prints[second].isNull())
            self.assertTrue(self.view.photo(second).isNull())
            self.view.table.scrollToBottom()
            self.wait_for_prints(3)
            self.assertEqual(self.view.prints[third].toImage().pixelColor(0, 0).red(), 3)
            self.click_tab(0)
        self.assertTrue(self.page.add_button.isVisible())
        self.assertTrue(self.page.confirm_button.isEnabled())
        self.assertEqual(self.page.destination_list.count(), 1)
        self.assertEqual(self.repository.get_job(self.job.job_id), self.accepted)

    def test_swapping_branches_changes_only_comparison_and_current_review(self):
        window = self.open_window((Direction("mugs", "Кружки", category="Кружки"),))
        mugs, bags = self.accepted.direction_runs
        window._open_workflow_stage("final_review", self.job.job_id, mugs.key)
        self.assertTrue(window.sidebar.buttons[8].isChecked())
        self.assertFalse(self.page.add_button.isVisible())
        with patch.object(self.view.photos, "get", return_value=None):
            self.click_tab(1)
            self.wait_for_prints(2)
            self.assertEqual([row.photo_url.rsplit("/", 1)[1] for row in self.view.rows], ["1", "3"])
            self.assertEqual([row.print_path for row in self.view.rows], mugs.files)
            QTest.mouseClick(self.page.queue_rows[1], Qt.MouseButton.LeftButton)
            self.wait_for_prints(1)
            self.assertEqual([row.print_path for row in self.view.rows], bags.files)
            self.assertEqual(self.page.destination_tabs.currentIndex(), 1)
            self.assertEqual(self.page.review_items()[0].source_node, bags.key)
            self.assertFalse(self.page.add_button.isVisible())
            self.page.confirm_batch()
            self.assertEqual([row.print_path for row in self.view.rows], mugs.files)
            self.page.confirm_batch()
            self.assertFalse(self.view.rows)
            self.assertFalse(self.page.confirm_button.isEnabled())

    def test_layout_uses_original_print_copies_even_with_repeated_articles(self):
        self.open_window((Direction("mugs", "Кружки", category="Кружки", layout="mug"),))
        run = self.accepted.direction_runs[0]
        originals = run.files
        run.stage_index = 1
        run.files = ["Лист.png"]
        rows = comparison_rows(self.accepted, run)
        self.assertEqual([row.print_path for row in rows], originals)
        self.assertEqual([row.caption for row in rows], ["ART · M", "ART · M"])
        run.file_categories.clear()
        legacy = comparison_rows(self.accepted, run)
        self.assertEqual([row.print_path for row in legacy], [row.original_path for row in rows])

    def test_pdf_and_tiff_previews_fit_without_distortion(self):
        path = self.root / "image.tif"
        Image.new("RGB", (80, 40), "red").save(path)
        with fitz.open() as doc:
            doc.new_page(width=80, height=40)
            doc.save(self.root / "image.pdf")
        for source in (path, self.root / "image.pdf"):
            image = read_print(str(source))
            self.assertFalse(image.isNull())
            self.assertEqual(image.width(), 2 * image.height())
