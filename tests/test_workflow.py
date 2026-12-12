import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class WorkspaceSettingsTests(unittest.TestCase):
    def test_settings_round_trip_and_derive_working_folder(self):
        from rex_workspace.workspace_settings import WorkspaceSettings, load_workspace_settings, save_workspace_settings

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "workspace.json"
            settings = WorkspaceSettings(working_parent=directory)
            save_workspace_settings(settings, path)

            restored = load_workspace_settings(path)

            self.assertEqual(restored, settings)
            self.assertEqual(restored.working_root, Path(directory) / "Найденные_принты_все")

    def test_removed_cloud_state_is_cleaned_idempotently(self):
        from rex_workspace.workspace_settings import cleanup_removed_yandex_state

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "workspace.json"
            path.write_text(json.dumps({"working_parent": directory, "local_yandex_root": "/old"}), encoding="utf-8")
            (root / "yandex_token.age").write_text("token", encoding="utf-8")
            (root / "yandex_identity.txt").write_text("key", encoding="utf-8")

            self.assertEqual(cleanup_removed_yandex_state(path, root), ())
            self.assertEqual(cleanup_removed_yandex_state(path, root), ())
            self.assertFalse((root / "yandex_token.age").exists())
            self.assertFalse((root / "yandex_identity.txt").exists())
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"working_parent": directory})

    def test_removed_cloud_cleanup_reports_access_error(self):
        from rex_workspace.workspace_settings import cleanup_removed_yandex_state

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch("pathlib.Path.unlink", side_effect=PermissionError):
                warnings = cleanup_removed_yandex_state(root / "missing.json", root)
            self.assertEqual(len(warnings), 2)


class WorkflowRepositoryTests(unittest.TestCase):
    def test_job_is_restored_with_stage(self):
        from rex_workspace.workflow import WorkflowJob, WorkflowRepository, WorkflowStage

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "workflow.db"
            repository = WorkflowRepository(database)
            job = WorkflowJob.create(
                source_path=str(Path(directory) / "supply.pdf"),
                marketplace="WB",
                store="Store",
                articles=(("A-1", "M", "Грудь"),),
            )
            job.stage = WorkflowStage.ARTICLES_REVIEW
            repository.save_job(job)

            restored = WorkflowRepository(database).get_job(job.job_id)

            self.assertIsNotNone(restored)
            self.assertEqual(restored.stage, WorkflowStage.ARTICLES_REVIEW)
            self.assertEqual(restored.articles, (("A-1", "M", "Грудь"),))

    def test_active_jobs_excludes_completed_jobs(self):
        from rex_workspace.workflow import WorkflowJob, WorkflowRepository, WorkflowStage

        with tempfile.TemporaryDirectory() as directory:
            repository = WorkflowRepository(Path(directory) / "workflow.db")
            active = WorkflowJob.create("a.pdf", "WB", "A", ())
            completed = WorkflowJob.create("b.pdf", "WB", "B", ())
            completed.stage = WorkflowStage.COMPLETED
            repository.save_job(active)
            repository.save_job(completed)

            self.assertEqual([item.job_id for item in repository.active_jobs()], [active.job_id])

    def test_delete_job_removes_database_state_but_not_source_file(self):
        from rex_workspace.workflow import WorkflowJob, WorkflowRepository

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "supply.pdf"
            source.write_bytes(b"pdf")
            repository = WorkflowRepository(root / "workflow.db")
            job = WorkflowJob.create(str(source), "WB", "Store", ())
            repository.save_job(job)
            repository.save_operation("operation", job.job_id, str(source), str(root / "copy.pdf"), "Копировать", "completed")

            repository.delete_job(job.job_id)

            self.assertIsNone(repository.get_job(job.job_id))
            self.assertIsNone(repository.operation("operation"))
            self.assertTrue(source.is_file())


class LocalRouteExecutorTests(unittest.TestCase):
    def test_copy_runs_before_move(self):
        from rex_workspace.file_operations import LocalRouteExecutor
        from rex_workspace.workflow import PlannedAction
        from rex_workspace.workflow import WorkflowRepository

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "supply.pdf"
            source.write_bytes(b"pdf")
            repository = WorkflowRepository(root / "workflow.db")
            executor = LocalRouteExecutor(repository)
            copy_action = PlannedAction("pdf", "pdf", "Локально", "Копировать", str(root / "archive"), "copy")
            move_action = PlannedAction("pdf", "pdf", "Локально", "Переместить", str(root / "inbox"), "move")

            results = executor.execute("job", [(source, move_action), (source, copy_action)])

            self.assertTrue((root / "archive" / "supply.pdf").is_file())
            self.assertTrue((root / "inbox" / "supply.pdf").is_file())
            self.assertFalse(source.exists())
            self.assertEqual([item.action for item in results], ["Копировать", "Переместить"])

    def test_retry_is_idempotent_and_conflict_is_not_overwritten(self):
        from rex_workspace.file_operations import LocalRouteExecutor, RouteConflictError
        from rex_workspace.workflow import PlannedAction
        from rex_workspace.workflow import WorkflowRepository

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "print.png"
            source.write_bytes(b"one")
            destination = root / "ready"
            action = PlannedAction("final", "prints", "Локально", "Копировать", str(destination), "result")
            repository = WorkflowRepository(root / "workflow.db")
            executor = LocalRouteExecutor(repository)
            executor.execute("job", [(source, action)])
            executor.execute("job", [(source, action)])
            self.assertEqual((destination / source.name).read_bytes(), b"one")

            (destination / source.name).write_bytes(b"changed")
            with self.assertRaises(RouteConflictError):
                executor.execute("job", [(source, action)])
            self.assertEqual((destination / source.name).read_bytes(), b"changed")

            other = root / "other" / "print.png"
            other.parent.mkdir()
            other.write_bytes(b"two")
            with self.assertRaises(RouteConflictError):
                executor.execute("other-job", [(other, action)])
            self.assertEqual((destination / source.name).read_bytes(), b"changed")

    def test_removed_storage_is_rejected_before_write(self):
        from rex_workspace.file_operations import LocalRouteExecutor
        from rex_workspace.workflow import PlannedAction
        from rex_workspace.workflow import WorkflowRepository

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "print.png"
            source.write_bytes(b"image")
            executor = LocalRouteExecutor(WorkflowRepository(root / "workflow.db"))
            local = PlannedAction("final", "prints", "Локально", "Копировать", str(root / "local"), "local")
            action = PlannedAction("final", "prints", "Требует настройки", "Копировать", str(root / "ready"), "result")
            with self.assertRaisesRegex(ValueError, "Выберите локальную папку"):
                executor.execute("job", [(source, local), (source, action)])
            self.assertTrue(source.exists())
            self.assertFalse((root / "local").exists())
            self.assertFalse((root / "ready").exists())

    def test_two_moves_of_same_source_are_rejected_before_writes(self):
        from rex_workspace.file_operations import LocalRouteExecutor
        from rex_workspace.workflow import PlannedAction
        from rex_workspace.workflow import WorkflowRepository

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "supply.pdf"
            source.write_bytes(b"pdf")
            executor = LocalRouteExecutor(WorkflowRepository(root / "workflow.db"))
            first = PlannedAction("pdf", "pdf", "Локально", "Переместить", str(root / "one"), "one")
            second = PlannedAction("pdf", "pdf", "Локально", "Переместить", str(root / "two"), "two")
            with self.assertRaisesRegex(ValueError, "одно перемещение"):
                executor.execute("job", [(source, first), (source, second)])
            self.assertTrue(source.exists())


class RexArticlesCollectionTests(unittest.TestCase):
    def test_collection_preserves_each_position_and_original_names(self):
        from rex_workspace.rexarticles_engine import ArticleSearchResult, DeliverySearchResult, collect_found_prints

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source" / "A.png"
            source.parent.mkdir()
            source.write_bytes(b"image")
            result = DeliverySearchResult(
                "supply.pdf", "Store", "WB",
                (
                    ArticleSearchResult("A", "M", "", "Найден", str(source), (str(source),)),
                    ArticleSearchResult("A", "L", "", "Найден", str(source), (str(source),)),
                ),
            )
            destination = root / "working" / "prints"

            copied = collect_found_prints(result, destination)

            self.assertEqual(copied, [str(destination / "1. A [M].png"), str(destination / "2. A [L].png")])
            self.assertEqual(collect_found_prints(result, destination), copied)
            other_source = root / "other" / "A.png"
            other_source.parent.mkdir()
            other_source.write_bytes(b"different")
            conflict = DeliverySearchResult(
                "supply.pdf", "Store", "WB",
                (ArticleSearchResult("A", "M", "", "Найден", str(other_source), (str(other_source),)),),
            )
            collect_found_prints(conflict, destination)
            self.assertEqual((destination / "1. A [M].png").read_bytes(), b"different")
            missing = DeliverySearchResult(
                "supply.pdf", "Store", "WB",
                (ArticleSearchResult("B", "M", "", "Не найден"),),
            )
            with self.assertRaises(ValueError):
                collect_found_prints(missing, destination)


class FixedWorkflowTests(unittest.TestCase):
    def test_store_registration_does_not_require_profile(self):
        from rex_workspace.rexarticles_settings import load_stores
        from rex_workspace.workflow_service import register_store, store_is_configured

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stores = root / "stores.json"
            prints = root / "prints"
            prints.mkdir()
            register_store("Store", "WB", str(prints), stores)
            self.assertTrue(store_is_configured("Store", "WB", stores))
            self.assertEqual(load_stores(stores)["Store"]["WB"]["path"], str(prints))

    def test_fixed_workflow_advances_from_pdf_to_articles_to_final(self):
        from rex_workspace.parsing import ParsedArticle, ParsedDelivery
        from rex_workspace.rexarticles_engine import ArticleSearchResult, DeliverySearchResult
        from rex_workspace.workflow import WorkflowRepository, WorkflowStage
        from rex_workspace.workflow_service import WorkflowCoordinator
        from rex_workspace.workspace_settings import WorkspaceSettings

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf = root / "source.pdf"
            pdf.write_bytes(b"pdf")
            image = root / "A.png"
            image.write_bytes(b"image")
            repository = WorkflowRepository(root / "workflow.db")
            coordinator = WorkflowCoordinator(repository, WorkspaceSettings(str(root / "work")))
            parsed = ParsedDelivery(str(pdf), "WB", "Store", (ParsedArticle("A", "M", ""),), "Готово")
            job = coordinator.create_job(parsed)

            coordinator.confirm_pdf(job.job_id)
            self.assertEqual(repository.get_job(job.job_id).stage, WorkflowStage.ARTICLES_REVIEW)
            result = DeliverySearchResult(
                str(pdf), "Store", "WB",
                (ArticleSearchResult("A", "M", "", "Найден", str(image), (str(image),)),),
            )
            coordinator.complete_articles(job.job_id, result)
            restored = repository.get_job(job.job_id)
            self.assertEqual(restored.stage, WorkflowStage.FINAL_REVIEW)
            self.assertTrue(Path(restored.print_folder).is_dir())

    def test_legacy_profile_fields_are_ignored_when_loading_job(self):
        from rex_workspace.workflow import WorkflowJob

        job = WorkflowJob.create("source.pdf", "WB", "Store", ())
        value = job.to_dict()
        value["profile_key"] = "old"
        value["profile_snapshot"] = {"key": "old"}
        restored = WorkflowJob.from_dict(value)
        self.assertFalse(hasattr(restored, "profile_key"))


if __name__ == "__main__":
    unittest.main()
