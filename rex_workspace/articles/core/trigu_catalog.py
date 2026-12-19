"""Shared, account-scoped Trigu list for the supply pickers."""
import hashlib
import json
from collections import defaultdict
from dataclasses import asdict, replace
from pathlib import Path
from threading import Event

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot
from PySide6.QtWidgets import QApplication

from .json_storage import atomic_write_json
from .logger import log_event, operation
from .paths import get_data_path
from .trigu_api import TriguClient, TriguSupply, load_api_key, remember_supply_shops


def _cache_path(key):
    digest = hashlib.sha256(key.encode()).hexdigest()
    return Path(get_data_path(f"trigu_supplies_{digest}.json"))


def _read_cache(key):
    if not key:
        return None
    try:
        rows = json.loads(_cache_path(key).read_text(encoding="utf-8"))
        if not isinstance(rows, list):
            return None
        supplies = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("categories"), list):
                return None
            row["categories"] = tuple(row["categories"])
            item = TriguSupply(**row)
            if not isinstance(item.items_count, int) or not all(
                isinstance(v, str) for v in (item.number, item.shop, item.name,
                item.marketplace, item.status, item.status_label, *item.categories)
            ):
                return None
            supplies.append(item)
        return supplies
    except (OSError, TypeError, ValueError):
        return None


def cached_supplies():
    """Read the current account's catalog without starting a network refresh."""
    return _read_cache(load_api_key()) or []


def _merge_categories(supplies, details):
    categories = {(s.marketplace, s.number, s.shop): s.categories for s in details}
    return [replace(s, categories=categories.get((s.marketplace, s.number, s.shop), s.categories))
            for s in supplies]


def _category_pages(rows, previous):
    """Predict page membership from the fresh list. Merge replies by ID only."""
    old = {(s.marketplace, s.number, s.shop): s for s in previous}
    offsets = defaultdict(int)
    priorities = {}
    for row in rows:
        market = row.marketplace
        page = offsets[market] // TriguClient.CATEGORY_PAGE_SIZE + 1
        offsets[market] += 1
        cached = old.get((market, row.number, row.shop))
        if cached is None or cached != row:
            priority = 0
        elif not cached.categories and row.items_count:
            priority = 1
        else:
            priority = 2
        priorities[market, page] = min(priority, priorities.get((market, page), 2))
    return sorted(priorities, key=lambda pair: (priorities[pair], pair[1]))


class _Signals(QObject):
    result = Signal(object, bool)
    failed = Signal(str)


class _Refresh(QRunnable):
    def __init__(self, key, previous):
        super().__init__()
        self.key = key
        self.previous = previous
        self.list_received = False
        self.cancelled = Event()
        self.signals = _Signals()

    @Slot()
    def run(self):
        try:
            client = TriguClient(self.key)
            with operation("TRIGU", "Загрузка списка поставок") as info:
                rows = client.list_active_supplies(cancelled=self.cancelled.is_set)
                info["supplies"] = len(rows)
            if self.cancelled.is_set():
                return
            rows = _merge_categories(rows, self.previous)
            self.signals.result.emit(rows, not rows)
            if rows:
                with operation("TRIGU", "Загрузка категорий поставок"):
                    pages = _category_pages(rows, self.previous)
                    for index, (market, page) in enumerate(pages, 1):
                        if self.cancelled.is_set():
                            return
                        details = client.category_page(market, page)
                        if self.cancelled.is_set():
                            return
                        updated = _merge_categories(rows, details)
                        done = index == len(pages)
                        if updated != rows or done:
                            rows = updated
                            self.signals.result.emit(rows, done)
        except Exception as error:
            self.signals.failed.emit(str(error))


class TriguCatalog(QObject):
    changed = Signal()
    fresh_list = Signal(object)

    @classmethod
    def for_window(cls, window):
        if not hasattr(window, "_trigu_catalog_session"):
            window._trigu_catalog_session = cls(window)
        return window._trigu_catalog_session

    def __init__(self, owner):
        super().__init__(owner)
        self.key = None
        self.rows = None
        self.worker = None
        self.message = ""
        QApplication.instance().aboutToQuit.connect(self.stop)

    def stop(self):
        if self.worker:
            self.worker.cancelled.set()
            self.worker = None

    def ensure_loaded(self):
        key = load_api_key()
        if self.key == key:
            return
        self.stop()
        self.key = key
        self.rows = _read_cache(key)
        self.refresh()

    def refresh(self):
        if self.key != load_api_key():
            self.ensure_loaded()
            return
        if self.worker:
            return
        if not self.key:
            self.message = "Укажите ключ Trigu в настройках API."
        else:
            self.message = "Обновляем список…" if self.rows is not None else "Загружаем поставки…"
            self.worker = _Refresh(self.key, self.rows or [])
            self.worker.signals.result.connect(self._received)
            self.worker.signals.failed.connect(self._failed)
            QThreadPool.globalInstance().start(self.worker)
        self.changed.emit()

    @Slot(object, bool)
    def _received(self, rows, done):
        if not self.worker or self.sender() != self.worker.signals:
            return
        if self.key != load_api_key():
            self.ensure_loaded()
            return
        first = not self.worker.list_received
        self.worker.list_received = True
        self.rows = rows
        self.message = "" if done else "Обновляем категории…"
        if done:
            self.worker = None
        self.changed.emit()
        try:
            atomic_write_json(str(_cache_path(self.key)), [asdict(s) for s in rows])
            if first:
                remember_supply_shops(rows)
        except OSError as error:
            log_event("TRIGU", "Ошибка сохранения списка", level="WARNING", error_type=type(error).__name__)

        if first:
            self.fresh_list.emit(rows)

    @Slot(str)
    def _failed(self, error):
        if not self.worker or self.sender() != self.worker.signals:
            return
        self.worker = None
        stage = "категории" if self.message == "Обновляем категории…" else "список поставок"
        self.message = f"Не удалось обновить {stage}. {error}"
        self.changed.emit()
