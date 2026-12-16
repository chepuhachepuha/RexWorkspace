"""Shared PDF ingestion and parsing for Rex Workspace."""

from __future__ import annotations

import io
import os
import re
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Callable

import fitz
import pdfplumber
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot


@dataclass(frozen=True)
class ParsedArticle:
    article: str
    size: str
    location: str


@dataclass(frozen=True)
class ParsedDelivery:
    source_path: str
    marketplace: str
    store: str
    articles: tuple[ParsedArticle, ...]
    status: str
    error: str = ""


def _normalise_store(value: str) -> str:
    value = str(value or "").strip()
    return value if value and value.upper() != "UNKNOWN" else "Не определён"


from .articles.supply_detector import detect_supply_type
from .articles.parser import parse_wb_supply
from .articles.ozon_parser import parse_ozon_supply
from .articles.core.logger import log_event, operation
from .articles.core.pdf_cache import invalidate_cache as invalidate_pdf_cache
from .articles import supply_detector as original_detector


def parse_delivery(pdf_path: str) -> ParsedDelivery:
    path = str(Path(pdf_path).resolve())
    invalidate_pdf_cache(path)
    original_detector._first_page_cache.pop(path, None)
    detected = detect_supply_type(path)
    supply_type = detected["supply_type"]
    store = detected["store_name"]
    try:
        if supply_type == "WB":
            parsed = parse_wb_supply(path)
            parsed_store = parsed.get("store", "UNKNOWN")
            articles, sizes, locations = parsed["articles"], parsed["sizes"], parsed["locations"]
            if parsed_store and parsed_store.upper() != "UNKNOWN":
                store = parsed_store
        elif supply_type == "OZON":
            articles, sizes, locations = parse_ozon_supply(path)
        else:
            return ParsedDelivery(path, "UNKNOWN", "Не определён", (), "Требует проверки", "Не удалось определить тип поставки")
        parsed_articles = tuple(
            ParsedArticle(article, sizes[index] if index < len(sizes) else "", locations[index] if index < len(locations) else "")
            for index, article in enumerate(articles)
        )
        visible_store = _normalise_store(store)
        problems = []
        if visible_store == "Не определён":
            problems.append("магазин не определён")
        if not parsed_articles:
            problems.append("артикулы не найдены")
        return ParsedDelivery(
            path,
            "Ozon" if supply_type == "OZON" else supply_type,
            visible_store,
            parsed_articles,
            "Требует проверки" if problems else "Готово",
            "; ".join(problems),
        )
    except Exception as error:
        return ParsedDelivery(path, "Ozon" if supply_type == "OZON" else supply_type, _normalise_store(store), (), "Требует проверки", str(error))


class _WorkerSignals(QObject):
    finished = Signal(str, object)


class _ParseWorker(QRunnable):
    def __init__(self, path: str, parser: Callable[[str], ParsedDelivery]):
        super().__init__()
        self.path = path
        self.parser = parser
        self.signals = _WorkerSignals()
        self.queued_at = perf_counter()

    @Slot()
    def run(self) -> None:
        with operation("PDF", "Разбор импортированного PDF", file=Path(self.path).name, queued_at=self.queued_at) as diagnostic:
            try:
                result = self.parser(self.path)
            except Exception as error:
                result = ParsedDelivery(self.path, "UNKNOWN", "Не определён", (), "Требует проверки", str(error))
            diagnostic.update(positions=len(result.articles), marketplace=result.marketplace,
                              status="error" if result.error else "ok", error=result.error)
            self.signals.finished.emit(self.path, result)


class PdfIngestionService(QObject):
    parse_started = Signal(str, str)
    result_ready = Signal(str, str, object)

    def __init__(self, parser: Callable[[str], ParsedDelivery] = parse_delivery, parent=None):
        super().__init__(parent)
        self._parser = parser
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(4)
        self._cache: dict[str, tuple[tuple[int, int], ParsedDelivery]] = {}
        self._pending: dict[str, list[str]] = {}
        self._workers: set[_ParseWorker] = set()

    @staticmethod
    def _fingerprint(path: str) -> tuple[int, int]:
        stat = os.stat(path)
        return stat.st_mtime_ns, stat.st_size

    def enqueue(self, paths, target: str) -> int:
        accepted = cached_count = pending_count = skipped = 0
        for raw_path in paths:
            path = str(Path(raw_path).resolve())
            try:
                fingerprint = self._fingerprint(path)
            except OSError:
                skipped += 1
                continue
            cached = self._cache.get(path)
            if cached and cached[0] == fingerprint:
                self.result_ready.emit(path, target, cached[1])
                cached_count += 1
                accepted += 1
                continue
            if path in self._pending:
                if target not in self._pending[path]:
                    self._pending[path].append(target)
                pending_count += 1
                accepted += 1
                continue
            self._pending[path] = [target]
            self.parse_started.emit(path, target)
            worker = _ParseWorker(path, self._parser)
            self._workers.add(worker)
            worker.signals.finished.connect(self._finished)
            self._pool.start(worker)
            accepted += 1
        log_event("PDF", "Постановка PDF в очередь", target=target, accepted=accepted, skipped=skipped,
                  cached=cached_count, pending=pending_count, queued=accepted - cached_count - pending_count)
        return accepted

    @Slot(str, object)
    def _finished(self, path: str, result: ParsedDelivery) -> None:
        try:
            self._cache[path] = (self._fingerprint(path), result)
        except OSError:
            pass
        targets = self._pending.pop(path, [])
        for target in targets:
            self.result_ready.emit(path, target, result)
        self._workers = {worker for worker in self._workers if worker.path != path}

    def cached_result(self, path: str) -> ParsedDelivery | None:
        normalised = str(Path(path).resolve())
        cached = self._cache.get(normalised)
        if not cached:
            return None
        try:
            return cached[1] if cached[0] == self._fingerprint(normalised) else None
        except OSError:
            return None
