"""Persistent application-wide paths for the local workflow."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path


APP_DIR = Path.home() / "Library" / "Application Support" / "Rex Workspace"
SETTINGS_FILE = APP_DIR / "workspace.json"


@dataclass(frozen=True)
class WorkspaceSettings:
    working_parent: str = str(Path.home() / "Documents")
    local_yandex_root: str = ""

    @property
    def working_root(self) -> Path:
        return Path(self.working_parent).expanduser() / "Найденные_принты_все"


def load_workspace_settings(path: Path = SETTINGS_FILE) -> WorkspaceSettings:
    try:
        with path.open("r", encoding="utf-8") as stream:
            value = json.load(stream)
    except (OSError, json.JSONDecodeError):
        return WorkspaceSettings()
    if not isinstance(value, dict):
        return WorkspaceSettings()
    defaults = WorkspaceSettings()
    return WorkspaceSettings(
        working_parent=str(value.get("working_parent") or defaults.working_parent),
        local_yandex_root=str(value.get("local_yandex_root") or ""),
    )


def save_workspace_settings(settings: WorkspaceSettings, path: Path = SETTINGS_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(asdict(settings), stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except Exception:
        Path(temporary).unlink(missing_ok=True)
        raise
