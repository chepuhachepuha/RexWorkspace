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
    def test_job_is_restored_with_profile_snapshot_and_stage(self):
        from rex_workspace.workflow import WorkflowJob, WorkflowRepository, WorkflowStage

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "workflow.db"
            repository = WorkflowRepository(database)
            job = WorkflowJob.create(
                source_path=str(Path(directory) / "supply.pdf"),
                marketplace="WB",
                store="Store",
                articles=(("A-1", "M", "Грудь"),),
                profile_key="manual",
                profile_snapshot={"key": "manual", "title": "Ручная"},
            )
            job.stage = WorkflowStage.ARTICLES_REVIEW
            repository.save_job(job)

            restored = WorkflowRepository(database).get_job(job.job_id)

            self.assertIsNotNone(restored)
            self.assertEqual(restored.stage, WorkflowStage.ARTICLES_REVIEW)
            self.assertEqual(restored.profile_snapshot["title"], "Ручная")
            self.assertEqual(restored.articles, (("A-1", "M", "Грудь"),))

    def test_active_jobs_excludes_completed_jobs(self):
        from rex_workspace.workflow import WorkflowJob, WorkflowRepository, WorkflowStage

        with tempfile.TemporaryDirectory() as directory:
            repository = WorkflowRepository(Path(directory) / "workflow.db")
            active = WorkflowJob.create("a.pdf", "WB", "A", (), "p", {"key": "p"})
            completed = WorkflowJob.create("b.pdf", "WB", "B", (), "p", {"key": "p"})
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
            job = WorkflowJob.create(str(source), "WB", "Store", (), "p", {"key": "p"})
            repository.save_job(job)
            repository.save_operation("operation", job.job_id, str(source), str(root / "copy.pdf"), "Копировать", "completed")

            repository.delete_job(job.job_id)

            self.assertIsNone(repository.get_job(job.job_id))
            self.assertIsNone(repository.operation("operation"))
            self.assertTrue(source.is_file())


class PipelineProfileStoreTests(unittest.TestCase):
    def test_seed_is_written_once_and_store_assignment_is_persistent(self):
        from rex_workspace.pipeline_profiles import PipelineProfileStore

        defaults = ({"key": "manual", "title": "Ручная", "nodes": [], "edges": []},)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profiles.json"
            store = PipelineProfileStore(path, defaults)
            store.assign("New Store", "Ozon", "manual")

            restored = PipelineProfileStore(path, ({"key": "other"},))

            self.assertEqual(restored.profile_for("new store", "OZON")["key"], "manual")
            self.assertEqual([item["key"] for item in restored.profiles()], ["manual"])
            self.assertIn("New Store · OZON", restored.profiles()[0]["assignments"])

    def test_new_builtin_profiles_are_added_without_replacing_user_profiles(self):
        from rex_workspace.pipeline_profiles import PipelineProfileStore

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profiles.json"
            path.write_text(json.dumps({
                "profiles": [{"key": "mine", "title": "Мой профиль", "nodes": [], "edges": []}],
                "assignments": {},
            }, ensure_ascii=False), encoding="utf-8")
            builtins = (
                {"key": "rules-resize", "title": "Resize", "builtin_revision": 1, "nodes": [], "edges": []},
            )

            store = PipelineProfileStore(path, builtins)

            self.assertEqual([item["key"] for item in store.profiles()], ["mine", "rules-resize"])
            self.assertEqual(store.profiles()[0]["title"], "Мой профиль")

    def test_new_builtin_revision_updates_only_builtin_profile(self):
        from rex_workspace.pipeline_profiles import PipelineProfileStore

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profiles.json"
            path.write_text(json.dumps({
                "profiles": [
                    {"key": "rules-resize", "title": "Старый", "builtin_revision": 1, "assignments": ["Store · WB"], "nodes": [], "edges": []},
                    {"key": "mine", "title": "Мой", "nodes": [["entry", "entry", 0, 0, {}]], "edges": []},
                ],
                "assignments": {},
            }, ensure_ascii=False), encoding="utf-8")
            builtins = ({
                "key": "rules-resize", "title": "Новый", "builtin_revision": 2,
                "assignments": (), "nodes": (("entry", "entry", 0, 0, {}),), "edges": (),
            },)

            profiles = PipelineProfileStore(path, builtins).profiles()

            self.assertEqual(profiles[0]["title"], "Новый")
            self.assertEqual(profiles[0]["assignments"], ["Store · WB"])
            self.assertEqual(profiles[1]["title"], "Мой")

    def test_generated_builtin_assignment_labels_are_removed(self):
        from rex_workspace.pipeline_profiles import PipelineProfileStore

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profiles.json"
            path.write_text(json.dumps({
                "profiles": [{
                    "key": "rules-resize",
                    "title": "Resize",
                    "assignments": ["Магазины с Resize · WB/Ozon", "Моё назначение"],
                    "nodes": [],
                    "edges": [],
                }],
                "assignments": {},
            }, ensure_ascii=False), encoding="utf-8")

            profile = PipelineProfileStore(path).profiles()[0]

            self.assertEqual(profile["assignments"], ["Моё назначение"])

    def test_legacy_cloud_folder_is_migrated_once(self):
        from rex_workspace.pipeline_profiles import PipelineProfileStore, REMOVED_STORAGE

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profiles.json"
            path.write_text(json.dumps({"profiles": [{"key": "old", "nodes": [["out", "folder", 0, 0, {"storage": "Яндекс Диск", "path": "/Архив"}]]}], "assignments": {}}), encoding="utf-8")

            store = PipelineProfileStore(path)
            config = store.profiles()[0]["nodes"][0][4]
            self.assertEqual(config["storage"], REMOVED_STORAGE)
            self.assertEqual(config["path"], "")
            self.assertEqual(config["legacy_path"], "/Архив")
            with self.assertRaisesRegex(ValueError, "локальные папки"):
                store.save_profiles(store.profiles())
            first = path.read_text(encoding="utf-8")
            PipelineProfileStore(path)
            self.assertEqual(path.read_text(encoding="utf-8"), first)


class PipelineExecutorTests(unittest.TestCase):
    def test_folder_path_modes_resolve_working_and_custom_bases(self):
        from rex_workspace.pipeline_engine import PipelineExecutor

        def plan(config):
            profile = {
                "nodes": (
                    ("entry", "entry", 0, 0, {}),
                    ("folder", "folder", 0, 0, config),
                ),
                "edges": (("entry", "PDF", "folder"),),
            }
            return PipelineExecutor().plan(profile, {"working": "/common/Найденные_принты_все"})

        working = plan({
            "storage": "Локально", "action": "Копировать", "path_mode": "working",
            "path": "/ignored", "working_path": "{working}", "template_segments": [],
        })
        custom = plan({
            "storage": "Локально", "action": "Копировать", "path_mode": "custom",
            "path": "/alternative", "template_segments": [],
        })
        legacy_working = plan({
            "storage": "Локально", "action": "Копировать", "path": "{working}/WB",
            "template_segments": [],
        })

        self.assertEqual(working.pdf_actions[0].path, "/common/Найденные_принты_все")
        self.assertEqual(custom.pdf_actions[0].path, "/alternative")
        self.assertEqual(legacy_working.pdf_actions[0].path, "/common/Найденные_принты_все/WB")

    def test_classifier_can_stop_after_first_matching_category(self):
        from rex_workspace.pipeline_engine import PipelineExecutor

        profile = {
            "nodes": (
                ("entry", "entry", 0, 0, {}),
                ("classifier", "classifier", 0, 0, {
                    "match_mode": "first",
                    "categories": (
                        {"id": "stickers", "name": "Стикеры", "mode": "any", "rules": (
                            {"field": "file_name", "operator": "contains", "value": "стики"},
                        )},
                        {"id": "orders", "name": "Поставка", "mode": "all", "rules": (
                            {"field": "page_format", "operator": "equals", "value": "A4"},
                        )},
                    ),
                }),
                ("stickers", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": "/Кардсон"}),
                ("orders", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": "/WB"}),
                ("review", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": "/Проверка"}),
            ),
            "edges": (
                ("entry", "PDF", "classifier"),
                ("classifier", "stickers", "stickers"),
                ("classifier", "orders", "orders"),
                ("classifier", "Не определено", "review"),
            ),
        }

        plan = PipelineExecutor().plan(profile, {"file_name": "Кружки стики.pdf", "page_format": "A4"})

        self.assertEqual([action.path for action in plan.pdf_actions], ["/Кардсон"])

    def test_plan_separates_pdf_and_final_actions_around_tools(self):
        from rex_workspace.pipeline_engine import PipelineExecutor

        profile = {
            "key": "resize",
            "nodes": (
                ("entry", "entry", 0, 0, {}),
                ("pdf", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": "/pdf", "template": "{store}"}),
                ("articles", "articles", 0, 0, {}),
                ("resizer", "resizer", 0, 0, {}),
                ("result", "folder", 0, 0, {"storage": "Локально", "action": "Переместить", "path": "/ready", "template": "{store} {date}"}),
            ),
            "edges": (
                ("entry", "PDF", "pdf"), ("pdf", "Далее", "articles"),
                ("articles", "Далее", "resizer"), ("resizer", "Далее", "result"),
            ),
        }
        plan = PipelineExecutor().plan(
            profile,
            {"store": "Store", "marketplace": "WB", "file_name": "supply.pdf", "delivery": "supply", "date": "06.10"},
        )

        self.assertEqual(plan.pdf_actions[0].path, "/pdf/Store")
        self.assertEqual(plan.final_actions[0].artifact_kind, "resized")
        self.assertEqual(plan.final_actions[0].path, "/ready/Store 06.10")
        self.assertTrue(plan.requires_articles)
        self.assertTrue(plan.requires_resizer)

    def test_manual_node_renders_input_and_reports_missing_variable(self):
        from rex_workspace.pipeline_engine import PipelineExecutor

        profile = {
            "key": "manual",
            "nodes": (
                ("entry", "entry", 0, 0, {}),
                ("manual", "manual", 0, 0, {"input_path": "/layouts/{store}/{missing}"}),
                ("result", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": "/done"}),
            ),
            "edges": (("entry", "PDF", "manual"), ("manual", "Далее", "result")),
        }

        plan = PipelineExecutor().plan(profile, {"store": "Store", "marketplace": "WB"})

        self.assertEqual(plan.manual_inputs, ("/layouts/Store/{missing}",))
        self.assertTrue(any("missing" in warning for warning in plan.warnings))

    def test_parallel_branch_contexts_do_not_leak_tags(self):
        from rex_workspace.pipeline_engine import PipelineExecutor

        profile = {
            "nodes": (
                ("entry", "entry", 0, 0, {}),
                ("left", "tag", 0, 0, {"tags": ["Лево"]}),
                ("right", "tag", 0, 0, {"tags": ["Право"]}),
                ("left_out", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": "/out/{tag}"}),
                ("right_out", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": "/out/{tag}"}),
            ),
            "edges": (
                ("entry", "PDF", "left"), ("entry", "PDF", "right"),
                ("left", "Далее", "left_out"), ("right", "Далее", "right_out"),
            ),
        }

        plan = PipelineExecutor().plan(profile, {"tags": []})

        self.assertEqual({item.path for item in plan.pdf_actions}, {"/out/Лево", "/out/Право"})

    def test_manual_nodes_must_resolve_to_distinct_folders(self):
        from rex_workspace.pipeline_engine import PipelineExecutor

        profile = {
            "nodes": (
                ("entry", "entry", 0, 0, {}),
                ("left", "manual", 0, 0, {"input_path": "/manual/{store}"}),
                ("right", "manual", 0, 0, {"input_path": "/manual/./{store}"}),
                ("left_out", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": "/left"}),
                ("right_out", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": "/right"}),
            ),
            "edges": (
                ("entry", "PDF", "left"), ("entry", "PDF", "right"),
                ("left", "Далее", "left_out"), ("right", "Далее", "right_out"),
            ),
        }

        plan = PipelineExecutor().plan(profile, {"store": "Store"})

        self.assertTrue(any("одну папку" in error for error in plan.errors))
        self.assertEqual({item.source_node for item in plan.final_actions}, {"left", "right"})

    def test_invalid_graph_is_rejected_before_planning(self):
        from rex_workspace.pipeline_engine import PipelineExecutor

        profile = {
            "key": "broken",
            "nodes": (
                ("entry", "entry", 0, 0, {}),
                ("market", "marketplace", 0, 0, {}),
                ("disk", "folder", 0, 0, {"storage": "Требует настройки", "action": "Копировать", "path": "", "legacy_path": "/ready"}),
                ("after", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": "/after"}),
                ("orphan", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": "/orphan"}),
            ),
            "edges": (("entry", "PDF", "market"), ("market", "WB", "disk"), ("disk", "Далее", "after")),
        }

        plan = PipelineExecutor().plan(profile, {"store": "Store", "marketplace": "WB"})

        self.assertTrue(any("Не все выходы" in error for error in plan.errors))
        self.assertTrue(any("локальное хранилище" in error for error in plan.errors))
        self.assertTrue(any("orphan" in error and "не подключен" in error for error in plan.errors))


class LocalRouteExecutorTests(unittest.TestCase):
    def test_copy_runs_before_move(self):
        from rex_workspace.file_operations import LocalRouteExecutor
        from rex_workspace.pipeline_engine import PlannedAction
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
        from rex_workspace.pipeline_engine import PlannedAction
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
        from rex_workspace.pipeline_engine import PlannedAction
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
        from rex_workspace.pipeline_engine import PlannedAction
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
    def test_collection_blocks_missing_and_copies_unique_matches(self):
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

            self.assertEqual(copied, [str(destination / "A.png")])
            self.assertEqual(collect_found_prints(result, destination), copied)
            other_source = root / "other" / "A.png"
            other_source.parent.mkdir()
            other_source.write_bytes(b"different")
            conflict = DeliverySearchResult(
                "supply.pdf", "Store", "WB",
                (ArticleSearchResult("A", "M", "", "Найден", str(other_source), (str(other_source),)),),
            )
            with self.assertRaisesRegex(FileExistsError, "другой файл"):
                collect_found_prints(conflict, destination)
            missing = DeliverySearchResult(
                "supply.pdf", "Store", "WB",
                (ArticleSearchResult("B", "M", "", "Не найден"),),
            )
            with self.assertRaises(ValueError):
                collect_found_prints(missing, destination)


class WorkflowCoordinatorTests(unittest.TestCase):
    def test_pdf_only_profile_completes_without_rexarticles(self):
        from rex_workspace.parsing import ParsedDelivery
        from rex_workspace.pipeline_profiles import PipelineProfileStore
        from rex_workspace.workflow import WorkflowRepository, WorkflowStage
        from rex_workspace.workflow_service import WorkflowCoordinator
        from rex_workspace.workspace_settings import WorkspaceSettings

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "Шульпинчик.pdf"
            source.write_bytes(b"pdf")
            destination = root / "Стороннее" / "Шульпинчик"
            profile = {
                "key": "external", "title": "Стороннее",
                "nodes": (
                    ("entry", "entry", 0, 0, {"allow_without_articles": True}),
                    ("folder", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": str(destination)}),
                ),
                "edges": (("entry", "PDF", "folder"),),
            }
            repository = WorkflowRepository(root / "workflow.db")
            coordinator = WorkflowCoordinator(
                repository,
                PipelineProfileStore(root / "profiles.json", (profile,)),
                WorkspaceSettings(str(root)),
            )
            job = coordinator.create_job(ParsedDelivery(str(source), "WB", "Шульпинчик", (), "Готово"), profile)

            self.assertEqual(job.status, "Готово")
            completed = coordinator.confirm_pdf(job.job_id)

            self.assertEqual(completed.stage, WorkflowStage.COMPLETED)
            self.assertTrue((destination / source.name).is_file())

    def test_job_advances_through_manual_checkpoints_and_persists_outputs(self):
        from rex_workspace.pipeline_profiles import PipelineProfileStore
        from rex_workspace.parsing import ParsedArticle, ParsedDelivery
        from rex_workspace.rexarticles_engine import ArticleSearchResult, DeliverySearchResult
        from rex_workspace.workflow import WorkflowRepository, WorkflowStage
        from rex_workspace.workflow_service import WorkflowCoordinator
        from rex_workspace.workspace_settings import WorkspaceSettings

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf = root / "Kristabell утро 25.09.pdf"
            pdf.write_bytes(b"pdf")
            print_file = root / "library" / "A.png"
            print_file.parent.mkdir()
            print_file.write_bytes(b"image")
            manual_folder = root / "manual" / "Store"
            manual_folder.mkdir(parents=True)
            (manual_folder / "layout.pdf").write_bytes(b"layout")
            profile = {
                "key": "manual", "title": "Ручная", "assignments": (),
                "nodes": (
                    ("entry", "entry", 0, 0, {}),
                    ("pdf", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": str(root / "pdf")}),
                    ("articles", "articles", 0, 0, {}),
                    ("prints", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": str(root / "prints" / "{store}")}),
                    ("manual", "manual", 0, 0, {"input_path": str(root / "manual" / "{store}")}),
                    ("layouts", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": str(root / "layouts" / "{store}")}),
                ),
                "edges": (
                    ("entry", "PDF", "pdf"), ("pdf", "Далее", "articles"),
                    ("articles", "Далее", "prints"), ("articles", "Далее", "manual"),
                    ("manual", "Далее", "layouts"),
                ),
            }
            repository = WorkflowRepository(root / "workflow.db")
            profiles = PipelineProfileStore(root / "profiles.json", (profile,))
            settings = WorkspaceSettings(str(root / "work"))
            coordinator = WorkflowCoordinator(repository, profiles, settings)
            parsed = ParsedDelivery(str(pdf), "WB", "Store", (ParsedArticle("A", "M", ""),), "Готово")
            job = coordinator.create_job(parsed, profile)

            coordinator.confirm_pdf(job.job_id)
            self.assertEqual(repository.get_job(job.job_id).stage, WorkflowStage.ARTICLES_REVIEW)
            with self.assertRaisesRegex(ValueError, "этапе проверки PDF"):
                coordinator.confirm_pdf(job.job_id)
            search = DeliverySearchResult(
                str(pdf), "Store", "WB",
                (ArticleSearchResult("A", "M", "", "Найден", str(print_file), (str(print_file),)),),
            )
            coordinator.complete_articles(job.job_id, search)
            self.assertEqual(repository.get_job(job.job_id).stage, WorkflowStage.MANUAL_WAIT)
            coordinator.refresh_manual_inputs(job.job_id)
            self.assertEqual(repository.get_job(job.job_id).stage, WorkflowStage.FINAL_REVIEW)
            coordinator.confirm_final(job.job_id)

            restored = repository.get_job(job.job_id)
            self.assertEqual(restored.stage, WorkflowStage.COMPLETED)
            self.assertEqual(Path(restored.print_folder), settings.working_root / "Kristabell утро 25.09")
            self.assertFalse((settings.working_root / "jobs").exists())
            self.assertEqual(set(restored.confirmations), {"pdf", "articles", "final"})
            self.assertTrue((root / "prints" / "Store").is_dir())
            self.assertTrue((root / "layouts" / "Store" / "layout.pdf").is_file())

    def test_delivery_folder_name_replaces_only_invalid_path_characters(self):
        from rex_workspace.workflow_service import _safe_name

        self.assertEqual(_safe_name('Kristabell: утро/25.09?'), "Kristabell_ утро_25.09_")
        self.assertEqual(_safe_name('  .  '), "Поставка")

    def test_resizer_stage_only_exists_when_profile_contains_resizer(self):
        from rex_workspace.pipeline_profiles import PipelineProfileStore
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
            profile = {
                "key": "resize", "title": "Resize", "nodes": (
                    ("entry", "entry", 0, 0, {}),
                    ("pdf", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": str(root / "pdf")}),
                    ("articles", "articles", 0, 0, {}),
                    ("resizer", "resizer", 0, 0, {}),
                    ("result", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": str(root / "ready")}),
                ), "edges": (("entry", "PDF", "pdf"), ("pdf", "Далее", "articles"), ("articles", "Далее", "resizer"), ("resizer", "Далее", "result")),
            }
            repository = WorkflowRepository(root / "workflow.db")
            coordinator = WorkflowCoordinator(repository, PipelineProfileStore(root / "profiles.json", (profile,)), WorkspaceSettings(str(root / "work")))
            job = coordinator.create_job(ParsedDelivery(str(pdf), "WB", "Store", (ParsedArticle("A", "M", ""),), "Готово"), profile)
            coordinator.confirm_pdf(job.job_id)
            coordinator.complete_articles(job.job_id, DeliverySearchResult(str(pdf), "Store", "WB", (ArticleSearchResult("A", "M", "", "Найден", str(image), (str(image),)),)))

            self.assertEqual(repository.get_job(job.job_id).stage, WorkflowStage.RESIZER_REVIEW)

    def test_mug_layout_is_a_persisted_checkpoint_and_its_png_continues_to_final_route(self):
        from rex_workspace.pipeline_profiles import PipelineProfileStore
        from rex_workspace.parsing import ParsedArticle, ParsedDelivery
        from rex_workspace.rexarticles_engine import ArticleSearchResult, DeliverySearchResult
        from rex_workspace.workflow import WorkflowRepository, WorkflowStage
        from rex_workspace.workflow_service import WorkflowCoordinator
        from rex_workspace.workspace_settings import WorkspaceSettings

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf = root / "Кружки лист.pdf"
            pdf.write_bytes(b"pdf")
            image = root / "A.png"
            image.write_bytes(b"image")
            profile = {
                "key": "mugs", "title": "Кружки", "nodes": (
                    ("entry", "entry", 0, 0, {}),
                    ("pdf", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": str(root / "pdf")}),
                    ("articles", "articles", 0, 0, {}),
                    ("mugs", "mug_layout", 0, 0, {}),
                    ("result", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": str(root / "ready")}),
                ), "edges": (
                    ("entry", "PDF", "pdf"), ("pdf", "Далее", "articles"),
                    ("articles", "Далее", "mugs"), ("mugs", "Далее", "result"),
                ),
            }
            repository = WorkflowRepository(root / "workflow.db")
            coordinator = WorkflowCoordinator(
                repository, PipelineProfileStore(root / "profiles.json", (profile,)),
                WorkspaceSettings(str(root / "work")),
            )
            parsed = ParsedDelivery(str(pdf), "WB", "Store", (ParsedArticle("A", "M", ""),), "Готово")
            job = coordinator.create_job(parsed, profile)
            coordinator.confirm_pdf(job.job_id)
            search = DeliverySearchResult(
                str(pdf), "Store", "WB",
                (ArticleSearchResult("A", "M", "", "Найден", str(image), (str(image),)),),
            )
            coordinator.complete_articles(job.job_id, search)

            self.assertEqual(repository.get_job(job.job_id).stage, WorkflowStage.MUG_LAYOUT_REVIEW)
            export = coordinator.mug_layout_output(job.job_id)
            export.mkdir(parents=True)
            (export / "layout.png").write_bytes(b"png")
            coordinator.complete_mug_layout(job.job_id, export)
            self.assertEqual(repository.get_job(job.job_id).stage, WorkflowStage.FINAL_REVIEW)
            coordinator.confirm_final(job.job_id)

            restored = repository.get_job(job.job_id)
            self.assertEqual(restored.stage, WorkflowStage.COMPLETED)
            self.assertEqual(restored.mug_layout_folder, str(export))
            self.assertTrue((root / "ready" / "layout.png").is_file())

    def test_register_unknown_store_persists_rexarticles_and_profile_assignment(self):
        from rex_workspace.pipeline_profiles import PipelineProfileStore
        from rex_workspace.rexarticles_settings import load_stores
        from rex_workspace.workflow_service import register_store

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = {"key": "manual", "title": "Ручная", "nodes": [], "edges": []}
            profiles = PipelineProfileStore(root / "profiles.json", (profile,))
            stores_path = root / "stores.json"

            register_store("New Store", "Ozon", str(root / "prints"), "manual", profiles, stores_path)

            values = load_stores(stores_path)
            self.assertEqual(values["New Store"]["OZON"]["path"], str(root / "prints"))
            self.assertEqual(values["New Store"]["OZON"]["matcher"], "Simple")
            self.assertEqual(profiles.profile_for("New Store", "Ozon")["key"], "manual")

    def test_store_is_configured_only_when_profile_and_print_folder_exist(self):
        from rex_workspace.pipeline_profiles import PipelineProfileStore
        from rex_workspace.workflow_service import configured_store_profile, register_store

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = {"key": "manual", "title": "Ручная", "nodes": [], "edges": []}
            profiles = PipelineProfileStore(root / "profiles.json", (profile,))
            stores_path = root / "stores.json"
            profiles.assign("Store", "WB", "manual")
            self.assertIsNone(configured_store_profile("Store", "WB", profiles, stores_path))
            register_store("Store", "WB", str(root / "prints"), "manual", profiles, stores_path)
            self.assertEqual(configured_store_profile("Store", "WB", profiles, stores_path)["key"], "manual")

    def test_file_conflict_is_persisted_without_advancing_checkpoint(self):
        from rex_workspace.pipeline_engine import ExecutionPlan, PlannedAction
        from rex_workspace.pipeline_profiles import PipelineProfileStore
        from rex_workspace.workflow import WorkflowJob, WorkflowRepository, WorkflowStage
        from rex_workspace.workflow_service import WorkflowCoordinator
        from rex_workspace.workspace_settings import WorkspaceSettings

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prints = root / "prints"
            prints.mkdir()
            (prints / "A.png").write_bytes(b"one")
            target = root / "ready"
            target.mkdir()
            (target / "A.png").write_bytes(b"two")
            profile = {"key": "p", "title": "P", "nodes": [], "edges": []}
            repository = WorkflowRepository(root / "workflow.db")
            coordinator = WorkflowCoordinator(repository, PipelineProfileStore(root / "profiles.json", (profile,)), WorkspaceSettings(str(root)))
            job = WorkflowJob.create(str(root / "supply.pdf"), "WB", "Store", (), "p", profile)
            job.stage = WorkflowStage.FINAL_REVIEW
            job.print_folder = str(prints)
            job.execution_plan = ExecutionPlan(final_actions=[PlannedAction("final", "prints", "Локально", "Копировать", str(target), "result")]).to_dict()
            repository.save_job(job)

            with self.assertRaises(Exception):
                coordinator.confirm_final(job.job_id)

            restored = repository.get_job(job.job_id)
            self.assertEqual(restored.stage, WorkflowStage.FINAL_REVIEW)
            self.assertEqual(restored.status, "Ошибка")
            self.assertTrue(restored.error)

    def test_manual_folder_is_exclusive_until_the_other_job_completes(self):
        from rex_workspace.pipeline_engine import ExecutionPlan
        from rex_workspace.pipeline_profiles import PipelineProfileStore
        from rex_workspace.workflow import WorkflowJob, WorkflowRepository, WorkflowStage
        from rex_workspace.workflow_service import WorkflowCoordinator
        from rex_workspace.workspace_settings import WorkspaceSettings

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manual = root / "manual"
            manual.mkdir()
            (manual / "layout.pdf").write_bytes(b"layout")
            profile = {"key": "p", "title": "P", "nodes": [], "edges": []}
            repository = WorkflowRepository(root / "workflow.db")
            coordinator = WorkflowCoordinator(
                repository,
                PipelineProfileStore(root / "profiles.json", (profile,)),
                WorkspaceSettings(str(root)),
            )
            first = WorkflowJob.create(str(root / "one.pdf"), "WB", "One", (), "p", profile)
            first.stage = WorkflowStage.FINAL_REVIEW
            first.execution_plan = ExecutionPlan(manual_inputs=(str(manual),)).to_dict()
            repository.save_job(first)
            second = WorkflowJob.create(str(root / "two.pdf"), "WB", "Two", (), "p", profile)
            second.stage = WorkflowStage.MANUAL_WAIT
            second.execution_plan = ExecutionPlan(manual_inputs=(str(manual),)).to_dict()
            repository.save_job(second)

            with self.assertRaisesRegex(ValueError, "другой активной поставкой"):
                coordinator.refresh_manual_inputs(second.job_id)

    def test_manual_files_follow_only_their_own_node_destination(self):
        from rex_workspace.pipeline_engine import ExecutionPlan, PlannedAction
        from rex_workspace.pipeline_profiles import PipelineProfileStore
        from rex_workspace.workflow import WorkflowArtifact, WorkflowJob, WorkflowRepository, WorkflowStage
        from rex_workspace.workflow_service import WorkflowCoordinator
        from rex_workspace.workspace_settings import WorkspaceSettings

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            left_file = root / "left.pdf"
            right_file = root / "right.pdf"
            left_file.write_bytes(b"left")
            right_file.write_bytes(b"right")
            profile = {"key": "p", "title": "P", "nodes": [], "edges": []}
            repository = WorkflowRepository(root / "workflow.db")
            coordinator = WorkflowCoordinator(
                repository,
                PipelineProfileStore(root / "profiles.json", (profile,)),
                WorkspaceSettings(str(root)),
            )
            job = WorkflowJob.create(str(root / "supply.pdf"), "WB", "Store", (), "p", profile)
            job.stage = WorkflowStage.FINAL_REVIEW
            job.artifacts.extend((
                WorkflowArtifact("manual_layout", str(left_file), "left"),
                WorkflowArtifact("manual_layout", str(right_file), "right"),
            ))
            job.execution_plan = ExecutionPlan(final_actions=[
                PlannedAction("final", "manual_layout", "Локально", "Копировать", str(root / "left-out"), "left-out", "left"),
                PlannedAction("final", "manual_layout", "Локально", "Копировать", str(root / "right-out"), "right-out", "right"),
            ]).to_dict()
            repository.save_job(job)

            coordinator.confirm_final(job.job_id)

            self.assertTrue((root / "left-out" / "left.pdf").is_file())
            self.assertFalse((root / "left-out" / "right.pdf").exists())
            self.assertTrue((root / "right-out" / "right.pdf").is_file())

    def test_all_manual_branches_need_a_ready_file(self):
        from rex_workspace.pipeline_engine import ExecutionPlan
        from rex_workspace.pipeline_profiles import PipelineProfileStore
        from rex_workspace.workflow import WorkflowJob, WorkflowRepository, WorkflowStage
        from rex_workspace.workflow_service import WorkflowCoordinator
        from rex_workspace.workspace_settings import WorkspaceSettings

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            left = root / "left"
            right = root / "right"
            left.mkdir()
            right.mkdir()
            (left / "ready.pdf").write_bytes(b"ready")
            profile = {"key": "p", "title": "P", "nodes": [], "edges": []}
            repository = WorkflowRepository(root / "workflow.db")
            coordinator = WorkflowCoordinator(
                repository,
                PipelineProfileStore(root / "profiles.json", (profile,)),
                WorkspaceSettings(str(root)),
            )
            job = WorkflowJob.create(str(root / "supply.pdf"), "WB", "Store", (), "p", profile)
            job.stage = WorkflowStage.MANUAL_WAIT
            job.execution_plan = ExecutionPlan(
                manual_inputs=(str(left), str(right)),
                manual_sources={"left": str(left), "right": str(right)},
            ).to_dict()
            repository.save_job(job)

            refreshed = coordinator.refresh_manual_inputs(job.job_id)

            self.assertEqual(refreshed.stage, WorkflowStage.MANUAL_WAIT)

    def test_real_pdf_properties_drive_workflow_classifier(self):
        import fitz
        from rex_workspace.pipeline_profiles import PipelineProfileStore
        from rex_workspace.parsing import ParsedDelivery
        from rex_workspace.workflow import WorkflowRepository
        from rex_workspace.workflow_service import WorkflowCoordinator
        from rex_workspace.workspace_settings import WorkspaceSettings

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf = root / "orders.pdf"
            document = fitz.open()
            document.new_page(width=595, height=842).insert_text((20, 20), "orders")
            document.save(pdf)
            document.close()
            categories = (
                {"id": "orders", "name": "Заказы", "mode": "all", "rules": ({"field": "page_format", "operator": "equals", "value": "A4"},)},
            )
            profile = {
                "key": "sorting", "title": "Сортировка",
                "nodes": (
                    ("entry", "entry", 0, 0, {"periods": ({"name": "Всегда", "start": "00:00", "end": "24:00"},)}), ("classifier", "classifier", 0, 0, {"categories": categories}),
                    ("orders", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": str(root / "{period}")}),
                    ("review", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": str(root / "review")}),
                ),
                "edges": (("entry", "PDF", "classifier"), ("classifier", "orders", "orders"), ("classifier", "Не определено", "review")),
            }
            repository = WorkflowRepository(root / "workflow.db")
            coordinator = WorkflowCoordinator(repository, PipelineProfileStore(root / "profiles.json", (profile,)), WorkspaceSettings(str(root)))

            job = coordinator.create_job(ParsedDelivery(str(pdf), "WB", "Store", (), "Готово"), profile)

            self.assertEqual(job.destinations[0]["path"], str(root / "Всегда"))
            self.assertEqual(job.status, "Требует проверки")
            self.assertIn("RexArticles", job.error)

    def test_parser_problem_keeps_pdf_confirmation_blocked(self):
        from rex_workspace.pipeline_profiles import PipelineProfileStore
        from rex_workspace.parsing import ParsedDelivery
        from rex_workspace.workflow import WorkflowRepository
        from rex_workspace.workflow_service import WorkflowCoordinator
        from rex_workspace.workspace_settings import WorkspaceSettings

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = {
                "key": "p", "title": "P",
                "nodes": (("entry", "entry", 0, 0, {}), ("pdf", "folder", 0, 0, {"storage": "Локально", "action": "Копировать", "path": str(root / "pdf")})),
                "edges": (("entry", "PDF", "pdf"),),
            }
            coordinator = WorkflowCoordinator(
                WorkflowRepository(root / "workflow.db"),
                PipelineProfileStore(root / "profiles.json", (profile,)),
                WorkspaceSettings(str(root)),
            )
            parsed = ParsedDelivery(str(root / "broken.pdf"), "WB", "Store", (), "Требует проверки", "артикулы не найдены")

            job = coordinator.create_job(parsed, profile)

            self.assertEqual(job.status, "Требует проверки")
            self.assertIn("артикулы не найдены", job.error)
            job.status = "Готово"
            coordinator.repository.save_job(job)
            with self.assertRaisesRegex(ValueError, "проверки"):
                coordinator.confirm_pdf(job.job_id)


class WorkflowUiTests(unittest.TestCase):
    def test_long_queue_title_expands_instead_of_being_clipped(self):
        from rex_workspace.app import RouteQueueRow, create_application

        create_application([])
        title = "Очень длинное название поставки " * 8
        row = RouteQueueRow(title, "Store · Ozon", "Очень длинный профиль " * 3, "Требует проверки")
        try:
            self.assertTrue(row.title_label.wordWrap())
            self.assertEqual(row.title_label.toolTip(), title)
            self.assertGreater(row.minimumHeight(), 76)
        finally:
            row.close()

    def test_existing_destination_editor_can_delete_assignment(self):
        from rex_workspace.app import DestinationEditorDialog, create_application
        from rex_workspace.data import RouteDestination

        create_application([])
        dialog = DestinationEditorDialog(RouteDestination("Локально", "Копировать", "/tmp", "folder"))
        try:
            dialog._delete()
            self.assertTrue(dialog.deleted)
            self.assertEqual(dialog.result(), dialog.DialogCode.Accepted)
        finally:
            dialog.close()

    def test_legacy_destination_requires_local_folder_selection(self):
        from rex_workspace.app import DestinationEditorDialog, create_application
        from rex_workspace.data import RouteDestination

        create_application([])
        with tempfile.TemporaryDirectory() as directory:
            dialog = DestinationEditorDialog(RouteDestination("Яндекс Диск", "Копировать", "/Архив", "old"))
            try:
                self.assertEqual(dialog.path.text(), "")
                self.assertFalse(dialog.save_button.isEnabled())
                with patch("rex_workspace.app.QFileDialog.getExistingDirectory", return_value=directory):
                    dialog._browse_local_path()
                self.assertTrue(dialog.save_button.isEnabled())
                self.assertEqual(dialog.value().storage, "Локально")
                self.assertEqual(dialog.value().path, directory)
            finally:
                dialog.close()

    def test_store_setup_requires_explicit_profile_and_existing_print_folder(self):
        from rex_workspace.app import StoreSetupDialog, create_application

        create_application([])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dialog = StoreSetupDialog("Store", "WB", ({"key": "p", "title": "Profile"},))
            try:
                self.assertFalse(dialog.save_button.isEnabled())
                dialog.profile.setCurrentIndex(1)
                self.assertFalse(dialog.save_button.isEnabled())
                dialog.print_folder.setText(str(root / "missing"))
                self.assertFalse(dialog.save_button.isEnabled())
                prints = root / "prints"
                prints.mkdir()
                dialog.print_folder.setText(str(prints))
                self.assertTrue(dialog.save_button.isEnabled())
            finally:
                dialog.close()

    def test_cancelled_unknown_store_is_not_added_to_workflow(self):
        from rex_workspace.app import PIPELINE_PROFILES, StoreSetupDialog, SuppliesPage, create_application
        from rex_workspace.parsing import ParsedDelivery
        from rex_workspace.pipeline_profiles import PipelineProfileStore
        from rex_workspace.workflow import WorkflowRepository
        from rex_workspace.workflow_service import WorkflowCoordinator
        from rex_workspace.workspace_settings import WorkspaceSettings

        create_application([])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf = root / "supply.pdf"
            pdf.write_bytes(b"pdf")
            repository = WorkflowRepository(root / "workflow.db")
            profiles = PipelineProfileStore(root / "profiles.json", PIPELINE_PROFILES)
            coordinator = WorkflowCoordinator(repository, profiles, WorkspaceSettings(str(root)))
            page = SuppliesPage(None, coordinator, profiles)
            page.add_pdf_paths((str(pdf),))

            with patch.object(StoreSetupDialog, "exec", return_value=StoreSetupDialog.DialogCode.Rejected):
                page._parser_result(str(pdf.resolve()), "supplies", ParsedDelivery(str(pdf), "WB", "New Store", (), "Готово"))

            self.assertEqual(page.items, [])
            self.assertEqual(repository.jobs(), [])
            page.close()

    def test_remove_supply_deletes_workflow_and_ignores_late_parser_result(self):
        from rex_workspace.app import PIPELINE_PROFILES, SuppliesPage, create_application
        from rex_workspace.parsing import ParsedDelivery
        from rex_workspace.pipeline_profiles import PipelineProfileStore
        from rex_workspace.workflow import WorkflowJob, WorkflowRepository
        from rex_workspace.workflow_service import WorkflowCoordinator
        from rex_workspace.workspace_settings import WorkspaceSettings
        from PySide6.QtWidgets import QMessageBox

        create_application([])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf = root / "supply.pdf"
            pdf.write_bytes(b"pdf")
            repository = WorkflowRepository(root / "workflow.db")
            profiles = PipelineProfileStore(root / "profiles.json", PIPELINE_PROFILES)
            coordinator = WorkflowCoordinator(repository, profiles, WorkspaceSettings(str(root)))
            job = WorkflowJob.create(str(pdf), "WB", "Store", (), PIPELINE_PROFILES[0]["key"], dict(PIPELINE_PROFILES[0]))
            repository.save_job(job)
            page = SuppliesPage(None, coordinator, profiles)

            with patch("rex_workspace.app.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
                page.remove_current_supply()

            page._parser_result(str(pdf.resolve()), "supplies", ParsedDelivery(str(pdf), "WB", "Store", (), "Готово"))
            self.assertEqual(page.items, [])
            self.assertIsNone(repository.get_job(job.job_id))
            self.assertTrue(pdf.is_file())
            self.assertEqual(page.add_pdf_paths((str(pdf),)), 1)
            page.close()

    def test_route_blocks_show_full_folders_and_pipeline_tools(self):
        from rex_workspace.app import PIPELINE_PROFILES, SuppliesPage, create_application
        from rex_workspace.pipeline_engine import ExecutionPlan, PlannedAction
        from rex_workspace.pipeline_profiles import PipelineProfileStore
        from rex_workspace.workflow import WorkflowJob, WorkflowRepository
        from rex_workspace.workflow_service import WorkflowCoordinator
        from rex_workspace.workspace_settings import WorkspaceSettings

        create_application([])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = dict(PIPELINE_PROFILES[0])
            repository = WorkflowRepository(root / "workflow.db")
            profiles = PipelineProfileStore(root / "profiles.json", PIPELINE_PROFILES)
            coordinator = WorkflowCoordinator(repository, profiles, WorkspaceSettings(str(root)))
            long_path = str(root / ("очень-длинный-путь-" * 8))
            job = WorkflowJob.create(str(root / "supply.pdf"), "WB", "Store", (), profile["key"], profile)
            plan = ExecutionPlan(
                pdf_actions=[
                    PlannedAction("pdf", "pdf", "Локально", "Копировать", long_path, "local"),
                    PlannedAction("pdf", "pdf", "Требует настройки", "Копировать", "", "legacy"),
                ],
                requires_articles=True,
                requires_resizer=True,
            )
            job.execution_plan = plan.to_dict()
            job.destinations = list(job.execution_plan["pdf_actions"])
            job.status = "Готово"
            repository.save_job(job)
            page = SuppliesPage(None, coordinator, profiles)

            self.assertEqual(page.destination_list.count(), 4)
            self.assertEqual([block.title for block in page.destination_list.stage_blocks], ["RexArticles", "RexResizer"])
            self.assertEqual(len(page.destination_list.folder_blocks), 2)
            self.assertTrue(page.destination_list.folder_blocks[0].path_label.wordWrap())
            self.assertEqual(page.destination_list.folder_blocks[0].path_label.text(), long_path)
            self.assertTrue(all(block.edit_button.isVisibleTo(block) for block in page.destination_list.folder_blocks))
            page.close()

    def test_manual_route_edit_is_persisted_before_confirmation(self):
        from rex_workspace.app import MainWindow, PIPELINE_PROFILES, create_application
        from rex_workspace.data import RouteDestination
        from rex_workspace.pipeline_engine import ExecutionPlan, PlannedAction
        from rex_workspace.pipeline_profiles import PipelineProfileStore
        from rex_workspace.workflow import WorkflowJob, WorkflowRepository
        from rex_workspace.workspace_settings import WorkspaceSettings

        create_application([])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = dict(PIPELINE_PROFILES[0])
            repository = WorkflowRepository(root / "workflow.db")
            job = WorkflowJob.create(str(root / "supply.pdf"), "WB", "Store", (), profile["key"], profile)
            job.status = "Готово"
            job.execution_plan = ExecutionPlan(
                pdf_actions=[PlannedAction("pdf", "pdf", "Локально", "Копировать", str(root / "old"), "pdf")],
                requires_articles=True,
            ).to_dict()
            job.destinations = list(job.execution_plan["pdf_actions"])
            repository.save_job(job)
            window = MainWindow(
                workflow_repository=repository,
                workspace_settings=WorkspaceSettings(str(root)),
                profile_store=PipelineProfileStore(root / "profiles.json", PIPELINE_PROFILES),
            )
            try:
                supplies = window.pages.widget(0)
                supplies.edit_destination(0, RouteDestination("Локально", "Копировать", str(root / "new"), "manual"))
                restored = repository.get_job(job.job_id)
                self.assertEqual(ExecutionPlan.from_dict(restored.execution_plan).pdf_actions[0].path, str(root / "new"))
            finally:
                window.close()

    def test_main_window_loads_pdf_review_queue_from_repository(self):
        from rex_workspace.app import MainWindow, PIPELINE_PROFILES, create_application
        from rex_workspace.pipeline_profiles import PipelineProfileStore
        from rex_workspace.workflow import WorkflowJob, WorkflowRepository
        from rex_workspace.workspace_settings import WorkspaceSettings

        create_application([])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repository = WorkflowRepository(root / "workflow.db")
            profile = dict(PIPELINE_PROFILES[0])
            job = WorkflowJob.create(str(root / "supply.pdf"), "WB", "Store", (), profile["key"], profile)
            job.destinations = [{"storage": "Локально", "action": "Копировать", "path": str(root / "pdf"), "node_key": "pdf", "stage": "pdf", "artifact_kind": "pdf"}]
            job.status = "Готово"
            repository.save_job(job)
            window = MainWindow(
                workflow_repository=repository,
                workspace_settings=WorkspaceSettings(str(root)),
                profile_store=PipelineProfileStore(root / "profiles.json", PIPELINE_PROFILES),
            )
            try:
                supplies = window.pages.widget(0)
                self.assertEqual(len(supplies.items), 1)
                self.assertEqual(supplies.items[0].workflow_id, job.job_id)
            finally:
                window.close()

    def test_main_window_loads_final_review_queue_from_repository(self):
        from rex_workspace.app import MainWindow, PIPELINE_PROFILES, create_application
        from rex_workspace.pipeline_engine import ExecutionPlan, PlannedAction
        from rex_workspace.pipeline_profiles import PipelineProfileStore
        from rex_workspace.workflow import WorkflowJob, WorkflowRepository, WorkflowStage
        from rex_workspace.workspace_settings import WorkspaceSettings

        create_application([])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prints = root / "Никита озон сорт лист 16.10"
            prints.mkdir()
            repository = WorkflowRepository(root / "workflow.db")
            profile = dict(PIPELINE_PROFILES[0])
            job = WorkflowJob.create(str(root / "supply.pdf"), "Ozon", "Никита", (), profile["key"], profile)
            job.stage = WorkflowStage.FINAL_REVIEW
            job.print_folder = str(prints)
            job.execution_plan = ExecutionPlan(final_actions=[
                PlannedAction("final", "prints", "Локально", "Копировать", str(root / "ready"), "ready"),
            ]).to_dict()
            repository.save_job(job)

            window = MainWindow(
                workflow_repository=repository,
                workspace_settings=WorkspaceSettings(str(root)),
                profile_store=PipelineProfileStore(root / "profiles.json", PIPELINE_PROFILES),
            )
            try:
                final_page = window.pages.widget(3)
                self.assertEqual(len(final_page.items), 1)
                self.assertEqual(final_page.items[0].workflow_id, job.job_id)
                self.assertEqual(final_page.items[0].source_path, str(prints))
            finally:
                window.close()

    def test_stage_pages_only_load_their_persisted_jobs(self):
        from rex_workspace.app import MainWindow, PIPELINE_PROFILES, create_application
        from rex_workspace.pipeline_profiles import PipelineProfileStore
        from rex_workspace.workflow import WorkflowArtifact, WorkflowJob, WorkflowRepository, WorkflowStage
        from rex_workspace.workspace_settings import WorkspaceSettings

        create_application([])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repository = WorkflowRepository(root / "workflow.db")
            profile = dict(PIPELINE_PROFILES[0])
            articles = WorkflowJob.create(str(root / "a.pdf"), "WB", "Articles", (("A", "M", ""),), profile["key"], profile)
            articles.stage = WorkflowStage.ARTICLES_REVIEW
            repository.save_job(articles)
            prints = root / "prints"
            prints.mkdir()
            resizer = WorkflowJob.create(str(root / "r.pdf"), "WB", "Resize", (), profile["key"], profile)
            resizer.stage = WorkflowStage.RESIZER_REVIEW
            resizer.print_folder = str(prints)
            resizer.artifacts.append(WorkflowArtifact("prints", str(prints), "articles"))
            repository.save_job(resizer)
            window = MainWindow(
                workflow_repository=repository,
                workspace_settings=WorkspaceSettings(str(root)),
                profile_store=PipelineProfileStore(root / "profiles.json", PIPELINE_PROFILES),
            )
            try:
                self.assertEqual(len(window.pages.widget(1).parsed_deliveries), 1)
                self.assertEqual(set(window.pages.widget(2).workflow_jobs), {resizer.job_id})
            finally:
                window.close()

    def test_pipeline_save_persists_canvas_changes(self):
        from rex_workspace.app import PIPELINE_PROFILES, PipelineLayoutPage, create_application
        from rex_workspace.pipeline_profiles import PipelineProfileStore

        create_application([])
        with tempfile.TemporaryDirectory() as directory:
            store = PipelineProfileStore(Path(directory) / "profiles.json", ({"key": "base", "title": "Базовый", "assignments": (), "nodes": (("entry", "entry", 0, 0, {}),), "edges": ()},))
            page = PipelineLayoutPage(store)
            page.create_empty_profile("Новый")
            with patch("rex_workspace.app.QMessageBox.information"):
                page.save_profiles()
            self.assertTrue(any(item.get("title") == "Новый" for item in PipelineProfileStore(store.path).profiles()))
            page.close()

    def test_unsupported_resizer_files_do_not_block_workflow_confirmation(self):
        from rex_workspace.app import MainWindow, PIPELINE_PROFILES, create_application
        from rex_workspace.pipeline_profiles import PipelineProfileStore
        from rex_workspace.workflow import WorkflowJob, WorkflowRepository, WorkflowStage
        from rex_workspace.workspace_settings import WorkspaceSettings

        create_application([])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prints = root / "prints"
            prints.mkdir()
            (prints / "layout.pdf").write_bytes(b"pdf")
            repository = WorkflowRepository(root / "workflow.db")
            profile = dict(PIPELINE_PROFILES[0])
            job = WorkflowJob.create(str(root / "supply.pdf"), "WB", "Store", (), profile["key"], profile)
            job.stage = WorkflowStage.RESIZER_REVIEW
            job.print_folder = str(prints)
            repository.save_job(job)
            window = MainWindow(
                workflow_repository=repository,
                workspace_settings=WorkspaceSettings(str(root)),
                profile_store=PipelineProfileStore(root / "profiles.json", PIPELINE_PROFILES),
            )
            try:
                resizer = window.pages.widget(2)
                with patch("rex_workspace.app.QMessageBox.warning"):
                    resizer.process()
                self.assertTrue(resizer.continue_action.isEnabled())
            finally:
                window.close()

    def test_final_page_watches_rendered_manual_input_folder(self):
        from rex_workspace.app import MainWindow, PIPELINE_PROFILES, create_application
        from rex_workspace.pipeline_engine import ExecutionPlan
        from rex_workspace.pipeline_profiles import PipelineProfileStore
        from rex_workspace.workflow import WorkflowJob, WorkflowRepository, WorkflowStage
        from rex_workspace.workspace_settings import WorkspaceSettings

        create_application([])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manual = root / "manual"
            manual.mkdir()
            repository = WorkflowRepository(root / "workflow.db")
            profile = dict(PIPELINE_PROFILES[0])
            job = WorkflowJob.create(str(root / "supply.pdf"), "WB", "Store", (), profile["key"], profile)
            job.stage = WorkflowStage.MANUAL_WAIT
            job.execution_plan = ExecutionPlan(manual_inputs=(str(manual),)).to_dict()
            repository.save_job(job)
            window = MainWindow(
                workflow_repository=repository,
                workspace_settings=WorkspaceSettings(str(root)),
                profile_store=PipelineProfileStore(root / "profiles.json", PIPELINE_PROFILES),
            )
            try:
                self.assertIn(str(manual.resolve()), window.pages.widget(3).manual_watcher.directories())
            finally:
                window.close()


if __name__ == "__main__":
    unittest.main()
