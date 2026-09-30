"""Independent RexResizer settings and one-time legacy migration."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import uuid
from pathlib import Path


APP_DIR = Path.home() / "Library" / "Application Support" / "Rex Workspace" / "RexResizer"
LEGACY_DIR = Path.home() / "Library" / "Application Support" / "RexResizer"
SETTINGS_FILE = APP_DIR / "settings.json"
DATABASE_FILE = APP_DIR / "history.db"
PREVIEWS_DIR = APP_DIR / "previews"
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
        store.setdefault("size_ranges", [])
        store.setdefault("range_presets", {})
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


def stores(config: dict | None = None) -> list[str]:
    return list((config or load_config()).get("stores", {}))


def store_types(store: str, config: dict | None = None) -> list[str]:
    return (config or load_config()).get("stores", {}).get(store, {}).get("types", DEFAULT_TYPES.copy())


def store_placements(store: str, config: dict | None = None) -> list[str]:
    return (config or load_config()).get("stores", {}).get(store, {}).get("placements", DEFAULT_PLACEMENTS.copy())


def preset(store: str, image_type: str, placement: str, size: str, config: dict | None = None):
    try:
        value = (config or load_config())["stores"][store]["presets"][image_type][placement][size]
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


def normalise_size(value: str) -> str:
    return " ".join(str(value or "").split()).casefold()


def new_size_range(name: str = "", sizes=None) -> dict:
    return {"id": uuid.uuid4().hex, "name": str(name).strip(), "sizes": list(sizes or [])}


def store_ranges(store: str, config: dict | None = None) -> list[dict]:
    config = config or load_config()
    values = config.get("stores", {}).get(store, {}).get("size_ranges", [])
    return [
        {"id": str(value.get("id") or uuid.uuid4().hex), "name": str(value.get("name") or "").strip(), "sizes": [str(size).strip() for size in value.get("sizes", []) if str(size).strip()]}
        for value in values if isinstance(value, dict)
    ]


def validate_ranges(ranges: list[dict]) -> None:
    names: set[str] = set()
    members: dict[str, str] = {}
    for index, value in enumerate(ranges, 1):
        name = str(value.get("name") or "").strip()
        sizes = [str(size).strip() for size in value.get("sizes", []) if str(size).strip()]
        name_key = normalise_size(name)
        if not name:
            raise ValueError(f"Диапазон {index}: не указано название")
        if name_key in names:
            raise ValueError(f"Диапазон «{name}» указан повторно")
        if not sizes:
            raise ValueError(f"Диапазон «{name}»: не указаны размеры")
        names.add(name_key)
        local: set[str] = set()
        for size in sizes:
            key = normalise_size(size)
            if key in local:
                raise ValueError(f"Диапазон «{name}»: размер «{size}» указан повторно")
            if key in members:
                raise ValueError(f"Размер «{size}» уже входит в диапазон «{members[key]}»")
            local.add(key)
            members[key] = name


def save_store_ranges(store: str, ranges: list[dict]) -> None:
    cleaned = [
        {
            "id": str(value.get("id") or uuid.uuid4().hex),
            "name": str(value.get("name") or "").strip(),
            "sizes": [str(size).strip() for size in value.get("sizes", []) if str(size).strip()],
        }
        for value in ranges
    ]
    validate_ranges(cleaned)
    config = load_config()
    config["stores"].setdefault(store, {
        "types": DEFAULT_TYPES.copy(), "placements": DEFAULT_PLACEMENTS.copy(), "presets": {}
    })["size_ranges"] = cleaned
    save_config(config)


def range_for_size(store: str, size: str, config: dict | None = None) -> dict | None:
    key = normalise_size(size)
    for value in store_ranges(store, config):
        if any(normalise_size(member) == key for member in value["sizes"]):
            return value
    return None


def range_preset_info(
    store: str,
    image_type: str,
    placement: str,
    range_id: str,
    config: dict | None = None,
    allow_legacy: bool = True,
) -> dict:
    config = config or load_config()
    store_data = config.get("stores", {}).get(store, {})
    explicit = store_data.get("range_presets", {}).get(image_type, {}).get(placement, {}).get(range_id)
    if isinstance(explicit, (list, tuple)) and len(explicit) >= 2:
        return {"value": (explicit[0], explicit[1]), "source": "range", "conflict": False}
    if not allow_legacy:
        return {"value": None, "source": "missing", "conflict": False}
    size_range = next((value for value in store_ranges(store, config) if value["id"] == range_id), None)
    if not size_range:
        return {"value": None, "source": "missing", "conflict": False}
    legacy = store_data.get("presets", {}).get(image_type, {}).get(placement, {})
    values = []
    for member in size_range["sizes"]:
        match = next((dims for size, dims in legacy.items() if normalise_size(size) == normalise_size(member)), None)
        if isinstance(match, (list, tuple)) and len(match) >= 2:
            values.append((match[0], match[1]))
    unique = []
    for value in values:
        if value not in unique:
            unique.append(value)
    if len(values) == len(size_range["sizes"]) and len(unique) == 1:
        return {"value": unique[0], "source": "legacy", "conflict": False}
    return {"value": None, "source": "legacy" if values else "missing", "conflict": len(unique) > 1}


def save_range_presets(store: str, image_type: str, placement: str, values: dict[str, list]) -> None:
    config = load_config()
    store_data = config["stores"].setdefault(store, {
        "types": DEFAULT_TYPES.copy(), "placements": DEFAULT_PLACEMENTS.copy(), "presets": {}
    })
    target = store_data.setdefault("range_presets", {}).setdefault(image_type, {})
    target[placement] = values
    save_config(config)
