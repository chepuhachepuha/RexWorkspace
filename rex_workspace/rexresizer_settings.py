"""Independent RexResizer settings and one-time legacy migration."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path


APP_DIR = Path.home() / "Library" / "Application Support" / "Rex Workspace" / "RexResizer"
LEGACY_DIR = Path.home() / "Library" / "Application Support" / "RexResizer"
SETTINGS_FILE = APP_DIR / "settings.json"
DATABASE_FILE = APP_DIR / "history.db"
DEFAULT_TYPES = ["Обычные", "Дети", "Особенные"]
DEFAULT_PLACEMENTS = ["Грудь", "Спина"]
DEFAULT_CONFIG = {
    "stores": {},
    "personalization": {
        "create_root_output_folder": False,
        "read_store_from_folder": False,
        "auto_read_found_prints": False,
    },
}


def _atomic_write(path: Path, value) -> None:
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


def _normalise(value: dict) -> dict:
    result = dict(value) if isinstance(value, dict) else {}
    result.setdefault("stores", {})
    result.setdefault("personalization", {})
    for store in result["stores"].values():
        store.setdefault("types", DEFAULT_TYPES.copy())
        store.setdefault("placements", DEFAULT_PLACEMENTS.copy())
        store.setdefault("presets", {})
    return result


def migrate_legacy_data(destination: Path = APP_DIR, source: Path = LEGACY_DIR) -> bool:
    """Copy original settings and print database once; never modify the source."""
    destination.mkdir(parents=True, exist_ok=True)
    copied = False
    for name in ("settings.json", "history.db"):
        target = destination / name
        legacy = source / name
        if not target.exists() and legacy.is_file():
            shutil.copy2(legacy, target)
            copied = True
    if not (destination / "settings.json").exists():
        _atomic_write(destination / "settings.json", DEFAULT_CONFIG)
    return copied


def load_config(path: Path = SETTINGS_FILE) -> dict:
    try:
        return _normalise(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError):
        return _normalise(DEFAULT_CONFIG)


def save_config(value: dict, path: Path = SETTINGS_FILE) -> None:
    _atomic_write(path, _normalise(value))


def stores() -> list[str]:
    return list(load_config().get("stores", {}))


def store_types(store: str) -> list[str]:
    return load_config().get("stores", {}).get(store, {}).get("types", DEFAULT_TYPES.copy())


def store_placements(store: str) -> list[str]:
    return load_config().get("stores", {}).get(store, {}).get("placements", DEFAULT_PLACEMENTS.copy())


def preset(store: str, image_type: str, placement: str, size: str):
    try:
        value = load_config()["stores"][store]["presets"][image_type][placement][size]
        return tuple(value[:2])
    except (KeyError, TypeError):
        return None


def save_preset(store: str, image_type: str, placement: str, sizes: dict) -> None:
    config = load_config()
    target = config["stores"].setdefault(store, {
        "types": DEFAULT_TYPES.copy(), "placements": DEFAULT_PLACEMENTS.copy(), "presets": {}
    })
    target.setdefault("presets", {}).setdefault(image_type, {})[placement] = sizes
    save_config(config)

