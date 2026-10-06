"""Standalone local RexArticles indexing, matching and search service."""

from __future__ import annotations

import os
import re
import shutil
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

from .parsing import ParsedDelivery
from .rexarticles_settings import load_overrides, load_stores, save_overrides


SUPPORTED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".pdf", ".tiff", ".tif", ".bmp", ".webp"}


def normalize_article(value) -> str:
    return unicodedata.normalize("NFC", str(value or ""))


def _override_key(store: str, supply_type: str) -> str:
    return f"{store}_{supply_type}"


def _override_subkey(article: str, size: str) -> str:
    return f"{normalize_article(article)}_{size}".strip("_")


def get_override(store: str, supply_type: str, article: str, size: str) -> str | None:
    value = load_overrides().get(_override_key(store, supply_type), {}).get(_override_subkey(article, size))
    return value if value and os.path.isfile(value) else None


def set_override(store: str, supply_type: str, article_sizes, file_path: str) -> None:
    overrides = load_overrides()
    values = overrides.setdefault(_override_key(store, supply_type), {})
    for article, size in article_sizes:
        values[_override_subkey(article, size)] = file_path
    save_overrides(overrides)


def apply_manual_override(store: str, supply_type: str, article_sizes, selected_path: str) -> tuple[str, str]:
    article_sizes = list(article_sizes)
    if not article_sizes:
        raise ValueError("Не выбраны артикулы для уточнения")
    settings = load_stores().get(store, {}).get(supply_type, {})
    final_path = selected_path
    status = "Уточнён (override)"
    if settings.get("copy_on_override"):
        root_value = settings.get("override_path") or settings.get("path")
        root = Path(root_value).expanduser() if root_value else None
        if not root:
            raise ValueError("Не указан путь для копирования")
        root.mkdir(parents=True, exist_ok=True)
        source = Path(selected_path).resolve()
        article = article_sizes[0][0]
        destination_name = f"{article}{source.suffix}"
        try:
            source.relative_to(root.resolve())
            destination = source.with_name(destination_name)
            if source != destination:
                if destination.exists():
                    destination.unlink()
                source.rename(destination)
            final_path = str(destination)
            status = "Уточнён (переименован)"
        except ValueError:
            destination_dir = root / "overrided"
            destination_dir.mkdir(parents=True, exist_ok=True)
            destination = destination_dir / destination_name
            shutil.copy2(source, destination)
            final_path = str(destination)
            status = "Уточнён (скопирован)"
    set_override(store, supply_type, article_sizes, final_path)
    return final_path, status


def build_local_index(folder: str, override_path: str = "") -> dict[str, list[str]]:
    index: dict[str, list[str]] = {}
    for root_value in (override_path, folder):
        root = Path(root_value).expanduser() if root_value else None
        if not root or not root.is_dir():
            continue
        for candidate in sorted(root.rglob("*"), key=lambda value: str(value).casefold()):
            if not candidate.is_file() or candidate.suffix.casefold() not in SUPPORTED_EXTENSIONS:
                continue
            article = normalize_article(candidate.stem)
            index.setdefault(article, []).append(str(candidate))
    return index


class BaseMatcher:
    def __init__(self, index: dict[str, list[str]], store: str, supply_type: str):
        self.index = index
        self.store = store
        self.supply_type = supply_type

    def _finish(self, matches, article, size, allowed_extensions=None):
        if allowed_extensions is not None:
            allowed = {value.casefold() for value in allowed_extensions}
            matches = [path for path in matches if Path(path).suffix.casefold() in allowed]
        if matches:
            return matches
        override = get_override(self.store, self.supply_type, article, size)
        return [override] if override else []


class SimpleMatcher(BaseMatcher):
    def find(self, article, size, allowed_extensions=None):
        matches = [path for path in self.index.get(normalize_article(article), []) if Path(path).suffix.casefold() != ".jpg"]
        return self._finish(matches, article, size, allowed_extensions)


class RozenbergMatcher(BaseMatcher):
    def find(self, article, size, allowed_extensions=None):
        key = normalize_article(article).split("-", 1)[0]
        return self._finish(self.index.get(key, []), article, size, allowed_extensions)


class AlekseevMatcher(BaseMatcher):
    def find(self, article, size, allowed_extensions=None):
        key = normalize_article(article)
        matches = self.index.get(key, []) or self.index.get(re.sub(r"(Black|White)$", "", key), [])
        return self._finish(matches, article, size, allowed_extensions)


class PdfOnlyMatcher(BaseMatcher):
    def find(self, article, size, allowed_extensions=None):
        matches = [path for path in self.index.get(normalize_article(article), []) if Path(path).suffix.casefold() == ".pdf"]
        return self._finish(matches, article, size, allowed_extensions)


class KristabellMatcher(BaseMatcher):
    def find(self, article, size, allowed_extensions=None):
        clean = normalize_article(article).replace("/", " ")
        size_upper = str(size or "").upper().strip()
        if size_upper in {"XS", "S", "M", "L", "XL"}:
            suffix = "(XS_XL)"
        elif size_upper in {"2XL", "3XL", "4XL", "5XL", "6XL"}:
            suffix = "(2XL_6XL)"
        else:
            return self._finish(self.index.get(clean, []), article, size, allowed_extensions)
        matches = self.index.get(f"{clean} {suffix}", []) or self.index.get(f"{clean} (XS_6XL)", [])
        return self._finish(matches, article, size, allowed_extensions)


MATCHERS = {
    "Simple": SimpleMatcher,
    "Rozenberg": RozenbergMatcher,
    "Alekseev": AlekseevMatcher,
    "PdfOnly": PdfOnlyMatcher,
    "Kristabell": KristabellMatcher,
}


@dataclass(frozen=True)
class ArticleSearchResult:
    article: str
    size: str
    location: str
    status: str
    matched_path: str = ""
    matches: tuple[str, ...] = ()


@dataclass(frozen=True)
class DeliverySearchResult:
    source_path: str
    store: str
    supply_type: str
    articles: tuple[ArticleSearchResult, ...]
    error: str = ""


def collect_found_prints(result: DeliverySearchResult, destination: Path | str) -> list[str]:
    """Copy each unique resolved print into a delivery working folder."""
    missing = [item for item in result.articles if item.status != "Найден" or not item.matched_path]
    if missing:
        raise ValueError("Не все принты найдены")
    target = Path(destination)
    target.mkdir(parents=True, exist_ok=True)
    copied = []
    seen = set()
    for item in result.articles:
        source = Path(item.matched_path).resolve()
        if source in seen:
            continue
        seen.add(source)
        output = target / source.name
        if output.exists():
            if output.read_bytes() != source.read_bytes():
                raise FileExistsError(f"В рабочей папке уже есть другой файл: {output.name}")
        else:
            shutil.copy2(source, output)
        copied.append(str(output))
    return copied


def search_delivery(delivery: ParsedDelivery) -> DeliverySearchResult:
    stores = load_stores()
    supply_type = "OZON" if delivery.marketplace == "Ozon" else delivery.marketplace
    type_data = stores.get(delivery.store, {}).get(supply_type)
    if not type_data:
        articles = tuple(ArticleSearchResult(item.article, item.size, item.location, "Нет настроек магазина") for item in delivery.articles)
        return DeliverySearchResult(delivery.source_path, delivery.store, supply_type, articles, "Не настроен магазин или тип поставки")
    folder = str(type_data.get("path", "")).strip()
    if not folder or not Path(folder).expanduser().is_dir():
        articles = tuple(ArticleSearchResult(item.article, item.size, item.location, "Папка не настроена") for item in delivery.articles)
        return DeliverySearchResult(delivery.source_path, delivery.store, supply_type, articles, "Не выбрана локальная папка принтов")
    override_path = str(type_data.get("override_path", "")) if type_data.get("copy_on_override") else ""
    index = build_local_index(folder, override_path)
    matcher_class = MATCHERS.get(type_data.get("matcher", "Simple"), SimpleMatcher)
    matcher = matcher_class(index, delivery.store, supply_type)
    allowed = {".png"} if type_data.get("png_only", False) else None
    results = []
    for item in delivery.articles:
        matches = matcher.find(item.article, item.size, allowed)
        results.append(ArticleSearchResult(item.article, item.size, item.location, "Найден" if matches else "Не найден", matches[0] if matches else "", tuple(matches)))
    return DeliverySearchResult(delivery.source_path, delivery.store, supply_type, tuple(results))


class _SearchSignals(QObject):
    finished = Signal(object)


class _SearchWorker(QRunnable):
    def __init__(self, delivery: ParsedDelivery):
        super().__init__()
        self.delivery = delivery
        self.signals = _SearchSignals()

    @Slot()
    def run(self):
        try:
            result = search_delivery(self.delivery)
        except Exception as error:
            result = DeliverySearchResult(self.delivery.source_path, self.delivery.store, self.delivery.marketplace, (), str(error))
        self.signals.finished.emit(result)


class RexArticlesSearchService(QObject):
    delivery_started = Signal(str)
    delivery_finished = Signal(object)
    batch_finished = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(4)
        self._workers: set[_SearchWorker] = set()
        self._remaining = 0

    def search(self, deliveries) -> int:
        values = [value for value in deliveries if value.articles]
        if not values:
            self.batch_finished.emit()
            return 0
        self._remaining += len(values)
        for delivery in values:
            self.delivery_started.emit(delivery.source_path)
            worker = _SearchWorker(delivery)
            self._workers.add(worker)
            worker.signals.finished.connect(self._finished)
            self._pool.start(worker)
        return len(values)

    @Slot(object)
    def _finished(self, result: DeliverySearchResult):
        self.delivery_finished.emit(result)
        self._workers = {worker for worker in self._workers if worker.delivery.source_path != result.source_path}
        self._remaining -= 1
        if self._remaining <= 0:
            self._remaining = 0
            self.batch_finished.emit()
