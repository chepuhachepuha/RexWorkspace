"""Personal, incremental Trigu order statistics stored outside the UI flow."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from rex_workspace.articles.core.json_storage import atomic_write_json
from rex_workspace.articles.core.paths import get_data_path, get_settings_dir


ROOT_FOLDER_NAME = "Статистика заказов"
LAST_SUCCESS_DATE_CONFIG_KEY = "trigu_statistics_last_success_date"


@dataclass(frozen=True)
class StatisticsUpdate:
    inserted_orders: int = 0
    updated_orders: int = 0


def _today() -> str:
    return datetime.now().astimezone().date().isoformat()


def _read_config() -> dict:
    try:
        with open(get_data_path("config.json"), encoding="utf-8") as file:
            value = json.load(file)
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def statistics_root() -> str:
    return os.path.join(get_settings_dir(), ROOT_FOLDER_NAME)


def _safe_store_filename(store_name: str) -> str:
    readable = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(store_name or "").strip())
    readable = readable.strip(" .") or "UNKNOWN"
    digest = hashlib.sha1(str(store_name or "").encode("utf-8")).hexdigest()[:8]
    return f"{readable[:80]} — {digest}"


def store_statistics_dir(store_name: str) -> str:
    return os.path.join(statistics_root(), _safe_store_filename(store_name))


def store_database_path(store_name: str) -> str:
    return os.path.join(store_statistics_dir(store_name), "заказы.sqlite3")


def historical_shop_pairs(known_names):
    """Recover exact Trigu names from the legacy local statistics, read-only."""
    names = {_safe_store_filename(name): name for name in known_names}
    pairs = set()
    for db in Path(statistics_root()).glob("*/заказы.sqlite3"):
        folder = db.parent.name
        name = names.get(folder, folder.rsplit(" — ", 1)[0])
        if _safe_store_filename(name) != folder:
            continue  # A shortened/sanitised directory name is not a shop name.
        try:
            # These archives no longer have a writer. Avoid creating WAL sidecars
            # in a read-only archive, but honour a WAL if one is still present.
            options = "?mode=ro" if db.with_name(db.name + "-wal").exists() else "?mode=ro&immutable=1"
            with closing(sqlite3.connect(db.as_uri() + options, uri=True, timeout=0.1)) as conn:
                for market, in conn.execute("SELECT DISTINCT marketplace FROM orders"):
                    if market in ("WB", "OZON"):
                        pairs.add((market, name))
        except sqlite3.Error:
            continue
    return pairs


def is_statistics_due(today: str | None = None) -> bool:
    return _read_config().get(LAST_SUCCESS_DATE_CONFIG_KEY) != (today or _today())


def mark_statistics_completed(today: str | None = None) -> None:
    config = _read_config()
    config[LAST_SUCCESS_DATE_CONFIG_KEY] = today or _today()
    atomic_write_json(get_data_path("config.json"), config)


def _connection(store_name: str) -> sqlite3.Connection:
    directory = store_statistics_dir(store_name)
    os.makedirs(directory, exist_ok=True)
    connection = sqlite3.connect(store_database_path(store_name))
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("""
        CREATE TABLE IF NOT EXISTS orders (
            supply_number TEXT NOT NULL,
            item_id TEXT NOT NULL,
            article TEXT NOT NULL,
            article_full TEXT NOT NULL,
            category TEXT NOT NULL,
            size TEXT NOT NULL,
            marketplace TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            first_seen_date TEXT NOT NULL,
            last_seen_date TEXT NOT NULL,
            PRIMARY KEY (supply_number, item_id, article_full, size)
        )
    """)
    return connection


def _normalise_item(item: dict) -> dict | None:
    if not isinstance(item, dict):
        return None
    item_id = str(item.get("id", "") or "").strip()
    article = str(item.get("article", "") or "").strip()
    article_full = str(item.get("article_full", "") or article).strip()
    if not item_id or not article_full:
        return None
    try:
        quantity = max(1, int(item.get("quantity", 1) or 1))
    except (TypeError, ValueError):
        quantity = 1
    return {
        "item_id": item_id,
        "article": article or article_full,
        "article_full": article_full,
        "category": str(item.get("category", "") or "").strip() or "Без категории",
        "size": str(item.get("size", "") or "").strip() or "Без размера",
        "quantity": quantity,
    }


def update_store_statistics(
    store_name: str, supply_number: str, marketplace: str, items,
    observed_date: str | None = None,
) -> StatisticsUpdate:
    """Upsert one supply without counting an already-seen Trigu position twice."""
    store_name = str(store_name or "").strip() or "UNKNOWN"
    supply_number = str(supply_number or "").strip().upper()
    if not supply_number:
        return StatisticsUpdate()
    today = observed_date or _today()
    inserted = updated = 0
    connection = _connection(store_name)
    try:
        with connection:
            for source_item in items or []:
                item = _normalise_item(source_item)
                if item is None:
                    continue
                existing = connection.execute(
                    "SELECT 1 FROM orders WHERE supply_number=? AND item_id=? AND article_full=? AND size=?",
                    (supply_number, item["item_id"], item["article_full"], item["size"]),
                ).fetchone()
                connection.execute("""
                    INSERT INTO orders (
                        supply_number, item_id, article, article_full, category, size,
                        marketplace, quantity, first_seen_date, last_seen_date
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(supply_number, item_id, article_full, size) DO UPDATE SET
                        article=excluded.article, category=excluded.category,
                        marketplace=excluded.marketplace, quantity=excluded.quantity,
                        last_seen_date=excluded.last_seen_date
                """, (
                    supply_number, item["item_id"], item["article"], item["article_full"],
                    item["category"], item["size"], str(marketplace or "").upper() or "UNKNOWN",
                    item["quantity"], today, today,
                ))
                if existing:
                    updated += 1
                else:
                    inserted += 1
    finally:
        connection.close()
    return StatisticsUpdate(inserted, updated)


def _write_csv(path: str, headers: list[str], rows) -> None:
    temporary = path + ".tmp"
    try:
        with open(temporary, "w", encoding="utf-8-sig", newline="") as file:
            writer = csv.writer(file, delimiter=";")
            writer.writerow(headers)
            writer.writerows(rows)
        os.replace(temporary, path)
    except Exception:
        try:
            os.remove(temporary)
        except OSError:
            pass
        raise


def export_store_csv(store_name: str) -> tuple[str, str]:
    """Publish current overall and daily rankings for one store."""
    directory = store_statistics_dir(store_name)
    connection = _connection(store_name)
    try:
        rating_rows = connection.execute("""
            SELECT marketplace, category, article, size,
                   COUNT(*) AS orders, SUM(quantity) AS units
            FROM orders
            GROUP BY marketplace, category, article, size
            ORDER BY orders DESC, units DESC, article COLLATE NOCASE, size COLLATE NOCASE
        """).fetchall()
        daily_rows = connection.execute("""
            SELECT first_seen_date, marketplace, category, article, size,
                   COUNT(*) AS orders, SUM(quantity) AS units
            FROM orders
            GROUP BY first_seen_date, marketplace, category, article, size
            ORDER BY first_seen_date DESC, orders DESC, units DESC, article COLLATE NOCASE
        """).fetchall()
    finally:
        connection.close()
    rating_path = os.path.join(directory, "рейтинг_товаров.csv")
    daily_path = os.path.join(directory, "заказы_по_дням.csv")
    _write_csv(rating_path, ["Площадка", "Категория", "Артикул", "Размер", "Заказов", "Единиц"], rating_rows)
    _write_csv(daily_path, ["Дата", "Площадка", "Категория", "Артикул", "Размер", "Заказов", "Единиц"], daily_rows)
    return rating_path, daily_path
