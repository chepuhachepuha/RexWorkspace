"""Journalled local copy/move backend for pipeline destinations."""

from __future__ import annotations

import filecmp
import hashlib
import shutil
from dataclasses import dataclass
from pathlib import Path

from .pipeline_engine import PlannedAction
from .workflow import WorkflowRepository


class RouteConflictError(RuntimeError):
    pass


@dataclass(frozen=True)
class OperationResult:
    action: str
    source_path: str
    destination_path: str
    status: str = "completed"


class LocalRouteExecutor:
    def __init__(self, repository: WorkflowRepository, local_yandex_root: Path | str):
        self.repository = repository
        self.local_yandex_root = Path(local_yandex_root).expanduser() if str(local_yandex_root).strip() else None

    def destination_directory(self, action: PlannedAction) -> Path:
        raw = Path(action.path).expanduser()
        if action.storage != "Яндекс Диск":
            if not raw.is_absolute():
                raise ValueError("Локальный путь назначения должен быть абсолютным")
            return raw
        if self.local_yandex_root is None:
            raise ValueError("Не выбрана локальная папка-замена Яндекс Диска")
        root = self.local_yandex_root.resolve()
        relative = Path(str(action.path).lstrip("/"))
        candidate = (root / relative).resolve()
        if candidate != root and root not in candidate.parents:
            raise ValueError("Путь Яндекс Диска выходит за локальный корень")
        return candidate

    @staticmethod
    def _operation_key(job_id: str, source: Path, destination: Path, action: PlannedAction) -> str:
        value = "\0".join((job_id, str(source.resolve()), str(destination), action.action, action.node_key))
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _signature(path: Path) -> str:
        digest = hashlib.sha256()
        values = [path] if path.is_file() else sorted(item for item in path.rglob("*") if item.is_file())
        for item in values:
            relative = item.name if path.is_file() else item.relative_to(path).as_posix()
            digest.update(relative.encode("utf-8"))
            with item.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
        return digest.hexdigest()

    def execute(self, job_id: str, operations) -> list[OperationResult]:
        values = list(operations)
        move_sources = [str(Path(source).resolve()) for source, action in values if action.action == "Переместить"]
        if len(move_sources) != len(set(move_sources)):
            raise ValueError("Для одного источника допускается только одно перемещение")
        ordered = sorted(values, key=lambda item: item[1].action == "Переместить")
        results = []
        for source_value, action in ordered:
            source = Path(source_value)
            directory = self.destination_directory(action)
            destination = directory if source.is_dir() else directory / source.name
            operation_key = self._operation_key(job_id, source, destination, action)
            previous = self.repository.operation(operation_key)
            if previous and previous["status"] == "completed":
                saved_destination = Path(previous["destination_path"])
                expected = str(previous.get("result_signature", ""))
                if saved_destination.exists() and expected and self._signature(saved_destination) == expected:
                    results.append(OperationResult(action.action, str(source), str(saved_destination)))
                    continue
                raise RouteConflictError(f"Журналированное назначение изменено или отсутствует: {saved_destination}")
            try:
                self._execute_one(source, destination, action.action)
            except Exception as error:
                self.repository.save_operation(
                    operation_key, job_id, str(source), str(destination), action.action, "error", str(error)
                )
                raise
            self.repository.save_operation(
                operation_key, job_id, str(source), str(destination), action.action, "completed",
                result_signature=self._signature(destination),
            )
            results.append(OperationResult(action.action, str(source), str(destination)))
        return results

    @staticmethod
    def _execute_one(source: Path, destination: Path, action: str) -> None:
        if not source.exists():
            raise FileNotFoundError(source)
        if destination.exists():
            if source.is_file() and destination.is_file() and filecmp.cmp(source, destination, shallow=False):
                if action == "Переместить":
                    source.unlink()
                return
            raise RouteConflictError(f"Назначение уже существует: {destination}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        if action == "Переместить":
            shutil.move(str(source), str(destination))
        elif source.is_dir():
            shutil.copytree(source, destination)
        else:
            shutil.copy2(source, destination)
