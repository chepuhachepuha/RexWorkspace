"""Persistent application-wide paths for the local workflow."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from .app_paths import APP_DIR
from .directions import Direction, ShopDestination
from .google_sheets import SheetsSettings


SETTINGS_FILE = APP_DIR / "workspace.json"


@dataclass(frozen=True)
class WorkspaceSettings:
    working_parent: str = str(Path.home() / "Documents")
    directions: tuple[Direction, ...] = ()
    google_sheets: SheetsSettings = SheetsSettings()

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
    directions = []
    raw_directions = value.get("directions", [])
    for item in raw_directions if isinstance(raw_directions, list) else ():
        if isinstance(item, dict):
            try:
                fields = dict(item)
                fields.pop("except_shops", None)
                fields.pop("except_marketplaces", None)
                fields["shop_destinations"] = tuple(
                    ShopDestination(**branch) for branch in fields.get("shop_destinations", ())
                )
                directions.append(Direction(**fields))
            except TypeError:
                continue
    raw_sheets = value.get("google_sheets")
    sheets = SheetsSettings()
    if isinstance(raw_sheets, dict):
        sheets = SheetsSettings(**{
            key: item for key, item in raw_sheets.items()
            if key in asdict(sheets) and isinstance(item, str)
        })
    return WorkspaceSettings(
        working_parent=str(value.get("working_parent") or defaults.working_parent),
        directions=tuple(directions),
        google_sheets=sheets,
    )


def save_workspace_settings(settings: WorkspaceSettings, path: Path = SETTINGS_FILE) -> None:
    _atomic_json_write(path, asdict(settings))


def cleanup_removed_yandex_state(path: Path = SETTINGS_FILE, app_dir: Path | None = None) -> tuple[str, ...]:
    """Remove obsolete credentials and the former local cloud-root setting."""
    root = Path(app_dir) if app_dir is not None else Path(path).parent
    warnings = []
    for name in ("yandex_token.age", "yandex_identity.txt"):
        try:
            (root / name).unlink(missing_ok=True)
        except OSError:
            warnings.append(f"Не удалось удалить устаревший файл доступа: {name}")
    try:
        with Path(path).open("r", encoding="utf-8") as stream:
            value = json.load(stream)
    except FileNotFoundError:
        return tuple(warnings)
    except (OSError, json.JSONDecodeError):
        warnings.append("Не удалось очистить устаревшие настройки хранилища")
        return tuple(warnings)
    if isinstance(value, dict) and "local_yandex_root" in value:
        value.pop("local_yandex_root", None)
        try:
            _atomic_json_write(Path(path), value)
        except OSError:
            warnings.append("Не удалось очистить устаревшие настройки хранилища")
    return tuple(warnings)


def _atomic_json_write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except Exception:
        Path(temporary).unlink(missing_ok=True)
        raise
