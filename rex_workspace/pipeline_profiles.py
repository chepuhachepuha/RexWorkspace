"""Persistent pipeline profiles and store/marketplace assignments."""

from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path


APP_DIR = Path.home() / "Library" / "Application Support" / "Rex Workspace"
PROFILES_FILE = APP_DIR / "pipeline_profiles.json"
REMOVED_STORAGE = "Требует настройки"
LEGACY_YANDEX_STORAGE = "Яндекс Диск"
REMOVED_BUILTIN_ASSIGNMENTS = {
    "rules-resize": {"Магазины с Resize · WB/Ozon"},
    "rules-direct-png": {"PNG без Resize · WB/Ozon"},
    "rules-manual": {"PDF/TIFF и ручные магазины · WB/Ozon"},
    "rules-external-shulpinchik": {"Шульпинчик · без RexArticles"},
}


def migrate_removed_yandex_destinations(profiles) -> tuple[list[dict], bool]:
    """Keep old destinations visible but make them impossible to execute."""
    result = copy.deepcopy(list(profiles))
    changed = False
    for profile in result:
        migrated_nodes = []
        for node in profile.get("nodes", ()):
            values = list(node)
            if len(values) >= 5 and values[1] == "folder" and isinstance(values[4], dict):
                config = copy.deepcopy(values[4])
                if config.get("storage") == LEGACY_YANDEX_STORAGE:
                    config.setdefault("legacy_path", str(config.get("path", "")))
                    config["storage"] = REMOVED_STORAGE
                    config["path"] = ""
                    values[4] = config
                    changed = True
            migrated_nodes.append(tuple(values) if isinstance(node, tuple) else values)
        profile["nodes"] = tuple(migrated_nodes) if isinstance(profile.get("nodes"), tuple) else migrated_nodes
    return result, changed


def _assignment_key(store: str, marketplace: str) -> str:
    market = "OZON" if str(marketplace).strip().casefold() == "ozon" else str(marketplace).strip().upper()
    return f"{str(store).strip().casefold()}|{market}"


class PipelineProfileStore:
    def __init__(self, path: Path = PROFILES_FILE, defaults=()):
        self.path = Path(path)
        self._defaults, _changed = migrate_removed_yandex_destinations(defaults)
        if not self.path.exists():
            self._write({"profiles": self._defaults, "assignments": {}})
        else:
            value = self._read()
            value["profiles"], changed = migrate_removed_yandex_destinations(value["profiles"])
            for profile in value["profiles"]:
                removed = REMOVED_BUILTIN_ASSIGNMENTS.get(str(profile.get("key", "")), set())
                assignments = list(profile.get("assignments", ()))
                cleaned = [item for item in assignments if item not in removed]
                if cleaned != assignments:
                    profile["assignments"] = cleaned
                    changed = True
            existing_keys = {str(profile.get("key", "")) for profile in value["profiles"]}
            new_builtins = [
                copy.deepcopy(profile)
                for profile in self._defaults
                if profile.get("builtin_revision") and str(profile.get("key", "")) not in existing_keys
            ]
            if new_builtins:
                value["profiles"].extend(new_builtins)
                changed = True
            defaults_by_key = {
                str(profile.get("key", "")): profile
                for profile in self._defaults if profile.get("builtin_revision")
            }
            for index, profile in enumerate(value["profiles"]):
                default = defaults_by_key.get(str(profile.get("key", "")))
                if default is None:
                    continue
                saved_revision = int(profile.get("builtin_revision", 0) or 0)
                default_revision = int(default.get("builtin_revision", 0) or 0)
                if saved_revision >= default_revision:
                    continue
                updated = copy.deepcopy(default)
                updated["assignments"] = copy.deepcopy(profile.get("assignments", ()))
                value["profiles"][index] = updated
                changed = True
            if changed:
                self._write(value)

    def _read(self) -> dict:
        try:
            with self.path.open("r", encoding="utf-8") as stream:
                value = json.load(stream)
        except (OSError, json.JSONDecodeError):
            value = {}
        return {
            "profiles": value.get("profiles", self._defaults) if isinstance(value, dict) else self._defaults,
            "assignments": value.get("assignments", {}) if isinstance(value, dict) else {},
        }

    def _write(self, value: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(value, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        except Exception:
            Path(temporary).unlink(missing_ok=True)
            raise

    def profiles(self) -> list[dict]:
        return copy.deepcopy(list(self._read()["profiles"]))

    def save_profiles(self, profiles) -> None:
        profiles = list(profiles)
        for profile in profiles:
            for node in profile.get("nodes", ()):
                if len(node) < 5 or node[1] != "folder" or not isinstance(node[4], dict):
                    continue
                config = node[4]
                if config.get("storage", "Локально") != "Локально" or not str(config.get("path", "")).strip():
                    raise ValueError("Все назначения должны использовать настроенные локальные папки")
        value = self._read()
        value["profiles"] = copy.deepcopy(profiles)
        self._write(value)

    def assign(self, store: str, marketplace: str, profile_key: str) -> None:
        value = self._read()
        profile = next((item for item in value["profiles"] if item.get("key") == profile_key), None)
        if profile is None:
            raise ValueError("Профиль конвейера не найден")
        assignment_key = _assignment_key(store, marketplace)
        value["assignments"][assignment_key] = profile_key
        market = assignment_key.rsplit("|", 1)[-1]
        label = f"{str(store).strip()} · {market}"
        labels = list(profile.get("assignments", ()))
        if label not in labels:
            labels.append(label)
        profile["assignments"] = labels
        self._write(value)

    def profile_for(self, store: str, marketplace: str) -> dict | None:
        value = self._read()
        key = value["assignments"].get(_assignment_key(store, marketplace))
        return copy.deepcopy(next((item for item in value["profiles"] if item.get("key") == key), None))
