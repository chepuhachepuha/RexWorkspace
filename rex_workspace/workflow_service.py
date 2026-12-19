"""Coordinate delivery routing through explicit review stages."""

from __future__ import annotations

import re
from dataclasses import asdict, replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from .directions import (
    DEFAULT_DIRECTION, MANUAL_LOCAL_FOLDER, PRINT_EXTENSIONS, READY_FOLDER, condition_values,
    final_directory, print_layout_directory, sheet_directory,
)
from .articles.core.logger import log_event, operation
from .file_operations import LocalRouteExecutor
from .folder_names import learn_words, suggested_name
from .mug_layout_engine import SUPPORTED_EXTENSIONS as MUG_EXTENSIONS
from .rexarticles_engine import DeliverySearchResult, collect_found_prints
from .rexarticles_settings import SETTINGS_FILE as REX_STORES_FILE, load_stores, save_stores
from .resizer.image_core import IMAGE_EXTENSIONS as RESIZER_EXTENSIONS
from .workflow import DirectionRun, ExecutionPlan, PlannedAction, WorkflowArtifact, WorkflowJob, WorkflowRepository, WorkflowStage
from .workspace_settings import WorkspaceSettings


TOOL_STAGES = {
    "resize": WorkflowStage.RESIZER_REVIEW,
    "print": WorkflowStage.PRINT_LAYOUT_REVIEW,
    "mug": WorkflowStage.MUG_LAYOUT_REVIEW,
}

ROUTE_STAGE_LABELS = {
    WorkflowStage.RESIZER_REVIEW: "RexResizer",
    WorkflowStage.MUG_LAYOUT_REVIEW: "Автораскладка кружек",
    WorkflowStage.PRINT_LAYOUT_REVIEW: "Раскладка принтов",
    WorkflowStage.MANUAL_SEND: "Передача в ручную раскладку",
    WorkflowStage.MANUAL_WAIT: "Ожидает ручную раскладку",
    WorkflowStage.FINAL_REVIEW: "Финальная обработка",
    WorkflowStage.COMPLETED: "Завершено",
}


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
            final_actions=[PlannedAction(
                "final", "prints", "Локально", "Копировать",
                str(self.settings.working_root / READY_FOLDER / DEFAULT_DIRECTION.final_folder),
                "final-destination",
            )],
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
        with operation("WORKFLOW", "Подтверждение PDF", job_id=job_id) as diagnostic:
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
            diagnostic["next_stage"] = job.stage.value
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
        """Freeze the reviewed routing and register the exact Articles files."""
        with operation("WORKFLOW", "Передача результатов Articles", job_id=job_id) as diagnostic:
            job = self._job(job_id)
            if job.stage != WorkflowStage.ARTICLES_REVIEW:
                raise ValueError("Поставка не находится на этапе RexArticles")
            positions = job.articles_state.get("positions", [])
            if not positions or any(
                value.get("status") != "Найден" or not value.get("copied_file")
                or not Path(value["copied_file"]).is_file() for value in positions
            ):
                raise ValueError("Не все принты успешно скопированы")
            if not folder:
                raise ValueError("Папка найденных принтов отсутствует")
            root = Path(folder).resolve()
            if not root.is_dir() or any(Path(value["copied_file"]).resolve().parent != root for value in positions):
                raise ValueError("Проверьте папку найденных принтов")
            job.destination_folder_name = self.destination_folder_name(job)
            job.print_folder = str(folder)
            runs = self.direction_preview(job)
            if not runs or any(run.error for run in runs):
                raise ValueError(next((run.error for run in runs if run.error), "Маршрут поставки не рассчитан"))
            job.artifacts = [value for value in job.artifacts if value.kind != "prints"]
            job.artifacts.append(WorkflowArtifact("prints", str(folder), "articles"))
            if any(rule.enabled for rule in self.settings.directions):
                for run in runs:
                    fingerprint = "\n".join(f"{path}\0{self._snapshot_file(Path(path))}" for path in run.files)
                    revision = sha256(fingerprint.encode()).hexdigest()[:16]
                    directory = self.tool_directory(job, run, WorkflowStage.ARTICLES_REVIEW) / revision
                    destinations = self._deliver_files(job, run, str(directory), WorkflowStage.ARTICLES_REVIEW)
                    run.file_categories = {
                        destination: run.file_categories[source]
                        for source, destination in zip(run.files, destinations, strict=True)
                        if source in run.file_categories
                    }
                    run.file_photos = {
                        destination: run.file_photos[source]
                        for source, destination in zip(run.files, destinations, strict=True)
                        if source in run.file_photos
                    }
                    run.files = destinations
                job.direction_runs = runs
                job.stage = WorkflowStage.ROUTING
            else:
                plan = ExecutionPlan.from_dict(job.execution_plan)
                plan.final_actions = [PlannedAction(
                    "final", "prints", "Локально", "Копировать", runs[0].final_path, "final-destination",
                )]
                job.execution_plan = plan.to_dict()
                job.stage = WorkflowStage.FINAL_REVIEW
            job.status = "Ожидает проверки"
            job.error = ""
            job.confirmations["articles"] = datetime.now(timezone.utc).isoformat()
            self.repository.save_job(job)
            diagnostic.update(next_stage=job.stage.value, directions=len(runs), positions=len(positions))
            return job

    def destination_folder_name(self, job: WorkflowJob) -> str:
        if job.destination_folder_name:
            return job.destination_folder_name
        if job.direction_runs:
            return Path(job.direction_runs[0].final_path).name
        if job.stage in {WorkflowStage.FINAL_REVIEW, WorkflowStage.COMPLETED}:
            actions = ExecutionPlan.from_dict(job.execution_plan).final_actions
            if actions:
                return Path(actions[0].path).name
        return suggested_name(
            job.file_name, pdf=not job.articles_state.get("trigu_number"),
            corrections=self.repository.folder_word_corrections(),
        )

    def rename_destination_folder(self, job_id: str, name: str) -> None:
        job = self._job(job_id)
        if job.stage not in {WorkflowStage.PDF_REVIEW, WorkflowStage.ARTICLES_REVIEW}:
            raise ValueError("Маршрут поставки уже подтверждён")
        name = " ".join(name.split()).strip()
        if (not name or name.startswith(".") or name.endswith(".") or len(name.encode()) > 150
                or not re.fullmatch(r'[ -~]+', name) or re.search(r'[\\/:*?"<>|]', name)):
            raise ValueError("Укажите имя папки латиницей, до 150 символов и без недопустимых знаков")
        corrections = learn_words(
            job.file_name, name, pdf=not job.articles_state.get("trigu_number"),
            corrections=self.repository.folder_word_corrections(),
        )
        job.destination_folder_name = name
        self.repository.save_job(job, word_corrections=corrections)

    def _reserved_destinations(self, job_id: str) -> set[str]:
        paths = set()
        for job in self.repository.jobs(WorkflowStage.ROUTING, WorkflowStage.FINAL_REVIEW):
            if job.job_id == job_id:
                continue
            for run in job.direction_runs:
                paths.update(path for path in (run.final_path, run.manual_inbox, run.manual_outbox) if path)
            if job.stage == WorkflowStage.FINAL_REVIEW:
                paths.update(action.path for action in ExecutionPlan.from_dict(job.execution_plan).final_actions)
        return {str(Path(path).resolve()).casefold() for path in paths}

    def direction_preview(self, job: WorkflowJob) -> list[DirectionRun]:
        if job.direction_runs:
            return job.direction_runs
        root = self.settings.working_root.resolve()
        positions = job.articles_state.get("positions") or [{} for _ in job.articles]
        shop = job.articles_state.get("trigu_shop") or job.store
        marketplace = job.articles_state.get("trigu_marketplace") or job.marketplace
        groups = {}
        final_review = job.stage == WorkflowStage.FINAL_REVIEW
        rules = (() if final_review else tuple(rule for rule in self.settings.directions if rule.enabled)) + (DEFAULT_DIRECTION,)
        # Category overrides apply to individual items before the exact store row.
        # Older, potentially broad rules still handle all other supplies.
        rules = sorted(rules, key=lambda rule: (
            not condition_values(rule.category), not rule.shop_pairs,
        ))
        rules = [rule for rule in rules if condition_values(rule.category) or rule.except_categories
                 or rule.matches("", shop, marketplace)]
        for position in positions:
            category = position.get("category") or ""
            rule = next(rule for rule in rules if rule.matches(category, shop, marketplace))
            groups.setdefault(rule.key, []).append(position)
        runs = []
        folder_name = self.destination_folder_name(job)
        reserved = self._reserved_destinations(job.job_id) if groups and not final_review else set()
        used = set()
        for rule in rules:
            if rule.key not in groups:
                continue
            group = groups[rule.key]
            stages = [TOOL_STAGES[step] for step in rule.processing_stages if step in TOOL_STAGES]
            if not rule.direct_sheets:
                stages.append(WorkflowStage.FINAL_REVIEW)
            run = DirectionRun(
                rule.key, rule.name,
                sorted({item.get("category") or "Категория не указана" for item in group}, key=str.casefold),
                len(group), [stage.value for stage in stages], str(root), "",
                loose_files=rule.loose_files and not rule.direct_sheets,
                files=[item["copied_file"] for item in group if item.get("copied_file")],
                file_categories={
                    item["copied_file"]: item["category"]
                    for item in group if item.get("copied_file") and item.get("category")
                },
                file_photos={
                    item["copied_file"]: item["photo_url"]
                    for item in group
                    if rule.resize and item.get("copied_file") and item.get("photo_url")
                },
            )
            try:
                if final_review:
                    plan = ExecutionPlan.from_dict(job.execution_plan)
                    run.final_path = next((action.path for action in plan.final_actions if action.artifact_kind == "prints"), "")
                else:
                    effective_rule = replace(rule, final_folder=rule.final_folder_for(shop, marketplace), shop_destinations=())
                    effective_rule.validate(root)
                    directory = sheet_directory if rule.direct_sheets else final_directory
                    base = directory(root, effective_rule.final_folder)
                    if rule.direct_sheets or run.loose_files:
                        run.final_path = str(base)
                    else:
                        candidate = base / folder_name
                        suffix = 1
                        while True:
                            key = str(candidate.resolve()).casefold()
                            occupied = key in reserved or candidate.exists() or candidate.is_symlink()
                            if not occupied and key not in used:
                                break
                            suffix += 1
                            identifier = f" [{job.job_id[:8]}]" if occupied else ""
                            counter = f" ({suffix})" if not occupied or suffix > 2 else ""
                            candidate = base / (folder_name + identifier + counter)
                        used.add(key)
                        run.final_path = str(candidate)
                for stage, supported in (
                    (WorkflowStage.RESIZER_REVIEW, RESIZER_EXTENSIONS), (WorkflowStage.MUG_LAYOUT_REVIEW, MUG_EXTENSIONS),
                    (WorkflowStage.PRINT_LAYOUT_REVIEW, PRINT_EXTENSIONS),
                ):
                    if stage not in stages:
                        continue
                    unsupported = [Path(path).name for path in run.files if Path(path).suffix.casefold() not in supported]
                    if unsupported:
                        raise ValueError(f"{ROUTE_STAGE_LABELS[stage]} не поддерживает: {', '.join(unsupported)}")
            except (OSError, ValueError) as error:
                run.error = str(error)
            runs.append(run)
        return runs

    def directions_for(self, *stages: WorkflowStage) -> list[tuple[WorkflowJob, DirectionRun]]:
        return [
            (job, run)
            for job in self.jobs_for(WorkflowStage.ROUTING)
            for run in job.direction_runs
            if run.stage in stages
        ]

    @staticmethod
    def can_add_resize(run: DirectionRun) -> bool:
        return (
            run.stage_index == 0 and not run.tool_outputs and bool(run.files)
            and WorkflowStage.RESIZER_REVIEW.value not in run.stages
            and run.stage in (WorkflowStage.MUG_LAYOUT_REVIEW, WorkflowStage.PRINT_LAYOUT_REVIEW,
                              WorkflowStage.MANUAL_SEND, WorkflowStage.FINAL_REVIEW)
        )

    def set_optional_resize(self, job_id: str, key: str, enabled: bool) -> None:
        job = self.repository.get_job(job_id)
        run = next((r for r in job.direction_runs if r.key == key), None) if job else None
        if not run or job.stage != WorkflowStage.ROUTING or run.stage_index or run.tool_outputs:
            raise ValueError("Направление уже обработано или недоступно.")
        if enabled:
            if not self.can_add_resize(run):
                raise ValueError("Нельзя добавить ресайз на этом этапе.")
            for path in run.files:
                if Path(path).suffix.casefold() not in RESIZER_EXTENSIONS or not self._checked_path(run, path).is_file():
                    raise ValueError(f"Файл недоступен для ресайза: {Path(path).name}")
            run.stages.insert(0, WorkflowStage.RESIZER_REVIEW.value)
        else:
            if not run.optional_resize or run.stage != WorkflowStage.RESIZER_REVIEW:
                raise ValueError("Ресайз обязателен для этого направления.")
            run.stages.pop(0)
        run.optional_resize = enabled
        run.error = ""
        self.repository.save_job(job)

    @staticmethod
    def _print_directory(job: WorkflowJob, run: DirectionRun) -> Path:
        # Revalidate the frozen route, even if settings changed after Articles.
        root = Path(run.root)
        ready = root / READY_FOLDER
        target = Path(run.final_path)
        if target.is_relative_to(ready):
            return sheet_directory(root, str(target.relative_to(ready)))
        # Previously confirmed runs used the workspace-level marketplace folder.
        marketplace = job.articles_state.get("trigu_marketplace")
        if not marketplace and job.articles_state.get("trigu_number"):
            marketplace = job.marketplace
        return print_layout_directory(root, marketplace or "")

    def tool_directory(self, job: WorkflowJob, run: DirectionRun, stage: WorkflowStage) -> Path:
        if stage == WorkflowStage.PRINT_LAYOUT_REVIEW and WorkflowStage.FINAL_REVIEW.value not in run.stages:
            target = self._print_directory(job, run)
            if run.stage != stage or target != Path(run.final_path):
                raise ValueError("Проверьте маршрут раскладки принтов")
            return target
        path = Path(run.root) / ".rex-workflow" / job.job_id / run.key / stage.value
        return self._checked_path(run, path)

    @staticmethod
    def _checked_path(run: DirectionRun, path: str | Path) -> Path:
        target = Path(path)
        root = Path(run.root)
        if not target.is_absolute() or target.resolve() == root or not target.resolve().is_relative_to(root):
            raise ValueError(f"Папка находится за пределами рабочего каталога: {target}")
        return target

    def _direction(self, job_id: str, key: str, stage: WorkflowStage) -> tuple[WorkflowJob, DirectionRun]:
        job = self._job(job_id)
        for run in job.direction_runs:
            if run.key == key and run.stage == stage:
                return job, run
        raise ValueError("Направление уже перешло на другой этап")

    @staticmethod
    def _snapshot_file(path: Path) -> str:
        stat = path.stat()
        return f"{stat.st_size}:{stat.st_mtime_ns}"

    def outputs_ready(self, run: DirectionRun) -> bool:
        try:
            return bool(run.tool_outputs) and all(
                self._checked_path(run, path).is_file()
                and self._snapshot_file(Path(path)) == signature
                for path, signature in run.tool_outputs.items()
            )
        except (OSError, ValueError):
            return False

    def clear_tool_outputs(self, job_id: str, key: str, stage: WorkflowStage) -> None:
        job, run = self._direction(job_id, key, stage)
        if run.tool_outputs or run.error:
            run.tool_outputs.clear()
            run.error = ""
            self.repository.save_job(job)

    def record_tool_outputs(self, job_id: str, key: str, stage: WorkflowStage, files) -> None:
        job, run = self._direction(job_id, key, stage)
        directory = self.tool_directory(job, run, stage).resolve()
        paths = {self._checked_path(run, path).resolve() for path in files}
        if not paths or (stage == WorkflowStage.RESIZER_REVIEW and len(paths) != len(run.files)) or any(
            not path.is_file() or not path.is_relative_to(directory)
            or (stage == WorkflowStage.PRINT_LAYOUT_REVIEW and path.parent != directory)
            for path in paths
        ):
            raise ValueError("Проверьте файлы результата: обработка завершена не полностью")
        run.tool_outputs = {str(path): self._snapshot_file(path) for path in sorted(paths)}
        run.error = ""
        self.repository.save_job(job)

    def record_tool_error(self, job_id: str, key: str, stage: WorkflowStage, error: Exception) -> None:
        job, run = self._direction(job_id, key, stage)
        run.tool_outputs.clear()
        self._direction_error(job, run, error)

    def confirm_tool(self, job_id: str, key: str, stage: WorkflowStage) -> None:
        with operation("WORKFLOW", "Подтверждение результата обработки", job_id=job_id, direction=key, stage=getattr(stage, "value", stage)):
            job, run = self._direction(job_id, key, stage)
            if not self.outputs_ready(run):
                raise ValueError("Обработайте и проверьте все файлы направления")
            run.files = list(run.tool_outputs)
            if stage == WorkflowStage.RESIZER_REVIEW:
                run.file_photos.clear()
            self._advance(job, run)

    def manual_results(self, run: DirectionRun) -> list[str]:
        directory = self._checked_path(run, run.manual_outbox)
        resolved = directory.resolve()
        return [
            str(path) for path in sorted(directory.rglob("*"))
            if path.is_file() and not path.is_symlink()
            and path.resolve().is_relative_to(resolved)
            and not any(part.startswith(".") for part in path.relative_to(directory).parts)
        ]

    def confirm_manual(self, job_id: str, key: str, stage: WorkflowStage, reviewed_files=()) -> None:
        with operation("WORKFLOW", "Подтверждение ручной обработки", job_id=job_id, direction=key, stage=getattr(stage, "value", stage)):
            job, run = self._direction(job_id, key, stage)
            try:
                if stage == WorkflowStage.MANUAL_SEND:
                    self._checked_path(run, run.manual_outbox).mkdir(parents=True, exist_ok=True)
                    self._deliver_files(job, run, run.manual_inbox)
                elif stage == WorkflowStage.MANUAL_WAIT:
                    files = self.manual_results(run)
                    if not files or list(reviewed_files) != files:
                        raise ValueError(f"Проверьте список готовых файлов: {run.manual_outbox}")
                    run.files = files
                else:
                    raise ValueError("Направление не ожидает ручную раскладку")
            except Exception as error:
                self._direction_error(job, run, error)
                raise
            self._advance(job, run)

    def confirm_direction_final(self, job_id: str, key: str) -> None:
        with operation("WORKFLOW", "Финальная отправка направления", job_id=job_id, direction=key):
            job, run = self._direction(job_id, key, WorkflowStage.FINAL_REVIEW)
            try:
                source = Path(job.print_folder).resolve() if job.print_folder else None
                if source and Path(run.final_path) == source / MANUAL_LOCAL_FOLDER:
                    run_for_copy = replace(run, root=str(source))
                else:
                    run_for_copy = run
                if run.loose_files:
                    ready = Path(run.root).resolve() / READY_FOLDER
                    if ready.is_symlink() or not Path(run.final_path).resolve().is_relative_to(ready):
                        raise ValueError("Проверьте путь к папке готовых файлов")
                run.files = self._deliver_files(job, run_for_copy, run.final_path)
            except Exception as error:
                self._direction_error(job, run, error)
                raise
            self._advance(job, run)

    def _deliver_files(
        self, job: WorkflowJob, run: DirectionRun, path: str, stage: WorkflowStage | None = None,
    ) -> list[str]:
        directory = self._checked_path(run, path)
        if not run.files:
            raise ValueError("Нет файлов для отправки")
        stage = stage or run.stage
        manual_root = Path(run.manual_outbox) if run.manual_outbox and stage == WorkflowStage.FINAL_REVIEW else None
        operations = []
        loose = run.loose_files and stage == WorkflowStage.FINAL_REVIEW
        for index, source in enumerate(map(Path, run.files), 1):
            if not source.is_file():
                raise FileNotFoundError(f"Файл результата отсутствует: {source}")
            relative = source.parent.relative_to(manual_root) if manual_root and source.is_relative_to(manual_root) else Path()
            target = self._checked_path(run, directory if loose else directory / relative)
            output_name = self._loose_name(job, run, source, index) if loose else ""
            self._checked_path(run, target / (output_name or source.name))
            operations.append((source, PlannedAction(
                stage.value, "prints", "Локально", "Копировать", str(target), run.key, output_name=output_name,
            )))
        return [result.destination_path for result in LocalRouteExecutor(self.repository).execute(job.job_id, operations)]

    @staticmethod
    def _loose_name(job: WorkflowJob, run: DirectionRun, source: Path, index: int) -> str:
        # Stable names keep retries idempotent even when two supplies share a title.
        token = sha256(f"{job.job_id}/{run.key}".encode()).hexdigest()[:8]
        name = _safe_name(job.destination_folder_name)
        stem = source.stem.removeprefix(name).lstrip(" _-")
        suffix = f" [{token}-{index:03d}]{source.suffix}"
        title = f"{name} - {stem}" if stem else name
        return title.encode()[:255 - len(suffix.encode())].decode(errors="ignore").rstrip() + suffix

    def _advance(self, job: WorkflowJob, run: DirectionRun) -> None:
        previous_stage = run.stage.value
        job.confirmations[f"{run.key}:{previous_stage}"] = datetime.now(timezone.utc).isoformat()
        run.stage_index += 1
        run.tool_outputs.clear()
        run.error = ""
        if all(item.stage == WorkflowStage.COMPLETED for item in job.direction_runs):
            job.stage = WorkflowStage.COMPLETED
            job.status = "Завершено"
        self.repository.save_job(job)
        log_event("WORKFLOW", "Этап направления подтверждён", job_id=job.job_id, direction=run.key,
                  previous_stage=previous_stage, next_stage=run.stage.value, files=len(run.files))

    def _direction_error(self, job: WorkflowJob, run: DirectionRun, error: Exception) -> None:
        run.error = str(error)
        self.repository.save_job(job)
        log_event("WORKFLOW", "Ошибка направления", level="ERROR", job_id=job.job_id, direction=run.key,
                  stage=run.stage.value, error=error)

    def confirm_final(self, job_id: str) -> WorkflowJob:
        with operation("WORKFLOW", "Финальная отправка поставки", job_id=job_id) as diagnostic:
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
            diagnostic["next_stage"] = job.stage.value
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
