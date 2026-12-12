"""Coordinator for the fixed PDF -> RexArticles -> final-review workflow."""

from __future__ import annotations

import re
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from .file_operations import LocalRouteExecutor
from .rexarticles_engine import DeliverySearchResult, collect_found_prints
from .rexarticles_settings import SETTINGS_FILE as REX_STORES_FILE, load_stores, save_stores
from .workflow import ExecutionPlan, PlannedAction, WorkflowArtifact, WorkflowJob, WorkflowRepository, WorkflowStage
from .workspace_settings import WorkspaceSettings


def _safe_name(value: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", str(value)).strip(" .")
    return cleaned or "Поставка"


def register_store(store: str, marketplace: str, print_folder: str, stores_path: Path = REX_STORES_FILE) -> None:
    """Save the RexArticles folder for a store without assigning a workflow profile."""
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


def store_is_configured(store: str, marketplace: str, stores_path: Path = REX_STORES_FILE) -> bool:
    supply_type = "OZON" if str(marketplace).casefold() == "ozon" else str(marketplace).upper()
    return bool(str(load_stores(stores_path).get(store, {}).get(supply_type, {}).get("path", "")).strip())


class WorkflowCoordinator:
    def __init__(self, repository: WorkflowRepository, settings: WorkspaceSettings):
        self.repository = repository
        self.settings = settings

    def create_job(self, parsed) -> WorkflowJob:
        articles = tuple((item.article, item.size, item.location) for item in parsed.articles)
        job = WorkflowJob.create(parsed.source_path, parsed.marketplace, parsed.store, articles)
        plan = ExecutionPlan(
            pdf_actions=[PlannedAction("pdf", "pdf", "Локально", "Копировать", str(self.settings.working_root / "Поставки"), "pdf-destination")],
            final_actions=[PlannedAction("final", "prints", "Локально", "Копировать", str(self.settings.working_root / "Готовые"), "final-destination")],
        )
        job.parse_status = str(parsed.status)
        job.parse_error = str(parsed.error)
        job.execution_plan = plan.to_dict()
        job.destinations = [asdict(item) for item in plan.pdf_actions]
        job.status = "Готово" if parsed.status == "Готово" else "Требует проверки"
        job.error = job.parse_error
        self.repository.save_job(job)
        return job

    def jobs_for(self, stage: WorkflowStage) -> list[WorkflowJob]:
        return self.repository.jobs(stage)

    def actual_destination(self, action: PlannedAction) -> str:
        return str(LocalRouteExecutor(self.repository).destination_directory(action))

    def reconfigure_store(self, job_id: str, store: str) -> WorkflowJob:
        job = self._job(job_id)
        if job.stage != WorkflowStage.PDF_REVIEW:
            raise ValueError("Магазин можно изменить только до отправки PDF")
        job.store = str(store)
        self.repository.save_job(job)
        return job

    def confirm_pdf(self, job_id: str) -> WorkflowJob:
        job = self._job(job_id)
        if job.stage != WorkflowStage.PDF_REVIEW:
            raise ValueError("Поставка уже не находится на этапе проверки PDF")
        if job.parse_status != "Готово" or job.status == "Требует проверки":
            raise ValueError("Поставка требует проверки перед отправкой PDF")
        plan = ExecutionPlan.from_dict(job.execution_plan)
        if not plan.pdf_actions:
            raise ValueError("Для PDF не выбрано назначение")
        try:
            results = LocalRouteExecutor(self.repository).execute(job.job_id, [(Path(job.source_path), action) for action in plan.pdf_actions])
        except Exception as error:
            self._persist_error(job, error)
            raise
        moved = next((item for item in reversed(results) if item.action == "Переместить"), None)
        if moved:
            job.source_path = moved.destination_path
        job.stage = WorkflowStage.ARTICLES_REVIEW
        job.status = "Ожидает проверки"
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
            collect_found_prints(result, folder)
        except Exception as error:
            self._persist_error(job, error)
            raise
        job.search_results = [asdict(item) for item in result.articles]
        job.print_folder = str(folder)
        job.artifacts.append(WorkflowArtifact("prints", str(folder), "articles"))
        job.stage = WorkflowStage.FINAL_REVIEW
        job.status = "Ожидает проверки"
        job.error = ""
        job.confirmations["articles"] = datetime.now(timezone.utc).isoformat()
        self.repository.save_job(job)
        return job

    def accept_articles_folder(self, job_id: str, folder: str) -> WorkflowJob:
        """Register an already assembled Articles result for final review."""
        job = self._job(job_id)
        if job.stage != WorkflowStage.ARTICLES_REVIEW:
            raise ValueError("Поставка не находится на этапе RexArticles")
        positions = job.articles_state.get("positions", [])
        if not positions or any(
            value.get("status") != "Найден" or not value.get("copied_file")
            or not Path(value["copied_file"]).is_file() for value in positions
        ):
            raise ValueError("Не все принты успешно скопированы")
        job.print_folder = str(folder)
        job.artifacts = [value for value in job.artifacts if value.kind != "prints"]
        job.artifacts.append(WorkflowArtifact("prints", str(folder), "articles"))
        job.stage = WorkflowStage.FINAL_REVIEW
        job.status = "Ожидает проверки"
        job.error = ""
        job.confirmations["articles"] = datetime.now(timezone.utc).isoformat()
        self.repository.save_job(job)
        return job

    def confirm_final(self, job_id: str) -> WorkflowJob:
        job = self._job(job_id)
        if job.stage != WorkflowStage.FINAL_REVIEW:
            raise ValueError("Поставка не готова к финальной обработке")
        plan = ExecutionPlan.from_dict(job.execution_plan)
        operations = [(Path(job.print_folder), action) for action in plan.final_actions if action.artifact_kind == "prints"] if job.print_folder else []
        if not operations:
            error = ValueError("Для итоговых результатов не выбрано назначение")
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
            return Path(job.print_folder).expanduser()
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
