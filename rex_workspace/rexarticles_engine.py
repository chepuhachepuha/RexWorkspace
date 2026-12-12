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


from .articles.core.text_normalization import normalize_article
from .articles.matcher import MATCHER_CLASSES
from .articles.gui.main_window import _result_file_base_name, _safe_filename_component, _sync_not_found_file
from .articles.core.storage_backend import copy_resource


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
                    raise FileExistsError(f"Требуется подтверждение замены: {destination}")
                source.rename(destination)
            final_path = str(destination)
            status = "Уточнён (переименован)"
        except ValueError:
            destination_dir = root / "overrided"
            destination_dir.mkdir(parents=True, exist_ok=True)
            destination = destination_dir / destination_name
            if destination.exists():
                raise FileExistsError(f"Требуется подтверждение замены: {destination}")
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
    matcher_name = "Simple"

    def __init__(self, index, store, supply_type):
        self.index = index
        self.store = store
        self.supply_type = supply_type

    def find(self, article, size, allowed_extensions=None):
        return MATCHER_CLASSES[self.matcher_name]().find_file_by_article_and_size(
            article, size, f"{self.store}_{self.supply_type}",
            allowed_extensions=allowed_extensions, index=self.index,
        )


class SimpleMatcher(BaseMatcher):
    matcher_name = "Simple"


class RozenbergMatcher(BaseMatcher):
    matcher_name = "Rozenberg"


class AlekseevMatcher(BaseMatcher):
    matcher_name = "Alekseev"


class PdfOnlyMatcher(BaseMatcher):
    matcher_name = "PdfOnly"


class KristabellMatcher(BaseMatcher):
    matcher_name = "Kristabell"


class SellerMatcher(BaseMatcher):
    matcher_name = "Seller"


MATCHERS = {cls.matcher_name: cls for cls in (
    SimpleMatcher, RozenbergMatcher, AlekseevMatcher, PdfOnlyMatcher,
    KristabellMatcher, SellerMatcher,
)}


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
    for position, item in enumerate(result.articles, 1):
        source = Path(item.matched_path).resolve()
        override = get_override(result.store, result.supply_type, item.article, item.size)
        base = _result_file_base_name(str(source), item.article, override)
        size = _safe_filename_component(item.size, "", 50)
        suffix = f"[{size} СПИНА]" if size and item.location == "СПИНА" else (
            "[СПИНА]" if item.location == "СПИНА" else f"[{size}]" if size else ""
        )
        name = f"{position}. {base}{' ' + suffix if suffix else ''}{source.suffix}"
        output = target / name
        copy_resource(str(source), str(output))
        copied.append(str(output))
    _sync_not_found_file(str(target), [])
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
