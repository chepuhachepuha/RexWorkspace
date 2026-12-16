import os
import ntpath
import json
import shutil
import sys
import re
import time
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QToolButton, QFrame, QLabel, QFileDialog, QMessageBox,
    QDialog, QLineEdit, QDialogButtonBox, QStackedWidget,
)
from PySide6.QtCore import (
    Qt, QUrl, QRunnable, QThreadPool, Signal, QObject, Slot,
    QTimer, QStandardPaths,
)
from PySide6.QtGui import QAction, QDesktopServices
from rex_workspace import design_tokens as t
from rex_workspace.theme import dialog_actions, ActionBar, equip_icon, icon, inset, set_ui

from rex_workspace.articles.core.paths import get_data_path
from rex_workspace.articles.core.json_storage import atomic_write_json
from rex_workspace.articles.core.cancellation import CancellationToken, OperationCancelled
from rex_workspace.articles.core.logger import current_operation_id, elapsed_ms, log_event, operation
from rex_workspace.articles.core.app_update import UpdateError, start_installer_after_exit
from rex_workspace.articles.core.personalization import (
    normalise_store_suffix_exclusions,
    should_append_store_suffix,
)
from rex_workspace.articles.gui.widgets.supply_tree import (
    SEARCH_ERROR_STATUS, SEARCH_WARNING_STATUS,
    SupplyTreeView, SupplyTreeModel, SupplyDeliveryItem, SupplyArticleItem,
)
from rex_workspace.articles.gui.widgets.override_delegate import OverrideButtonDelegate
from rex_workspace.articles.gui.dialogs.parse_progress_dialog import ParseProgressDialog
from rex_workspace.articles.gui.dialogs.load_supplies_dialog import LoadSuppliesDialog
from rex_workspace.articles.gui.dialogs.product_image_dialog import ProductImageDialog
from rex_workspace.articles.core.store_manager import load_stores, save_stores, get_type_data
from rex_workspace.articles.core.storage_backend import NetworkReadError, copy_resource
from rex_workspace.articles.core.network_paths import is_network_path
from rex_workspace.articles.parser import parse_wb_supply
from rex_workspace.articles.ozon_parser import parse_ozon_supply
from rex_workspace.articles.supply_detector import TRIGU_OZON_PICK_LIST_FORMAT, detect_supply_type
from rex_workspace.articles.indexer import (
    get_index_for_source,
    has_source_index,
    normalise_source,
    remove_missing_path_from_index,
    update_source_index,
    update_index_for_store,
)
from rex_workspace.articles.matcher import get_matcher_for_store
from rex_workspace.articles.manual_overrides import get_override, set_override, set_overrides
from rex_workspace.articles.article_corrections import get_corrected_article, set_article_correction
from rex_workspace.articles.core.trigu_api import (
    TriguApiError, TriguClient, load_category_order, load_marketplace_order,
    mark_supply_processed, register_categories, export_daily_active_supplies,
)
from rex_workspace.articles.core.ozon_sizes import strip_matching_article_size_suffix
from rex_workspace.articles.core.trigu_product_images import (
    download_supply_product_images, should_download_product_images,
)
from rex_workspace.articles.core.trigu_statistics import (
    export_store_csv, is_statistics_due, mark_statistics_completed,
    statistics_root, update_store_statistics,
)


# ============================================
# Флаг отмены (разделяется между main thread и workers)
# ============================================


def _system_desktop_path():
    """Return the physical Windows desktop, including OneDrive redirection."""
    desktop = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.DesktopLocation
    )
    if not desktop:
        desktop = os.path.join(os.path.expanduser("~"), "Desktop")
    return os.path.normpath(os.path.expandvars(os.path.expanduser(desktop)))


def _normalise_output_folder(path):
    """Replace stale cross-platform paths with the current system desktop."""
    value = os.path.normpath(
        os.path.expandvars(os.path.expanduser(str(path or "").strip()))
    )
    if value and os.path.isdir(value):
        return value
    return _system_desktop_path()

def _override_dialog_directory(store_path, delivery_folder):
    """Return the first existing physical folder suitable for file selection."""
    candidates = [
        store_path,
        delivery_folder,
        QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DocumentsLocation
        ),
        os.path.expanduser("~"),
    ]
    for candidate in candidates:
        raw_value = str(candidate or "").strip()
        raw_value = re.sub(
            r"%([^%]+)%",
            lambda match: os.environ.get(match.group(1), match.group(0)),
            raw_value,
        )
        value = os.path.normpath(
            os.path.expandvars(os.path.expanduser(raw_value))
        )
        if value and os.path.isdir(value):
            return value
    return os.path.normpath(os.path.expanduser("~"))


def _matching_article_indices(delivery_item, article):
    """Return every row in this delivery with the same trimmed article."""
    target = str(article or "").strip()
    return [
        index
        for index in range(delivery_item.child_count())
        if str(delivery_item.child(index).article or "").strip() == target
    ]

def _output_directory_dialog_options():
    """Use filesystem-only folder selection on Windows.

    The native Windows dialog can return a virtual Desktop shell object
    instead of its physical path. Qt's dialog always returns a path.
    """
    options = QFileDialog.Option.ShowDirsOnly
    if sys.platform.startswith("win"):
        options |= QFileDialog.Option.DontUseNativeDialog
    return options

def _sync_not_found_file(output_folder, not_found_items, cancel_token=None):
    """Atomically make ненайденные.txt reflect one completed search."""
    not_found_path = os.path.join(output_folder, "ненайденные.txt")
    temporary_path = not_found_path + ".part"

    if cancel_token:
        cancel_token.raise_if_cancelled()

    if not not_found_items:
        try:
            os.remove(not_found_path)
        except FileNotFoundError:
            pass
        return

    try:
        with open(temporary_path, "w", encoding="utf-8", newline="") as file:
            for position, article, size, location in not_found_items:
                if cancel_token:
                    cancel_token.raise_if_cancelled()
                if size and location:
                    file.write(f"{position}.{article}[{size} {location}]\n")
                elif size:
                    file.write(f"{position}.{article}[{size}]\n")
                else:
                    file.write(f"{position}.{article}\n")
            file.flush()
            os.fsync(file.fileno())
        if cancel_token:
            cancel_token.raise_if_cancelled()
        os.replace(temporary_path, not_found_path)
    except Exception:
        try:
            os.remove(temporary_path)
        except FileNotFoundError:
            pass
        raise

_WINDOWS_INVALID_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}


def _safe_filename_component(value, fallback="result", max_length=180):
    """Return one Windows-safe path component; never create nested paths."""
    name = _WINDOWS_INVALID_NAME.sub("_", str(value or ""))
    name = re.sub(r"\s+", " ", name).strip(" .")
    if not name:
        name = fallback
    if name.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        name = f"_{name}"
    name = name[:max_length].rstrip(" .")
    return name or fallback


def _pdf_name_without_suffix(path):
    """Remove only a real PDF suffix, preserving dots in a supply name."""
    name = ntpath.basename(str(path))
    return name[:-4] if name.casefold().endswith(".pdf") else name


def _delivery_output_folder_name(pdf_path, store_name, append_store_name):
    folder_name = _safe_filename_component(
        _pdf_name_without_suffix(pdf_path), "Поставка", 120
    )
    if append_store_name and store_name:
        safe_store_name = _safe_filename_component(store_name, "", 80)
        if safe_store_name:
            folder_name = _safe_filename_component(
                f"{folder_name} [{safe_store_name}]", "Поставка", 200
            )
    return folder_name


def _result_file_base_name(file_path, article, manual_override_path):
    """Return a safe flat filename for automatic and manual matches."""
    original_name = os.path.splitext(ntpath.basename(str(file_path)))[0]
    source_name = (
        article
        if manual_override_path and file_path == manual_override_path
        else original_name
    )
    return _safe_filename_component(source_name, "print", 180)


def _rename_trigu_pick_list_pdf(pdf_path, supply_name, supply_number):
    """Rename a Trigu picking list without overwriting an existing PDF."""
    directory = os.path.dirname(os.path.abspath(pdf_path))
    safe_name = _safe_filename_component(supply_name, "Поставка", 180)
    safe_number = _safe_filename_component(supply_number, "", 60)
    current_path = os.path.abspath(pdf_path)
    candidates = [os.path.join(directory, f"{safe_name}.pdf")]
    if safe_number:
        candidates.append(
            os.path.join(directory, f"{safe_name} [{safe_number}].pdf")
        )

    counter = 2
    while True:
        if candidates:
            candidate = os.path.abspath(candidates.pop(0))
        else:
            suffix = f" [{safe_number}]" if safe_number else ""
            candidate = os.path.join(
                directory, f"{safe_name}{suffix} ({counter}).pdf"
            )
            counter += 1
        if candidate == current_path:
            return current_path
        if not os.path.exists(candidate):
            os.rename(current_path, candidate)
            return candidate

class CancellationFlag(CancellationToken):
    """Backward-compatible parse cancellation flag."""

    def is_canceled(self):
        return self.is_cancelled()


class ArticleCorrectionDialog(QDialog):
    """Edit the factual article while keeping the parsed value visible."""

    def __init__(self, detected_article, factual_article, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Уточнить артикул")
        self.setModal(True)
        layout = QVBoxLayout(self)
        inset(layout, t.DIALOG_INSET)
        layout.setSpacing(t.ITEM_GAP)

        layout.addWidget(QLabel("Артикул, прочитанный программой:"))
        detected_label = QLabel(str(detected_article))
        detected_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        detected_label.setWordWrap(True)
        layout.addWidget(detected_label)

        layout.addWidget(QLabel("Фактический артикул:"))
        self.article_input = QLineEdit(str(factual_article))
        layout.addWidget(self.article_input)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        dialog_actions(buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def showEvent(self, event):
        super().showEvent(event)
        self.article_input.setFocus(Qt.FocusReason.OtherFocusReason)
        self.article_input.selectAll()

    def factual_article(self):
        return self.article_input.text().strip()


# ============================================
# Сигналы и Worker'ы
# ============================================

class ParseSignals(QObject):
    started = Signal(object, str)       # delivery_item, pdf_path
    finished = Signal(object, list, list, list, str)
    error = Signal(object, str)


class ParseWorker(QRunnable):
    """Worker для парсинга PDF в фоне."""

    def __init__(self, pdf_path, delivery_item, supply_type, cancel_flag):
        super().__init__()
        self.setAutoDelete(True)
        self.pdf_path = pdf_path
        self.delivery_item = delivery_item
        self.supply_type = supply_type
        self.cancel_flag = cancel_flag
        self.signals = ParseSignals()
        self.queued_at = time.perf_counter()

    @Slot()
    def run(self):
        with operation("PDF", "Разбор PDF поставки", queued_at=self.queued_at, file=os.path.basename(self.pdf_path), marketplace=self.supply_type) as diagnostic:
            if self.cancel_flag.is_canceled():
                diagnostic["status"] = "cancelled"
                return

            try:
                self.signals.started.emit(self.delivery_item, self.pdf_path)

                if self.supply_type == "WB":
                    parsed = parse_wb_supply(self.pdf_path)
                    articles = parsed["articles"]
                    sizes = parsed["sizes"]
                    locations = parsed["locations"]
                    store_name = parsed.get("store", "UNKNOWN")
                elif self.supply_type == "OZON":
                    articles, sizes, locations = parse_ozon_supply(self.pdf_path)
                    store_name = "UNKNOWN"
                else:
                    raise ValueError(f"Неизвестный тип поставки: {self.supply_type}")

                if self.cancel_flag.is_canceled():
                    diagnostic["status"] = "cancelled"
                    return

                diagnostic.update(positions=len(articles), store=store_name)
                self.signals.finished.emit(
                    self.delivery_item, articles, sizes, locations, store_name
                )
            except Exception as e:
                if self.cancel_flag.is_canceled():
                    diagnostic["status"] = "cancelled"
                else:
                    diagnostic.update(status="error", error=e)
                    self.signals.error.emit(self.delivery_item, str(e))


class IndexRebuildSignals(QObject):
    progress = Signal(int, int, str)
    finished = Signal()
    warning = Signal(str)


class IndexRebuildWorker(QRunnable):
    def __init__(self, stores_to_rebuild, cancel_token=None):
        super().__init__()
        self.setAutoDelete(True)
        self.stores_to_rebuild = stores_to_rebuild
        self.cancel_token = cancel_token
        self.signals = IndexRebuildSignals()
        self.parent_id = current_operation_id()
        self.queued_at = time.perf_counter()
        self.warning_count = 0

    @Slot()
    def run(self):
        with operation("INDEX", "Обновление индексов перед поиском", queued_at=self.queued_at, stores=len(self.stores_to_rebuild), parent_id=self.parent_id) as diagnostic:
            try:
                total = len(self.stores_to_rebuild)
                updated_source_keys = set()
                for i, (key, info) in enumerate(self.stores_to_rebuild.items(), start=1):
                    if self.cancel_token:
                        self.cancel_token.raise_if_cancelled()
                    self.signals.progress.emit(i, total, f"{info['store_name']} ({info['supply_type']})")
                    try:
                        self._update_store(key, info, updated_source_keys)
                    except OperationCancelled:
                        raise
                    except Exception as error:
                        self._report_warning(key, info.get("folder"), error)
                if self.cancel_token:
                    self.cancel_token.raise_if_cancelled()
                diagnostic.update(warnings=self.warning_count, status="partial" if self.warning_count else "ok")
                self.signals.finished.emit()
            except OperationCancelled:
                diagnostic["status"] = "cancelled"
                return

    def _update_store(self, key, info, updated_source_keys):
        for source in info.get("additional_sources", []):
            source_path = None
            try:
                source_type = source.get("source", "local")
                source_path = source.get("path", "").strip()
                if not source_path or source_type == "yandex":
                    continue
                spec = normalise_source(source_type, source_path)
                if spec["key"] in updated_source_keys:
                    continue
                update_source_index(
                    source_type, source_path, force_full=False,
                    cancel_token=self.cancel_token,
                )
                updated_source_keys.add(spec["key"])
            except OperationCancelled:
                raise
            except Exception as error:
                self._report_warning(key, source_path, error)

        if info.get("source") == "yandex":
            self._report_warning(key, info["folder"], "REST-источник Яндекс Диска отключён")
            return
        update_index_for_store(
            key, info["folder"],
            override_path=info.get("override_path"),
            force=info.get("force", False),
            cancel_token=self.cancel_token,
            updated_source_keys=updated_source_keys,
            on_source_error=lambda path, error: self._report_warning(key, path, error),
        )

    def _report_warning(self, key, path, error):
        self.warning_count += 1
        log_event(
            "INDEX", "Не удалось обновить индекс",
            level="WARNING", store=key, source=path, error=error,
        )
        self.signals.warning.emit(key)


class DailySupplyExportSignals(QObject):
    completed = Signal(bool)
    error = Signal(str)


class DailySupplyExportWorker(QRunnable):
    """Fetch today's Trigu delivery-to-store map without blocking the UI."""

    def __init__(self):
        super().__init__()
        self.setAutoDelete(True)
        self.signals = DailySupplyExportSignals()

    @Slot()
    def run(self):
        try:
            self.signals.completed.emit(export_daily_active_supplies())
        except (OSError, TriguApiError) as error:
            self.signals.error.emit(str(error))
        except Exception as error:
            self.signals.error.emit(f"Непредвиденная ошибка: {error}")


class TriguStatisticsSignals(QObject):
    completed = Signal(bool, int, int, int)
    error = Signal(str)


class TriguStatisticsWorker(QRunnable):
    """Collect active Trigu positions slowly, without touching the import UI."""

    REQUEST_PAUSE_SECONDS = 0.15

    def __init__(self, cancel_token=None):
        super().__init__()
        self.setAutoDelete(True)
        self.cancel_token = cancel_token
        self.signals = TriguStatisticsSignals()

    @Slot()
    def run(self):
        if not is_statistics_due():
            self.signals.completed.emit(False, 0, 0, 0)
            return
        try:
            client = TriguClient()
            supplies = client.list_active_supplies()
        except (OSError, TriguApiError) as error:
            self.signals.error.emit(str(error))
            return

        inserted = updated = failed = 0
        touched_stores = set()
        for supply in supplies:
            if self.cancel_token and self.cancel_token.is_cancelled():
                self.signals.completed.emit(False, inserted, updated, failed)
                return
            try:
                items = client.get_supply_items(supply.number)
                result = update_store_statistics(
                    supply.shop, supply.number, supply.marketplace, items,
                )
                inserted += result.inserted_orders
                updated += result.updated_orders
                touched_stores.add(supply.shop or "UNKNOWN")
            except (OSError, TriguApiError) as error:
                failed += 1
                log_event(
                    "STATISTICS", "Не удалось получить состав поставки",
                    level="WARNING", number=supply.number, store=supply.shop,
                    marketplace=supply.marketplace, error=error,
                )
            time.sleep(self.REQUEST_PAUSE_SECONDS)

        try:
            for store_name in touched_stores:
                export_store_csv(store_name)
            if not failed:
                mark_statistics_completed()
        except OSError as error:
            self.signals.error.emit(str(error))
            return
        self.signals.completed.emit(not failed, inserted, updated, failed)


class TriguImageDownloadSignals(QObject):
    completed = Signal(str, int, int)


class TriguImageDownloadWorker(QRunnable):
    """Store selected supply photos without delaying the import UI."""

    def __init__(self, supply, store_name, marketplace, items):
        super().__init__()
        self.supply = supply
        self.store_name = store_name
        self.marketplace = marketplace
        self.items = list(items)
        self.signals = TriguImageDownloadSignals()

    @Slot()
    def run(self):
        result = download_supply_product_images(
            self.supply, self.store_name, self.marketplace, self.items,
        )
        self.signals.completed.emit(
            self.supply.name or self.supply.number,
            result.downloaded, result.failed,
        )


class SearchSignals(QObject):
    article_status = Signal(object, int, str)
    article_copied = Signal(object, int, str)
    delivery_finished = Signal(object)
    delivery_failed = Signal(object)
    all_finished = Signal()


class SearchWorker(QRunnable):
    def __init__(
        self,
        delivery_items,
        output_folder,
        matcher_cache,
        append_store_name=False,
        cancel_token=None,
        store_suffix_exclusions=None,
    ):
        super().__init__()
        self.setAutoDelete(True)
        self.delivery_items = delivery_items
        self.output_folder = output_folder
        self.matcher_cache = matcher_cache
        self.append_store_name = append_store_name
        self.cancel_token = cancel_token
        self.store_suffix_exclusions = normalise_store_suffix_exclusions(
            store_suffix_exclusions
        )
        self.signals = SearchSignals()
        self.parent_id = current_operation_id()
        self.queued_at = time.perf_counter()

    @Slot()
    def run(self):
        with operation("SEARCH", "Поиск по очереди", queued_at=self.queued_at, deliveries=len(self.delivery_items), parent_id=self.parent_id) as diagnostic:
            failed = 0
            try:
                for delivery_item in self.delivery_items:
                    if self.cancel_token:
                        self.cancel_token.raise_if_cancelled()
                    try:
                        self._process_delivery(delivery_item)
                    except OperationCancelled:
                        raise
                    except Exception as error:
                        log_event(
                            "SEARCH", "Не удалось завершить поиск по поставке",
                            level="ERROR", supply=delivery_item.pdf_path,
                            store=delivery_item.store_name, error=error,
                        )
                        failed += 1
                        self.signals.delivery_failed.emit(delivery_item)
                if self.cancel_token:
                    self.cancel_token.raise_if_cancelled()
                diagnostic.update(failed=failed, status="partial" if failed else "ok")
                self.signals.all_finished.emit()
            except OperationCancelled:
                diagnostic.update(status="cancelled", failed=failed)
                return

    def _additional_indexes(self, delivery_item, sources):
        indexes = []
        for source in sources:
            path = None
            try:
                source_type = source.get("source", "local")
                path = source.get("path", "").strip()
                if not path:
                    continue
                if source_type == "yandex":
                    raise ValueError("REST-источник Яндекс Диска отключён")
                if not has_source_index(source_type, path):
                    raise FileNotFoundError("Индекс источника отсутствует")
                indexes.append((path, get_index_for_source(source_type, path)))
            except OperationCancelled:
                raise
            except Exception as error:
                delivery_item.index_warning = True
                log_event(
                    "SEARCH", "Дополнительный источник пропущен",
                    level="WARNING", supply=delivery_item.pdf_path,
                    source=path, error=error,
                )
        return indexes

    def _process_delivery(self, delivery_item):
        store_name = delivery_item.store_name
        supply_type = delivery_item.supply_type
        supply_name = _pdf_name_without_suffix(delivery_item.pdf_path)
        started = time.perf_counter()
        found_count = 0
        missing_count = 0
        copy_error_count = 0
        match_seconds = copy_seconds = 0.0
        index_store_name = f"{store_name}_{supply_type}"

        type_data = get_type_data(store_name, supply_type)
        if index_store_name not in self.matcher_cache:
            self.matcher_cache[index_store_name] = get_matcher_for_store(
                index_store_name,
                type_data.get("matcher"),
            )
        matcher = self.matcher_cache[index_store_name]
        allowed_extensions = {".png"} if type_data.get("png_only", False) else None

        base_output_folder = os.path.join(self.output_folder, "Найденные_принты_все")
        os.makedirs(base_output_folder, exist_ok=True)

        folder_name = _delivery_output_folder_name(
            delivery_item.pdf_path,
            getattr(delivery_item, "display_store_name", store_name),
            should_append_store_suffix(
                store_name,
                self.append_store_name,
                self.store_suffix_exclusions,
            ),
        )
        output_folder = os.path.join(base_output_folder, folder_name)
        os.makedirs(output_folder, exist_ok=True)
        log_event(
            "SEARCH", "Начат поиск принтов по поставке",
            supply=supply_name, store=store_name, marketplace=supply_type,
            positions=delivery_item.child_count(), matcher=type_data.get("matcher"),
            output=output_folder,
        )

        not_found_items = []
        delivery_item.index_warning = False
        search_sources = [("Индекс магазина", None, False)]
        additional_indexes = self._additional_indexes(
            delivery_item, type_data.get("additional_sources") or [],
        )
        search_sources.extend((path, index, False) for path, index in additional_indexes)
        search_sources.append(("Ручные замены", {}, True))

        for i in range(delivery_item.child_count()):
            if self.cancel_token:
                self.cancel_token.raise_if_cancelled()
            article_item = delivery_item.child(i)
            article = article_item.article
            size = article_item.size
            location = article_item.location

            match_started = time.perf_counter()
            candidates = []
            search_error = False
            for source_name, source_index, include_override in search_sources:
                try:
                    if self.cancel_token:
                        self.cancel_token.raise_if_cancelled()
                    candidates.extend(matcher.find_file_by_article_and_size(
                        article, size, index_store_name,
                        allowed_extensions=allowed_extensions,
                        size_ranges=type_data.get("size_ranges", []),
                        index=source_index,
                        include_override=include_override,
                    ) or [])
                except OperationCancelled:
                    raise
                except Exception as error:
                    search_error = True
                    delivery_item.index_warning = True
                    log_event(
                        "SEARCH", "Ошибка поиска в источнике",
                        level="ERROR", supply=supply_name, store=store_name,
                        marketplace=supply_type, article=article, size=size,
                        location=location, source=source_name, error=error,
                    )

            match_seconds += time.perf_counter() - match_started
            if candidates:
                copied = False
                last_error = None
                manual_override_path = None
                try:
                    manual_override_path = get_override(store_name, supply_type, article, size)
                except OperationCancelled:
                    raise
                except Exception as error:
                    delivery_item.index_warning = True
                    log_event(
                        "SEARCH", "Не удалось прочитать ручную замену",
                        level="WARNING", supply=supply_name, store=store_name,
                        marketplace=supply_type, article=article, size=size, error=error,
                    )
                for file in candidates:
                    try:
                        if self.cancel_token:
                            self.cancel_token.raise_if_cancelled()
                        _, ext = os.path.splitext(os.path.basename(file))
                        base_name = _result_file_base_name(
                            file, article, manual_override_path
                        )
                        safe_size = _safe_filename_component(size, "", 50)
                        if location == "СПИНА":
                            suffix = f"[{safe_size} СПИНА]" if safe_size else "[СПИНА]"
                        else:
                            suffix = f"[{safe_size}]" if safe_size else ""

                        if suffix:
                            numbered_name = f"{i+1}. {base_name} {suffix}{ext}"
                        else:
                            numbered_name = f"{i+1}. {base_name}{ext}"

                        target_path = os.path.abspath(
                            os.path.join(output_folder, numbered_name)
                        )
                        output_root = os.path.abspath(output_folder)
                        if os.path.commonpath([output_root, target_path]) != output_root:
                            raise ValueError("Недопустимое имя итогового файла")
                        copy_started = time.perf_counter()
                        try:
                            copy_resource(file, target_path, cancel_token=self.cancel_token)
                        finally:
                            copy_seconds += time.perf_counter() - copy_started
                        self.signals.article_status.emit(
                            delivery_item, i, "Найден"
                        )
                        self.signals.article_copied.emit(
                            delivery_item, i, target_path
                        )
                        copied = True
                        found_count += 1
                        break
                    except OperationCancelled:
                        raise
                    except Exception as error:
                        last_error = error
                        copy_error_count += 1
                        log_event(
                            "SEARCH", "Ошибка копирования принта",
                            level="ERROR", supply=supply_name, store=store_name,
                            marketplace=supply_type, article=article, size=size,
                            location=location, source=file, error=error,
                        )
                        print(f"[ПОИСК] Ошибка копирования {file}: {error}")
                        if isinstance(error, FileNotFoundError):
                            try:
                                remove_missing_path_from_index(index_store_name, file)
                            except OperationCancelled:
                                raise
                            except Exception as index_error:
                                delivery_item.index_warning = True
                                log_event(
                                    "INDEX", "Не удалось удалить отсутствующий путь",
                                    level="WARNING", source=file, error=index_error,
                                )

                if not copied:
                    delivery_item.index_warning = True
                    not_found_items.append((i + 1, article, size, location))
                    missing_count += 1
                    self.signals.article_status.emit(
                        delivery_item, i,
                        "Ошибка WebDAV"
                        if isinstance(last_error, NetworkReadError)
                        else "Ошибка копирования",
                    )
                    print(
                        f"[ПОИСК] Ни один найденный файл не скопирован для "
                        f"{article}: {last_error}"
                    )
                    log_event(
                        "SEARCH", "Принт не добавлен в результат",
                        level="WARNING", supply=supply_name, store=store_name,
                        marketplace=supply_type, article=article, size=size,
                        location=location, reason="ошибка копирования",
                        error=last_error,
                    )
            else:
                not_found_items.append((i + 1, article, size, location))
                missing_count += 1
                if search_error:
                    self.signals.article_status.emit(delivery_item, i, SEARCH_ERROR_STATUS)
                    continue
                self.signals.article_status.emit(delivery_item, i, "Не найден")
                log_event(
                    "SEARCH", "Принт не найден",
                    level="WARNING", supply=supply_name, store=store_name,
                    marketplace=supply_type, article=article, size=size,
                    location=location, reason="совпадений нет",
                )

        _sync_not_found_file(
            output_folder, not_found_items, cancel_token=self.cancel_token
        )
        log_event(
            "SEARCH", "Поиск по поставке завершён",
            supply=supply_name, store=store_name, marketplace=supply_type,
            found=found_count, missing=missing_count,
            copy_errors=copy_error_count,
            match_ms=round(match_seconds * 1000, 1), copy_ms=round(copy_seconds * 1000, 1),
            duration_ms=round((time.perf_counter() - started) * 1000),
            output=output_folder,
        )
        self.signals.delivery_finished.emit(delivery_item)


# ============================================
# Главное окно
# ============================================

class MainWindow(QMainWindow):
    output_folder_key = "output_folder"
    embedded_workspace = False
    CLOUD_AUTO_INDEX_RETRY_MS = 15 * 60 * 1000

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Автосбор принтов по поставкам")
        self.resize(1200, 700)

        self.config_file = get_data_path("config.json")
        self.load_config()

        self.thread_pool = QThreadPool()
        self.thread_pool.setMaxThreadCount(6)
        self.image_download_pool = QThreadPool()
        self.image_download_pool.setMaxThreadCount(2)
        self.shutdown_token = CancellationToken()
        self._shutdown_started = False
        self._shutdown_dialog = None
        self._shutdown_poll_timer = None
        self._shutdown_deadline_timer = None
        self._daily_supply_export_worker = None
        self._trigu_statistics_worker = None

        self.pdf_files = []
        self.delivery_items = []
        self.matcher_cache = {}
        self.is_searching = False
        self._pending_restart_item = None
        self._index_warning_stores = set()
        self._search_warning_deliveries = 0
        self._search_failed_deliveries = 0
        self._last_toggle_time = 0  # Для debounce кликов

        # ✅ Новое: диалог прогресса и флаг отмены
        self.parse_dialog = None
        self.cancel_flag = CancellationFlag()
        self.active_parse_workers = 0

        self.setup_ui()
        self.setup_toolbar()
        if self.embedded_workspace:
            self.work_area = self.takeCentralWidget()
            self.supply_pages = QStackedWidget()
            self.supply_pages.addWidget(self.work_area)
            self.setCentralWidget(self.supply_pages)
        self.setup_drag_drop()
        # Compatibility for callers that used to stop the retired cloud timer.
        self.cloud_auto_timer = QTimer(self)

    def start_daily_supply_export(self):
        """Queue the once-per-day Trigu mapping export after the window opens."""
        if self._shutdown_started or self._daily_supply_export_worker:
            return
        worker = DailySupplyExportWorker()
        worker.signals.completed.connect(self._on_daily_supply_export_completed)
        worker.signals.error.connect(self._on_daily_supply_export_error)
        self._daily_supply_export_worker = worker
        self.thread_pool.start(worker)

    def _on_daily_supply_export_completed(self, updated):
        self._daily_supply_export_worker = None
        if updated:
            print("[TRIGU] Обновлён ежедневный файл поставок и магазинов")

    def _on_daily_supply_export_error(self, error):
        self._daily_supply_export_worker = None
        print(f"[TRIGU] Ежедневный файл поставок не обновлён: {error}")

    def start_daily_trigu_statistics(self):
        """Start the private daily order-statistics collection after UI startup."""
        if self._shutdown_started or self._trigu_statistics_worker:
            return
        worker = TriguStatisticsWorker(self.shutdown_token)
        worker.signals.completed.connect(self._on_trigu_statistics_completed)
        worker.signals.error.connect(self._on_trigu_statistics_error)
        self._trigu_statistics_worker = worker
        self.thread_pool.start(worker)

    def _on_trigu_statistics_completed(self, complete, inserted, updated, failed):
        self._trigu_statistics_worker = None
        if inserted or updated or failed:
            log_event(
                "STATISTICS", "Ежедневный сбор статистики завершён",
                complete=complete, inserted_orders=inserted,
                updated_orders=updated, failed_supplies=failed,
                output=statistics_root(),
            )
            print(
                "[STATISTICS] Сбор завершён: "
                f"новых {inserted}, обновлённых {updated}, ошибок {failed}"
            )

    def _on_trigu_statistics_error(self, error):
        self._trigu_statistics_worker = None
        log_event("STATISTICS", "Ежедневный сбор статистики не завершён", level="ERROR", error=error)
        print(f"[STATISTICS] Сбор не завершён: {error}")

    def _queue_trigu_product_images(self, supply, store_name, marketplace, items):
        if self._shutdown_started or not should_download_product_images(store_name):
            return
        worker = TriguImageDownloadWorker(supply, store_name, marketplace, items)
        worker.signals.completed.connect(self._on_trigu_images_completed)
        self.image_download_pool.start(worker)

    def _on_trigu_images_completed(self, supply_name, downloaded, failed):
        if downloaded or failed:
            print(
                f"[TRIGU] Фото поставки {supply_name}: "
                f"сохранено {downloaded}, ошибок {failed}"
            )

    # ============================================
    # Конфигурация
    # ============================================

    def load_config(self):
        config = {}
        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, "r", encoding="utf-8") as f:
                    config = json.load(f)
            except (OSError, json.JSONDecodeError):
                config = {}
        removed_report_data = any(
            config.pop(key, None) is not None
            for key in (
                "trigu_processed_supply_reports",
                "trigu_search_runs",
                "trigu_work_finishes",
                "trigu_report_schema_version",
                "trigu_report_catalogs",
                "trigu_report_profiles",
            )
        )
        configured_output_folder = config.get(self.output_folder_key, "")
        self._output_folder_setting = self._load_output_folder(configured_output_folder)
        token_removed = config.pop("yandex_oauth_token", None) is not None
        if removed_report_data or (token_removed and sys.platform.startswith("win")):
            atomic_write_json(self.config_file, config)
        self.auto_expand_delivery = bool(
            config.get("personalization_auto_expand_delivery", True)
        )
        self.open_results_folder = bool(
            config.get("personalization_open_results_folder", False)
        )
        self.append_store_to_delivery_folder = bool(config.get(
            "personalization_append_store_to_delivery_folder", False
        ))
        self.store_suffix_exclusions = normalise_store_suffix_exclusions(
            config.get("personalization_store_suffix_exclusions", [])
        )
        self.store_display_names = dict(
            config.get("store_display_names", {}) or {}
        )
        self.trigu_marketplace_order = load_marketplace_order()
        self.trigu_category_order = load_category_order()
        if (
            not os.path.exists(self.config_file)
            or configured_output_folder != self._output_folder_setting
        ):
            self.save_config()

    def _load_output_folder(self, configured):
        self.output_folder = _normalise_output_folder(configured)
        return self.output_folder

    def save_config(self):
        config = {}
        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, "r", encoding="utf-8") as f:
                    config = json.load(f)
            except (OSError, json.JSONDecodeError):
                config = {}
        config.pop("yandex_oauth_token", None)
        config.update({
            "search_folder": "",
            self.output_folder_key: self._output_folder_setting,
            "personalization_auto_expand_delivery": self.auto_expand_delivery,
            "personalization_open_results_folder": self.open_results_folder,
            "personalization_append_store_to_delivery_folder": (
                self.append_store_to_delivery_folder
            ),
            "personalization_store_suffix_exclusions": sorted(
                self.store_suffix_exclusions,
                key=str.casefold,
            ),
            "store_display_names": self.store_display_names,
        })
        atomic_write_json(self.config_file, config)


    # ============================================
    # UI Setup
    # ============================================

    def setup_ui(self):
        central_widget = QWidget()
        self.setCentralWidget(central_widget)

        layout = QVBoxLayout(central_widget)
        inset(layout, t.PAGE_INSET)
        layout.setSpacing(t.ITEM_GAP)

        self.tree_model = SupplyTreeModel()
        self.tree_view = SupplyTreeView()
        self.tree_view.set_model(self.tree_model)

        self.override_delegate = OverrideButtonDelegate()
        self.override_delegate.override_clicked.connect(self.on_override_clicked)
        self.override_delegate.restart_clicked.connect(self.on_restart_clicked)
        self.override_delegate.photo_clicked.connect(self.on_photo_clicked)
        self.override_delegate.attach_menu(self.tree_view, self.on_article_clicked)
        self.tree_view.setItemDelegateForColumn(5, self.override_delegate)

        # ✅ Пункт 1: Клик по строке поставки раскрывает/сворачивает
        self.tree_view.clicked.connect(self.on_tree_clicked)

        layout.addWidget(self.tree_view, stretch=1)
        self.empty_message = set_ui(QLabel("Загрузите PDF или выберите поставки Trigu"), role="caption")
        layout.addWidget(self.empty_message)
        self.search_summary = QLabel()
        self.search_summary.setObjectName("warningText")
        self.search_summary.setWordWrap(True)
        self.search_summary.hide()
        layout.addWidget(self.search_summary)
        for signal in (self.tree_model.rowsInserted, self.tree_model.rowsRemoved, self.tree_model.modelReset):
            signal.connect(self._update_empty_message)

    def _update_empty_message(self, *_):
        self.empty_message.setVisible(self.tree_model.rowCount() == 0)

    def on_tree_clicked(self, index):
        """
        Пункт 1: Клик по parent-строке (не в колонке "Действия")
        раскрывает/сворачивает поставку.
        """
        if not index.isValid():
            return

        item = index.internalPointer()
        if isinstance(item, SupplyArticleItem):
            if index.column() == 0:
                self.on_article_clicked(item)
            return
        if not isinstance(item, SupplyDeliveryItem):
            return

        # Колонка 4 = "Действия" — не обрабатываем
        if index.column() == 5:
            return

        # Toggle expand/collapse
        if self.tree_view.isExpanded(index):
            self.tree_view.collapse(index)
        else:
            self.tree_view.expand(index)

    def on_photo_clicked(self, delivery_item, article_index):
        article_item = delivery_item.child(article_index)
        photo_url = getattr(article_item, "photo_url", "") if article_item else ""
        if not photo_url:
            return
        ProductImageDialog(photo_url, article_item.article, self).exec()

    def on_article_clicked(self, article_item):
        """Persist and apply a factual article correction for one store/type."""
        if self.is_searching:
            QMessageBox.information(
                self, "Поиск выполняется",
                "Дождитесь завершения поиска перед уточнением артикула.",
            )
            return

        delivery_item = article_item.parent()
        dialog = ArticleCorrectionDialog(
            article_item.detected_article, article_item.article, self
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        factual_article = dialog.factual_article()
        if not factual_article:
            QMessageBox.warning(
                self, "Пустой артикул", "Введите фактический артикул.",
            )
            return

        try:
            factual_article = set_article_correction(
                delivery_item.store_name,
                delivery_item.supply_type,
                article_item.detected_article,
                factual_article,
            )
        except (OSError, ValueError) as error:
            QMessageBox.critical(
                self, "Ошибка сохранения", f"Не удалось сохранить уточнение: {error}",
            )
            return

        changed_rows = self.tree_model.update_articles_by_detected_article(
            delivery_item, article_item.detected_article, factual_article
        )
        for row in changed_rows:
            self.tree_model.update_article_status(delivery_item, row, "Ожидание")
            delivery_item.child(row).copied_file = None

    def setup_toolbar(self):
        self.action_bar = ActionBar()
        self.action_bar.setObjectName("mainToolbar")
        self.action_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.centralWidget().layout().insertWidget(0, self.action_bar)

        self.load_action = QAction(icon("folder"), "Загрузить", self)
        self.load_action.triggered.connect(self.load_supplies)
        self.load_button = self._add_action_button(self.load_action, self.action_bar.leading)

        self.clear_action = QAction(icon("trash"), "Очистить", self)
        self.clear_action.triggered.connect(self.clear_table)
        self._add_action_button(self.clear_action, self.action_bar.leading)

        if not self.embedded_workspace:
            self.settings_action = QAction(icon("settings"), "Настройки", self)
            self.settings_action.triggered.connect(self.open_settings)
            self._add_action_button(self.settings_action, self.action_bar.leading)

        self.path_button = QPushButton()
        self.path_button.setObjectName("pathButton")
        self.path_button.setMaximumWidth(500)
        equip_icon(self.path_button, "folder", "Папка найденных принтов")
        self.path_button.clicked.connect(self.change_output_path)
        self._update_path_button_text()
        self.action_bar.leading.addWidget(self.path_button)

        self.run_action = QAction("Запустить", self)
        self.run_action.triggered.connect(self.run_all)
        self.run_button = self._add_action_button(self.run_action, self.action_bar.trailing, "primary")

    @staticmethod
    def _add_action_button(action, layout, role="secondary"):
        button = QToolButton()
        button.setDefaultAction(action)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        set_ui(button, role=role)
        layout.addWidget(button)
        return button

    def _update_path_button_text(self):
        path = self.output_folder
        if len(path) > 60:
            display = "..." + path[-57:]
        else:
            display = path
        self.path_button.setText(display)
        self.path_button.setToolTip(f"Папка найденных принтов:\n{path}\n\nНажмите для изменения")

    def change_output_path(self):
        initial_folder = _normalise_output_folder(self.output_folder)
        folder = QFileDialog.getExistingDirectory(
            self,
            "Выберите папку для найденных принтов",
            initial_folder,
            _output_directory_dialog_options(),
        )
        if folder:
            self.output_folder = _normalise_output_folder(folder)
            self._output_folder_setting = self.output_folder
            self._update_path_button_text()
            self.save_config()

    # ============================================
    # Drag & Drop
    # ============================================

    def setup_drag_drop(self):
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        pdf_paths = [
            url.toLocalFile() for url in urls
            if url.toLocalFile().lower().endswith('.pdf')
        ]
        if pdf_paths:
            self.add_pdfs_to_table(pdf_paths)

    # ============================================
    # Загрузка PDF
    # ============================================

    def load_supplies(self):
        if self.embedded_workspace:
            if self.supply_pages.currentWidget() is not self.work_area:
                return
            screen = LoadSuppliesDialog(self.supply_pages, embedded=True)
            self.supply_pages.addWidget(screen)
            screen.finished.connect(self._finish_embedded_supply_import)
            self.supply_pages.setCurrentWidget(screen)
            screen.name_search.setFocus()
            return
        dialog = LoadSuppliesDialog(self)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self._import_supply_selection(dialog)
        finally:
            dialog.deleteLater()

    @Slot(int)
    def _finish_embedded_supply_import(self, result):
        screen = self.sender()
        self.supply_pages.setCurrentWidget(self.work_area)
        self.supply_pages.removeWidget(screen)
        screen.deleteLater()
        self.load_button.setFocus()
        if result == QDialog.DialogCode.Accepted:
            self._import_supply_selection(screen)

    def _import_supply_selection(self, selection):
        if selection.local_files:
            self.add_pdfs_to_table(selection.local_files)
        if selection.selected_supplies:
            self.add_trigu_supplies(selection.selected_supplies)

    def _sort_delivery_items(self):
        rank = {
            value: index
            for index, value in enumerate(self.trigu_marketplace_order)
        }
        self.delivery_items.sort(
            key=lambda item: rank.get(
                str(item.supply_type or "").upper(), len(rank)
            )
        )
        self.tree_model.reorder_deliveries(self.trigu_marketplace_order)

    @staticmethod
    def _trigu_location(item):
        name = str(item.get("name", "")).casefold()
        return "СПИНА" if "принт на спине" in name else ""

    @staticmethod
    def _sort_trigu_items(items, category_order):
        category_rank = {
            category.casefold(): index
            for index, category in enumerate(category_order)
        }
        indexed_items = list(enumerate(items))

        def category_sort_key(pair):
            category = str(
                pair[1].get("category", "") or ""
            ).strip().casefold()
            if not category:
                return (len(category_rank) + 1, "", pair[0])
            return (
                category_rank.get(category, len(category_rank)),
                category,
                pair[0],
            )

        indexed_items.sort(key=category_sort_key)
        return [item for _original_index, item in indexed_items]

    def add_trigu_supplies(self, supplies):
        """Fetch selected API deliveries and adapt them to the existing tree."""
        stores = load_stores()
        used_names = {
            os.path.basename(item.pdf_path) for item in self.delivery_items
        }
        client = TriguClient()
        prepared = []
        for supply in supplies:
            store_name = supply.shop or "UNKNOWN"
            supply_type = supply.marketplace.upper()
            type_data = stores.get(store_name, {}).get(supply_type, {})
            if type_data.get("source") == "yandex":
                QMessageBox.warning(
                    self, "Источник недоступен",
                    f"Для {store_name} ({supply_type}) сохранён устаревший источник Яндекс Диска. Выберите локальную или смонтированную папку."
                )
                type_data = {}
            if not type_data:
                from rex_workspace.articles.gui.dialogs.new_store_dialog import NewStoreDialog
                dialog = NewStoreDialog(
                    self, None, existing_store=bool(stores.get(store_name)),
                    existing_types=list(stores.get(store_name, {}).keys()),
                    store_name=store_name, supply_type=supply_type,
                )
                if dialog.exec() != QDialog.DialogCode.Accepted:
                    continue
                store_name = dialog.result["store_name"]
                supply_type = dialog.result["supply_type"]
                type_data = get_type_data(store_name, supply_type)
                stores = load_stores()
            try:
                items = client.get_supply_items(supply.number)
            except TriguApiError as error:
                log_event(
                    "TRIGU", "Не удалось получить состав поставки",
                    level="ERROR", number=supply.number, error=error,
                )
                QMessageBox.warning(self, "Trigu API", f"{supply.number}: {error}")
                continue
            log_event(
                "TRIGU", "Получен состав поставки",
                number=supply.number, supply=supply.name, store=store_name,
                marketplace=supply_type, items=len(items),
            )
            prepared.append((supply, store_name, supply_type, type_data, items))

        categories = {
            str(item.get("category", "") or "").strip()
            for _supply, _store, _type, _data, items in prepared
            for item in items
            if str(item.get("category", "") or "").strip()
        }
        try:
            self.trigu_category_order = register_categories(categories)
        except OSError as error:
            print(f"[TRIGU] Не удалось сохранить категории: {error}")
        added_deliveries = []
        for supply, store_name, supply_type, type_data, items in prepared:
            delivery_name = supply.name or supply.number
            if delivery_name in used_names:
                delivery_name = f"{delivery_name} — {supply.number}"
            used_names.add(delivery_name)
            delivery = self.tree_model.add_delivery(
                delivery_name, store_name, supply_type, type_data.get("path", ""),
                self._display_store_name(store_name),
            )
            delivery.trigu_number = supply.number
            delivery.trigu_shop = supply.shop
            delivery.trigu_marketplace = supply.marketplace
            articles, sizes, locations, photo_urls, categories = [], [], [], [], []
            sorted_items = self._sort_trigu_items(
                items, self.trigu_category_order
            )
            for item in sorted_items:
                quantity = max(1, int(item.get("quantity", 1) or 1))
                size = str(item.get("size", "")).strip() or "0"
                article = str(item.get("article", "")).strip()
                article = strip_matching_article_size_suffix(article, size) or article
                photo_url = str(
                    item.get("photo_big", "") or item.get("photo_min", "")
                ).strip()
                category = str(item.get("category", "") or "").strip()
                for _ in range(quantity):
                    articles.append(article)
                    sizes.append(size)
                    locations.append(self._trigu_location(item))
                    photo_urls.append(photo_url)
                    categories.append(category)
            self.tree_model.add_articles(
                delivery, articles, sizes, locations,
                article_transform=lambda article: get_corrected_article(
                    store_name, supply_type, article
                ),
                photo_urls=photo_urls,
                categories=categories,
            )
            self._queue_trigu_product_images(
                supply, store_name, supply_type, items,
            )
            self.delivery_items.append(delivery)
            added_deliveries.append(delivery)
            log_event(
                "TRIGU", "Поставка добавлена в очередь",
                number=supply.number, supply=delivery_name, store=store_name,
                marketplace=supply_type, positions=len(articles),
            )

        self._sort_delivery_items()
        for delivery in added_deliveries:
            self.tree_view.setExpanded(
                self.tree_model.index(delivery.row(), 0), self.auto_expand_delivery
            )

    def add_pdfs_to_table(self, pdf_paths):
        """Добавляет PDF с показом диалога прогресса."""
        from PySide6.QtWidgets import QApplication

        # Сбрасываем флаг отмены
        self.cancel_flag = CancellationFlag()

        stores = load_stores()
        workers_to_start = []

        # Подготовка данных
        for pdf_path in pdf_paths:
            if pdf_path in self.pdf_files:
                continue

            QApplication.processEvents()

            detected = detect_supply_type(pdf_path)
            store_name = detected["store_name"]
            supply_type = detected["supply_type"]

            if detected.get("format") == TRIGU_OZON_PICK_LIST_FORMAT:
                try:
                    pdf_path = _rename_trigu_pick_list_pdf(
                        pdf_path,
                        detected.get("supply_name", ""),
                        detected.get("supply_number", ""),
                    )
                except OSError as error:
                    QMessageBox.warning(
                        self,
                        "Переименование PDF",
                        "Не удалось переименовать лист подбора. "
                        f"Разбор продолжится с исходным именем.\n\n{error}",
                    )

            if pdf_path in self.pdf_files:
                continue

            store_data = stores.get(store_name, {})
            type_data = store_data.get(supply_type) if isinstance(store_data, dict) else None

            if type_data:
                folder = type_data["path"]
            else:
                from rex_workspace.articles.gui.dialogs.new_store_dialog import NewStoreDialog
                existing_types = list(store_data.keys()) if isinstance(store_data, dict) else []

                QApplication.processEvents()
                dialog = NewStoreDialog(
                    self, pdf_path,
                    existing_store=bool(store_data),
                    existing_types=existing_types
                )

                if dialog.exec():
                    store_name = dialog.result["store_name"]
                    supply_type = dialog.result["supply_type"]
                    folder = dialog.result["folder"]
                    stores = load_stores()
                else:
                    continue

            self.pdf_files.append(pdf_path)
            log_event(
                "PARSE", "PDF добавлен в обработку",
                pdf=pdf_path, store=store_name, marketplace=supply_type,
            )

            delivery_item = self.tree_model.add_delivery(
                pdf_path,
                store_name,
                supply_type,
                folder,
                self._display_store_name(store_name),
            )
            self.tree_model.update_delivery_status(delivery_item, "Парсинг...")
            self.delivery_items.append(delivery_item)

            worker = ParseWorker(pdf_path, delivery_item, supply_type, self.cancel_flag)
            worker.signals.started.connect(self._on_parse_started)
            worker.signals.finished.connect(self._on_parse_finished)
            worker.signals.error.connect(self._on_parse_error)
            workers_to_start.append((worker, pdf_path))

            QApplication.processEvents()

        self._sort_delivery_items()
        if not workers_to_start:
            return

        # ✅ Пункт 2: Создаём диалог прогресса
        self.active_parse_workers = len(workers_to_start)
        self.parse_dialog = ParseProgressDialog(len(workers_to_start), self)
        self.parse_dialog.canceled.connect(self.on_parse_canceled)
        self.parse_dialog.show()

        # Запускаем worker'ы
        for worker, pdf_path in workers_to_start:
            if self.cancel_flag.is_canceled():
                break
            self.thread_pool.start(worker)
            QApplication.processEvents()

    def _on_parse_started(self, delivery_item, pdf_path):
        """Worker начал парсинг — обновляем диалог."""
        if self.parse_dialog and not self.cancel_flag.is_canceled():
            self.parse_dialog.set_current_file(pdf_path)

    def _on_parse_finished(self, delivery_item, articles, sizes, locations, store_name):
        """Парсинг завершён — обновляем поставку и диалог."""
        # Игнорируем если была отмена
        if self.cancel_flag.is_canceled():
            return

        if store_name and store_name != "UNKNOWN" and store_name != delivery_item.store_name:
            self.tree_model.update_store_name(
                delivery_item,
                store_name,
                self._display_store_name(store_name),
            )

        if not articles:
            self.tree_model.update_delivery_status(delivery_item, "Пусто")
        else:
            self.tree_model.add_articles(
                delivery_item,
                articles,
                sizes,
                locations,
                article_transform=lambda article: get_corrected_article(
                    delivery_item.store_name, delivery_item.supply_type, article
                ),
            )
            self.tree_model.update_delivery_status(delivery_item, "Ожидание")
            delivery_index = self.tree_model.index(delivery_item.row(), 0)
            self.tree_view.setExpanded(
                delivery_index, self.auto_expand_delivery
            )

        # Обновляем диалог прогресса
        if self.parse_dialog:
            self.parse_dialog.on_file_completed(delivery_item.pdf_path)
        log_event(
            "PARSE", "Разбор поставки завершён",
            supply=_pdf_name_without_suffix(delivery_item.pdf_path),
            store=delivery_item.store_name,
            marketplace=delivery_item.supply_type,
            articles=len(articles), sizes=len(sizes),
            result="пусто" if not articles else "готово",
        )

    def _on_parse_error(self, delivery_item, error_message):
        """Ошибка парсинга."""
        if self.cancel_flag.is_canceled():
            return

        self.tree_model.update_delivery_status(delivery_item, "Ошибка")
        log_event(
            "PARSE", "Ошибка разбора поставки",
            level="ERROR",
            supply=_pdf_name_without_suffix(delivery_item.pdf_path),
            store=delivery_item.store_name,
            marketplace=delivery_item.supply_type,
            error=error_message,
        )
        QMessageBox.warning(
            self, "Ошибка парсинга",
            f"Не удалось распарсить {os.path.basename(delivery_item.pdf_path)}:\n{error_message}"
        )

        if self.parse_dialog:
            self.parse_dialog.on_file_error(delivery_item.pdf_path)

    def on_parse_canceled(self):
        """
        Пункт 2: Отмена парсинга.
        - Устанавливает флаг
        - Очищает таблицу
        - Worker'ы при следующей проверке флага завершатся без действий
        """
        self.cancel_flag.cancel()

        # Очищаем список PDF, чтобы их можно было загрузить снова
        self.pdf_files.clear()
        self.delivery_items.clear()
        self.tree_model.clear()

        QMessageBox.information(
            self, "Отмена",
            "Парсинг отменён. Таблица очищена.\n\n"
            "Примечание: запущенные worker'ы завершат свою работу в фоне, "
            "но их результаты будут проигнорированы."
        )

    # ============================================
    # Очистка
    # ============================================

    def clear_table(self):
        if not self.delivery_items:
            return

        reply = QMessageBox.question(
            self, "Подтверждение",
            "Очистить все загруженные поставки?",
            QMessageBox.Yes | QMessageBox.No
        )

        if reply != QMessageBox.Yes:
            return

        self.pdf_files.clear()
        self.delivery_items.clear()
        self.tree_model.clear()

    # ============================================
    # Override
    # ============================================

    def _remember_override_for_article(
        self, delivery_item, article, file_path, status
    ):
        matching_indices = _matching_article_indices(delivery_item, article)
        article_sizes = [
            (delivery_item.child(index).article, delivery_item.child(index).size)
            for index in matching_indices
        ]
        set_overrides(
            delivery_item.store_name,
            delivery_item.supply_type,
            article_sizes,
            file_path,
        )
        for index in matching_indices:
            self.tree_model.update_article_status(delivery_item, index, status)
        return len(matching_indices)

    def on_override_clicked(self, delivery_item, article_index):
        """
        Обработка клика по кнопке 'Уточнить' для артикула.

        Логика:
        - Если copy_on_override = False → запоминаем путь в manual_overrides.json
        - Если copy_on_override = True:
            - Файл НЕ в override_path (и подпапках) → копируем в override_path/overrided/{article}{ext}
            - Файл УЖЕ в override_path (или подпапках) → переименовываем на месте в {article}{ext}
        """
        if article_index >= delivery_item.child_count():
            return

        article_item = delivery_item.child(article_index)
        article = article_item.article
        size = article_item.size
        store_name = delivery_item.store_name
        supply_type = delivery_item.supply_type

        # Синхронизируем буфер с нативным окном выбора файла до его открытия.
        QApplication.clipboard().setText(article)
        QApplication.processEvents()
        type_data = get_type_data(store_name, supply_type)
        if type_data.get("source") == "yandex":
            QMessageBox.warning(
                self, "Источник недоступен",
                "REST-интеграция Яндекс Диска удалена. Выберите локальную или смонтированную папку в настройках.",
            )
            return

        initial_directory = _override_dialog_directory(
            type_data.get("path", ""), delivery_item.folder
        )
        file_path, _ = QFileDialog.getOpenFileName(
            self, f"Укажите путь артикула {article}", initial_directory,
            "Изображения (*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff *.webp);;Все файлы (*.*)"
        )
        if not file_path:
            return

        copy_on_override = type_data.get("copy_on_override", False)
        override_path = type_data.get("override_path", "")
        index_store_name = f"{store_name}_{supply_type}"

        if not copy_on_override:
            # === Режим "Только запомнить путь" ===
            linked_count = self._remember_override_for_article(
                delivery_item, article, file_path, "Уточнён (override)"
            )
            QMessageBox.information(
                self, "Успех",
                f"Путь сохранён для {linked_count} поз.:\n{file_path}",
            )
            return

        # === Режим "Копировать и переименовывать" ===

        # Определяем корневую папку для операций
        target_root = override_path if override_path else delivery_item.folder

        if not target_root:
            QMessageBox.warning(
                self, "Ошибка",
                "Не указан путь для копирования. Укажите его в настройках магазина."
            )
            return

        # Нормализуем пути для точного сравнения
        file_norm = os.path.normpath(os.path.realpath(file_path))
        root_norm = os.path.normpath(os.path.realpath(target_root))

        # Проверяем: находится ли файл внутри target_root (или его подпапок)
        # Используем разделитель для точного совпадения префикса
        is_in_root = (
            not is_network_path(file_path) and (
                file_norm == root_norm or
                file_norm.startswith(root_norm + os.sep)
            )
        )

        _, ext = os.path.splitext(file_path)
        new_filename = f"{article}{ext}"

        try:
            if is_in_root:
                # === Файл уже в папке магазина → переименовываем на месте ===
                current_dir = os.path.dirname(file_path)
                new_path = os.path.join(current_dir, new_filename)
                new_path_norm = os.path.normpath(new_path)

                # Если файл уже назван правильно — ничего не делаем
                if file_norm == new_path_norm:
                    QMessageBox.information(
                        self, "Готово",
                        f"Файл уже имеет правильное имя:\n{file_path}"
                    )
                    self.tree_model.update_article_status(
                        delivery_item, article_index, "Уточнён (уже на месте)"
                    )
                else:
                    # Проверка: нет ли конфликта имен
                    if os.path.exists(new_path):
                        reply = QMessageBox.question(
                            self, "Конфликт имен",
                            f"Файл уже существует:\n{new_path}\n\n"
                            f"Заменить его выбранным файлом?",
                            QMessageBox.Yes | QMessageBox.No
                        )
                        if reply != QMessageBox.Yes:
                            return

                        # Удаляем конфликтующий файл
                        try:
                            os.remove(new_path)
                        except Exception as e:
                            QMessageBox.critical(
                                self, "Ошибка",
                                f"Не удалось удалить конфликтующий файл:\n{e}"
                            )
                            return

                    # Переименовываем
                    os.rename(file_path, new_path)
                    print(f"[OVERRIDE] Переименован: {file_path} → {new_path}")
                    QMessageBox.information(
                        self, "Успех",
                        f"Файл переименован на месте:\n{new_path}"
                    )
                    self.tree_model.update_article_status(
                        delivery_item, article_index, "Уточнён (переименован)"
                    )
            else:
                # === Файл извне → копируем в overrided ===
                overrided_dir = os.path.join(target_root, "overrided")
                os.makedirs(overrided_dir, exist_ok=True)

                new_path = os.path.join(overrided_dir, new_filename)

                # Проверка: нет ли конфликта имен
                if os.path.exists(new_path):
                    reply = QMessageBox.question(
                        self, "Конфликт имен",
                        f"Файл уже существует:\n{new_path}\n\n"
                        f"Заменить его?",
                        QMessageBox.Yes | QMessageBox.No
                    )
                    if reply != QMessageBox.Yes:
                        return

                    try:
                        os.remove(new_path)
                    except Exception as e:
                        QMessageBox.critical(
                            self, "Ошибка",
                            f"Не удалось удалить конфликтующий файл:\n{e}"
                        )
                        return

                # Копируем
                copy_resource(
                    file_path, new_path, cancel_token=self.shutdown_token
                )
                print(f"[OVERRIDE] Скопирован: {file_path} → {new_path}")
                QMessageBox.information(
                    self, "Успех",
                    f"Файл скопирован в:\n{new_path}"
                )
                self.tree_model.update_article_status(
                    delivery_item, article_index, "Уточнён (скопирован)"
                )

            # После операций обновляем только изменившиеся файлы индекса.
            update_index_for_store(
                index_store_name,
                delivery_item.folder,
                override_path=override_path,
                force=True
            )

        except Exception as e:
            QMessageBox.critical(
                self, "Ошибка",
                f"Не удалось обработать файл:\n{e}"
            )

    def on_restart_clicked(self, delivery_item):
        if self.is_searching:
            QMessageBox.information(self, "Информация", "Дождитесь завершения текущего поиска")
            return

        reply = QMessageBox.question(
            self, "Подтверждение",
            f"Перезапустить поиск для поставки:\n{os.path.basename(delivery_item.pdf_path)}?\n\n"
            f"Все скопированные файлы будут удалены.",
            QMessageBox.Yes | QMessageBox.No
        )

        if reply != QMessageBox.Yes:
            return

        if delivery_item.output_folder and os.path.exists(delivery_item.output_folder):
            try:
                shutil.rmtree(delivery_item.output_folder)
            except Exception as e:
                QMessageBox.critical(
                    self, "Ошибка повторного поиска",
                    "Не удалось очистить папку предыдущего результата.\n\n"
                    f"{delivery_item.output_folder}\n\n{e}",
                )
                return

        for i in range(delivery_item.child_count()):
            self.tree_model.update_article_status(delivery_item, i, "Ожидание")
            delivery_item.child(i).copied_file = None
        self.tree_model.update_delivery_status(delivery_item, "Ожидание")

        self._pending_restart_item = delivery_item
        self._prepare_search([delivery_item], self._on_restart_index_finished)

    def _on_restart_index_finished(self):
        delivery_item = self._pending_restart_item
        self._pending_restart_item = None
        if delivery_item is not None:
            self._start_search([delivery_item])

    def run_all(self):
        if self.is_searching:
            log_event("UI", "Запуск поиска", outcome="blocked", reason="already_running")
            QMessageBox.information(self, "Информация", "Поиск уже идёт")
            return
        if not self.delivery_items:
            log_event("UI", "Запуск поиска", outcome="blocked", reason="empty_queue")
            QMessageBox.information(self, "Информация", "Нет загруженных поставок")
            return

        log_event(
            "SEARCH", "Запущен поиск по всем поставкам",
            deliveries=len(self.delivery_items), output=self.output_folder,
        )
        self._prepare_search(self.delivery_items, self._on_index_finished)

    def _prepare_search(self, deliveries, on_index_finished):
        with operation("SEARCH", "Подготовка поиска", deliveries=len(deliveries)):
            self._search_started_at = time.perf_counter()
            self._search_operation_id = current_operation_id()
            self.is_searching = True
            self._index_warning_stores.clear()
            self._search_warning_deliveries = 0
            self._search_failed_deliveries = 0
            self.search_summary.hide()
            self._set_actions_enabled(False)

            stores = {}
            seen = set()
            for item in deliveries:
                key = f"{item.store_name}_{item.supply_type}"
                if key in seen:
                    continue
                seen.add(key)
                try:
                    type_data = get_type_data(item.store_name, item.supply_type)
                    stores[key] = {
                        "store_name": item.store_name,
                        "supply_type": item.supply_type,
                        "folder": item.folder,
                        "override_path": type_data.get("override_path") if type_data.get("copy_on_override") else None,
                        "source": type_data.get("source", "local"),
                        "additional_sources": type_data.get("additional_sources") or [],
                    }
                except Exception as error:
                    log_event(
                        "INDEX", "Не удалось прочитать настройки источников",
                        level="ERROR", store=key, error=error,
                    )
                    self._on_index_warning(key)
            if not stores:
                on_index_finished()
                return
            worker = IndexRebuildWorker(stores, self.shutdown_token)
            worker.signals.finished.connect(on_index_finished)
            worker.signals.warning.connect(self._on_index_warning)
            self.thread_pool.start(worker)

    @Slot(str)
    def _on_index_warning(self, key):
        self._index_warning_stores.add(key)

    def _set_actions_enabled(self, enabled):
        self.load_action.setEnabled(enabled)
        self.run_action.setEnabled(enabled)
        self.clear_action.setEnabled(enabled)
        if not self.embedded_workspace:
            self.settings_action.setEnabled(enabled)

    def _on_index_finished(self):
        self._start_search(list(self.delivery_items))

    def _start_search(self, deliveries):
        if self._shutdown_started or self.shutdown_token.is_cancelled():
            return
        log_event(
            "SEARCH", "Начинается поиск принтов",
            deliveries=len(deliveries),
        )
        for delivery_item in deliveries:
            for i in range(delivery_item.child_count()):
                self.tree_model.update_article_status(delivery_item, i, "Ожидание")
                delivery_item.child(i).copied_file = None
            self.tree_model.update_delivery_status(delivery_item, "Поиск...")

        worker = SearchWorker(
            deliveries,
            self.output_folder,
            self.matcher_cache,
            self.append_store_to_delivery_folder,
            self.shutdown_token,
            store_suffix_exclusions=self.store_suffix_exclusions,
        )
        worker.parent_id = getattr(self, "_search_operation_id", None)
        worker.signals.article_status.connect(self._on_article_status)
        worker.signals.article_copied.connect(self._on_article_copied)
        worker.signals.delivery_finished.connect(self._on_delivery_finished)
        worker.signals.delivery_failed.connect(self._on_delivery_failed)
        worker.signals.all_finished.connect(self._on_search_finished)
        self.thread_pool.start(worker)

    def _on_article_status(self, delivery_item, article_index, status):
        self.tree_model.update_article_status(delivery_item, article_index, status)

    def _on_article_copied(self, delivery_item, article_index, file_path):
        self.tree_model.set_article_copied_file(delivery_item, article_index, file_path)

    def _on_delivery_finished(self, delivery_item):
        base_output_folder = os.path.join(self.output_folder, "Найденные_принты_все")
        folder_name = _delivery_output_folder_name(
            delivery_item.pdf_path,
            getattr(
                delivery_item,
                "display_store_name",
                delivery_item.store_name,
            ),
            should_append_store_suffix(
                delivery_item.store_name,
                self.append_store_to_delivery_folder,
                self.store_suffix_exclusions,
            ),
        )
        output_folder = os.path.join(base_output_folder, folder_name)

        delivery_item.output_folder = output_folder
        key = f"{delivery_item.store_name}_{delivery_item.supply_type}"
        warning = delivery_item.index_warning or key in self._index_warning_stores
        status = SEARCH_WARNING_STATUS if warning else "Готово"
        self._search_warning_deliveries += int(warning)
        self.tree_model.update_delivery_status(delivery_item, status)
        trigu_number = getattr(delivery_item, "trigu_number", "")
        if trigu_number:
            try:
                mark_supply_processed(trigu_number)
            except Exception as error:
                log_event(
                    "TRIGU", "Не удалось сохранить историю поставки",
                    level="ERROR", number=trigu_number, error=error,
                )

    def _on_delivery_failed(self, delivery_item):
        self._search_failed_deliveries += 1
        for index in range(delivery_item.child_count()):
            if delivery_item.child(index).status == "Ожидание":
                self.tree_model.update_article_status(delivery_item, index, SEARCH_ERROR_STATUS)
        self.tree_model.update_delivery_status(delivery_item, SEARCH_ERROR_STATUS)

    def _on_search_finished(self):
        if self._shutdown_started or self.shutdown_token.is_cancelled():
            return
        self.is_searching = False
        self._set_actions_enabled(True)
        results_folder = os.path.join(
            self.output_folder, "Найденные_принты_все"
        )
        if self.open_results_folder and os.path.isdir(results_folder):
            QDesktopServices.openUrl(QUrl.fromLocalFile(results_folder))
        log_event(
            "SEARCH", "Обработка всех поставок завершена",
            deliveries=len(self.delivery_items), output=results_folder,
            failed=self._search_failed_deliveries, warnings=self._search_warning_deliveries,
            duration_ms=elapsed_ms(getattr(self, "_search_started_at", time.perf_counter())),
            parent_id=getattr(self, "_search_operation_id", None),
        )
        if self._search_failed_deliveries or self._search_warning_deliveries:
            self.search_summary.setText(
                f"Поиск завершён. Поставок с ошибкой — {self._search_failed_deliveries}. "
                f"С предупреждениями — {self._search_warning_deliveries}. Подробности в логах."
            )
            self.search_summary.show()
        else:
            QMessageBox.information(self, "Готово", "Обработка всех поставок завершена")

    # ============================================
    # Диалоги
    # ============================================

    def _display_store_name(self, store_name):
        display_name = str(self.store_display_names.get(store_name, "")).strip()
        return display_name or store_name

    def open_settings(self, api=False):
        from rex_workspace.articles.gui.settings_window import SettingsWindow
        dialog = SettingsWindow(self)
        if api:
            dialog.tabs.setCurrentWidget(dialog.api_tab)
        dialog.exec()
        if getattr(dialog, 'needs_reset_cache', False):
            self.matcher_cache.clear()
        self.load_config()
        self.tree_model.refresh_store_display_names(self.store_display_names)
        self._sort_delivery_items()

    def start_application_update(self, installer_path):
        """Schedule a verified Windows installer after this process exits."""
        if not sys.platform.startswith("win"):
            raise UpdateError("Автообновление доступно только в Windows-версии.")
        if not getattr(sys, "frozen", False):
            raise UpdateError(
                "Автообновление доступно только в установленной версии программы."
            )
        if self._shutdown_started:
            raise UpdateError("Программа уже завершает работу.")
        start_installer_after_exit(installer_path, sys.executable)
        self._start_windows_shutdown()

    def _finish_windows_shutdown(self):
        if self._shutdown_poll_timer:
            self._shutdown_poll_timer.stop()
        if self._shutdown_deadline_timer:
            self._shutdown_deadline_timer.stop()
        if self._shutdown_dialog:
            self._shutdown_dialog.close()
        QApplication.instance().quit()

    def _poll_windows_shutdown(self):
        pools_idle = (
            self.thread_pool.activeThreadCount() == 0
            and self.image_download_pool.activeThreadCount() == 0
            and QThreadPool.globalInstance().activeThreadCount() == 0
        )
        if pools_idle:
            self._finish_windows_shutdown()

    def _force_windows_shutdown(self):
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        finally:
            os._exit(0)

    def _start_windows_shutdown(self):
        if self._shutdown_started:
            return
        self._shutdown_started = True
        self.shutdown_token.cancel()
        self.cancel_flag.cancel()
        self.cloud_auto_timer.stop()
        self.thread_pool.clear()
        self.image_download_pool.clear()
        QThreadPool.globalInstance().clear()
        self.hide()
        self._shutdown_dialog = QProgressDialog(
            "Останавливаются фоновые операции…", "", 0, 0, None
        )
        self._shutdown_dialog.setWindowTitle("Завершение работы")
        self._shutdown_dialog.setCancelButton(None)
        self._shutdown_dialog.setMinimumDuration(0)
        self._shutdown_dialog.setWindowModality(Qt.ApplicationModal)
        self._shutdown_dialog.setWindowFlag(Qt.WindowCloseButtonHint, False)
        self._shutdown_dialog.show()
        self._shutdown_poll_timer = QTimer(self)
        self._shutdown_poll_timer.timeout.connect(self._poll_windows_shutdown)
        self._shutdown_poll_timer.start(100)
        self._shutdown_deadline_timer = QTimer(self)
        self._shutdown_deadline_timer.setSingleShot(True)
        self._shutdown_deadline_timer.timeout.connect(self._force_windows_shutdown)
        self._shutdown_deadline_timer.start(15_000)
        self._poll_windows_shutdown()

    def closeEvent(self, event):
        if sys.platform.startswith("win"):
            event.ignore()
            QTimer.singleShot(0, self._start_windows_shutdown)
            return
        if getattr(self, "allow_quit", False) or not event.spontaneous():
            event.accept()
            return
        event.ignore()
        self.hide()

    def open_logs(self):
        from rex_workspace.articles.gui.dialogs.log_window import LogWindow
        dialog = LogWindow(self)
        dialog.show()
