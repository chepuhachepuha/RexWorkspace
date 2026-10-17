"""Coordinator that advances persisted deliveries through manual checkpoints."""

from __future__ import annotations

import copy
import re
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import fitz

from .file_operations import LocalRouteExecutor
from .pipeline_engine import ExecutionPlan, PipelineExecutor, PlannedAction, resolve_period
from .rexarticles_engine import DeliverySearchResult, collect_found_prints
from .rexarticles_settings import SETTINGS_FILE as REX_STORES_FILE, load_stores, save_stores
from .workflow import WorkflowArtifact, WorkflowJob, WorkflowRepository, WorkflowStage
from .workspace_settings import WorkspaceSettings


MONTHS = ("Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь")


def _safe_name(value: str) -> str:
    cleaned = re.sub(r"[\\/:*?\"<>|]+", "_", str(value)).strip(" .")
    return cleaned or "Поставка"


def register_store(store: str, marketplace: str, print_folder: str, profile_key: str, profile_store, stores_path: Path = REX_STORES_FILE) -> None:
    name = str(store).strip()
    folder = str(print_folder).strip()
    if not name or name == "Не определён":
        raise ValueError("Укажите название магазина")
    if not folder:
        raise ValueError("Укажите папку принтов")
    supply_type = "OZON" if str(marketplace).casefold() == "ozon" else str(marketplace).upper()
    stores = load_stores(stores_path)
    values = stores.setdefault(name, {}).setdefault(supply_type, {})
    values.update({
        "path": folder,
        "matcher": values.get("matcher", "Simple"),
        "copy_on_override": bool(values.get("copy_on_override", False)),
        "override_path": str(values.get("override_path", "")),
        "source": "local",
        "png_only": bool(values.get("png_only", False)),
    })
    save_stores(stores, stores_path)
    profile_store.assign(name, supply_type, profile_key)


def configured_store_profile(store: str, marketplace: str, profile_store, stores_path: Path = REX_STORES_FILE) -> dict | None:
    profile = profile_store.profile_for(store, marketplace)
    if profile is None:
        return None
    supply_type = "OZON" if str(marketplace).casefold() == "ozon" else str(marketplace).upper()
    values = load_stores(stores_path).get(store, {}).get(supply_type, {})
    return profile if str(values.get("path", "")).strip() else None


def _allows_without_articles(profile: dict) -> bool:
    entry = next((node for node in profile.get("nodes", ()) if len(node) >= 5 and node[0] == "entry"), None)
    return bool(entry and isinstance(entry[4], dict) and entry[4].get("allow_without_articles"))


class WorkflowCoordinator:
    def __init__(self, repository: WorkflowRepository, profile_store, settings: WorkspaceSettings):
        self.repository = repository
        self.profile_store = profile_store
        self.settings = settings
        self.pipeline = PipelineExecutor()

    def create_job(self, parsed, profile: dict) -> WorkflowJob:
        articles = tuple((item.article, item.size, item.location) for item in parsed.articles)
        job = WorkflowJob.create(
            parsed.source_path, parsed.marketplace, parsed.store, articles,
            str(profile.get("key", "")), copy.deepcopy(profile),
        )
        context = self._context(job)
        plan = self.pipeline.plan(job.profile_snapshot, context)
        if not plan.requires_articles and not _allows_without_articles(job.profile_snapshot):
            plan.errors.append("Маршрут поставки должен проходить через RexArticles")
        job.parse_status = str(parsed.status)
        job.parse_error = str(parsed.error)
        job.execution_plan = plan.to_dict()
        job.destinations = [asdict(item) for item in plan.pdf_actions]
        job.status = (
            "Готово"
            if parsed.status == "Готово" and not plan.errors and job.destinations
            else "Требует проверки"
        )
        job.error = "; ".join([job.parse_error, *plan.errors]).strip("; ")
        self.repository.save_job(job)
        return job

    def _context(self, job: WorkflowJob) -> dict:
        now = datetime.now(timezone(timedelta(hours=3)))
        hour = now.hour
        entry = next((node for node in job.profile_snapshot.get("nodes", ()) if node[0] == "entry"), None)
        entry_config = entry[4] if entry and len(entry) > 4 else {}
        period = resolve_period(hour, now.minute, entry_config.get("periods"))
        pdf_text = ""
        page_sizes = []
        try:
            with fitz.open(job.source_path) as document:
                pdf_text = "\n".join(page.get_text() for page in document)
                page_sizes = [(page.rect.width * 25.4 / 72, page.rect.height * 25.4 / 72) for page in document]
        except Exception:
            pass
        first_width, first_height = page_sizes[0] if page_sizes else (0.0, 0.0)
        short_side, long_side = sorted((first_width, first_height))
        page_format = "A4" if 195 <= short_side <= 220 and 280 <= long_side <= 310 else "Другой"
        article_text = " ".join(" ".join(item) for item in job.articles)
        return {
            "store": job.store,
            "marketplace": job.marketplace,
            "date": now.strftime("%d.%m"),
            "month": MONTHS[now.month - 1],
            "period": period,
            "suffix": period,
            "delivery": Path(job.source_path).stem,
            "file_name": Path(job.source_path).name,
            "source_path": str(Path(job.source_path).parent),
            "extension": Path(job.source_path).suffix.casefold(),
            "text": " ".join((pdf_text, article_text)),
            "page_width_mm": round(first_width, 1),
            "page_height_mm": round(first_height, 1),
            "page_format": page_format,
            "page_sizes": page_sizes,
            "working": str(self.settings.working_root),
            "result_route": "/Результаты",
            "manual_input": str(self.settings.working_root / "Ручная работа" / _safe_name(job.store)),
            "manual_ready": str(self.settings.working_root / "Ручные раскладки" / _safe_name(job.store)),
            "tags": [],
        }

    def jobs_for(self, stage: WorkflowStage) -> list[WorkflowJob]:
        return self.repository.jobs(stage)

    def actual_destination(self, action: PlannedAction) -> str:
        return str(LocalRouteExecutor(self.repository).destination_directory(action))

    def reconfigure_job(self, job_id: str, store: str, profile: dict) -> WorkflowJob:
        job = self._job(job_id)
        if job.stage != WorkflowStage.PDF_REVIEW:
            raise ValueError("Профиль можно заменить только до отправки PDF")
        job.store = str(store)
        job.profile_key = str(profile.get("key", ""))
        job.profile_snapshot = copy.deepcopy(profile)
        plan = self.pipeline.plan(job.profile_snapshot, self._context(job))
        if not plan.requires_articles and not _allows_without_articles(job.profile_snapshot):
            plan.errors.append("Маршрут поставки должен проходить через RexArticles")
        job.execution_plan = plan.to_dict()
        job.destinations = [asdict(item) for item in plan.pdf_actions]
        job.status = (
            "Готово"
            if job.parse_status == "Готово" and not plan.errors and job.destinations
            else "Требует проверки"
        )
        job.error = "; ".join([job.parse_error, *plan.errors]).strip("; ")
        self.repository.save_job(job)
        return job

    def confirm_pdf(self, job_id: str) -> WorkflowJob:
        job = self._job(job_id)
        if job.stage != WorkflowStage.PDF_REVIEW:
            raise ValueError("Поставка уже не находится на этапе проверки PDF")
        if job.parse_status != "Готово" or job.status == "Требует проверки":
            raise ValueError("Поставка требует проверки перед отправкой PDF")
        plan = ExecutionPlan.from_dict(job.execution_plan)
        if plan.errors or not plan.pdf_actions:
            raise ValueError("Для PDF не рассчитаны корректные назначения")
        executor = LocalRouteExecutor(self.repository)
        try:
            results = executor.execute(job.job_id, [(Path(job.source_path), action) for action in plan.pdf_actions])
        except Exception as error:
            self._persist_error(job, error)
            raise
        moved = next((item for item in reversed(results) if item.action == "Переместить"), None)
        if moved:
            job.source_path = moved.destination_path
        if plan.requires_articles:
            job.stage = WorkflowStage.ARTICLES_REVIEW
            job.status = "Ожидает проверки"
        elif plan.requires_mug_layout or plan.requires_resizer or plan.manual_inputs or plan.final_actions:
            job.stage = self._stage_after_articles(plan)
            job.status = "Ожидает проверки"
        else:
            job.stage = WorkflowStage.COMPLETED
            job.status = "Завершено"
        job.error = ""
        job.confirmations["pdf"] = datetime.now(timezone.utc).isoformat()
        self.repository.save_job(job)
        return job

    def complete_articles(self, job_id: str, result: DeliverySearchResult) -> WorkflowJob:
        job = self._job(job_id)
        if job.stage != WorkflowStage.ARTICLES_REVIEW:
            raise ValueError("Поставка не находится на этапе RexArticles")
        folder = self._delivery_root(job)
        try:
            copied = collect_found_prints(result, folder)
        except Exception as error:
            self._persist_error(job, error)
            raise
        job.search_results = [asdict(item) for item in result.articles]
        job.print_folder = str(folder)
        job.artifacts.append(WorkflowArtifact("prints", str(folder), "articles"))
        plan = ExecutionPlan.from_dict(job.execution_plan)
        job.stage = self._stage_after_articles(plan)
        job.status = "Ожидает проверки"
        job.error = ""
        job.confirmations["articles"] = datetime.now(timezone.utc).isoformat()
        self.repository.save_job(job)
        return job

    @staticmethod
    def _stage_after_articles(plan: ExecutionPlan) -> WorkflowStage:
        if plan.requires_mug_layout:
            return WorkflowStage.MUG_LAYOUT_REVIEW
        if plan.requires_resizer:
            return WorkflowStage.RESIZER_REVIEW
        if plan.manual_inputs:
            return WorkflowStage.MANUAL_WAIT
        return WorkflowStage.FINAL_REVIEW

    def mug_layout_output(self, job_id: str) -> Path:
        """Return the isolated export directory for a mug-layout workflow job."""
        return self._delivery_root(self._job(job_id)) / "Автораскладка"

    def complete_mug_layout(self, job_id: str, output_folder: Path | str) -> WorkflowJob:
        job = self._job(job_id)
        if job.stage != WorkflowStage.MUG_LAYOUT_REVIEW:
            raise ValueError("Поставка не находится на этапе автораскладки кружек")
        output = Path(output_folder)
        png_files = sorted(path for path in output.rglob("*.png") if path.is_file()) if output.is_dir() else []
        if not png_files:
            raise ValueError("В папке автораскладки не найдены готовые PNG")
        job.mug_layout_folder = str(output)
        job.artifacts = [item for item in job.artifacts if item.kind != "mug_layout"]
        job.artifacts.append(WorkflowArtifact("mug_layout", str(output), "mug_layout"))
        plan = ExecutionPlan.from_dict(job.execution_plan)
        if plan.requires_resizer:
            job.stage = WorkflowStage.RESIZER_REVIEW
        elif plan.manual_inputs:
            job.stage = WorkflowStage.MANUAL_WAIT
        else:
            job.stage = WorkflowStage.FINAL_REVIEW
        job.status = "Ожидает проверки"
        job.error = ""
        job.confirmations["mug_layout"] = datetime.now(timezone.utc).isoformat()
        self.repository.save_job(job)
        return job

    def complete_resize(self, job_id: str, output_folder: Path | str) -> WorkflowJob:
        job = self._job(job_id)
        if job.stage != WorkflowStage.RESIZER_REVIEW:
            raise ValueError("Поставка не находится на этапе RexResizer")
        output = Path(output_folder)
        if not output.is_dir():
            raise ValueError("Папка результатов RexResizer не найдена")
        job.resize_folder = str(output)
        job.artifacts.append(WorkflowArtifact("resized", str(output), "resizer"))
        plan = ExecutionPlan.from_dict(job.execution_plan)
        job.stage = WorkflowStage.MANUAL_WAIT if plan.manual_inputs else WorkflowStage.FINAL_REVIEW
        job.status = "Ожидает проверки"
        job.confirmations["resizer"] = datetime.now(timezone.utc).isoformat()
        self.repository.save_job(job)
        return job

    def refresh_manual_inputs(self, job_id: str) -> WorkflowJob:
        job = self._job(job_id)
        plan = ExecutionPlan.from_dict(job.execution_plan)
        manual_sources = plan.manual_sources or {
            f"manual-{index}": value for index, value in enumerate(plan.manual_inputs)
        }
        raw_paths = {node_key: Path(value).expanduser() for node_key, value in manual_sources.items()}
        if any(not path.is_absolute() for path in raw_paths.values()):
            error = ValueError("Путь ручной работы должен быть абсолютным")
            self._persist_error(job, error)
            raise error
        paths = {node_key: path.resolve() for node_key, path in raw_paths.items()}
        other_paths = {
            Path(value).expanduser().resolve()
            for other in self.repository.active_jobs() if other.job_id != job.job_id
            for value in ExecutionPlan.from_dict(other.execution_plan).manual_inputs
        }
        if any(path in other_paths for path in paths.values()):
            error = ValueError("Папка ручной работы используется другой активной поставкой")
            self._persist_error(job, error)
            raise error
        for path in paths.values():
            path.mkdir(parents=True, exist_ok=True)
        files = [
            (node_key, candidate)
            for node_key, path in paths.items() if path.is_dir()
            for candidate in sorted(path.rglob("*")) if candidate.is_file()
        ]
        job.artifacts = [item for item in job.artifacts if item.kind != "manual_layout"]
        job.artifacts.extend(WorkflowArtifact("manual_layout", str(path), node_key) for node_key, path in files)
        job.manual_folder = str(next(iter(paths.values()))) if paths else ""
        ready_nodes = {node_key for node_key, _path in files}
        if manual_sources and set(manual_sources).issubset(ready_nodes):
            job.stage = WorkflowStage.FINAL_REVIEW
            job.status = "Ожидает проверки"
        self.repository.save_job(job)
        return job

    def confirm_final(self, job_id: str) -> WorkflowJob:
        job = self._job(job_id)
        if job.stage != WorkflowStage.FINAL_REVIEW:
            raise ValueError("Поставка не готова к финальной обработке")
        plan = ExecutionPlan.from_dict(job.execution_plan)
        manual_nodes = set(plan.manual_sources)
        available_manual_nodes = {item.source_node for item in job.artifacts if item.kind == "manual_layout"}
        if manual_nodes - available_manual_nodes:
            error = ValueError("Не для всех веток ручной работы найдены готовые файлы")
            self._persist_error(job, error)
            raise error
        sources = {
            "prints": [Path(job.print_folder)] if job.print_folder else [],
            "resized": [Path(job.resize_folder)] if job.resize_folder else [],
            "mug_layout": [Path(job.mug_layout_folder)] if job.mug_layout_folder else [],
        }
        operations = []
        for action in plan.final_actions:
            if action.artifact_kind == "manual_layout":
                action_sources = [
                    Path(item.path) for item in job.artifacts
                    if item.kind == "manual_layout" and (not action.source_node or item.source_node == action.source_node)
                ]
            else:
                action_sources = sources.get(action.artifact_kind, ())
            operations.extend((source, action) for source in action_sources)
        if not operations:
            error = ValueError("Для итоговых результатов не рассчитаны назначения")
            self._persist_error(job, error)
            raise error
        try:
            LocalRouteExecutor(self.repository).execute(job.job_id, operations)
        except Exception as error:
            self._persist_error(job, error)
            raise
        job.stage = WorkflowStage.COMPLETED
        job.status = "Завершено"
        job.error = ""
        job.confirmations["final"] = datetime.now(timezone.utc).isoformat()
        self.repository.save_job(job)
        return job

    def _delivery_root(self, job: WorkflowJob) -> Path:
        if job.print_folder:
            saved = Path(job.print_folder).expanduser()
            if saved.name == "Принты" and saved.parent.parent.name == "jobs":
                return saved.parent
            return saved
        value = self.settings.working_root / _safe_name(Path(job.file_name).stem)
        value.mkdir(parents=True, exist_ok=True)
        return value

    def _job(self, job_id: str) -> WorkflowJob:
        job = self.repository.get_job(job_id)
        if job is None:
            raise KeyError(job_id)
        return job

    def _persist_error(self, job: WorkflowJob, error: Exception) -> None:
        job.status = "Ошибка"
        job.error = str(error)
        self.repository.save_job(job)
