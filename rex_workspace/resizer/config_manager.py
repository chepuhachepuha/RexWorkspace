import json
import os
import re
import tempfile
from copy import deepcopy
from pathlib import Path
from uuid import uuid4
from .storage import DATA_DIR

CONFIG_PATH = DATA_DIR / "settings.json"
DEFAULT_TYPES = ["Обычные", "Дети", "Особенные"]
DEFAULT_PLACEMENTS = ["Грудь", "Спина"]
DEFAULT_PERSONALIZATION = {
    "create_root_output_folder": False,
    "read_store_from_folder": False,
    "auto_read_found_prints": False,
}
def load_config(path=None, *, restore_presets=True) -> dict:
    path = CONFIG_PATH if path is None else path
    if path.exists():
        try:
            with path.open("r", encoding="utf-8") as f:
                cfg = json.load(f)

            # 🔹 Миграция глобальных типов и расположений в каждый магазин
            if "types" in cfg:
                root_types = cfg.pop("types")
                for s in cfg.get("stores", {}).values():
                    if "types" not in s: s["types"] = root_types.copy()
            if "placements" in cfg:
                root_placements = cfg.pop("placements")
                for s in cfg.get("stores", {}).values():
                    if "placements" not in s: s["placements"] = root_placements.copy()

            # 🔹 Гарантируем структуру
            cfg.setdefault("stores", {})
            personalization = cfg.setdefault("personalization", {})
            personalization.pop("processed_folders", None)
            for key, value in DEFAULT_PERSONALIZATION.items():
                personalization.setdefault(key, value)
            for store_data in cfg["stores"].values():
                store_data.setdefault("types", DEFAULT_TYPES.copy())
                store_data.setdefault("placements", DEFAULT_PLACEMENTS.copy())
                store_data.setdefault("presets", {})

            if restore_presets:
                restore_store_presets(cfg)
            return cfg
        except Exception:
            pass

    return {"stores": {}, "personalization": DEFAULT_PERSONALIZATION.copy()}


def restore_store_presets(config):
    """Restore per-store tables once and retain the original named entries for recovery."""
    if config.get("store_presets_restored"):
        return False
    catalog = config.get("print_presets", {})
    profiles = config.get("profiles", {})
    if not catalog and not profiles:
        return False
    entries_by_store = {}
    for key, preset in catalog.items():
        for store in preset.get("stores", ()):
            default = config.get("preset_bindings", {}).get(store, {}).get("")
            priority = 0 if preset.get("legacy_store") == store else 1 if key == default else 2
            entries_by_store.setdefault(store, []).append((priority, preset))
    for store, bindings in config.get("profile_bindings", {}).items():
        for key in dict.fromkeys(bindings.values()):
            if key in profiles:
                priority = 1 if key == bindings.get("") else 2
                entries_by_store.setdefault(store, []).append((priority, profiles[key]))

    for store, entries in entries_by_store.items():
        settings = config["stores"].setdefault(store, {})
        types = settings.setdefault("types", DEFAULT_TYPES.copy())
        placements = settings.setdefault("placements", DEFAULT_PLACEMENTS.copy())
        for _, preset in sorted(entries, key=lambda entry: entry[0]):
            image_type, placement = preset["type"], preset["placement"]
            if image_type not in types:
                types.append(image_type)
            if placement not in placements:
                placements.append(placement)
            sizes = settings.setdefault("presets", {}).setdefault(image_type, {}).setdefault(placement, {})
            existing = {size.casefold() for size in sizes}
            for size, dimensions in preset.get("sizes", {}).items():
                if size.casefold() not in existing:
                    sizes[size] = dimensions
                    existing.add(size.casefold())
    config["store_presets_restored"] = True
    return True

def save_config(data: dict, path=None):
    path = CONFIG_PATH if path is None else path
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_path = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary_path, path)
    except Exception:
        try:
            os.unlink(temporary_path)
        except FileNotFoundError:
            pass
        raise

def get_personalization() -> dict:
    cfg = load_config()
    saved = cfg.get("personalization", {})
    result = DEFAULT_PERSONALIZATION.copy()
    result.update({key: bool(saved.get(key, value)) for key, value in result.items()})
    return result

def set_personalization(create_root_output_folder: bool, read_store_from_folder: bool,
                        auto_read_found_prints: bool | None = None):
    cfg = load_config()
    personalization = cfg.setdefault("personalization", {})
    personalization["create_root_output_folder"] = bool(create_root_output_folder)
    personalization["read_store_from_folder"] = bool(read_store_from_folder)
    if auto_read_found_prints is not None:
        personalization["auto_read_found_prints"] = bool(auto_read_found_prints)
    personalization.setdefault("folder_store_aliases", {})
    save_config(cfg)

def get_output_folder() -> str:
    return str(load_config()["personalization"].get("output_folder") or "")


def set_output_folder(path: str):
    cfg = load_config()
    cfg["personalization"]["output_folder"] = path
    save_config(cfg)


def get_found_prints_folder() -> str:
    return str(load_config().get("personalization", {}).get("found_prints_folder") or "")

def set_found_prints_folder(path: str):
    cfg = load_config()
    cfg.setdefault("personalization", {})["found_prints_folder"] = str(path or "")
    save_config(cfg)

def get_known_folder_store_tags() -> list:
    cfg = load_config()
    personalization = cfg.get("personalization", {})
    labels = {}
    for key, value in personalization.get("folder_store_aliases", {}).items():
        label = value.get("label") if isinstance(value, dict) else key
        if label:
            labels[_normalize_folder_store_tag(str(label))] = str(label).strip()
    for label in get_excluded_folder_tags():
        labels.setdefault(_normalize_folder_store_tag(label), label)
    root = Path(personalization.get("found_prints_folder") or "")
    if root.is_dir():
        try:
            folders = [item for item in root.iterdir() if item.is_dir()]
        except OSError:
            folders = []
        for folder in folders:
            matches = [match.group(1).strip() for match in re.finditer(r"\[([^\[\]]+)\]", folder.name) if match.group(1).strip()]
            if matches:
                labels.setdefault(_normalize_folder_store_tag(matches[-1]), matches[-1])
    return sorted(labels.values(), key=str.casefold)

def get_excluded_folder_tags() -> list:
    personalization = load_config().get("personalization", {})
    values = personalization.get("excluded_folder_tags")
    if values is None:
        old_stores = set(personalization.get("excluded_auto_stores", []))
        values = []
        for key, value in personalization.get("folder_store_aliases", {}).items():
            store = value.get("store") if isinstance(value, dict) else value
            label = value.get("label") if isinstance(value, dict) else key
            if store in old_stores and label:
                values.append(label)
    return [str(value).strip() for value in values if str(value).strip()]

def set_excluded_folder_tags(tags: list):
    cfg = load_config()
    personalization = cfg.setdefault("personalization", {})
    unique = {}
    for tag in tags:
        label = str(tag).strip()
        if label:
            unique[_normalize_folder_store_tag(label)] = label
    personalization["excluded_folder_tags"] = list(unique.values())
    personalization.pop("excluded_auto_stores", None)
    save_config(cfg)

def exclude_folder_tag(tag: str):
    tags = get_excluded_folder_tags()
    key = _normalize_folder_store_tag(tag)
    if key and all(_normalize_folder_store_tag(value) != key for value in tags):
        tags.append(tag.strip())
        set_excluded_folder_tags(tags)

def _normalize_folder_store_tag(tag: str) -> str:
    return re.sub(r"\s+", " ", tag.strip()).casefold()

def normalize_value_name(value: str) -> str:
    return re.sub(r"\s+", " ", str(value).strip()).casefold()

def get_value_colors(category: str) -> dict:
    if category not in {"types", "placements"}:
        return {}
    saved = load_config().get("value_colors", {}).get(category, {})
    return {
        normalize_value_name(name): str(color)
        for name, color in saved.items() if normalize_value_name(name) and color
    }

def get_value_color(category: str, value: str) -> str | None:
    return get_value_colors(category).get(normalize_value_name(value))

def save_value_colors(types: dict, placements: dict):
    cfg = load_config()
    cfg["value_colors"] = {
        "types": {
            normalize_value_name(name): str(color)
            for name, color in types.items() if normalize_value_name(name) and color
        },
        "placements": {
            normalize_value_name(name): str(color)
            for name, color in placements.items() if normalize_value_name(name) and color
        },
    }
    save_config(cfg)

def get_all_store_values(category: str) -> list:
    if category not in {"types", "placements"}:
        return []
    values = {}
    cfg = load_config()
    key = category
    fallback = DEFAULT_TYPES if category == "types" else DEFAULT_PLACEMENTS
    stores = cfg.get("stores", {})
    collections = [store.get(key, fallback) for store in stores.values()] or [fallback]
    for collection in collections:
        for value in collection:
            label = str(value).strip()
            if label:
                values.setdefault(normalize_value_name(label), label)
    return sorted(values.values(), key=str.casefold)

def get_folder_store_alias(tag: str) -> str | None:
    key = _normalize_folder_store_tag(tag)
    aliases = load_config().get("personalization", {}).get("folder_store_aliases", {})
    value = aliases.get(key)
    if isinstance(value, dict):
        return value.get("store") or None
    return value or None

def remember_folder_store_alias(tag: str, store: str) -> bool:
    key = _normalize_folder_store_tag(tag)
    if not key or not store:
        return False
    cfg = load_config()
    personalization = cfg.setdefault("personalization", {})
    aliases = personalization.setdefault("folder_store_aliases", {})
    if key in aliases:
        return False
    aliases[key] = {"label": tag.strip(), "store": store}
    save_config(cfg)
    return True

def get_folder_store_aliases() -> list:
    aliases = load_config().get("personalization", {}).get("folder_store_aliases", {})
    result = []
    for key, value in aliases.items():
        if isinstance(value, dict):
            label, store = value.get("label") or key, value.get("store") or ""
        else:
            label, store = key, value or ""
        result.append({"label": label, "store": store})
    return sorted(result, key=lambda item: item["label"].casefold())

def save_folder_store_aliases(entries: list):
    aliases = {}
    for entry in entries:
        label = str(entry.get("label") or "").strip()
        store = str(entry.get("store") or "").strip()
        key = _normalize_folder_store_tag(label)
        if not key or not store or key in aliases:
            raise ValueError("Связки содержат пустые значения или дубликаты")
        aliases[key] = {"label": label, "store": store}
    cfg = load_config()
    cfg.setdefault("personalization", {})["folder_store_aliases"] = aliases
    save_config(cfg)

def get_store_output_routes(store: str) -> dict:
    saved = load_config().get("personalization", {}).get("store_output_routes", {}).get(store, {})
    return {
        "all_types": str(saved.get("all_types") or ""),
        "specific_types": {
            str(image_type): str(folder)
            for image_type, folder in saved.get("specific_types", {}).items()
            if image_type and folder
        },
    }

def save_store_output_routes(store: str, all_types: str, specific_types: dict):
    cfg = load_config()
    routes = cfg.setdefault("personalization", {}).setdefault("store_output_routes", {})
    value = {
        "all_types": str(all_types or "").strip(),
        "specific_types": {
            str(image_type): str(folder).strip()
            for image_type, folder in specific_types.items() if image_type and str(folder).strip()
        },
    }
    if value["all_types"] or value["specific_types"]:
        routes[store] = value
    else:
        routes.pop(store, None)
    save_config(cfg)

def save_all_store_output_routes(routes_by_store: dict):
    cfg = load_config()
    saved = {}
    for store, routes in routes_by_store.items():
        all_types = str(routes.get("all_types") or "").strip()
        specific = {
            str(image_type): str(folder).strip()
            for image_type, folder in routes.get("specific_types", {}).items()
            if image_type and str(folder).strip()
        }
        if all_types or specific:
            saved[store] = {"all_types": all_types, "specific_types": specific}
    cfg.setdefault("personalization", {})["store_output_routes"] = saved
    save_config(cfg)

def get_store_output_route(store: str, image_type: str) -> str | None:
    routes = get_store_output_routes(store)
    return routes["specific_types"].get(image_type) or routes["all_types"] or None

def get_stores() -> list: return list(load_config().get("stores", {}).keys())

def get_trigu_preset_links(config=None):
    config = load_config() if config is None else config
    return config.get("personalization", {}).get("trigu_preset_links", {})

def save_trigu_preset_links(links):
    config = load_config()
    config["personalization"]["trigu_preset_links"] = {
        shop.strip(): preset for shop, preset in links.items() if shop.strip() and preset in config["stores"]
    }
    save_config(config)

def preset_for_supply(store, trigu_shop, config):
    key = normalize_value_name(trigu_shop)
    if key:
        for shop, preset in get_trigu_preset_links(config).items():
            if normalize_value_name(shop) == key and preset in config["stores"]:
                return preset
    if store in config["stores"]:
        return store
    return next((
        name for name, settings in config["stores"].items() if store and settings.get("history_scope") == store
    ), "")

def preset_history_scope(config, name):
    return config["stores"].get(name, {}).get("history_scope", name)

def _new_history_scope(config, name):
    if name in {preset_history_scope(config, store) for store in config["stores"]}:
        return f"{name} ({uuid4().hex[:8]})"
    return name

def change_preset_name(source, name, *, copy=False):
    config = load_config()
    stores = config["stores"]
    name = name.strip()
    if source not in stores or not name or any(
        normalize_value_name(name) == normalize_value_name(existing)
        for existing in stores if copy or existing != source
    ):
        return False
    if copy:
        scope = _new_history_scope(config, name)
        stores[name] = deepcopy(stores[source])
        stores[name]["history_scope"] = scope
    else:
        stores[source]["history_scope"] = preset_history_scope(config, source)
        config["stores"] = {name if key == source else key: value for key, value in stores.items()}
        personalization = config["personalization"]
        routes = personalization.get("store_output_routes", {})
        if source in routes:
            routes[name] = routes.pop(source)
        for label, entry in personalization.get("folder_store_aliases", {}).items():
            if isinstance(entry, dict) and entry.get("store") == source:
                entry["store"] = name
            elif entry == source:
                personalization["folder_store_aliases"][label] = name
        personalization["trigu_preset_links"] = {
            shop: name if preset == source else preset for shop, preset in get_trigu_preset_links(config).items()
        }
    save_config(config)
    return True

def get_store_types(store: str) -> list:
    return load_config().get("stores", {}).get(store, {}).get("types", DEFAULT_TYPES.copy())

def add_store_type(store: str, name: str):
    cfg = load_config()
    if store in cfg["stores"] and name not in cfg["stores"][store].get("types", []):
        cfg["stores"][store].setdefault("types", []).append(name)
        save_config(cfg)
        return True
    return False

def remove_store_type(store: str, name: str):
    cfg = load_config()
    if store in cfg["stores"] and name in cfg["stores"][store].get("types", []):
        cfg["stores"][store]["types"].remove(name)
        cfg["stores"][store].get("presets", {}).pop(name, None)
        save_config(cfg)
        return True
    return False

def get_store_placements(store: str) -> list:
    return load_config().get("stores", {}).get(store, {}).get("placements", DEFAULT_PLACEMENTS.copy())

def add_store_placement(store: str, name: str):
    cfg = load_config()
    if store in cfg["stores"] and name not in cfg["stores"][store].get("placements", []):
        cfg["stores"][store].setdefault("placements", []).append(name)
        save_config(cfg)
        return True
    return False

def remove_store_placement(store: str, name: str):
    cfg = load_config()
    if store in cfg["stores"] and name in cfg["stores"][store].get("placements", []):
        cfg["stores"][store]["placements"].remove(name)
        for placements in cfg["stores"][store].get("presets", {}).values():
            placements.pop(name, None)
        save_config(cfg)
        return True
    return False

def add_store(name: str):
    cfg = load_config()
    if name and all(normalize_value_name(name) != normalize_value_name(store) for store in cfg["stores"]):
        scope = _new_history_scope(cfg, name)
        cfg["stores"][name] = {
            "types": DEFAULT_TYPES.copy(),
            "placements": DEFAULT_PLACEMENTS.copy(),
            "history_scope": scope,
        }
        save_config(cfg)
        return True
    return False

def remove_store(name: str):
    cfg = load_config()
    if name in cfg["stores"]:
        del cfg["stores"][name]
        personalization = cfg.setdefault("personalization", {})
        aliases = personalization.setdefault("folder_store_aliases", {})
        for key in list(aliases):
            value = aliases[key]
            linked_store = value.get("store") if isinstance(value, dict) else value
            if linked_store == name:
                aliases.pop(key, None)
        personalization.setdefault("store_output_routes", {}).pop(name, None)
        personalization["trigu_preset_links"] = {
            shop: preset for shop, preset in get_trigu_preset_links(cfg).items() if preset != name
        }
        save_config(cfg)
        return True
    return False


def get_sizes_for(store, image_type, placement, config=None):
    config = load_config() if config is None else config
    return config["stores"].get(store, {}).get("presets", {}).get(image_type, {}).get(placement, {})


def save_sizes_for(store, image_type, placement, sizes):
    config = load_config()
    settings = config["stores"].setdefault(store, {})
    settings.setdefault("presets", {}).setdefault(image_type, {})[placement] = sizes
    save_config(config)
