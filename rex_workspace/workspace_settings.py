"""Persistent application-wide paths for the local workflow."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path, PureWindowsPath

from .app_paths import APP_DIR
from .directions import DEFAULT_DIRECTION, Direction, ShopDestination, condition_values, shop_identity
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
                # Only editable lines migrate. Confirmed runs live separately in workflow.db.
                fields.pop("manual_inbox", None)
                fields.pop("manual_outbox", None)
                if fields.get("layout") in ("manual", "manual_local"):
                    fields.update(layout="print", print_to_ready=True)
                    if fields.get("name") in ("Ручные · с ресайзом", "Ручные · без ресайза"):
                        fields["name"] = fields["name"].replace("Ручные", "Раскладка принтов", 1)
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


_ROUTE_FORMAT = "rex-workspace-directions"
_ROUTE_VERSION = 1


def _portable_rule(data: dict) -> Direction:
    """Reject incomplete or mistyped rules instead of silently broadening their filters."""
    if not isinstance(data, dict) or data.keys() != Direction.__dataclass_fields__.keys():
        raise ValueError("Неполное или неизвестное правило")
    for key in ("enabled", "resize", "loose_files", "print_to_ready"):
        if type(data[key]) is not bool:
            raise ValueError(f"Некорректный параметр {key}")
    if not all(isinstance(data[key], str) for key in ("key", "name", "layout", "final_folder")):
        raise ValueError("Проверьте название, этапы и папку")
    if not isinstance(data["shop_destinations"], list):
        raise ValueError("Некорректный список веток")
    for field in ("category", "shop", "marketplace", "except_categories", "default_shops", "default_marketplaces"):
        values = data[field]
        if not isinstance(values, (str, list)) or not all(
            isinstance(v, str) and v.strip() for v in condition_values(values)
        ):
            raise ValueError(f"Некорректный фильтр {field}")
    branches = []
    for branch in data["shop_destinations"]:
        if not isinstance(branch, dict) or not isinstance(branch.get("final_folder"), str):
            raise ValueError("Некорректная ветка")
        for field in ("shops", "marketplaces"):
            if not isinstance(branch.get(field), list) or not all(
                isinstance(v, str) and v.strip() for v in branch[field]
            ):
                raise ValueError("Некорректный фильтр ветки")
        branches.append(ShopDestination(**{**branch, "final_folder": branch["final_folder"].replace("\\", "/")}))
    for path in (data["final_folder"], *(b.final_folder for b in branches)):
        if PureWindowsPath(path.strip()).anchor or ".." in PureWindowsPath(path).parts:
            raise ValueError("Укажите относительный путь внутри !READY")
    return Direction(**{**data, "final_folder": data["final_folder"].replace("\\", "/"),
                        "shop_destinations": tuple(branches)})


def load_direction_config(path: Path, root: Path) -> tuple[Direction, ...]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, RecursionError) as error:
        raise ValueError("Не удалось прочитать JSON с направлениями.") from error
    if not isinstance(payload, dict) or payload.get("format") != _ROUTE_FORMAT:
        raise ValueError("Выберите файл направлений Rex Workspace.")
    if type(payload.get("version")) is not int or payload["version"] != _ROUTE_VERSION:
        raise ValueError("Версия файла направлений не поддерживается.")
    if not isinstance(payload.get("directions"), list):
        raise ValueError("В файле отсутствует список направлений.")
    rules = []
    keys = {DEFAULT_DIRECTION.key}
    assigned = set()
    for number, data in enumerate(payload["directions"], 1):
        try:
            rule = _portable_rule(data)
            if rule.key in keys or PureWindowsPath(rule.key).name != rule.key or ":" in rule.key:
                raise ValueError("Повторяющийся или недопустимый идентификатор")
            keys.add(rule.key)
            rule.validate(root)
            if rule.shop_pairs:
                categories = condition_values(rule.category)
                if (categories and len(rule.shop_pairs) != 1) or not rule.enabled or any((
                    rule.shop, rule.marketplace, rule.except_categories, rule.shop_destinations,
                    rule.default_shops, rule.default_marketplaces,
                )):
                    raise ValueError("Некорректное правило магазина")
                for pair in rule.shop_pairs:
                    for category in categories or ("",):
                        identity = (shop_identity(pair), category.strip().casefold())
                        if identity in assigned:
                            raise ValueError("Повторяется маршрут магазина или категории")
                        assigned.add(identity)
            rules.append(rule)
        except (TypeError, ValueError, OSError) as error:
            raise ValueError(f"Правило №{number}. {error}") from error
    return tuple(rules)


def save_direction_config(path: Path, rules: tuple[Direction, ...]) -> None:
    if path.resolve() == SETTINGS_FILE.resolve():
        raise ValueError("Выберите отдельный файл для экспорта направлений.")
    _atomic_json_write(path, {
        "format": _ROUTE_FORMAT, "version": _ROUTE_VERSION,
        "directions": [asdict(rule) for rule in rules],
    })
