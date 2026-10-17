"""Persistent models and repository for the local delivery workflow."""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path


APP_DIR = Path.home() / "Library" / "Application Support" / "Rex Workspace"
DATABASE_FILE = APP_DIR / "workflow.db"


class WorkflowStage(str, Enum):
    PDF_REVIEW = "pdf_review"
    ARTICLES_REVIEW = "articles_review"
    MUG_LAYOUT_REVIEW = "mug_layout_review"
    RESIZER_REVIEW = "resizer_review"
    MANUAL_WAIT = "manual_wait"
    FINAL_REVIEW = "final_review"
    COMPLETED = "completed"
    ERROR = "error"


@dataclass
class WorkflowArtifact:
    kind: str
    path: str
    source_node: str = ""


@dataclass
class WorkflowJob:
    job_id: str
    source_path: str
    file_name: str
    marketplace: str
    store: str
    articles: tuple[tuple[str, str, str], ...]
    profile_key: str
    profile_snapshot: dict
    stage: WorkflowStage = WorkflowStage.PDF_REVIEW
    status: str = "Требует проверки"
    error: str = ""
    parse_status: str = "Готово"
    parse_error: str = ""
    destinations: list[dict] = field(default_factory=list)
    artifacts: list[WorkflowArtifact] = field(default_factory=list)
    search_results: list[dict] = field(default_factory=list)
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
        profile_key: str,
        profile_snapshot: dict,
    ) -> "WorkflowJob":
        now = datetime.now(timezone.utc).isoformat()
        return cls(
            job_id=uuid.uuid4().hex,
            source_path=str(source_path),
            file_name=Path(source_path).name,
            marketplace=str(marketplace),
            store=str(store),
            articles=tuple(tuple(value) for value in articles),
            profile_key=str(profile_key),
            profile_snapshot=dict(profile_snapshot),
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
        data["stage"] = WorkflowStage(data.get("stage", WorkflowStage.PDF_REVIEW.value))
        data["articles"] = tuple(tuple(item) for item in data.get("articles", ()))
        data["artifacts"] = [WorkflowArtifact(**item) for item in data.get("artifacts", ())]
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
            if "result_signature" not in columns:
                connection.execute(
                    "ALTER TABLE workflow_operations ADD COLUMN result_signature TEXT NOT NULL DEFAULT ''"
                )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    def save_job(self, job: WorkflowJob) -> None:
        job.updated_at = datetime.now(timezone.utc).isoformat()
        payload = json.dumps(job.to_dict(), ensure_ascii=False)
        with self._connect() as connection:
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
