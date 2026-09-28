"""Shared PDF ingestion and parsing for Rex Workspace."""

from __future__ import annotations

import io
import os
import re
from dataclasses import dataclass
from pathlib import Path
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


def detect_supply_type(pdf_path: str) -> dict[str, str]:
    """Port of RexArticles supply_detector: inspect only the first page."""
    try:
        with fitz.open(pdf_path) as document:
            if not document.page_count:
                return {"store_name": "UNKNOWN", "supply_type": "UNKNOWN"}
            lines = document[0].get_text().splitlines()
    except Exception:
        return {"store_name": "UNKNOWN", "supply_type": "UNKNOWN"}
    if not lines:
        return {"store_name": "UNKNOWN", "supply_type": "UNKNOWN"}
    supply_type = "WB" if any("WB" in line.upper() for line in lines[:50]) else "OZON"
    prefix = "Магазин:" if supply_type == "WB" else "Склад:"
    store = "UNKNOWN"
    for line in lines[:100]:
        stripped = line.strip()
        if stripped.startswith(prefix):
            store = stripped[len(prefix):].strip()
            break
    return {"store_name": store, "supply_type": supply_type}


class WbSupplyParser:
    COLOR_MARKERS = {"черный", "белый"}
    SIZE_PATTERN = re.compile(r"\b(XS|S|M|L|XL|2XL|3XL|4XL|5XL|6XL)\b", re.IGNORECASE)
    LOCATION_PATTERNS = {
        "ДВОЙНОЙ": ("грудь+спина", "двусторонняя", "грудь и спина", "с двух сторон"),
        "СПИНА": ("на спине", "спина", "сзади", "принт на спине"),
    }
    STORE_REGEX = re.compile(r"Магазин:\s*(.+?)\s*Дата:", re.IGNORECASE)

    def _location(self, value) -> str:
        text = " ".join(value).lower() if isinstance(value, list) else str(value).lower()
        for location, patterns in self.LOCATION_PATTERNS.items():
            if any(pattern in text for pattern in patterns):
                return location
        return ""

    def _size(self, value: str) -> str:
        match = self.SIZE_PATTERN.search(value or "")
        return match.group(1).upper() if match else (value or "").split("(")[0].strip().upper()

    def _parse_tables(self, tables) -> tuple[str, list[str], list[str], list[str]]:
        store, articles, sizes, locations = "UNKNOWN", [], [], []
        for table in tables:
            article_column = name_column = size_column = None
            for row in table:
                row = [str(cell).strip().replace("\n", " ") if cell else "" for cell in row]
                match = self.STORE_REGEX.search(" ".join(row))
                if match and store == "UNKNOWN":
                    store = match.group(1).strip()
                for index, value in enumerate(row):
                    lowered = value.lower()
                    if "артикул" in lowered:
                        article_column = index
                    if "наименование" in lowered:
                        name_column = index
                    if lowered == "размер":
                        size_column = index
                if article_column is not None and size_column is not None:
                    break
            if article_column is None or size_column is None:
                continue
            header_found = False
            for raw_row in table:
                row = [str(cell).strip().replace("\n", " ") if cell else "" for cell in raw_row]
                if not header_found:
                    header_found = any("артикул" in value.lower() for value in row)
                    continue
                required = max(article_column, size_column, name_column or 0)
                if len(row) <= required:
                    continue
                article = row[article_column].strip()
                if not article or article.lower() in {"артикул", "сорт", "печать", "стикер", "скан", "киз"}:
                    continue
                size = self._size(row[size_column])
                if not size:
                    continue
                name = row[name_column] if name_column is not None else ""
                articles.append(article)
                sizes.append(size)
                locations.append(self._location(name))
        return store, articles, sizes, locations

    def _parse_lines(self, lines: list[str]) -> tuple[list[str], list[str], list[str]]:
        clean = [line.strip() for line in lines if line.strip()]
        articles, sizes, locations = [], [], []
        for index, line in enumerate(clean):
            if line.upper() not in {"WB", "BW"} or index < 2:
                continue
            first = clean[index - 1]
            above = clean[index - 2]
            if above.lower() in self.COLOR_MARKERS:
                article, color_index = first, index - 2
            else:
                article, color_index = above + first, index - 3
            if color_index < 1:
                continue
            size_line = clean[color_index - 1]
            size_index = color_index - 1
            if ")" in size_line and "(" not in size_line and color_index >= 2:
                size_line = clean[color_index - 2] + " " + size_line
                size_index = color_index - 2
            size = self._size(size_line)
            names = []
            cursor = size_index - 1
            while cursor >= 0:
                candidate = clean[cursor]
                if candidate.startswith("Склад:") or self.SIZE_PATTERN.search(candidate):
                    break
                names.insert(0, candidate)
                cursor -= 1
            if article and size:
                articles.append(article)
                sizes.append(size)
                locations.append(self._location(names))
        return articles, sizes, locations

    def parse(self, pdf_path: str) -> tuple[str, list[str], list[str], list[str]]:
        try:
            with pdfplumber.open(pdf_path) as pdf:
                tables = []
                for page in pdf.pages:
                    tables.extend(page.extract_tables() or [])
            if tables:
                store, articles, sizes, locations = self._parse_tables(tables)
                if articles:
                    return store, articles, sizes, locations
        except Exception:
            pass
        with fitz.open(pdf_path) as document:
            text = "\n".join(page.get_text() for page in document)
        store = "UNKNOWN"
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("Магазин:"):
                store = stripped[len("Магазин:"):].strip()
                break
            match = self.STORE_REGEX.search(stripped)
            if match:
                store = match.group(1).strip()
                break
        articles, sizes, locations = self._parse_lines(text.splitlines())
        return store, articles, sizes, locations


def _ozon_location(name: str) -> str:
    lowered = name.lower()
    if any(value in lowered for value in ("грудь+спина ", "двусторонняя ", "грудь и спина ", "с двух сторон ")):
        return "ДВОЙНОЙ"
    if any(value in lowered for value in ("на спине", "спина", "сзади", "принт на спине")):
        return "СПИНА"
    return ""


def _is_ozon_header(row) -> bool:
    text = " ".join(str(cell).lower() if cell else "" for cell in row or [])
    return any(value in text for value in ("фото", "товар", "артикул", "кол-во", "этикетка", "номер отправления"))


def _mark_ozon_pdf(pdf_path: str) -> bytes:
    """Port of ozon_marker.mark_ozon_pdf_in_memory used by the original parser."""
    cm_to_pt = 72 / 2.54
    with fitz.open(pdf_path) as document:
        for page_number, page in enumerate(document):
            width, height = page.rect.width, page.rect.height
            horizontal = []
            for drawing in page.get_drawings():
                for item in drawing.get("items", []):
                    if item[0] == "l":
                        first, second = item[1], item[2]
                        if abs(first.y - second.y) <= 2:
                            horizontal.append(((first.y + second.y) / 2, min(first.x, second.x), max(first.x, second.x)))
                    elif item[0] == "re":
                        rect = item[1]
                        horizontal.extend(((rect.y0, rect.x0, rect.x1), (rect.y1, rect.x0, rect.x1)))
            merged = []
            for current in sorted(horizontal):
                if merged and abs(current[0] - merged[-1][0]) <= 3:
                    previous = merged[-1]
                    merged[-1] = ((previous[0] + current[0]) / 2, min(previous[1], current[1]), max(previous[2], current[2]))
                else:
                    merged.append(current)
            warehouses = []
            words = page.get_text("words")
            for index, word in enumerate(words):
                if "Склад" not in word[4]:
                    continue
                following = []
                for candidate in words[index + 1:index + 5]:
                    if abs(candidate[1] - word[1]) < 5:
                        following.append(candidate[4])
                    else:
                        break
                warehouses.append((word[1], word[3], " ".join(following)))
            shape = page.new_shape()
            first_vertical_start = warehouses[0][1] + 2 if warehouses else 0
            for index, value in enumerate((4.5, 13.5, 17.0)):
                x = value * cm_to_pt + (14.7 if index == 1 else 0)
                shape.draw_line(fitz.Point(x, first_vertical_start if index == 0 else 0), fitz.Point(x, height))
            conflict_lines = list(merged)
            for top, bottom, _name in warehouses:
                shape.draw_line(fitz.Point(0, top - 2), fitz.Point(width, top - 2))
                shape.draw_line(fitz.Point(0, bottom + 2), fitz.Point(width, bottom + 2))
                conflict_lines.extend(((top - 2, 0, width), (bottom + 2, 0, width)))
            if merged:
                current = min(value[0] for value in merged) if page_number == 0 else max(value[0] for value in merged)
                limit = max(max(value[0] for value in merged), height - 40) if page_number == 0 else 0
                step = 51.02 if page_number == 0 else -51.02
                while current <= limit if step > 0 else current >= limit:
                    if not any(abs(current - value[0]) <= 2 for value in conflict_lines):
                        shape.draw_line(fitz.Point(0, current), fitz.Point(width, current))
                        conflict_lines.append((current, 0, width))
                    current += step
            shape.finish(color=(0, 0, 0), width=0.5)
            shape.commit()
        buffer = io.BytesIO()
        document.save(buffer, garbage=4, deflate=True)
        return buffer.getvalue()


def parse_ozon_supply(pdf_path: str) -> tuple[list[str], list[str], list[str]]:
    """Port of the RexArticles Ozon table parser."""
    articles, sizes, locations = [], [], []
    marked_pdf = io.BytesIO(_mark_ozon_pdf(pdf_path))
    with pdfplumber.open(marked_pdf) as pdf:
        for page in pdf.pages:
            for table in page.extract_tables() or []:
                for row in table:
                    if not row or all(not cell or not str(cell).strip() for cell in row):
                        continue
                    if _is_ozon_header(row):
                        continue
                    values = [str(cell).strip().replace("\n", " ") for cell in row if cell and str(cell).strip()]
                    if len(values) < 2:
                        continue
                    name, variant = values[0], values[1]
                    if not name or "," not in variant:
                        continue
                    article, size = (part.strip() for part in variant.split(",", 1))
                    if article and size:
                        articles.append(article)
                        sizes.append(size)
                        locations.append(_ozon_location(name))
    return articles, sizes, locations


def parse_delivery(pdf_path: str) -> ParsedDelivery:
    path = str(Path(pdf_path).resolve())
    detected = detect_supply_type(path)
    supply_type = detected["supply_type"]
    store = detected["store_name"]
    try:
        if supply_type == "WB":
            parsed_store, articles, sizes, locations = WbSupplyParser().parse(path)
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

    @Slot()
    def run(self) -> None:
        try:
            result = self.parser(self.path)
        except Exception as error:
            result = ParsedDelivery(self.path, "UNKNOWN", "Не определён", (), "Требует проверки", str(error))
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
        accepted = 0
        for raw_path in paths:
            path = str(Path(raw_path).resolve())
            try:
                fingerprint = self._fingerprint(path)
            except OSError:
                continue
            cached = self._cache.get(path)
            if cached and cached[0] == fingerprint:
                self.result_ready.emit(path, target, cached[1])
                accepted += 1
                continue
            if path in self._pending:
                if target not in self._pending[path]:
                    self._pending[path].append(target)
                accepted += 1
                continue
            self._pending[path] = [target]
            self.parse_started.emit(path, target)
            worker = _ParseWorker(path, self._parser)
            self._workers.add(worker)
            worker.signals.finished.connect(self._finished)
            self._pool.start(worker)
            accepted += 1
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
