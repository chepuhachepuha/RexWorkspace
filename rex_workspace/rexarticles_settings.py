"""Independent RexArticles settings owned by Rex Workspace."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path


APP_DIR = Path.home() / "Library" / "Application Support" / "Rex Workspace" / "RexArticles"
LEGACY_DIR = Path.home() / "Library" / "Application Support" / "RexArticles"
SETTINGS_FILE = APP_DIR / "stores.json"
OVERRIDES_FILE = APP_DIR / "manual_overrides.json"
CONFIG_FILE = APP_DIR / "config.json"


def _atomic_write(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _read_json(path: Path, fallback):
    try:
        with path.open("r", encoding="utf-8") as stream:
            value = json.load(stream)
        return value
    except (OSError, json.JSONDecodeError):
        return fallback


def _localise_stores(stores: dict) -> tuple[dict, list[str]]:
    converted = {}
    warnings = []
    for store_name, store_data in stores.items():
        if not isinstance(store_data, dict):
            continue
        converted[store_name] = {}
        for supply_type, raw_data in store_data.items():
            data = dict(raw_data) if isinstance(raw_data, dict) else {"path": str(raw_data)}
            if data.get("source", "local") == "yandex":
                data["source"] = "local"
                data["path"] = ""
                warnings.append(f"{store_name} · {supply_type}")
            else:
                data["source"] = "local"
            data.setdefault("matcher", "Simple")
            data.setdefault("copy_on_override", False)
            data.setdefault("override_path", "")
            data.setdefault("png_only", False)
            converted[store_name][supply_type] = data
    return converted, warnings


def migrate_legacy_settings(destination: Path = APP_DIR, source: Path = LEGACY_DIR) -> list[str]:
    """Import once without writing to the legacy RexArticles directory."""
    stores_path = destination / "stores.json"
    if stores_path.exists():
        return []
    stores = _read_json(source / "stores.json", {})
    converted, warnings = _localise_stores(stores if isinstance(stores, dict) else {})
    destination.mkdir(parents=True, exist_ok=True)
    _atomic_write(stores_path, converted)
    legacy_overrides = source / "manual_overrides.json"
    if legacy_overrides.is_file() and not (destination / "manual_overrides.json").exists():
        shutil.copy2(legacy_overrides, destination / "manual_overrides.json")
    elif not (destination / "manual_overrides.json").exists():
        _atomic_write(destination / "manual_overrides.json", {})
    legacy_config = _read_json(source / "config.json", {})
    aliases = legacy_config.get("store_display_names", {}) if isinstance(legacy_config, dict) else {}
    _atomic_write(destination / "config.json", {"store_display_names": aliases, "cloud_migration_warnings": warnings})
    return warnings


def load_stores(path: Path = SETTINGS_FILE) -> dict:
    value = _read_json(path, {})
    return value if isinstance(value, dict) else {}


def save_stores(stores: dict, path: Path = SETTINGS_FILE) -> None:
    _atomic_write(path, stores)


def load_config(path: Path = CONFIG_FILE) -> dict:
    value = _read_json(path, {})
    return value if isinstance(value, dict) else {}


def load_overrides(path: Path = OVERRIDES_FILE) -> dict:
    value = _read_json(path, {})
    return value if isinstance(value, dict) else {}


def save_overrides(overrides: dict, path: Path = OVERRIDES_FILE) -> None:
    _atomic_write(path, overrides)


def count_local_files(folder: str) -> int:
    root = Path(folder).expanduser()
    if not root.is_dir():
        return 0
    return sum(1 for path in root.rglob("*") if path.is_file())


def rebuild_local_index(stores: dict, path: Path = APP_DIR / "local_index.json") -> tuple[int, int]:
    index = _read_json(path, {})
    if not isinstance(index, dict):
        index = {}
    indexed_types = total_files = 0
    for store_name, store_data in stores.items():
        for supply_type, values in store_data.items():
            root = Path(values.get("path", "")).expanduser()
            files = []
            if root.is_dir():
                png_only = bool(values.get("png_only", False))
                files = [
                    str(candidate)
                    for candidate in root.rglob("*")
                    if candidate.is_file() and (not png_only or candidate.suffix.casefold() == ".png")
                ]
            index[f"{store_name}_{supply_type}"] = files
            indexed_types += 1
            total_files += len(files)
    _atomic_write(path, index)
    return indexed_types, total_files
