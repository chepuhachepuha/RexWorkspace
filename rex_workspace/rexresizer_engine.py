"""Core image resizing and print-history storage ported from RexResizer."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

from .rexresizer_settings import DATABASE_FILE, preset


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
            PRIMARY KEY (store_scope, base_name, size_code)
        )
    """)
    return connection


def history_entry(base: str, size: str, store_scope: str = "", path: Path = DATABASE_FILE):
    with _connect(path) as connection:
        row = connection.execute(
            "SELECT width,height,store,placement,image_type FROM print_sizes WHERE store_scope=? AND base_name=? AND size_code=?",
            (store_scope, base, size),
        ).fetchone()
    if not row:
        return None
    return {"width": row["width"], "height": row["height"], "store": row["store"], "placement": row["placement"], "type": row["image_type"]}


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
        rows = connection.execute("""
            SELECT size_code,width,height,store,image_type,placement
            FROM print_sizes WHERE store_scope='' AND base_name=? ORDER BY rowid
        """, (base,)).fetchall()
    return [
        {
            "size": row["size_code"], "width": row["width"], "height": row["height"],
            "store": row["store"], "type": row["image_type"], "placement": row["placement"],
        }
        for row in rows
    ]


def save_history(rows: list[tuple], path: Path = DATABASE_FILE) -> None:
    expanded = []
    for row in rows:
        expanded.append(row)
        if row[0]:
            expanded.append(("", *row[1:]))
    with _connect(path) as connection:
        with connection:
            connection.executemany("""
                INSERT INTO print_sizes(store_scope,base_name,size_code,width,height,store,placement,image_type)
                VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(store_scope,base_name,size_code) DO UPDATE SET
                width=excluded.width,height=excluded.height,store=excluded.store,
                placement=excluded.placement,image_type=excluded.image_type
            """, expanded)


def build_image_data(path: str, store_scope: str = "") -> dict:
    parsed = parse_filename(Path(path).name, ["Грудь", "Спина", "Двойные", "Двойные (в высоту)"])
    data = {"path": path, "name": Path(path).name, **parsed, "store": store_scope, "type": "", "width": "", "height": "", "status": "Ожидание"}
    saved = history_entry(data["base"], data["size"], store_scope)
    if saved:
        data.update({"store": saved["store"], "type": saved["type"], "placement": saved["placement"], "width": saved["width"] or "", "height": saved["height"] or ""})
    return data


def apply_preset(data: dict, clear_if_missing: bool = False) -> None:
    value = preset(data["store"], data["type"], data["placement"], data["size"])
    if value:
        data["width"] = "" if value[0] is None else value[0]
        data["height"] = "" if value[1] is None else value[1]
    elif clear_if_missing:
        data["width"] = ""
        data["height"] = ""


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
            self.signals.finished.emit(self.index, True, "")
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
