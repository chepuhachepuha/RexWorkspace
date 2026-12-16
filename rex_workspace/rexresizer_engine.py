"""Core image resizing and print-history storage ported from RexResizer."""

from __future__ import annotations

import re
import sqlite3
import hashlib
import os
import shutil
import tempfile
from contextlib import closing, contextmanager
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


def _open_database(path: Path):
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
    if "range_id" not in columns:
        try:
            connection.execute("ALTER TABLE print_sizes ADD COLUMN range_id TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError:
            pass
    return connection


@contextmanager
def _connect(path: Path = DATABASE_FILE):
    with closing(_open_database(path)) as connection, connection:
        yield connection


def _has_reference_type(connection) -> bool:
    return "reference_type" in {row[1] for row in connection.execute("PRAGMA table_info(print_sizes)")}


def _has_range_id(connection) -> bool:
    return "range_id" in {row[1] for row in connection.execute("PRAGMA table_info(print_sizes)")}


def history_entry(base: str, size: str, store_scope: str = "", path: Path = DATABASE_FILE):
    with _connect(path) as connection:
        reference_column = "reference_type" if _has_reference_type(connection) else "'' AS reference_type"
        range_column = "range_id" if _has_range_id(connection) else "'' AS range_id"
        rows = connection.execute(
            f"""SELECT size_code,width,height,store,placement,image_type,
                       {reference_column},{range_column}
                FROM print_sizes WHERE store_scope=? AND base_name=? ORDER BY rowid DESC""",
            (store_scope, base),
        ).fetchall()
    size_key = normalise_size(size)
    row = next((item for item in rows if normalise_size(item["size_code"]) == size_key), None)
    if not row:
        config = load_config()
        for item in rows:
            size_range = range_for_size(item["store"], size, config)
            if size_range and (
                item["range_id"] == size_range["id"]
                or normalise_size(item["size_code"]) == normalise_size(size_range["name"])
            ):
                row = item
                break
    if not row:
        return None
    return {"width": row["width"], "height": row["height"], "store": row["store"], "placement": row["placement"], "type": row["image_type"], "reference_type": row["reference_type"]}


def article_defaults(base: str, store_scope: str = "", path: Path = DATABASE_FILE):
    """Return stable article parameters even when the requested shirt size is new."""
    try:
        with _connect(path) as connection:
            reference_column = "reference_type" if _has_reference_type(connection) else "'' AS reference_type"
            row = connection.execute(
                f"""SELECT store,placement,image_type,{reference_column}
                    FROM print_sizes WHERE store_scope=? AND base_name=? ORDER BY rowid DESC LIMIT 1""",
                (store_scope, base),
            ).fetchone()
    except sqlite3.Error:
        return None
    if not row:
        return None
    return {
        "store": row["store"], "placement": row["placement"],
        "type": row["image_type"], "reference_type": row["reference_type"],
    }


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
        range_column = "range_id" if _has_range_id(connection) else "'' AS range_id"
        rows = connection.execute(f"""
            SELECT size_code,width,height,store,image_type,placement,{reference_column},{range_column}
            FROM print_sizes WHERE store_scope='' AND base_name=? ORDER BY rowid
        """, (base,)).fetchall()
    config = load_config()
    grouped: dict[tuple, dict] = {}
    for row in rows:
        configured_ranges = store_ranges(row["store"], config)
        size_range = next((value for value in configured_ranges if value["id"] == row["range_id"]), None)
        size_range = size_range or range_for_size(row["store"], row["size_code"], config)
        display_size = size_range["name"] if size_range else row["size_code"]
        range_id = size_range["id"] if size_range else ""
        key = (
            row["store"], row["image_type"], row["placement"], row["reference_type"],
            range_id or normalise_size(display_size),
        )
        grouped[key] = {
            "size": display_size, "width": row["width"], "height": row["height"],
            "store": row["store"], "type": row["image_type"], "placement": row["placement"],
            "reference_type": row["reference_type"], "range_id": range_id,
            "range_members": list(size_range["sizes"]) if size_range else [],
        }
    return list(grouped.values())


def save_history(rows: list[tuple], path: Path = DATABASE_FILE) -> None:
    config = load_config()
    collapsed = {}
    for row in rows:
        normalised = tuple(row) + (("",) if len(row) == 8 else ())
        store_scope, base, size, width, height, store, placement, image_type, reference_type = normalised
        size_range = range_for_size(store, size, config)
        size_code = size_range["name"] if size_range else size
        range_id = size_range["id"] if size_range else ""
        scopes = [store_scope, ""] if store_scope else [""]
        for scope in scopes:
            value = (scope, base, size_code, width, height, store, placement, image_type, reference_type, range_id)
            collapsed[(scope, base, normalise_size(size_code))] = value
    expanded = list(collapsed.values())
    with _connect(path) as connection:
        with connection:
            for scope, base, size_code, _width, _height, store, placement, image_type, _reference_type, range_id in expanded:
                if not range_id:
                    continue
                size_range = next((value for value in store_ranges(store, config) if value["id"] == range_id), None)
                if not size_range:
                    continue
                member_keys = {normalise_size(value) for value in size_range["sizes"]}
                range_column = "range_id" if _has_range_id(connection) else "'' AS range_id"
                existing = connection.execute(
                    f"""SELECT rowid,size_code,{range_column} FROM print_sizes
                       WHERE store_scope=? AND base_name=? AND store=? AND placement=? AND image_type=?""",
                    (scope, base, store, placement, image_type),
                ).fetchall()
                obsolete = [
                    row["rowid"] for row in existing
                    if row["range_id"] == range_id
                    or normalise_size(row["size_code"]) in member_keys
                    or normalise_size(row["size_code"]) == normalise_size(size_code)
                ]
                connection.executemany("DELETE FROM print_sizes WHERE rowid=?", [(rowid,) for rowid in obsolete])
            if _has_reference_type(connection) and _has_range_id(connection):
                connection.executemany("""
                    INSERT INTO print_sizes(store_scope,base_name,size_code,width,height,store,placement,image_type,reference_type,range_id)
                    VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(store_scope,base_name,size_code) DO UPDATE SET
                    width=excluded.width,height=excluded.height,store=excluded.store,
                    placement=excluded.placement,image_type=excluded.image_type,
                    reference_type=excluded.reference_type,range_id=excluded.range_id
                """, expanded)
            elif _has_reference_type(connection):
                connection.executemany("""
                    INSERT INTO print_sizes(store_scope,base_name,size_code,width,height,store,placement,image_type,reference_type)
                    VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(store_scope,base_name,size_code) DO UPDATE SET
                    width=excluded.width,height=excluded.height,store=excluded.store,
                    placement=excluded.placement,image_type=excluded.image_type,
                    reference_type=excluded.reference_type
                """, [row[:9] for row in expanded])
            else:
                connection.executemany("""
                    INSERT INTO print_sizes(store_scope,base_name,size_code,width,height,store,placement,image_type)
                    VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(store_scope,base_name,size_code) DO UPDATE SET
                    width=excluded.width,height=excluded.height,store=excluded.store,
                    placement=excluded.placement,image_type=excluded.image_type
                """, [row[:8] for row in expanded])


def consolidate_print_ranges(path: Path = DATABASE_FILE, config: dict | None = None) -> int:
    """Migrate legacy per-size records to one canonical record per configured range."""
    config = config or load_config()
    try:
        with _connect(path) as connection:
            if not _has_range_id(connection):
                return 0
            rows = connection.execute("SELECT rowid,* FROM print_sizes ORDER BY rowid").fetchall()
            groups: dict[tuple, list] = {}
            for row in rows:
                ranges = store_ranges(row["store"], config)
                size_range = next((value for value in ranges if value["id"] == row["range_id"]), None)
                size_range = size_range or range_for_size(row["store"], row["size_code"], config)
                if not size_range:
                    continue
                key = (row["store_scope"], row["base_name"], size_range["id"])
                groups.setdefault(key, []).append((row, size_range))
            changed = 0
            with connection:
                for (_scope, _base, _range_id), values in groups.items():
                    latest, size_range = values[-1]
                    preset_info = range_preset_info(
                        latest["store"], latest["image_type"], latest["placement"], size_range["id"], config,
                        allow_legacy=False,
                    )
                    dimensions = preset_info["value"] or (latest["width"], latest["height"])
                    rowids = [row["rowid"] for row, _value in values]
                    already_canonical = (
                        len(values) == 1
                        and latest["range_id"] == size_range["id"]
                        and normalise_size(latest["size_code"]) == normalise_size(size_range["name"])
                        and (latest["width"], latest["height"]) == tuple(dimensions)
                    )
                    if already_canonical:
                        continue
                    connection.executemany("DELETE FROM print_sizes WHERE rowid=?", [(rowid,) for rowid in rowids])
                    connection.execute("""
                        INSERT INTO print_sizes(
                            store_scope,base_name,size_code,width,height,store,placement,image_type,reference_type,range_id
                        ) VALUES(?,?,?,?,?,?,?,?,?,?)
                    """, (
                        latest["store_scope"], latest["base_name"], size_range["name"],
                        dimensions[0], dimensions[1], latest["store"], latest["placement"],
                        latest["image_type"], latest["reference_type"], size_range["id"],
                    ))
                    changed += len(values)
            return changed
    except sqlite3.Error:
        return 0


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
    entered_size = str(values.get("size") or "").strip()
    if not entered_size:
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
    config = load_config()
    configured_ranges = store_ranges(store, config)
    previous_member_keys = {normalise_size(value) for value in values.get("range_members", [])}
    size_range = next(
        (item for item in configured_ranges if normalise_size(item["name"]) == normalise_size(entered_size)),
        None,
    ) or range_for_size(store, entered_size, config) or next(
        (
            item for item in configured_ranges
            if previous_member_keys
            and {normalise_size(value) for value in item["sizes"]} == previous_member_keys
        ),
        None,
    )
    size = size_range["name"] if size_range else entered_size
    range_id = size_range["id"] if size_range else ""
    original_range_id = str(values.get("range_id") or "")
    original_store = str(values.get("original_store") or store)
    original_type = str(values.get("original_type") or image_type)
    original_placement = str(values.get("original_placement") or placement)
    with _connect(path) as connection:
        candidates = connection.execute("SELECT rowid,* FROM print_sizes WHERE base_name=?", (base,)).fetchall()
        old_range = next((item for item in store_ranges(original_store, config) if item["id"] == original_range_id), None)
        old_member_keys = {normalise_size(value) for value in old_range["sizes"]} if old_range else set()
        rows = []
        for row in candidates:
            same_metadata = (
                str(row["store"] or "") == original_store
                and str(row["image_type"] or "") == original_type
                and str(row["placement"] or "") == original_placement
            )
            if original_range_id and same_metadata and (
                (_has_range_id(connection) and row["range_id"] == original_range_id)
                or normalise_size(row["size_code"]) in old_member_keys
                or (old_range and normalise_size(row["size_code"]) == normalise_size(old_range["name"]))
            ):
                rows.append(row)
            elif not original_range_id and normalise_size(row["size_code"]) == normalise_size(original_size):
                rows.append(row)
        if not rows:
            raise ValueError("Запись больше не существует")
        selected_rowids = {row["rowid"] for row in rows}
        for row in candidates:
            if row["rowid"] in selected_rowids:
                continue
            same_target = (
                range_id and _has_range_id(connection) and row["range_id"] == range_id
            ) or normalise_size(row["size_code"]) == normalise_size(size)
            if same_target:
                raise ValueError(f"Размер «{size}» уже существует у этого артикула")
        old_stores = {str(row["store"] or "") for row in rows}
        scopes = {"" if not row["store_scope"] else store for row in rows}
        with connection:
            connection.executemany("DELETE FROM print_sizes WHERE rowid=?", [(rowid,) for rowid in selected_rowids])
            for scope in scopes:
                connection.execute("""
                    INSERT INTO print_sizes(store_scope,base_name,size_code,width,height,store,placement,image_type,reference_type,range_id)
                    VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(store_scope,base_name,size_code) DO UPDATE SET
                    width=excluded.width,height=excluded.height,store=excluded.store,
                    placement=excluded.placement,image_type=excluded.image_type,
                    reference_type=excluded.reference_type,range_id=excluded.range_id
                """, (scope, base, size, width, height, store, placement, image_type, reference_type, range_id))
            for old_store in old_stores:
                _copy_or_move_preview(connection, base, old_store, store, previews_dir)
    return {
        "size": size, "width": width, "height": height, "store": store,
        "type": image_type, "reference_type": reference_type, "placement": placement,
        "range_id": range_id, "range_members": list(size_range["sizes"]) if size_range else [],
    }


def sync_article_range_dimensions(
    base: str,
    store: str,
    image_type: str,
    placement: str,
    members: list[str],
    width,
    height,
    path: Path = DATABASE_FILE,
) -> int:
    """Keep every saved shirt size in one article range on the same dimensions."""
    member_keys = {normalise_size(value) for value in members}
    if not member_keys:
        return 0
    with _connect(path) as connection:
        size_range = next(
            (value for value in store_ranges(store) if {normalise_size(item) for item in value["sizes"]} == member_keys),
            None,
        )
        rows = connection.execute(
            """SELECT rowid,size_code,range_id FROM print_sizes
               WHERE base_name=? AND store=? AND image_type=? AND placement=?""",
            (base, store, image_type, placement),
        ).fetchall()
        rowids = [
            row["rowid"] for row in rows
            if normalise_size(row["size_code"]) in member_keys
            or (size_range and row["range_id"] == size_range["id"])
            or (size_range and normalise_size(row["size_code"]) == normalise_size(size_range["name"]))
        ]
        with connection:
            connection.executemany(
                "UPDATE print_sizes SET width=?,height=? WHERE rowid=?",
                [(width, height, rowid) for rowid in rowids],
            )
    return len(rowids)


def sync_database_range_dimensions(
    store: str,
    image_type: str,
    placement: str,
    members: list[str],
    width,
    height,
    path: Path = DATABASE_FILE,
) -> int:
    """Apply a range preset to matching existing records without changing size codes."""
    member_keys = {normalise_size(value) for value in members}
    if not member_keys:
        return 0
    try:
        with _connect(path) as connection:
            size_range = next(
                (value for value in store_ranges(store) if {normalise_size(item) for item in value["sizes"]} == member_keys),
                None,
            )
            rows = connection.execute(
                """SELECT rowid,size_code,range_id FROM print_sizes
                   WHERE store=? AND image_type=? AND placement=?""",
                (store, image_type, placement),
            ).fetchall()
            rowids = [
                row["rowid"] for row in rows
                if normalise_size(row["size_code"]) in member_keys
                or (size_range and row["range_id"] == size_range["id"])
                or (size_range and normalise_size(row["size_code"]) == normalise_size(size_range["name"]))
            ]
            with connection:
                connection.executemany(
                    "UPDATE print_sizes SET width=?,height=? WHERE rowid=?",
                    [(width, height, rowid) for rowid in rowids],
                )
    except sqlite3.Error:
        return 0
    return len(rowids)


def build_image_data(path: str, store_scope: str = "") -> dict:
    parsed = parse_filename(Path(path).name, ["Грудь", "Спина", "Двойные", "Двойные (в высоту)"])
    data = {"path": path, "name": Path(path).name, **parsed, "store": store_scope, "type": "", "width": "", "height": "", "status": "Ожидание", "manual": False, "manual_axes": set(), "reference_type": "", "generated_sizes": {}}
    saved = history_entry(data["base"], data["size"], store_scope)
    if saved:
        data.update({"store": saved["store"], "type": saved["type"], "placement": saved["placement"], "width": saved["width"] or "", "height": saved["height"] or "", "manual": saved["type"] == "Особенные", "reference_type": saved["reference_type"]})
    else:
        defaults = article_defaults(data["base"], store_scope)
        if defaults:
            data.update({
                "store": defaults["store"], "type": defaults["type"],
                "placement": defaults["placement"], "reference_type": defaults["reference_type"],
                "manual": defaults["type"] == "Особенные",
            })
            apply_preset(data, config=load_config())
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
