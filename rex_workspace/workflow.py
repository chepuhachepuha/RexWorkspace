"""Persistent models and repository for the local delivery workflow."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path


from .app_paths import APP_DIR


DATABASE_FILE = APP_DIR / "workflow.db"


class WorkflowStage(str, Enum):
    PDF_REVIEW = "pdf_review"
    ARTICLES_REVIEW = "articles_review"
    MUG_LAYOUT_REVIEW = "mug_layout_review"
    PRINT_LAYOUT_REVIEW = "print_layout_review"
    RESIZER_REVIEW = "resizer_review"
    MANUAL_WAIT = "manual_wait"
    MANUAL_SEND = "manual_send"
    ROUTING = "routing"
    FINAL_REVIEW = "final_review"
    COMPLETED = "completed"
    ERROR = "error"


@dataclass(frozen=True)
class PlannedAction:
    stage: str
    artifact_kind: str
    storage: str
    action: str
    path: str
    node_key: str
    source_node: str = ""
    output_name: str = ""


@dataclass
class ExecutionPlan:
    """Persisted destinations for the fixed workflow; no graph or profile state."""
    pdf_actions: list[PlannedAction] = field(default_factory=list)
    final_actions: list[PlannedAction] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "pdf_actions": [asdict(item) for item in self.pdf_actions],
            "final_actions": [asdict(item) for item in self.final_actions],
        }

    @classmethod
    def from_dict(cls, value: dict) -> "ExecutionPlan":
        return cls(
            pdf_actions=[PlannedAction(**item) for item in value.get("pdf_actions", ())],
            final_actions=[PlannedAction(**item) for item in value.get("final_actions", ())],
        )


@dataclass
class WorkflowArtifact:
    kind: str
    path: str
    source_node: str = ""


@dataclass
class DirectionRun:
    key: str
    name: str
    categories: list[str]
    position_count: int
    stages: list[str]
    root: str
    final_path: str
    manual_inbox: str = ""
    manual_outbox: str = ""
    stage_index: int = 0
    files: list[str] = field(default_factory=list)
    tool_outputs: dict[str, str] = field(default_factory=dict)
    error: str = ""
    file_categories: dict[str, str] = field(default_factory=dict)
    file_photos: dict[str, str] = field(default_factory=dict)
    optional_resize: bool = False
    loose_files: bool = False

    @property
    def stage(self) -> WorkflowStage:
        return WorkflowStage(self.stages[self.stage_index]) if self.stage_index < len(self.stages) else WorkflowStage.COMPLETED


@dataclass
class WorkflowJob:
    job_id: str
    source_path: str
    file_name: str
    marketplace: str
    store: str
    articles: tuple[tuple[str, str, str], ...]
    stage: WorkflowStage = WorkflowStage.PDF_REVIEW
    status: str = "Требует проверки"
    error: str = ""
    parse_status: str = "Готово"
    parse_error: str = ""
    destinations: list[dict] = field(default_factory=list)
    artifacts: list[WorkflowArtifact] = field(default_factory=list)
    search_results: list[dict] = field(default_factory=list)
    articles_state: dict = field(default_factory=dict)
    direction_runs: list[DirectionRun] = field(default_factory=list)
    destination_folder_name: str = ""
    print_folder: str = ""
    resize_folder: str = ""
    mug_layout_folder: str = ""
    manual_folder: str = ""
    execution_plan: dict = field(default_factory=dict)
    confirmations: dict[str, str] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def create(
        cls,
        source_path: str,
        marketplace: str,
        store: str,
        articles,
    ) -> "WorkflowJob":
        now = datetime.now(timezone.utc).isoformat()
        return cls(
            job_id=uuid.uuid4().hex,
            source_path=str(source_path),
            file_name=Path(source_path).name,
            marketplace=str(marketplace),
            store=str(store),
            articles=tuple(tuple(value) for value in articles),
            artifacts=[WorkflowArtifact("pdf", str(source_path), "entry")],
            created_at=now,
            updated_at=now,
        )

    def to_dict(self) -> dict:
        value = asdict(self)
        value["stage"] = self.stage.value
        return value

    @classmethod
    def from_dict(cls, value: dict) -> "WorkflowJob":
        data = dict(value)
        data.pop("profile_key", None)
        data.pop("profile_snapshot", None)
        legacy_stage = data.get("stage", WorkflowStage.PDF_REVIEW.value)
        if legacy_stage in {"mug_layout_review", "resizer_review", "manual_wait"}:
            data["stage"] = WorkflowStage.FINAL_REVIEW
            data["print_folder"] = (
                data.get("mug_layout_folder") or data.get("resize_folder")
                or data.get("manual_folder") or data.get("print_folder", "")
            )
            plan = ExecutionPlan.from_dict(data.get("execution_plan", {}))
            plan.final_actions = [
                PlannedAction(item.stage, "prints", item.storage, item.action, item.path, item.node_key)
                for item in plan.final_actions
            ]
            data["execution_plan"] = plan.to_dict()
        else:
            data["stage"] = WorkflowStage(legacy_stage)
        data["articles"] = tuple(tuple(item) for item in data.get("articles", ()))
        data["artifacts"] = [WorkflowArtifact(**item) for item in data.get("artifacts", ())]
        data["direction_runs"] = [DirectionRun(**item) for item in data.get("direction_runs", ())]
        return cls(**data)


class WorkflowRepository:
    def __init__(self, path: Path = DATABASE_FILE):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS workflow_jobs (
                    job_id TEXT PRIMARY KEY,
                    stage TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    payload TEXT NOT NULL
                )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS workflow_operations (
                    operation_key TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL,
                    source_path TEXT NOT NULL,
                    destination_path TEXT NOT NULL,
                    action TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT NOT NULL DEFAULT '',
                    result_signature TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                )"""
            )
            columns = {row[1] for row in connection.execute("PRAGMA table_info(workflow_operations)")}
            connection.execute("CREATE TABLE IF NOT EXISTS folder_word_corrections (word TEXT PRIMARY KEY, spelling TEXT NOT NULL)")
            if "result_signature" not in columns:
                connection.execute(
                    "ALTER TABLE workflow_operations ADD COLUMN result_signature TEXT NOT NULL DEFAULT ''"
                )

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def folder_word_corrections(self) -> dict[str, str]:
        with self._connect() as connection:
            return dict(connection.execute("SELECT word, spelling FROM folder_word_corrections"))

    def save_job(self, job: WorkflowJob, *, word_corrections: dict[str, str] | None = None) -> None:
        job.updated_at = datetime.now(timezone.utc).isoformat()
        payload = json.dumps(job.to_dict(), ensure_ascii=False)
        with self._connect() as connection:
            if word_corrections:
                connection.executemany(
                    "INSERT INTO folder_word_corrections VALUES (?, ?) "
                    "ON CONFLICT(word) DO UPDATE SET spelling=excluded.spelling",
                    word_corrections.items(),
                )
            connection.execute(
                """INSERT INTO workflow_jobs(job_id, stage, created_at, updated_at, payload)
                   VALUES(?,?,?,?,?)
                   ON CONFLICT(job_id) DO UPDATE SET
                     stage=excluded.stage, updated_at=excluded.updated_at, payload=excluded.payload""",
                (job.job_id, job.stage.value, job.created_at, job.updated_at, payload),
            )

    def get_job(self, job_id: str) -> WorkflowJob | None:
        with self._connect() as connection:
            row = connection.execute("SELECT payload FROM workflow_jobs WHERE job_id=?", (job_id,)).fetchone()
        return WorkflowJob.from_dict(json.loads(row["payload"])) if row else None

    def delete_job(self, job_id: str) -> None:
        """Remove persisted workflow state without touching any filesystem artifacts."""
        with self._connect() as connection:
            connection.execute("DELETE FROM workflow_operations WHERE job_id=?", (job_id,))
            connection.execute("DELETE FROM workflow_jobs WHERE job_id=?", (job_id,))

    def jobs(self, *stages: WorkflowStage) -> list[WorkflowJob]:
        query = "SELECT payload FROM workflow_jobs"
        values: tuple[str, ...] = ()
        if stages:
            placeholders = ",".join("?" for _ in stages)
            query += f" WHERE stage IN ({placeholders})"
            values = tuple(stage.value for stage in stages)
        query += " ORDER BY created_at"
        with self._connect() as connection:
            rows = connection.execute(query, values).fetchall()
        return [WorkflowJob.from_dict(json.loads(row["payload"])) for row in rows]

    def active_jobs(self) -> list[WorkflowJob]:
        return self.jobs(*[stage for stage in WorkflowStage if stage != WorkflowStage.COMPLETED])

    def print_source_folders(self) -> set[Path]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT DISTINCT json_extract(payload, '$.print_folder') FROM workflow_jobs"
            )
            return {Path(row[0]).resolve() for row in rows if row[0]}

    def completed_jobs(self) -> list[WorkflowJob]:
        return [
            job for job in self.jobs()
            if job.stage in {WorkflowStage.COMPLETED, WorkflowStage.ERROR} or job.status == "Ошибка"
        ]

    def operation(self, operation_key: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM workflow_operations WHERE operation_key=?", (operation_key,)
            ).fetchone()
        return dict(row) if row else None

    def save_operation(
        self,
        operation_key: str,
        job_id: str,
        source_path: str,
        destination_path: str,
        action: str,
        status: str,
        error: str = "",
        result_signature: str = "",
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO workflow_operations(
                       operation_key, job_id, source_path, destination_path, action, status, error,
                       result_signature, updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(operation_key) DO UPDATE SET
                     status=excluded.status, error=excluded.error,
                     result_signature=excluded.result_signature, updated_at=excluded.updated_at""",
                (operation_key, job_id, source_path, destination_path, action, status, error, result_signature, now),
            )
