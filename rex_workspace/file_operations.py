"""Journalled local copy/move backend for workflow destinations."""

from __future__ import annotations

import errno
import filecmp
import hashlib
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .workflow import PlannedAction, WorkflowRepository
from .articles.core.logger import operation


class RouteConflictError(RuntimeError):
    pass


@dataclass(frozen=True)
class OperationResult:
    action: str
    source_path: str
    destination_path: str
    status: str = "completed"


class LocalRouteExecutor:
    def __init__(self, repository: WorkflowRepository):
        self.repository = repository

    def destination_directory(self, action: PlannedAction) -> Path:
        if action.storage != "Локально":
            raise ValueError("Назначение использует удалённое хранилище. Выберите локальную папку")
        raw = Path(action.path).expanduser()
        if not raw.is_absolute():
            raise ValueError("Локальный путь назначения должен быть абсолютным")
        return raw

    @staticmethod
    def _operation_key(job_id: str, source: Path, destination: Path, action: PlannedAction) -> str:
        value = "\0".join((job_id, str(source.resolve()), str(destination), action.action, action.node_key))
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _signature(path: Path, output_name: str = "") -> str:
        digest = hashlib.sha256()
        values = [path] if path.is_file() else sorted(item for item in path.rglob("*") if item.is_file())
        for item in values:
            relative = (output_name or item.name) if path.is_file() else item.relative_to(path).as_posix()
            digest.update(relative.encode("utf-8"))
            with item.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
        return digest.hexdigest()

    def execute(self, job_id: str, operations) -> list[OperationResult]:
        with operation("FILES", "Копирование или перемещение результатов", job_id=job_id) as diagnostic:
            values = [
                (Path(source), action, self.destination_directory(action))
                for source, action in operations
            ]
            move_sources = [str(source.resolve()) for source, action, _directory in values if action.action == "Переместить"]
            if len(move_sources) != len(set(move_sources)):
                raise ValueError("Для одного источника допускается только одно перемещение")
            ordered = sorted(values, key=lambda item: item[1].action == "Переместить")
            diagnostic.update(operations=len(ordered), moves=len(move_sources), copies=len(ordered) - len(move_sources))
            reused = 0
            results = []
            for source, action, directory in ordered:
                if action.output_name and (
                    Path(action.output_name).name != action.output_name or action.output_name in {".", ".."}
                    or not source.is_file()
                ):
                    raise ValueError("Недопустимое имя итогового файла")
                destination = directory if source.is_dir() else directory / (action.output_name or source.name)
                operation_key = self._operation_key(job_id, source, destination, action)
                previous = self.repository.operation(operation_key)
                if previous and previous["status"] == "completed":
                    saved_destination = Path(previous["destination_path"])
                    expected = str(previous.get("result_signature", ""))
                    same_source = source.exists() and expected and self._signature(source, action.output_name) == expected
                    if (saved_destination.exists() and expected and self._signature(saved_destination) == expected
                            and (same_source or action.action == "Переместить")):
                        results.append(OperationResult(action.action, str(source), str(saved_destination)))
                        reused += 1
                        continue
                    if saved_destination.exists() or not same_source or action.action != "Копировать":
                        raise RouteConflictError(f"Источник или ранее сохранённое назначение изменились: {saved_destination}")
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
            diagnostic["reused"] = reused
            return results

    @staticmethod
    def _execute_one(source: Path, destination: Path, action: str) -> None:
        if not source.exists():
            raise FileNotFoundError(source)
        if destination.exists() or destination.is_symlink():
            if source.is_file() and destination.is_file() and filecmp.cmp(source, destination, shallow=False):
                if action == "Переместить":
                    source.unlink()
                return
            raise RouteConflictError(f"Назначение уже существует: {destination}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        if action == "Переместить":
            shutil.move(str(source), str(destination))
        else:
            LocalRouteExecutor._copy(source, destination)

    @staticmethod
    def _copy(source: Path, destination: Path) -> None:
        with tempfile.TemporaryDirectory(prefix=".rex-copy-", dir=destination.parent) as directory:
            staged = Path(directory) / destination.name
            if source.is_dir():
                shutil.copytree(source, staged)
            else:
                shutil.copy2(source, staged)
                try:
                    os.link(staged, destination)
                    return
                except FileExistsError as error:
                    raise RouteConflictError(f"Назначение уже существует: {destination}") from error
                except OSError as error:
                    if error.errno not in {errno.EPERM, errno.ENOTSUP, errno.ENOSYS}:
                        raise
            if destination.exists() or destination.is_symlink():
                raise RouteConflictError(f"Назначение уже существует: {destination}")
            staged.rename(destination)
