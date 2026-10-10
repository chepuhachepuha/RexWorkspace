"""Persistent canvas presets for the standalone mug layout tool."""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

from .mug_layout_engine import CanvasMargins, CanvasPreset
from .workspace_settings import APP_DIR


PRESETS_FILE = APP_DIR / "mug_layout_presets.json"
PREFERENCES_FILE = APP_DIR / "mug_layout_settings.json"
BUILTIN_PRESETS = (
    CanvasPreset("a4-portrait", "A4 · книжный", 21.0, 29.7, True),
    CanvasPreset("a4-landscape", "A4 · альбомный", 29.7, 21.0, True),
    CanvasPreset("a3-portrait", "A3 · книжный", 29.7, 42.0, True),
    CanvasPreset("a3-landscape", "A3 · альбомный", 42.0, 29.7, True),
)


@dataclass(frozen=True)
class MugLayoutPreferences:
    preset_key: str = "a4-portrait"
    gap_mm: float = 2.0
    margins: CanvasMargins = CanvasMargins()
    output_path: str = ""


class MugLayoutPreferencesStore:
    def __init__(self, path: Path = PREFERENCES_FILE):
        self.path = Path(path)

    def load(self) -> MugLayoutPreferences:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            margins_value = value.get("margins", {})
            margins = CanvasMargins(
                float(margins_value.get("left_cm", 0.5)),
                float(margins_value.get("top_cm", 0.5)),
                float(margins_value.get("right_cm", 0.5)),
                float(margins_value.get("bottom_cm", 0.5)),
            )
            gap_mm = float(value.get("gap_mm", 2.0))
            if gap_mm < 0 or any(component < 0 for component in asdict(margins).values()):
                raise ValueError
            return MugLayoutPreferences(
                str(value.get("preset_key") or "a4-portrait"),
                gap_mm,
                margins,
                str(value.get("output_path") or ""),
            )
        except (AttributeError, OSError, TypeError, ValueError, json.JSONDecodeError):
            return MugLayoutPreferences()

    def save(self, preferences: MugLayoutPreferences) -> None:
        value = asdict(preferences)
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


class MugLayoutPresetStore:
    def __init__(self, path: Path = PRESETS_FILE):
        self.path = Path(path)

    def custom_presets(self) -> list[CanvasPreset]:
        try:
            values = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        result = []
        for value in values if isinstance(values, list) else ():
            try:
                preset = CanvasPreset(
                    str(value["key"]), str(value["name"]), float(value["width_cm"]),
                    float(value["height_cm"]), False,
                )
            except (KeyError, TypeError, ValueError):
                continue
            if preset.name.strip() and preset.width_cm > 0 and preset.height_cm > 0:
                result.append(preset)
        return result

    def presets(self) -> list[CanvasPreset]:
        return [*BUILTIN_PRESETS, *self.custom_presets()]

    def save_custom(self, presets: list[CanvasPreset]) -> None:
        values = [asdict(preset) | {"builtin": False} for preset in presets if not preset.builtin]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(values, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        except Exception:
            Path(temporary).unlink(missing_ok=True)
            raise

    def create(self, name: str, width_cm: float, height_cm: float) -> CanvasPreset:
        preset = CanvasPreset(f"custom-{uuid.uuid4().hex}", name.strip(), width_cm, height_cm, False)
        values = self.custom_presets()
        values.append(preset)
        self.save_custom(values)
        return preset

    def update(self, preset: CanvasPreset) -> None:
        if preset.builtin:
            raise ValueError("Встроенный пресет нельзя изменить")
        values = self.custom_presets()
        if not any(value.key == preset.key for value in values):
            raise KeyError(preset.key)
        self.save_custom([preset if value.key == preset.key else value for value in values])

    def delete(self, key: str) -> None:
        if any(value.key == key for value in BUILTIN_PRESETS):
            raise ValueError("Встроенный пресет нельзя удалить")
        self.save_custom([value for value in self.custom_presets() if value.key != key])
