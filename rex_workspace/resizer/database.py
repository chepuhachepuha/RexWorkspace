import json
import shutil
import sqlite3
import threading
from contextlib import ExitStack, closing, contextmanager
from contextvars import ContextVar

from .storage import DATA_DIR
from .special_sizes import Anchor, size_key


DB_PATH = DATA_DIR / "history.db"
LEGACY_HISTORY_PATH = DATA_DIR / "history.json"
LEGACY_BACKUP_PATH = DATA_DIR / "history.json.backup"

_INIT_LOCK = threading.Lock()
_initialized_path = None
OVERRIDE_FIELDS = frozenset(("width", "height", "type", "placement"))
_history_reader = ContextVar("resizer_history_reader", default=None)


def initialize_history():
    global _initialized_path
    current_path = str(DB_PATH)
    if _initialized_path == current_path:
        return

    with _INIT_LOCK:
        if _initialized_path == current_path:
            return
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(DB_PATH)) as connection, connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=NORMAL")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS print_sizes (
                    store_scope TEXT NOT NULL DEFAULT '',
                    base_name TEXT NOT NULL,
                    size_code TEXT NOT NULL,
                    width REAL,
                    height REAL,
                    store TEXT NOT NULL DEFAULT '',
                    placement TEXT NOT NULL DEFAULT '',
                    image_type TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (store_scope, base_name, size_code)
                )
            """)
            _migrate_store_scope(connection)
            connection.execute("CREATE INDEX IF NOT EXISTS idx_print_sizes_store ON print_sizes(store)")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
            """)
            _migrate_legacy_json(connection)
            _isolate_store_history(connection)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS special_anchors (
                    store TEXT NOT NULL, article TEXT NOT NULL, placement TEXT NOT NULL,
                    size TEXT NOT NULL, width REAL, height REAL, reference TEXT NOT NULL,
                    PRIMARY KEY (store, article, placement, size)
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS special_choices (
                    store TEXT NOT NULL, article TEXT NOT NULL, placement TEXT NOT NULL,
                    choices TEXT NOT NULL, PRIMARY KEY (store, article, placement)
                )
            """)
        _initialized_path = current_path


def _migrate_store_scope(connection):
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in connection.execute("PRAGMA table_info(print_sizes)")}
        if "store_scope" in columns:
            return
        connection.execute("ALTER TABLE print_sizes RENAME TO print_sizes_legacy_scope")
        connection.execute("""
            CREATE TABLE print_sizes (
                store_scope TEXT NOT NULL DEFAULT '',
                base_name TEXT NOT NULL,
                size_code TEXT NOT NULL,
                width REAL,
                height REAL,
                store TEXT NOT NULL DEFAULT '',
                placement TEXT NOT NULL DEFAULT '',
                image_type TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (store_scope, base_name, size_code)
            )
        """)
        connection.execute("""
            INSERT INTO print_sizes (
                store_scope, base_name, size_code, width, height,
                store, placement, image_type
            )
            SELECT '', base_name, size_code, width, height,
                   store, placement, image_type
            FROM print_sizes_legacy_scope
        """)
        connection.execute("DROP TABLE print_sizes_legacy_scope")


def _migrate_legacy_json(connection):
    migrated = connection.execute(
        "SELECT value FROM metadata WHERE key = 'history_json_migrated'"
    ).fetchone()
    if migrated or not LEGACY_HISTORY_PATH.exists():
        return

    try:
        history = json.loads(LEGACY_HISTORY_PATH.read_text(encoding="utf-8"))
        if not isinstance(history, dict):
            raise ValueError("history.json должен содержать объект")
    except (OSError, json.JSONDecodeError, ValueError):
        return

    rows = []
    for base_name, sizes in history.items():
        if not isinstance(sizes, dict):
            continue
        for size_code, values in sizes.items():
            if not isinstance(values, dict):
                continue
            rows.append((
                str(base_name), str(size_code), values.get("width"), values.get("height"),
                values.get("store") or "", values.get("placement") or "",
                values.get("type") or "",
            ))

    with connection:
        connection.executemany("""
            INSERT INTO print_sizes (
                store_scope, base_name, size_code, width, height, store, placement, image_type
            ) VALUES ('', ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(store_scope, base_name, size_code) DO NOTHING
        """, rows)
        connection.execute(
            "INSERT OR REPLACE INTO metadata(key, value) VALUES ('history_json_migrated', ?)",
            (str(len(rows)),),
        )

    migrated_count = connection.execute("SELECT COUNT(*) FROM print_sizes").fetchone()[0]
    if migrated_count < len(rows):
        raise RuntimeError("Не удалось полностью перенести history.json в SQLite")
    if not LEGACY_BACKUP_PATH.exists():
        shutil.copy2(LEGACY_HISTORY_PATH, LEGACY_BACKUP_PATH)


def _isolate_store_history(connection):
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute("SELECT 1 FROM metadata WHERE key = 'store_history_isolated'").fetchone():
            return
        columns = {row[1] for row in connection.execute("PRAGMA table_info(print_sizes)")}
        if "override_fields" not in columns:
            connection.execute("ALTER TABLE print_sizes ADD COLUMN override_fields TEXT")
        connection.execute("""
            CREATE TABLE print_sizes_legacy_archive AS
            SELECT * FROM print_sizes WHERE TRIM(store_scope) = ''
        """)
        connection.execute("""
            INSERT INTO print_sizes
                (store_scope, base_name, size_code, width, height, store, placement, image_type, override_fields)
            SELECT store, base_name, size_code, width, height, store, placement, image_type, override_fields
            FROM print_sizes WHERE TRIM(store_scope) = '' AND TRIM(store) <> ''
            ON CONFLICT(store_scope, base_name, size_code) DO NOTHING
        """)
        connection.execute("DELETE FROM print_sizes WHERE TRIM(store_scope) = ''")
        connection.execute("UPDATE print_sizes SET store = store_scope WHERE store <> store_scope")
        connection.execute("INSERT INTO metadata VALUES ('store_history_isolated', '1')")


@contextmanager
def _connect():
    initialize_history()
    connection = sqlite3.connect(DB_PATH, timeout=30)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _entry(row):
    if row is None:
        return None
    fields = row["override_fields"]
    return {
        "width": row["width"], "height": row["height"], "store": row["store_scope"],
        "placement": row["placement"], "type": row["image_type"],
        "fields": OVERRIDE_FIELDS if fields is None else frozenset(fields.split(",")),
    }


def _get_override(connection, base_name, size_code, store):
    row = connection.execute("""
        SELECT * FROM print_sizes WHERE store_scope = ? AND base_name = ? AND size_code = ?
    """, (store, base_name, size_code)).fetchone()
    if row is not None:
        return row
    candidates = connection.execute("""
        SELECT * FROM print_sizes WHERE store_scope = ? AND base_name = ?
    """, (store, base_name))
    matches = [record for record in candidates if record["size_code"].casefold() == size_code.casefold()]
    return matches[0] if len(matches) == 1 else None


@contextmanager
def batch_read():
    """Reuse one read connection while resolving a batch on the UI thread."""
    if _history_reader.get() is not None:
        yield
        return
    with ExitStack() as stack:
        connection = None

        def reader():
            nonlocal connection
            if connection is None:
                connection = stack.enter_context(_connect())
            return connection

        token = _history_reader.set(reader)
        try:
            yield
        finally:
            _history_reader.reset(token)


def get_override(base_name: str, size_code: str, store_scope: str = "") -> dict | None:
    if not store_scope:
        return None
    reader = _history_reader.get()
    if reader is not None:
        return _entry(_get_override(reader(), base_name, size_code, store_scope))
    with _connect() as connection:
        return _entry(_get_override(connection, base_name, size_code, store_scope))


def get_history_stores() -> list[str]:
    with _connect() as connection:
        rows = connection.execute("SELECT DISTINCT store_scope FROM print_sizes WHERE store_scope <> ''").fetchall()
    return [row[0] for row in rows]


def get_all_base_names(store: str) -> list[str]:
    if not store:
        return []
    with _connect() as connection:
        rows = connection.execute("""
            SELECT DISTINCT base_name FROM print_sizes WHERE store_scope = ?
            ORDER BY base_name COLLATE NOCASE
        """, (store,)).fetchall()
    return [row[0] for row in rows]


def get_print_sizes(base_name: str, store_scope: str = "") -> dict:
    if not store_scope:
        return {}
    with _connect() as connection:
        rows = connection.execute("""
            SELECT * FROM print_sizes WHERE store_scope = ? AND base_name = ? ORDER BY rowid
        """, (store_scope, base_name)).fetchall()
    return {row["size_code"]: _entry(row) for row in rows}


def save_override(base_name, size_code, width, height, store, placement, image_type, store_scope=""):
    save_batch_overrides([(store_scope or store, base_name, size_code, {
        "width": width, "height": height, "placement": placement, "type": image_type,
        "fields": OVERRIDE_FIELDS,
    })])


def save_print_sizes(base_name: str, sizes: dict, store: str):
    if not store:
        raise ValueError("Выберите магазин")
    with _connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        previous_placements = {size_key(row["size_code"]): row["placement"] for row in connection.execute("""
            SELECT size_code, placement FROM print_sizes WHERE store_scope = ? AND base_name = ?
        """, (store, base_name))}
        connection.execute("DELETE FROM print_sizes WHERE store_scope = ? AND base_name = ?", (store, base_name))
        for size, values in sizes.items():
            _upsert(connection, store, base_name, size, values)
        edited_sizes = {size_key(size): values for size, values in sizes.items()}
        anchors = connection.execute(
            "SELECT * FROM special_anchors WHERE store = ? AND article = ?", (store, base_name),
        ).fetchall()
        for anchor in anchors:
            values = edited_sizes.get(anchor["size"])
            edited_placement = values.get("placement") if values else None
            if values is None or (
                edited_placement != anchor["placement"] == previous_placements.get(anchor["size"])
            ) or (edited_placement == anchor["placement"] and any(
                anchor[axis] is not None and values.get(axis) != anchor[axis] for axis in ("width", "height")
            )):
                connection.execute("""
                    DELETE FROM special_anchors WHERE store = ? AND article = ? AND placement = ? AND size = ?
                """, (store, base_name, anchor["placement"], anchor["size"]))


def get_special_state(scopes):
    result = {}
    if not scopes:
        return result
    with _connect() as connection:
        for scope in scopes:
            rows = connection.execute("""
                SELECT size, width, height, reference FROM special_anchors
                WHERE store = ? AND article = ? AND placement = ? ORDER BY size
            """, scope)
            anchors = {row["size"]: Anchor(*row) for row in rows}
            if anchors:
                choice = connection.execute("""
                    SELECT choices FROM special_choices WHERE store = ? AND article = ? AND placement = ?
                """, scope).fetchone()
                result[scope] = (anchors, json.loads(choice["choices"]) if choice else {})
    return result


def save_batch_overrides(overrides: list, special_edits=()):
    """Merge explicit edits from a completed batch without replacing other fields."""
    if not overrides and not special_edits:
        return
    with _connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        for store, base, size, values in overrides:
            if not store or not values["fields"]:
                continue
            row = _get_override(connection, base, size, store)
            existing = _entry(row) or {}
            fields = set(existing.get("fields", ()))
            placement = values["placement"] if values["fields"] & {"placement", "width", "height"} else existing.get("placement")
            if existing.get("placement") != placement:
                fields.difference_update(("width", "height"))
            merged = {field: existing[field] for field in fields}
            merged.update({field: values[field] for field in values["fields"]})
            merged["placement"] = placement
            merged["fields"] = fields | values["fields"]
            _upsert(connection, store, base, row["size_code"] if row is not None else size, merged)
        for scope, anchor, choices in special_edits:
            if anchor is not None and anchor.width is None and anchor.height is None:
                connection.execute("""
                    DELETE FROM special_anchors WHERE store = ? AND article = ? AND placement = ? AND size = ?
                """, (*scope, size_key(anchor.size)))
            elif anchor is not None:
                connection.execute("""
                    INSERT INTO special_anchors VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(store, article, placement, size) DO UPDATE SET
                    width = excluded.width, height = excluded.height, reference = excluded.reference
                """, (*scope, size_key(anchor.size), anchor.width, anchor.height, anchor.reference))
            if choices is not None:
                connection.execute("""
                    INSERT INTO special_choices VALUES (?, ?, ?, ?)
                    ON CONFLICT(store, article, placement) DO UPDATE SET choices = excluded.choices
                """, (*scope, json.dumps(choices)))


def _upsert(connection, store, base, size, values):
    connection.execute("""
        INSERT INTO print_sizes
            (store_scope, base_name, size_code, width, height, store, placement, image_type, override_fields)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(store_scope, base_name, size_code) DO UPDATE SET
            width = excluded.width, height = excluded.height, placement = excluded.placement,
            image_type = excluded.image_type, override_fields = excluded.override_fields
    """, (
        store, base, size, values.get("width"), values.get("height"), store,
        values.get("placement") or "", values.get("type") or "",
        ",".join(sorted(values.get("fields", OVERRIDE_FIELDS))),
    ))
