"""Persistent pipeline profiles and store/marketplace assignments."""

from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path


APP_DIR = Path.home() / "Library" / "Application Support" / "Rex Workspace"
PROFILES_FILE = APP_DIR / "pipeline_profiles.json"


def _assignment_key(store: str, marketplace: str) -> str:
    market = "OZON" if str(marketplace).strip().casefold() == "ozon" else str(marketplace).strip().upper()
    return f"{str(store).strip().casefold()}|{market}"


class PipelineProfileStore:
    def __init__(self, path: Path = PROFILES_FILE, defaults=()):
        self.path = Path(path)
        self._defaults = copy.deepcopy(list(defaults))
        if not self.path.exists():
            self._write({"profiles": self._defaults, "assignments": {}})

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
        value = self._read()
        value["profiles"] = copy.deepcopy(list(profiles))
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
