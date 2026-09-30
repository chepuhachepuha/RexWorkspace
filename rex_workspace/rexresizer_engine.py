"""Core image resizing and print-history storage ported from RexResizer."""

from __future__ import annotations

import re
import sqlite3
import hashlib
import os
import shutil
import tempfile
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

from .rexresizer_settings import (
    DATABASE_FILE,
    PREVIEWS_DIR,
    load_config,
    normalise_size,
    preset,
    range_for_size,
    range_preset_info,
    store_ranges,
)


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
BLOCKED_EXTENSIONS = {".pdf", ".tif", ".tiff"}
OUTPUT_FOLDER = "!Измененные размеры"
Image.MAX_IMAGE_PIXELS = None


def parse_filename(filename: str, placements: list[str]) -> dict:
    match = re.search(r"\[([^\]]+)\]", filename)
    if not match:
        return {"base": Path(filename).stem, "size": "", "placement": "Грудь"}
    raw = match.group(1).strip()
    parts = raw.split()
    placement_map = {value.casefold(): value for value in placements}
    placement = placement_map.get(parts[-1].casefold()) if parts else None
    size = " ".join(parts[:-1]) if placement and len(parts) > 1 else raw
    base = re.sub(r"^\d+\.\s*", "", filename[:match.start()].strip()).strip()
    return {"base": base, "size": size, "placement": placement or "Грудь"}


def resize_to_cm(source: str, width_cm: float | None, height_cm: float | None, destination: str) -> None:
    with Image.open(source) as opened:
        image = opened.convert("RGBA")
    original_width, original_height = image.size
    if not width_cm and not height_cm:
        raise ValueError("Не указана ни ширина, ни высота")
    width_px = round(width_cm / 2.54 * 300) if width_cm else None
    height_px = round(height_cm / 2.54 * 300) if height_cm else None
    if width_px and height_px:
        scale = min(width_px / original_width, height_px / original_height)
    elif width_px:
        scale = width_px / original_width
    else:
        scale = height_px / original_height
    resized = image.resize(
        (max(1, round(original_width * scale)), max(1, round(original_height * scale))),
        Image.Resampling.LANCZOS,
    )
    extension = Path(destination).suffix.casefold()
    if extension in {".jpg", ".jpeg"}:
        background = Image.new("RGB", resized.size, (255, 255, 255))
        background.paste(resized, mask=resized.getchannel("A"))
        resized = background
    resized.save(destination, dpi=(300, 300), quality=95 if extension in {".jpg", ".jpeg"} else None)


def _connect(path: Path = DATABASE_FILE):
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("""
        CREATE TABLE IF NOT EXISTS print_sizes (
            store_scope TEXT NOT NULL DEFAULT '', base_name TEXT NOT NULL,
            size_code TEXT NOT NULL, width REAL, height REAL, store TEXT NOT NULL DEFAULT '',
            placement TEXT NOT NULL DEFAULT '', image_type TEXT NOT NULL DEFAULT '',
            reference_type TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (store_scope, base_name, size_code)
        )
    """)
    try:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS print_previews (
                store TEXT NOT NULL, base_name TEXT NOT NULL,
                file_name TEXT NOT NULL, source_name TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (store, base_name)
            )
        """)
    except sqlite3.OperationalError:
        pass
    columns = {row[1] for row in connection.execute("PRAGMA table_info(print_sizes)")}
    if "reference_type" not in columns:
        try:
            connection.execute("ALTER TABLE print_sizes ADD COLUMN reference_type TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError:
            # Read-only inspection remains available; a normal app launch performs the migration.
            pass
    return connection


def _has_reference_type(connection) -> bool:
    return "reference_type" in {row[1] for row in connection.execute("PRAGMA table_info(print_sizes)")}


def history_entry(base: str, size: str, store_scope: str = "", path: Path = DATABASE_FILE):
    with _connect(path) as connection:
        reference_column = "reference_type" if _has_reference_type(connection) else "'' AS reference_type"
        row = connection.execute(
            f"SELECT width,height,store,placement,image_type,{reference_column} FROM print_sizes WHERE store_scope=? AND base_name=? AND size_code=?",
            (store_scope, base, size),
        ).fetchone()
    if not row:
        return None
    return {"width": row["width"], "height": row["height"], "store": row["store"], "placement": row["placement"], "type": row["image_type"], "reference_type": row["reference_type"]}


def print_names(store: str | None = None, path: Path = DATABASE_FILE) -> list[str]:
    with _connect(path) as connection:
        if store:
            rows = connection.execute(
                "SELECT DISTINCT base_name FROM print_sizes WHERE store=? ORDER BY base_name COLLATE NOCASE",
                (store,),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT DISTINCT base_name FROM print_sizes ORDER BY base_name COLLATE NOCASE"
            ).fetchall()
    return [row["base_name"] for row in rows]


def print_sizes(base: str, path: Path = DATABASE_FILE) -> list[dict]:
    with _connect(path) as connection:
        reference_column = "reference_type" if _has_reference_type(connection) else "'' AS reference_type"
        rows = connection.execute(f"""
            SELECT size_code,width,height,store,image_type,placement,{reference_column}
            FROM print_sizes WHERE store_scope='' AND base_name=? ORDER BY rowid
        """, (base,)).fetchall()
    return [
        {
            "size": row["size_code"], "width": row["width"], "height": row["height"],
            "store": row["store"], "type": row["image_type"], "placement": row["placement"],
            "reference_type": row["reference_type"],
        }
        for row in rows
    ]


def save_history(rows: list[tuple], path: Path = DATABASE_FILE) -> None:
    expanded = []
    for row in rows:
        normalised = tuple(row) + (("",) if len(row) == 8 else ())
        expanded.append(normalised)
        if normalised[0]:
            expanded.append(("", *normalised[1:]))
    with _connect(path) as connection:
        with connection:
            if _has_reference_type(connection):
                connection.executemany("""
                    INSERT INTO print_sizes(store_scope,base_name,size_code,width,height,store,placement,image_type,reference_type)
                    VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(store_scope,base_name,size_code) DO UPDATE SET
                    width=excluded.width,height=excluded.height,store=excluded.store,
                    placement=excluded.placement,image_type=excluded.image_type,
                    reference_type=excluded.reference_type
                """, expanded)
            else:
                connection.executemany("""
                    INSERT INTO print_sizes(store_scope,base_name,size_code,width,height,store,placement,image_type)
                    VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(store_scope,base_name,size_code) DO UPDATE SET
                    width=excluded.width,height=excluded.height,store=excluded.store,
                    placement=excluded.placement,image_type=excluded.image_type
                """, [row[:8] for row in expanded])


def _preview_file_name(store: str, base: str) -> str:
    digest = hashlib.sha256(f"{store}\0{base}".encode("utf-8")).hexdigest()
    return f"{digest}.webp"


def create_print_preview(
    source: str,
    store: str,
    base: str,
    path: Path = DATABASE_FILE,
    previews_dir: Path = PREVIEWS_DIR,
) -> dict:
    if not store.strip():
        raise ValueError("не указан магазин")
    if not base.strip():
        raise ValueError("не указан артикул")
    previews_dir.mkdir(parents=True, exist_ok=True)
    file_name = _preview_file_name(store, base)
    destination = previews_dir / file_name
    descriptor, temporary_name = tempfile.mkstemp(prefix=".preview-", suffix=".tmp", dir=previews_dir)
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        with Image.open(source) as opened:
            image = ImageOps.exif_transpose(opened).convert("RGBA")
            image.thumbnail((640, 640), Image.Resampling.LANCZOS)
            image.save(temporary, format="WEBP", quality=60, method=4)
        os.replace(temporary, destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    updated_at = datetime.now(timezone.utc).isoformat()
    with _connect(path) as connection:
        with connection:
            connection.execute("""
                INSERT INTO print_previews(store,base_name,file_name,source_name,updated_at)
                VALUES(?,?,?,?,?) ON CONFLICT(store,base_name) DO UPDATE SET
                file_name=excluded.file_name,source_name=excluded.source_name,
                updated_at=excluded.updated_at
            """, (store, base, file_name, Path(source).name, updated_at))
    return {"store": store, "base": base, "path": str(destination), "source_name": Path(source).name, "updated_at": updated_at}


def print_preview(base: str, store: str, path: Path = DATABASE_FILE, previews_dir: Path = PREVIEWS_DIR) -> dict | None:
    if not base or not store:
        return None
    try:
        with _connect(path) as connection:
            row = connection.execute(
                "SELECT file_name,source_name,updated_at FROM print_previews WHERE store=? AND base_name=?",
                (store, base),
            ).fetchone()
    except sqlite3.OperationalError:
        return None
    if not row:
        return None
    return {
        "store": store,
        "base": base,
        "path": str(previews_dir / row["file_name"]),
        "source_name": row["source_name"],
        "updated_at": row["updated_at"],
    }


def _copy_or_move_preview(connection, base: str, old_store: str, new_store: str, previews_dir: Path) -> None:
    if not old_store or not new_store or old_store == new_store:
        return
    row = connection.execute(
        "SELECT file_name,source_name,updated_at FROM print_previews WHERE store=? AND base_name=?",
        (old_store, base),
    ).fetchone()
    if not row:
        return
    target = connection.execute(
        "SELECT 1 FROM print_previews WHERE store=? AND base_name=?", (new_store, base)
    ).fetchone()
    old_path = previews_dir / row["file_name"]
    new_name = _preview_file_name(new_store, base)
    new_path = previews_dir / new_name
    old_still_used = connection.execute(
        "SELECT 1 FROM print_sizes WHERE base_name=? AND store=? LIMIT 1", (base, old_store)
    ).fetchone()
    if not target and old_path.is_file():
        previews_dir.mkdir(parents=True, exist_ok=True)
        if old_still_used:
            shutil.copy2(old_path, new_path)
        else:
            os.replace(old_path, new_path)
        connection.execute(
            "INSERT INTO print_previews(store,base_name,file_name,source_name,updated_at) VALUES(?,?,?,?,?)",
            (new_store, base, new_name, row["source_name"], datetime.now(timezone.utc).isoformat()),
        )
    if not old_still_used:
        connection.execute("DELETE FROM print_previews WHERE store=? AND base_name=?", (old_store, base))
        if old_path != new_path:
            old_path.unlink(missing_ok=True)


def update_print_size(
    base: str,
    original_size: str,
    values: dict,
    path: Path = DATABASE_FILE,
    previews_dir: Path = PREVIEWS_DIR,
) -> dict:
    size = str(values.get("size") or "").strip()
    if not size:
        raise ValueError("Размер не может быть пустым")
    try:
        width = float(values["width"]) if str(values.get("width") or "").strip() else None
        height = float(values["height"]) if str(values.get("height") or "").strip() else None
    except (TypeError, ValueError):
        raise ValueError("Ширина и высота должны быть числами") from None
    if width is None and height is None:
        raise ValueError("Укажите ширину или высоту")
    store = str(values.get("store") or "").strip()
    image_type = str(values.get("type") or "").strip()
    reference_type = str(values.get("reference_type") or "").strip()
    placement = str(values.get("placement") or "").strip()
    with _connect(path) as connection:
        rows = connection.execute(
            "SELECT * FROM print_sizes WHERE base_name=? AND size_code=?", (base, original_size)
        ).fetchall()
        if not rows:
            raise ValueError("Запись больше не существует")
        if normalise_size(size) != normalise_size(original_size):
            existing_sizes = connection.execute(
                "SELECT DISTINCT size_code FROM print_sizes WHERE base_name=?", (base,)
            ).fetchall()
            if any(normalise_size(row["size_code"]) == normalise_size(size) for row in existing_sizes):
                raise ValueError(f"Размер «{size}» уже существует у этого артикула")
        old_stores = {str(row["store"] or "") for row in rows}
        with connection:
            connection.execute("DELETE FROM print_sizes WHERE base_name=? AND size_code=?", (base, original_size))
            for row in rows:
                scope = "" if not row["store_scope"] else store
                connection.execute("""
                    INSERT INTO print_sizes(store_scope,base_name,size_code,width,height,store,placement,image_type,reference_type)
                    VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(store_scope,base_name,size_code) DO UPDATE SET
                    width=excluded.width,height=excluded.height,store=excluded.store,
                    placement=excluded.placement,image_type=excluded.image_type,
                    reference_type=excluded.reference_type
                """, (scope, base, size, width, height, store, placement, image_type, reference_type))
            for old_store in old_stores:
                _copy_or_move_preview(connection, base, old_store, store, previews_dir)
    return {
        "size": size, "width": width, "height": height, "store": store,
        "type": image_type, "reference_type": reference_type, "placement": placement,
    }


def build_image_data(path: str, store_scope: str = "") -> dict:
    parsed = parse_filename(Path(path).name, ["Грудь", "Спина", "Двойные", "Двойные (в высоту)"])
    data = {"path": path, "name": Path(path).name, **parsed, "store": store_scope, "type": "", "width": "", "height": "", "status": "Ожидание", "manual": False, "manual_axes": set(), "reference_type": "", "generated_sizes": {}}
    saved = history_entry(data["base"], data["size"], store_scope)
    if saved:
        data.update({"store": saved["store"], "type": saved["type"], "placement": saved["placement"], "width": saved["width"] or "", "height": saved["height"] or "", "manual": saved["type"] == "Особенные", "reference_type": saved["reference_type"]})
    return data


def apply_preset(data: dict, clear_if_missing: bool = False, config: dict | None = None) -> None:
    config = config or load_config()
    size_range = range_for_size(data["store"], data["size"], config)
    info = range_preset_info(
        data["store"], data["type"], data["placement"], size_range["id"], config, allow_legacy=False
    ) if size_range else {"value": None}
    value = info["value"] or preset(data["store"], data["type"], data["placement"], data["size"], config)
    if value:
        data["width"] = "" if value[0] is None else value[0]
        data["height"] = "" if value[1] is None else value[1]
    elif clear_if_missing:
        data["width"] = ""
        data["height"] = ""


def _number(value):
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def ordered_range_values(store: str, image_type: str, placement: str, config: dict | None = None) -> list[dict]:
    config = config or load_config()
    result = []
    for value in store_ranges(store, config):
        info = range_preset_info(store, image_type, placement, value["id"], config, allow_legacy=False)
        dimensions = info["value"]
        result.append({**value, "width": _number(dimensions[0]) if dimensions else None, "height": _number(dimensions[1]) if dimensions else None, "source": info["source"], "conflict": info["conflict"]})
    return result


def range_deltas(store: str, image_type: str, placement: str, config: dict | None = None) -> list[dict]:
    values = ordered_range_values(store, image_type, placement, config)
    result = []
    for current, following in zip(values, values[1:]):
        result.append({
            "from": current["id"], "to": following["id"],
            "width": following["width"] - current["width"] if current["width"] is not None and following["width"] is not None else None,
            "height": following["height"] - current["height"] if current["height"] is not None and following["height"] is not None else None,
        })
    return result


def reference_candidates(store: str, placement: str, shirt_size: str, width, height, config: dict | None = None) -> list[tuple[str, float]]:
    config = config or load_config()
    anchor = range_for_size(store, shirt_size, config)
    manual_width, manual_height = _number(width), _number(height)
    if not anchor or (manual_width is None and manual_height is None):
        return []
    candidates = []
    image_types = config.get("stores", {}).get(store, {}).get("types", [])
    for image_type in image_types:
        if normalise_size(image_type) == normalise_size("Особенные"):
            continue
        info = range_preset_info(store, image_type, placement, anchor["id"], config)
        dimensions = info["value"]
        if not dimensions:
            continue
        candidate_width, candidate_height = _number(dimensions[0]), _number(dimensions[1])
        if manual_width is not None and candidate_width is None:
            continue
        if manual_height is not None and candidate_height is None:
            continue
        distance = (abs(manual_width - candidate_width) if manual_width is not None else 0) + (abs(manual_height - candidate_height) if manual_height is not None else 0)
        candidates.append((image_type, round(distance, 6)))
    return sorted(candidates, key=lambda value: (value[1], value[0].casefold()))


@dataclass(frozen=True)
class SpecialSizePlan:
    reference_type: str
    sizes: dict[str, tuple[float | None, float | None]]
    warnings: tuple[str, ...] = ()


def calculate_special_sizes(store: str, placement: str, anchor_size: str, width, height, reference_type: str, config: dict | None = None) -> SpecialSizePlan:
    config = config or load_config()
    ranges = ordered_range_values(store, reference_type, placement, config)
    anchor = range_for_size(store, anchor_size, config)
    if not anchor:
        return SpecialSizePlan(reference_type, {}, (f"Размер «{anchor_size}» не входит в диапазоны магазина",))
    anchor_index = next((index for index, value in enumerate(ranges) if value["id"] == anchor["id"]), -1)
    if anchor_index < 0:
        return SpecialSizePlan(reference_type, {}, ("Исходный диапазон не найден",))
    deltas = range_deltas(store, reference_type, placement, config)
    anchor_width, anchor_height = _number(width), _number(height)
    range_dimensions: dict[int, list[float | None]] = {anchor_index: [anchor_width, anchor_height]}
    warnings = []
    for index in range(anchor_index, len(ranges) - 1):
        previous = range_dimensions[index]
        delta = deltas[index]
        current = [
            previous[0] + delta["width"] if previous[0] is not None and delta["width"] is not None else None,
            previous[1] + delta["height"] if previous[1] is not None and delta["height"] is not None else None,
        ]
        range_dimensions[index + 1] = current
        if (previous[0] is not None and current[0] is None) or (previous[1] is not None and current[1] is None):
            warnings.append(f"Нет полного перехода {ranges[index]['name']} → {ranges[index + 1]['name']}")
    for index in range(anchor_index - 1, -1, -1):
        following = range_dimensions[index + 1]
        delta = deltas[index]
        current = [
            following[0] - delta["width"] if following[0] is not None and delta["width"] is not None else None,
            following[1] - delta["height"] if following[1] is not None and delta["height"] is not None else None,
        ]
        range_dimensions[index] = current
        if (following[0] is not None and current[0] is None) or (following[1] is not None and current[1] is None):
            warnings.append(f"Нет полного перехода {ranges[index]['name']} → {ranges[index + 1]['name']}")
    sizes = {}
    for index, value in enumerate(ranges):
        dimensions = range_dimensions.get(index, [None, None])
        for size in value["sizes"]:
            sizes[size] = tuple(round(number, 4) if number is not None else None for number in dimensions)
    return SpecialSizePlan(reference_type, sizes, tuple(dict.fromkeys(warnings)))


class _ResizeSignals(QObject):
    finished = Signal(int, bool, str)


class _ResizeWorker(QRunnable):
    def __init__(self, index: int, task: dict):
        super().__init__()
        self.index = index
        self.task = task
        self.signals = _ResizeSignals()

    @Slot()
    def run(self):
        try:
            resize_to_cm(self.task["path"], self.task["width"], self.task["height"], self.task["output"])
            warning = ""
            try:
                create_print_preview(
                    self.task["path"], self.task.get("store", ""), self.task.get("base", "")
                )
            except Exception as error:
                warning = f"миниатюра не сохранена: {error}"
            self.signals.finished.emit(self.index, True, warning)
        except Exception as error:
            self.signals.finished.emit(self.index, False, str(error))


class ResizeService(QObject):
    item_finished = Signal(int, bool, str)
    batch_finished = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(4)
        self.workers = set()
        self.remaining = 0

    def process(self, tasks: list[dict]) -> int:
        self.remaining = len(tasks)
        if not tasks:
            self.batch_finished.emit()
            return 0
        for index, task in enumerate(tasks):
            worker = _ResizeWorker(index, task)
            self.workers.add(worker)
            worker.signals.finished.connect(lambda row, ok, error, current=worker: self._done(current, row, ok, error))
            self.pool.start(worker)
        return len(tasks)

    def _done(self, worker, row: int, ok: bool, error: str):
        self.workers.discard(worker)
        self.item_finished.emit(row, ok, error)
        self.remaining -= 1
        if self.remaining <= 0:
            self.batch_finished.emit()
