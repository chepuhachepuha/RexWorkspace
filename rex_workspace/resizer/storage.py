"""Reuse the existing Workspace data directory and import older data on startup."""

import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile

from ..rexresizer_settings import APP_DIR as DATA_DIR, LEGACY_DIR


def prepare_data(destination=DATA_DIR, source=LEGACY_DIR):
    from . import config_manager

    destination.mkdir(parents=True, exist_ok=True)
    settings = destination / "settings.json"
    if not settings.exists() and (source / settings.name).is_file():
        shutil.copy2(source / settings.name, settings)

    history = destination / "history.db"
    if not history.exists():
        legacy_json = source / "history.json"
        if legacy_json.is_file() and not (destination / legacy_json.name).exists():
            shutil.copy2(legacy_json, destination / legacy_json.name)
        legacy_history = source / history.name
        if legacy_history.is_file():
            with NamedTemporaryFile(dir=destination, suffix=".db", delete=False) as temporary:
                snapshot = Path(temporary.name)
            try:
                _copy_sqlite(legacy_history, snapshot)
                os.replace(snapshot, history)
            finally:
                snapshot.unlink(missing_ok=True)

    config = config_manager.load_config(settings, restore_presets=False)
    restored = config_manager.restore_store_presets(config)
    ranges = {} if config.get("workspace_ranges_expanded") else _expand_presets(config)
    if ranges and history.is_file():
        _expand_history(history, ranges)
    if ranges:
        config["workspace_ranges_expanded"] = True
    if ranges or restored or not settings.exists():
        config_manager.save_config(config, settings)


def _copy_sqlite(source, destination):
    uri = source.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(destination)) as target:
        try:
            with closing(sqlite3.connect(uri, uri=True)) as legacy:
                legacy.backup(target)
            return
        except sqlite3.OperationalError as error:
            if (error.sqlite_errorcode & 255) != sqlite3.SQLITE_CANTOPEN:
                raise
            # A checkpointed WAL database may still require sidecars to open normally.
            # On read-only storage, SQLite can read the main file when no WAL is present.
            if source.with_name(source.name + "-wal").exists():
                raise
            before = source.stat()
            with closing(sqlite3.connect(uri + "&immutable=1", uri=True)) as legacy:
                legacy.backup(target)
            after = source.stat()
            if (
                (before.st_ino, before.st_size, before.st_mtime_ns)
                != (after.st_ino, after.st_size, after.st_mtime_ns)
                or source.with_name(source.name + "-wal").exists()
            ):
                raise RuntimeError("База RexResizer изменилась во время импорта")


def _expand_presets(config):
    ranges_by_store = {}
    for store, values in config["stores"].items():
        ranges = {
            entry["id"]: entry["sizes"]
            for entry in values.get("size_ranges", [])
            if isinstance(entry, dict) and entry.get("id") and entry.get("sizes")
        }
        if not ranges:
            continue
        ranges_by_store[store] = ranges
        for image_type, placements in values.get("range_presets", {}).items():
            for placement, presets in placements.items():
                sizes = values["presets"].setdefault(image_type, {}).setdefault(placement, {})
                for range_id, dimensions in presets.items():
                    for size in ranges.get(range_id, ()):
                        sizes.setdefault(size, dimensions)
    return ranges_by_store


def _expand_history(path, ranges):
    with closing(sqlite3.connect(path)) as connection, connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(print_sizes)")}
        if "range_id" not in columns:
            return
        rows = connection.execute("""
            SELECT store_scope, base_name, width, height, store, placement, image_type, range_id
            FROM print_sizes WHERE range_id <> ''
        """).fetchall()
        connection.executemany("""
            INSERT OR IGNORE INTO print_sizes
                (store_scope, base_name, size_code, width, height, store, placement, image_type)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            (scope, base, size, width, height, store, placement, image_type)
            for scope, base, width, height, store, placement, image_type, range_id in rows
            for size in ranges.get(store, {}).get(range_id, ())
        ))
