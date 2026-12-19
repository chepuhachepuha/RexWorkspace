import copy
import math
import re
import sys
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QEvent, QObject, QRunnable, QSize, Qt, QThreadPool, QUrl, Signal, QTimer
from PySide6.QtGui import QColor, QDesktopServices, QKeySequence, QPainter, QShortcut, QTextDocument, QTextOption
import fitz

from PySide6.QtWidgets import (
    QApplication,
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QCheckBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QFormLayout,
    QFileDialog,
    QGroupBox,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .data import (
    DEMO_DELIVERIES,
    DEMO_FINAL_RESULTS,
    DEMO_RULES,
    DEMO_SUPPLIES,
    DeliveryPdf,
    FinalRouteReview,
    RouteDestination,
    Supply,
    subtype_names,
)
from .articles.core.trigu_api import load_category_order, load_excluded_shops
from .articles.core.logger import current_operation_id, elapsed_ms, log_event, operation, setup_logging, shutdown_logging
from .articles.gui.dialogs.log_window import LogWindow
from .articles.core.trigu_catalog import TriguCatalog, shop_pairs
from .articles.gui.dialogs.load_supplies_dialog import LoadSuppliesDialog
from .directions_settings import DirectionsSettings
from .ready_results import ReadyResultsDialog
from .final_comparison import FinalComparison, comparison_rows
from .layout_hover import LayoutHover, layout_photo_urls
from .directions import PRINT_EXTENSIONS, PRINT_LAYOUT_FOLDER, condition_values, print_layout_directory
from .folder_names import suggested_name
from .google_sheets import SheetsSettings
from .counts_page import OrderCountsPage
from .parsing import ParsedArticle, ParsedDelivery, PdfIngestionService, parse_delivery
from .mug_layout_engine import (
    SUPPORTED_EXTENSIONS as MUG_IMAGE_EXTENSIONS,
    CanvasMargins,
    CanvasPreset,
    LayoutResult,
    LayoutSheet,
    PrintItem,
    analyze_prints,
    export_layout,
    move_placement,
    pack_prints,
    validate_output_basename,
)
from .mug_layout_canvas import MugLayoutCanvas
from .print_layout import PrintCanvas, PrintLayoutWorker, PrintPreferences, PrintPreferencesStore
from .mug_layout_settings import MugLayoutPreferences, MugLayoutPreferencesStore, MugLayoutPresetStore
from .rexarticles_engine import DeliverySearchResult, RexArticlesSearchService, apply_manual_override
from .rexarticles_settings import load_config as load_rex_config, load_overrides, load_stores, migrate_legacy_settings, rebuild_local_index, save_overrides, save_stores
from .resizer.main_window import IMAGE_EXTENSIONS, ResizerPage
from .resizer.settings_window import ResizerSettingsWidget
from .resizer.storage import prepare_data as prepare_resizer_data
from .resizer.database import initialize_history as initialize_resizer_history
from . import design_tokens as t
from .theme import (
    ActionBar, EmptyState, SearchField, StatusListItem, Symbol, WrappedText, appearance_settings,
    apply_theme, button, choose_theme, equip_icon, icon, inset, label, scroll_content, set_ui,
)
from .workflow import DATABASE_FILE as WORKFLOW_DATABASE_FILE, ExecutionPlan, PlannedAction, WorkflowArtifact, WorkflowJob, WorkflowRepository, WorkflowStage
from .workflow_service import ROUTE_STAGE_LABELS, WorkflowCoordinator, register_store, store_is_configured
from .workspace_settings import APP_DIR, WorkspaceSettings, cleanup_removed_yandex_state, load_workspace_settings, save_workspace_settings


def clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().hide()
            item.widget().deleteLater()
        elif item.layout():
            clear_layout(item.layout())


def collect_pdf_paths(paths) -> list[str]:
    """Collect PDF files from files and folders while preserving input order."""
    collected: list[str] = []
    seen: set[str] = set()
    for raw_path in paths:
        path = Path(raw_path)
        candidates = [path]
        if path.is_dir():
            try:
                candidates = sorted(
                    (item for item in path.rglob("*") if item.is_file() and item.suffix.casefold() == ".pdf"),
                    key=lambda item: str(item).casefold(),
                )
            except OSError:
                candidates = []
        for candidate in candidates:
            if not candidate.is_file() or candidate.suffix.casefold() != ".pdf":
                continue
            try:
                key = str(candidate.resolve())
            except OSError:
                key = str(candidate.absolute())
            if key not in seen:
                seen.add(key)
                collected.append(key)
    return collected


class StatusDot(QWidget):
    def __init__(self, color: str = t.SUCCESS, parent=None):
        super().__init__(parent)
        self.color = QColor(color)
        self.setFixedSize(14, 14)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.color.red(), self.color.green(), self.color.blue(), 38))
        painter.drawEllipse(0, 0, 14, 14)
        painter.setBrush(self.color)
        painter.drawEllipse(4, 4, 6, 6)


class StepCard(QFrame):
    def __init__(self, number: str, title: str, detail: str, state: str = "idle", parent=None):
        super().__init__(parent)
        self.setObjectName("softPanel")
        tone = {"current": "info", "done": "success"}.get(state)
        set_ui(self, tone=tone)
        layout = QVBoxLayout(self)
        inset(layout)
        layout.setSpacing(t.LABEL_GAP)
        badge = set_ui(label(number, "tag"), role="badge", tone=tone)
        badge.setFixedSize(t.DENSE_TARGET, t.DENSE_TARGET)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(badge, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(label(title, "sectionTitle"))
        layout.addWidget(label(detail, "muted"))


class RouteRow(QFrame):
    def __init__(self, title: str, path: str, destination: str, parent=None):
        super().__init__(parent)
        self.setObjectName("softPanel")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(t.PANEL_INSET, t.ITEM_GAP, t.ITEM_GAP, t.ITEM_GAP)
        title_label = label(title)
        title_label.setMinimumWidth(120)
        layout.addWidget(title_label)
        path_label = label(path, "muted")
        layout.addWidget(path_label, 1)
        layout.addWidget(label(destination, "tag"))


class SupplyDetail(QWidget):
    subtype_changed = Signal(int, str)
    tags_changed = Signal(int, tuple)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.content_layout = QVBoxLayout(self)
        self.content_layout.setContentsMargins(t.PAGE_INSET, t.PAGE_INSET, t.PAGE_INSET, t.PAGE_INSET)
        self.content_layout.setSpacing(t.SECTION_GAP)
        self.supply_index = -1

    def set_supply(self, supply: Supply, supply_index: int = -1) -> None:
        self.supply_index = supply_index
        clear_layout(self.content_layout)
        top = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(t.LABEL_GAP)
        title_box.addWidget(label(supply.title, "detailTitle"))
        title_box.addWidget(label(f"{supply.file_name}  ·  {supply.marketplace}  ·  {supply.article_count} артикулов", "detailMeta"))
        top.addLayout(title_box, 1)
        top.addWidget(label(supply.stage, "statusChip"), 0, Qt.AlignmentFlag.AlignTop)
        self.content_layout.addLayout(top)

        self.content_layout.addWidget(label("РЕЗУЛЬТАТ PARSER", "eyebrow"))
        parser_panel = QFrame()
        parser_panel.setObjectName("softPanel")
        parser_layout = QVBoxLayout(parser_panel)
        parser_layout.setContentsMargins(t.PANEL_INSET, t.ITEM_GAP, t.PANEL_INSET, t.ITEM_GAP)
        parser_layout.setSpacing(0)
        if supply.parsed_stores:
            for store_name, article_count in supply.parsed_stores:
                store_row = QHBoxLayout()
                store_row.setContentsMargins(0, 4, 0, 4)
                store_row.addWidget(label(store_name, "sectionTitle"))
                store_row.addStretch()
                store_row.addWidget(label(f"{article_count} артикулов", "tag"))
                parser_layout.addLayout(store_row)
        else:
            parser_layout.addWidget(label("Магазины ещё не определены", "muted"))
        self.content_layout.addWidget(parser_panel)

        steps = QHBoxLayout()
        steps.setSpacing(t.ITEM_GAP)
        stage_index = {
            "Требует внимания": 0,
            "Распределение": 1,
            "RexArticles": 2,
            "Финальная обработка": 3,
        }.get(supply.stage, 0)
        step_data = (("Получение", "PDF загружен"), ("Маршрут", "Распределение PDF"), ("RexArticles", "Поиск принтов"), ("Готово", "Материалы"))
        for index, (title, detail) in enumerate(step_data):
            state = "done" if index < stage_index else "current" if index == stage_index else "idle"
            card = StepCard("✓" if state == "done" else str(index + 1), title, detail, state)
            steps.addWidget(card, 1)
        self.content_layout.addLayout(steps)

        if supply.warning:
            warning = QFrame()
            warning.setObjectName("softPanel")
            set_ui(warning, tone="warning")
            warning_layout = QHBoxLayout(warning)
            warning_layout.addWidget(StatusDot(t.WARNING))
            warning_layout.addWidget(label(supply.warning), 1)
            self.content_layout.addWidget(warning)

        self.content_layout.addWidget(label("КЛАССИФИКАЦИЯ", "eyebrow"))
        classification = QFrame()
        classification.setObjectName("softPanel")
        classification_layout = QVBoxLayout(classification)
        classification_layout.setSpacing(t.ITEM_GAP)
        classification_top = QHBoxLayout()
        classification_top.addWidget(label("Подтип", "muted"))
        subtype = QComboBox()
        subtype.addItems((*subtype_names(), "Требует проверки"))
        subtype.setCurrentText(supply.subtype)
        subtype.currentTextChanged.connect(self._change_subtype)
        classification_top.addWidget(subtype, 1)
        classification_top.addWidget(label(supply.classification_status, "statusChip"))
        classification_layout.addLayout(classification_top)
        source = supply.classification_source
        keyword = supply.matched_keyword or "совпадений нет"
        classification_layout.addWidget(label(f"Источник: {source}  ·  Ключевое слово: {keyword}", "muted"))
        if supply.classification_options:
            classification_layout.addWidget(label(f"Найдены варианты: {', '.join(supply.classification_options)}", "muted"))
        self.content_layout.addWidget(classification)

        tags_header = QHBoxLayout()
        tags_header.addWidget(label("ТЕГИ ПОСТАВКИ", "eyebrow"))
        tags_header.addStretch()
        edit_tags = button("Изменить теги", "ghostButton")
        edit_tags.clicked.connect(lambda: self._edit_tags(supply))
        tags_header.addWidget(edit_tags)
        self.content_layout.addLayout(tags_header)
        tags = QHBoxLayout()
        for tag in supply.tags:
            tags.addWidget(label(f"# {tag}", "tag"))
        if not supply.tags:
            tags.addWidget(label("Теги не назначены", "muted"))
        tags.addStretch()
        self.content_layout.addLayout(tags)

        if supply.stage != "Распределение":
            self.content_layout.addWidget(label("СЛЕДУЮЩЕЕ ДЕЙСТВИЕ", "eyebrow"))
            action = QFrame()
            action.setObjectName("softPanel")
            action_layout = QHBoxLayout(action)
            action_text = QVBoxLayout()
            action_text.setSpacing(t.LABEL_GAP)
            action_text.addWidget(label(supply.action_title, "sectionTitle"))
            action_text.addWidget(label(supply.action_detail, "muted"))
            action_layout.addLayout(action_text, 1)
            open_button = button(self._action_label(supply.stage))
            open_button.clicked.connect(lambda: self._show_demo_message(supply))
            action_layout.addWidget(open_button)
            self.content_layout.addWidget(action)

        self.content_layout.addWidget(label("РАБОЧИЕ ГРУППЫ", "eyebrow"))
        groups = QHBoxLayout()
        groups.setSpacing(t.ITEM_GAP)
        for group in supply.groups:
            groups.addWidget(label(group, "tag"))
        groups.addStretch()
        edit_groups = button("Изменить", "ghostButton")
        edit_groups.clicked.connect(lambda: self._show_placeholder("Настройка рабочих групп будет подключена на функциональном этапе."))
        groups.addWidget(edit_groups)
        self.content_layout.addLayout(groups)

        self.content_layout.addWidget(label("МАРШРУТЫ МАГАЗИНА", "eyebrow"))
        if supply.routes:
            for route in supply.routes:
                self.content_layout.addWidget(RouteRow(route.title, route.path, route.destination))
        else:
            empty = label("Маршруты появятся после выбора магазина.", "muted")
            empty.setContentsMargins(4, 8, 4, 8)
            self.content_layout.addWidget(empty)
        self.content_layout.addStretch()

    def set_summary(self, title: str, supply_count: int, article_count: int) -> None:
        self.supply_index = -1
        clear_layout(self.content_layout)
        self.content_layout.addWidget(label(title, "detailTitle"))
        self.content_layout.addWidget(label("Сводка выбранной группы", "detailMeta"))
        summary = QHBoxLayout()
        for value, caption in ((supply_count, "PDF-поставок"), (article_count, "артикулов")):
            card = QFrame()
            card.setObjectName("softPanel")
            card_layout = QVBoxLayout(card)
            value_label = label(str(value), "pageTitle")
            card_layout.addWidget(value_label)
            card_layout.addWidget(label(caption, "muted"))
            summary.addWidget(card)
        self.content_layout.addLayout(summary)
        self.content_layout.addWidget(label("Раскройте ветку и выберите конкретную поставку для просмотра деталей.", "muted"))
        self.content_layout.addStretch()

    @staticmethod
    def _action_label(stage: str) -> str:
        return {
            "RexArticles": "Открыть RexArticles",
            "Финальная обработка": "Открыть обработку",
            "Требует внимания": "Выбрать магазин",
        }.get(stage, "Продолжить")

    def _show_demo_message(self, supply: Supply) -> None:
        self._show_placeholder(f"«{supply.action_title}» — демонстрационная кнопка макета.")

    def _show_placeholder(self, text: str) -> None:
        QMessageBox.information(self, "Rex Workspace", text)

    def _change_subtype(self, subtype: str) -> None:
        if self.supply_index >= 0:
            self.subtype_changed.emit(self.supply_index, subtype)

    def _edit_tags(self, supply: Supply) -> None:
        value, accepted = QInputDialog.getText(
            self,
            "Теги поставки",
            "Введите теги через запятую:",
            text=", ".join(supply.tags),
        )
        if accepted and self.supply_index >= 0:
            tags = tuple(dict.fromkeys(part.strip() for part in value.split(",") if part.strip()))
            self.tags_changed.emit(self.supply_index, tags)


class SupplyCard(QPushButton):
    def __init__(self, supply: Supply, parent=None):
        super().__init__(parent)
        self.setObjectName("supplyCard")
        self.setCheckable(True)
        self.setMinimumHeight(60)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"{supply.store} · {', '.join(supply.tags) or 'без тегов'}")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(t.PANEL_INSET, t.ITEM_GAP, t.PANEL_INSET, t.ITEM_GAP)
        layout.setSpacing(t.LABEL_GAP)
        title_row = QHBoxLayout()
        title = label(supply.title)
        set_ui(title, role="emphasis")
        title_row.addWidget(title, 1)
        title_row.addWidget(label(f"{supply.article_count} шт.", "tag"))
        layout.addLayout(title_row)
        layout.addWidget(label(supply.stage, "cardMeta"))


class RouteQueueRow(QPushButton):
    def __init__(self, title: str, metadata: str, route: str, status: str, parent=None, *, compact=False):
        super().__init__(parent)
        self.setObjectName("deliveryQueueRow")
        self.setCheckable(True)
        self.setMinimumHeight(t.ROW_HEIGHT)
        layout = QVBoxLayout(self)
        vertical = t.LABEL_GAP if compact else t.ITEM_GAP
        layout.setContentsMargins(t.PANEL_INSET, vertical, t.PANEL_INSET, vertical)
        layout.setSpacing(t.LABEL_GAP)
        name = label(title)
        self.title_label = name
        set_ui(name, role="emphasis")
        name.setMinimumWidth(0)
        name.setToolTip(title)
        name.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        title_row = QHBoxLayout()
        title_row.addWidget(name, 1)
        layout.addLayout(title_row)
        tone = {"Требует проверки": "warning", "Ошибка": "danger"}.get(status)
        status_label = set_ui(label(status, "tag"), tone=tone)
        status_label.setWordWrap(False)
        metadata_label = label(metadata, "cardMeta")
        route_label = label(f"Маршрут: {route}", "cardMeta")
        if compact:
            name.setWordWrap(False)
            name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            title_row.addWidget(status_label)
            metadata_label.setText(f"{metadata} · {route}")
            metadata_label.setToolTip(metadata_label.text())
            metadata_label.setWordWrap(False)
            metadata_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            route_label.hide()
            layout.addWidget(metadata_label)
            self._wrapped_labels = ()
            self._compact_labels = (name, metadata_label)
        else:
            layout.addWidget(status_label, 0, Qt.AlignmentFlag.AlignLeft)
            layout.addWidget(metadata_label)
            layout.addWidget(route_label)
            self._wrapped_labels = (name, metadata_label, route_label)
            self._compact_labels = ()
        self.setAccessibleName(title)
        self.setAccessibleDescription(f"{metadata}. {route}. {status}")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self):
        layout = self.layout()
        return QSize(0, layout.sizeHint().height()) if layout else super().sizeHint()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = max(1, event.size().width() - 2 * t.PANEL_INSET)
        for caption in self._compact_labels:
            caption.setText(caption.fontMetrics().elidedText(
                caption.toolTip(), Qt.TextElideMode.ElideRight, caption.width()
            ))
        for caption in self._wrapped_labels:
            height = max(caption.fontMetrics().height(), caption.heightForWidth(width))
            if caption.minimumHeight() != height:
                caption.setFixedHeight(height)


class RouteStageBlock(QFrame):
    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.title = title
        self.setObjectName("routeStageBlock")
        root = QHBoxLayout(self)
        root.setContentsMargins(t.PANEL_INSET, t.ITEM_GAP, t.PANEL_INSET, t.ITEM_GAP)
        root.addWidget(label(title, "sectionTitle"))
        root.addStretch()


class RouteFolderBlock(QFrame):
    edit_requested = Signal(int)

    def __init__(self, index: int, destination: RouteDestination, parent=None):
        super().__init__(parent)
        self.index = index
        self.setObjectName("routeFolderBlock")
        root = QVBoxLayout(self)
        root.setContentsMargins(t.PANEL_INSET, t.ITEM_GAP, t.PANEL_INSET, t.ITEM_GAP)
        root.setSpacing(t.LABEL_GAP)
        header = QHBoxLayout()
        header.addWidget(label(f"{destination.storage} · {destination.action}", "sectionTitle"), 1)
        self.edit_button = equip_icon(button("", "compactButton"), "edit", "Изменить папку", icon_only=True)
        self.edit_button.clicked.connect(lambda: self.edit_requested.emit(self.index))
        header.addWidget(self.edit_button)
        root.addLayout(header)
        path = destination.resolved_path or destination.path
        self.path_label = WrappedText(path, "Путь назначения")
        self.path_label.setObjectName("routePathLabel")
        self.path_label.setToolTip(path)
        root.addWidget(self.path_label)


class RouteDestinationBlocks(QScrollArea):
    edit_requested = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("routeDestinationBlocks")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._new_container()
        self.setWidget(self.container)

    def _new_container(self):
        self.container = QWidget()
        self.blocks_layout = QVBoxLayout(self.container)
        self.blocks_layout.setContentsMargins(t.LABEL_GAP, t.LABEL_GAP, t.LABEL_GAP, t.LABEL_GAP)
        self.blocks_layout.setSpacing(t.ITEM_GAP)
        self.folder_blocks: list[RouteFolderBlock] = []
        self.stage_blocks: list[RouteStageBlock] = []

    def clear(self) -> None:
        clear_layout(self.blocks_layout)
        self.folder_blocks.clear()
        self.stage_blocks.clear()

    def set_route(self, destinations, *, articles: bool, resizer: bool) -> None:
        self.clear()
        for index, destination in enumerate(destinations):
            block = RouteFolderBlock(index, destination, self.container)
            block.edit_requested.connect(self.edit_requested.emit)
            self.folder_blocks.append(block)
            self.blocks_layout.addWidget(block)
        for title, enabled in (("RexArticles", articles), ("RexResizer", resizer)):
            if enabled:
                block = RouteStageBlock(title, self.container)
                self.stage_blocks.append(block)
                self.blocks_layout.addWidget(block)
        self.blocks_layout.addStretch()

    def count(self) -> int:
        return len(self.folder_blocks) + len(self.stage_blocks)

    def add_details(self, title: str, captions, paths=(), action=None) -> None:
        card = QFrame(self.container)
        card.setObjectName("routeFolderBlock")
        layout = QVBoxLayout(card)
        inset(layout, t.PANEL_INSET)
        layout.setSpacing(t.LABEL_GAP)
        layout.addWidget(label(title, "sectionTitle"))
        for caption in captions:
            if caption:
                layout.addWidget(label(caption, "muted"))
        for caption, path in paths:
            if path:
                layout.addWidget(label(caption, "eyebrow"))
                text = label(path, "routePathLabel")
                text.setTextFormat(Qt.TextFormat.PlainText)
                text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                text.setMinimumWidth(0)
                text.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                text.setAccessibleName(caption)
                layout.addWidget(text)
        if action:
            open_stage = button("Открыть этап", "secondaryButton")
            open_stage.clicked.connect(action)
            layout.addWidget(open_stage, 0, Qt.AlignmentFlag.AlignLeft)
        self.blocks_layout.insertWidget(self.blocks_layout.count() - 1, card)


class DestinationEditorDialog(QDialog):
    def __init__(self, destination: RouteDestination | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Назначение")
        self.deleted = False
        self.setMinimumWidth(t.FORM_WIDTH)
        root = QVBoxLayout(self)
        root.setContentsMargins(t.DIALOG_INSET, t.DIALOG_INSET, t.DIALOG_INSET, t.DIALOG_INSET)
        root.setSpacing(t.ITEM_GAP)
        root.addWidget(label("Назначение", "dialogTitle"))
        self.action = QComboBox()
        self.action.addItems(("Копировать", "Переместить"))
        self.path = QLineEdit()
        self.path.setPlaceholderText("Выберите локальную папку")
        for title, widget in (("Действие", self.action),):
            caption = label(title.upper(), "eyebrow")
            caption.setBuddy(widget)
            root.addWidget(caption)
            root.addWidget(widget)
        legacy_destination = bool(destination and destination.storage != "Локально")
        if legacy_destination:
            root.addWidget(label("Устаревшее назначение отключено. Выберите новую локальную папку.", "warningChip"))
            if destination.path:
                root.addWidget(label(f"Прежний путь: {destination.path}", "muted"))
        path_caption = label("ПУТЬ", "eyebrow")
        path_caption.setBuddy(self.path)
        root.addWidget(path_caption)
        path_row = QHBoxLayout()
        path_row.addWidget(self.path, 1)
        browse = equip_icon(button("", "compactButton"), "more", "Выбрать папку", icon_only=True)
        browse.setToolTip("Выбрать локальную папку")
        browse.clicked.connect(self._browse_local_path)
        path_row.addWidget(browse)
        root.addLayout(path_row)
        if destination:
            self.action.setCurrentText(destination.action)
            self.path.setText("" if legacy_destination else destination.path)
        actions = QHBoxLayout()
        if destination is not None:
            remove = button("Удалить назначение", "dangerButton")
            remove.clicked.connect(self._delete)
            actions.addWidget(remove)
        actions.addStretch()
        cancel = button("Отмена", "ghostButton")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        self.save_button = button("Сохранить", "primaryButton")
        self.save_button.clicked.connect(self.accept)
        actions.addWidget(self.save_button)
        root.addLayout(actions)
        self.path.textChanged.connect(self._update_state)
        self._update_state()

    def _browse_local_path(self) -> None:
        selected = QFileDialog.getExistingDirectory(self, "Выберите папку назначения", self.path.text())
        if selected:
            self.path.setText(selected)

    def _update_state(self) -> None:
        path = Path(self.path.text().strip()).expanduser()
        self.save_button.setEnabled(path.is_absolute())

    def value(self) -> RouteDestination:
        return RouteDestination("Локально", self.action.currentText(), self.path.text().strip(), "Ручная правка", True)

    def _delete(self) -> None:
        self.deleted = True
        self.accept()


class StoreSetupDialog(QDialog):
    """Required first-use RexArticles folder setup for a store."""
    def __init__(self, store: str, marketplace: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Настройка нового магазина")
        self.setMinimumWidth(t.STORE_WIDTH)
        root = QVBoxLayout(self)
        root.setContentsMargins(t.DIALOG_INSET, t.DIALOG_INSET, t.DIALOG_INSET, t.DIALOG_INSET)
        root.setSpacing(t.ITEM_GAP)
        root.addWidget(label("Новый магазин", "dialogTitle"))
        root.addWidget(label("Перед продолжением укажите локальную папку принтов RexArticles.", "muted"))
        self.store_name = QLineEdit("" if store == "Не определён" else store)
        self.store_name.setAccessibleName("Название магазина")
        self.store_name.setPlaceholderText("Название магазина")
        self.marketplace = label(marketplace, "detailValue")
        folder_row = QHBoxLayout()
        self.print_folder = QLineEdit()
        self.print_folder.setAccessibleName("Локальная папка принтов")
        self.print_folder.setPlaceholderText("Локальная папка принтов")
        folder_row.addWidget(self.print_folder, 1)
        choose = button("Выбрать", "secondaryButton")
        choose.clicked.connect(self._choose_folder)
        folder_row.addWidget(choose)
        for title, widget in (("МАГАЗИН", self.store_name), ("МАРКЕТПЛЕЙС", self.marketplace)):
            root.addWidget(label(title, "eyebrow"))
            root.addWidget(widget)
        root.addWidget(label("ПАПКА ПРИНТОВ REXARTICLES", "eyebrow"))
        root.addLayout(folder_row)
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = button("Отмена", "ghostButton")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        self.save_button = button("Сохранить и продолжить", "primaryButton")
        self.save_button.clicked.connect(self.accept)
        actions.addWidget(self.save_button)
        root.addLayout(actions)
        self.store_name.textChanged.connect(self._update_state)
        self.print_folder.textChanged.connect(self._update_state)
        self._update_state()

    def _choose_folder(self) -> None:
        selected = QFileDialog.getExistingDirectory(self, "Выберите папку с принтами", self.print_folder.text())
        if selected:
            self.print_folder.setText(selected)

    def _update_state(self) -> None:
        folder_text = self.print_folder.text().strip()
        folder = Path(folder_text).expanduser()
        self.save_button.setEnabled(bool(
            self.store_name.text().strip()
            and folder_text
            and folder.is_dir()
        ))

    def value(self) -> tuple[str, str]:
        return self.store_name.text().strip(), self.print_folder.text().strip()


class ReviewTextDelegate(QStyledItemDelegate):
    """Wrap delivery review cells at word boundaries or inside a long path."""

    @staticmethod
    def _document(option, width):
        document = QTextDocument()
        document.setDocumentMargin(0)
        document.setDefaultFont(option.font)
        text_option = document.defaultTextOption()
        text_option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        document.setDefaultTextOption(text_option)
        document.setPlainText(option.text)
        document.setTextWidth(max(1, width - 2 * t.ITEM_GAP))
        return document

    def sizeHint(self, option, index):
        cell = QStyleOptionViewItem(option)
        self.initStyleOption(cell, index)
        width = self.parent().columnWidth(index.column())
        document = self._document(cell, width)
        return QSize(width, max(t.ROW_HEIGHT, math.ceil(document.size().height()) + 2 * t.LABEL_GAP))

    def paint(self, painter, option, index):
        cell = QStyleOptionViewItem(option)
        self.initStyleOption(cell, index)
        document = self._document(cell, cell.rect.width())
        cell.text = ""
        cell.widget.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, cell, painter, cell.widget)
        painter.save()
        painter.setClipRect(cell.rect)
        painter.translate(cell.rect.x() + t.ITEM_GAP, cell.rect.y() + t.LABEL_GAP)
        context = document.documentLayout().PaintContext()
        context.palette = cell.palette
        document.documentLayout().draw(painter, context)
        painter.restore()


class DeliveryReviewDialog(QDialog):
    def __init__(self, reviews, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Проверка отправки")
        self.resize(*t.REVIEW_SIZE)
        root = QVBoxLayout(self)
        root.setContentsMargins(t.DIALOG_INSET, t.DIALOG_INSET, t.DIALOG_INSET, t.DIALOG_INSET)
        root.addWidget(label("Проверка отправки", "dialogTitle"))
        root.addWidget(label("Итоговое сопоставление объектов и рассчитанных назначений", "muted"))
        table = QTableWidget(len(reviews), 2)
        table.setHorizontalHeaderLabels(("Объект", "Назначения"))
        for row, review in enumerate(reviews):
            title = getattr(review, "file_name", getattr(review, "title", "—"))
            destinations = getattr(review, "destinations", ())
            mapping = getattr(review, "review_summary", "") or "\n".join(
                f"{title} → {destination.storage} · {destination.action} · {destination.resolved_path or destination.path}"
                for destination in destinations
            ) or f"{title} → маршрут не выбран"
            for column, value in enumerate((title, mapping)):
                cell = QTableWidgetItem(value)
                cell.setToolTip(value)
                table.setItem(row, column, cell)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        table.horizontalHeader().resizeSection(0, t.ROUTE_COLUMNS_COMPACT[0])
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        table.setItemDelegate(ReviewTextDelegate(table))
        table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().sectionResized.connect(lambda *_: table.resizeRowsToContents())
        root.addWidget(table)
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = button("Назад", "ghostButton")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        send = button("Подтвердить отправку", "primaryButton")
        send.clicked.connect(self.accept)
        actions.addWidget(send)
        root.addLayout(actions)


class RouteReviewPage(QWidget):
    def __init__(self, title: str, queue_title: str, items, parent=None):
        super().__init__(parent)
        self.items = items
        self.current_index = 0
        self.queue_rows: dict[int, RouteQueueRow] = {}
        root = QVBoxLayout(self)
        inset(root, t.SECTION_GAP)
        root.setSpacing(t.SECTION_GAP)
        root.addWidget(label(title, "pageTitle"))

        self.review_stack = QStackedWidget()
        root.addWidget(self.review_stack, 1)
        review = QWidget()
        self.review_stack.addWidget(review)
        body = QVBoxLayout(review)
        inset(body, t.NONE)
        body.setSpacing(t.SECTION_GAP)
        content = QHBoxLayout()
        content.setSpacing(t.PANEL_INSET)
        queue_panel = QFrame()
        queue_panel.setObjectName("panel")
        self.queue_panel = queue_panel
        queue_panel.setFixedWidth(t.ROUTE_COLUMNS_COMPACT[0])
        queue_layout = QVBoxLayout(queue_panel)
        queue_layout.setContentsMargins(t.PANEL_INSET, t.PANEL_INSET, t.PANEL_INSET, t.PANEL_INSET)
        queue_header = QHBoxLayout()
        queue_header.addWidget(label(queue_title, "sectionTitle"))
        queue_header.addStretch()
        self.queue_count = label("", "muted")
        set_ui(self.queue_count, role="badge")
        queue_header.addWidget(self.queue_count)
        queue_layout.addLayout(queue_header)
        self.queue_search = SearchField("Найти поставку", self)
        self.queue_search.textChanged.connect(self._filter_queue)
        self.queue_search.returnPressed.connect(self._open_match)
        queue_layout.addWidget(self.queue_search)
        self.no_matches = label("Совпадений нет. Измените запрос.", "muted")
        queue_layout.addWidget(self.no_matches)
        self.queue_container = QWidget()
        self.queue_items_layout = QVBoxLayout(self.queue_container)
        self.queue_items_layout.setContentsMargins(0, 0, 0, 0)
        self.queue_items_layout.setSpacing(t.ITEM_GAP)
        queue_scroll = QScrollArea()
        queue_scroll.setWidgetResizable(True)
        queue_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        queue_scroll.setWidget(self.queue_container)
        queue_layout.addWidget(queue_scroll, 1)
        content.addWidget(queue_panel)

        destination_panel = QFrame()
        self.destination_panel = destination_panel
        destination_panel.setObjectName("panel")
        destination_panel.setMinimumWidth(t.ROUTE_CENTER_MINIMUM)
        destination_layout = QVBoxLayout(destination_panel)
        destination_layout.setContentsMargins(t.PANEL_INSET, t.PANEL_INSET, t.PANEL_INSET, t.PANEL_INSET)
        self.add_button = equip_icon(button("", "compactButton"), "add", "Добавить назначение", icon_only=True)
        self.add_button.clicked.connect(self.add_destination)
        self.destination_list = RouteDestinationBlocks()
        self.destination_list.edit_requested.connect(self.edit_destination)
        self._setup_destinations(destination_layout)
        content.addWidget(destination_panel, 1)

        detail_panel = QFrame()
        detail_panel.setObjectName("panel")
        self.detail_panel = detail_panel
        detail_panel.setFixedWidth(t.ROUTE_COLUMNS_COMPACT[1])
        detail_panel_layout = QVBoxLayout(detail_panel)
        inset(detail_panel_layout)
        details = QWidget()
        detail_layout = QVBoxLayout(details)
        inset(detail_layout, t.NONE)
        detail_layout.setSpacing(t.ITEM_GAP)
        detail_panel_layout.addWidget(scroll_content(details, horizontal=False))
        detail_layout.addWidget(label("Сведения", "sectionTitle"))
        self.detail_title = label("", "sectionTitle")
        detail_layout.addWidget(self.detail_title)
        self.detail_fields = QVBoxLayout()
        self.detail_fields.setSpacing(t.ITEM_GAP)
        detail_layout.addLayout(self.detail_fields)
        detail_layout.addStretch()
        self.manual_note = label("Ручные изменения действуют только для этой отправки.", "muted")
        detail_layout.addWidget(self.manual_note)
        content.addWidget(detail_panel)
        body.addLayout(content, 1)

        self.footer = QWidget()
        footer = QHBoxLayout(self.footer)
        inset(footer, t.NONE)
        self.footer_layout = footer
        self.footer_status = label("", "muted")
        footer.addWidget(self.footer_status)
        footer.addStretch()
        self.confirm_button = button("Проверить и отправить", "primaryButton")
        self.confirm_button.setObjectName("routeBatchConfirm")
        self.confirm_button.clicked.connect(self.open_review)
        footer.addWidget(self.confirm_button)
        body.addWidget(self.footer)
        if isinstance(self, SuppliesPage):
            self.start_import = button("Загрузить поставки", "primaryButton")
            self.start_import.clicked.connect(self.load_requested)
            empty = EmptyState("supplies", "Добавьте поставки",
                               "Выберите поставки Trigu или перетащите сюда PDF и папки с ними.",
                               self.start_import)
        else:
            empty = EmptyState("folder", "Нет результатов для отправки",
                               "Здесь появятся файлы после завершения обработки.")
        self.review_stack.addWidget(empty)
        self.rebuild_queue()

    def _setup_destinations(self, layout):
        header = QHBoxLayout()
        header.addWidget(label("Рассчитанные назначения", "sectionTitle"), 1)
        header.addWidget(self.add_button)
        layout.addLayout(header)
        layout.addWidget(self.destination_list, 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = event.size().width() < t.COMPACT_BREAKPOINT
        queue_width, detail_width = t.ROUTE_COLUMNS_COMPACT if compact else t.ROUTE_COLUMNS
        self.queue_panel.setFixedWidth(queue_width)
        self.detail_panel.setFixedWidth(detail_width)
        inset(self.layout(), t.SECTION_GAP if compact else t.PAGE_INSET)

    def item_title(self, item) -> str:
        return getattr(item, "file_name", getattr(item, "title", "—"))

    def item_metadata(self, item) -> str:
        if isinstance(item, DeliveryPdf):
            return f"{item.store}  ·  {item.marketplace}"
        return f"{item.result_type}  ·  {item.store}"

    def detail_values(self, item):
        if isinstance(item, DeliveryPdf):
            return (
                ("МАГАЗИН", item.store),
                ("МАРКЕТПЛЕЙС", item.marketplace),
                ("АРТИКУЛЫ", f"{item.article_count} шт." if item.article_count else "Не определены"),
                ("МАРШРУТ", item.route),
                ("СОСТОЯНИЕ", item.status),
            )
        return (
            ("ИСХОДНАЯ ПОСТАВКА", item.source_delivery),
            ("ТИП РЕЗУЛЬТАТА", item.result_type),
            ("МАГАЗИН", item.store),
            ("МАРШРУТ", item.route),
            ("СОСТОЯНИЕ", item.status),
        )

    def rebuild_queue(self, select_index: int | None = None) -> None:
        clear_layout(self.queue_items_layout)
        self.queue_rows.clear()
        for index, item in enumerate(self.items):
            row = RouteQueueRow(self.item_title(item), self.item_metadata(item), item.route, item.status,
                                compact=isinstance(self, SuppliesPage))
            row.clicked.connect(partial(self.select_delivery, index))
            self.queue_rows[index] = row
            self.queue_items_layout.addWidget(row)
        self.review_stack.setCurrentIndex(0 if self.items else 1)
        self.queue_items_layout.addStretch()
        if self.items:
            target = self.current_index if select_index is None else select_index
            self.select_delivery(max(0, min(target, len(self.items) - 1)))
        else:
            self.destination_list.clear()
            self.detail_title.clear()
            clear_layout(self.detail_fields)
            self.footer_status.clear()
        self._filter_queue(self.queue_search.text())
        self._update_batch_state()

    def _open_match(self):
        for row in self.queue_rows.values():
            if not row.isHidden():
                row.click()
                row.setFocus()
                break

    def _filter_queue(self, text):
        query = text.strip().casefold()
        count = 0
        for row in self.queue_rows.values():
            visible = query in (row.accessibleName() + " " + row.accessibleDescription()).casefold()
            row.setVisible(visible)
            count += int(visible)
        self.queue_count.setText(f"{count} / {len(self.items)}" if query else str(count))
        self.no_matches.setVisible(count == 0)
        self._sync_selection_access()

    def _sync_selection_access(self):
        selected = self.queue_rows.get(self.current_index)
        active = selected is not None and not selected.isHidden()
        self.detail_panel.setEnabled(active)
        self.destination_panel.setEnabled(active)
        self.footer.setEnabled(active or not self.items)

    def select_delivery(self, index: int) -> None:
        if not self.items:
            return
        self.current_index = index
        self._sync_selection_access()
        for row_index, row in self.queue_rows.items():
            row.setChecked(row_index == index)
        item = self.items[index]
        self.detail_title.setText(self.item_title(item))
        clear_layout(self.detail_fields)
        for title, value in self.detail_values(item):
            self.detail_fields.addWidget(label(title, "eyebrow"))
            self.detail_fields.addWidget(label(value, "detailValue"))
        error = getattr(item, "parse_error", "") or getattr(item, "error", "")
        if error:
            self.detail_fields.addWidget(set_ui(label(error, "tag"), tone="danger"))
        self._render_destinations()
        self.footer_status.setText(f"Назначений: {len(item.destinations)}")

    def _render_destinations(self) -> None:
        if not self.items:
            self.destination_list.clear()
            return
        articles, resizer = self.route_stage_flags(self.items[self.current_index])
        self.destination_list.set_route(
            self.items[self.current_index].destinations,
            articles=articles,
            resizer=resizer,
        )

    def route_stage_flags(self, item) -> tuple[bool, bool]:
        return False, False

    def add_destination(self, destination: RouteDestination | None = None) -> None:
        if not self.items:
            return
        if destination is None:
            dialog = DestinationEditorDialog(parent=self)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            destination = dialog.value()
        self.items[self.current_index].destinations.append(destination)
        self._mark_manual()

    def edit_destination(self, index: int | None = None, destination: RouteDestination | None = None) -> None:
        if not self.items:
            return
        if index is None:
            return
        if index < 0 or index >= len(self.items[self.current_index].destinations):
            return
        current = self.items[self.current_index].destinations[index]
        if destination is None:
            dialog = DestinationEditorDialog(current, self)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            if dialog.deleted:
                self.delete_destination(index)
                return
            destination = dialog.value()
        self.items[self.current_index].destinations[index] = destination
        self._mark_manual()

    def delete_destination(self, index: int | None = None) -> None:
        if not self.items:
            return
        if index is None:
            return
        if index < 0 or index >= len(self.items[self.current_index].destinations):
            return
        del self.items[self.current_index].destinations[index]
        self._mark_manual()

    def _mark_manual(self) -> None:
        item = self.items[self.current_index]
        item.status = "Изменено вручную" if item.destinations else "Требует проверки"
        self.persist_review_state()
        self.rebuild_queue(select_index=self.current_index)

    def persist_review_state(self) -> None:
        """Subclasses persist edits when backed by a workflow repository."""

    def _update_batch_state(self) -> None:
        ready = bool(self.items) and all(
            item.status not in {"Требует проверки", "Ошибка"}
            and bool(item.destinations)
            and all(destination.is_valid() for destination in item.destinations)
            for item in self.items
        )
        self.confirm_button.setEnabled(ready)
        self.confirm_button.setToolTip("" if ready else "Для каждого объекта требуется корректное назначение")

    def open_review(self) -> None:
        if self.confirm_button.isEnabled():
            reviews = self.review_items()
            dialog = DeliveryReviewDialog(reviews, self)
            with operation("UI", "Решение о выполнении маршрута", deliveries=len(reviews)) as decision:
                accepted = dialog.exec() == QDialog.DialogCode.Accepted
                decision["status"] = "accepted" if accepted else "cancelled"
            if accepted:
                try:
                    self.confirm_batch()
                except Exception as error:
                    log_event("UI", "Показана ошибка выполнения маршрута", level="ERROR", error=error)
                    QMessageBox.critical(self, "Выполнение маршрута", str(error))

    def review_items(self):
        return self.items

    def confirm_batch(self) -> None:
        """Subclasses execute the reviewed batch."""


class SuppliesPage(RouteReviewPage):
    open_stage = Signal(str, str, str)
    load_requested = Signal()
    removed = Signal()

    def __init__(self, ingestion: PdfIngestionService | None = None, workflow: WorkflowCoordinator | None = None, parent=None):
        self.ingestion = ingestion
        self.workflow = workflow
        self.pending_results: dict[str, ParsedDelivery] = {}
        self.dismissed_paths: set[str] = set()
        items = self._workflow_items() if workflow else DEMO_DELIVERIES
        super().__init__("Маршруты поставок", "Поставки", items, parent)
        if workflow:
            header = QHBoxLayout()
            header.addWidget(self.layout().takeAt(0).widget(), 1)
            self.results_button = equip_icon(button("Готовые файлы"), "folder", "Готовые файлы")
            self.results_button.clicked.connect(self._show_ready_results)
            header.addWidget(self.results_button)
            self.layout().insertLayout(0, header)
            self.load_button = button("Загрузить", "secondaryButton")
            self.load_button.clicked.connect(self.load_requested)
            self.footer_layout.insertWidget(1, self.load_button)
            self.setup_store_button = button("Настроить магазин", "secondaryButton")
            self.setup_store_button.clicked.connect(self.configure_current_store)
            self.footer_layout.insertWidget(1, self.setup_store_button)
            self.remove_supply_button = button("Удалить", "ghostButton")
            self.remove_supply_button.clicked.connect(self.remove_current_supply)
            self.footer_layout.insertWidget(2, self.remove_supply_button)
            self.stage_button = button("Открыть этап", "primaryButton")
            self.stage_button.clicked.connect(self.open_current_stage)
            self.footer_layout.insertWidget(self.footer_layout.count() - 1, self.stage_button)
            self._update_batch_state()
        if self.ingestion:
            self.ingestion.result_ready.connect(self._parser_result)

    def _show_ready_results(self):
        dialog = ReadyResultsDialog(self.workflow, self)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def _delivery_from_job(self, job: WorkflowJob) -> DeliveryPdf:
        destinations = []
        for item in job.destinations if job.stage == WorkflowStage.PDF_REVIEW else ():
            action = PlannedAction(
                str(item.get("stage", "pdf")), str(item.get("artifact_kind", "pdf")),
                str(item.get("storage", "")), str(item.get("action", "")),
                str(item.get("path", "")), str(item.get("node_key", item.get("node", ""))),
            )
            try:
                resolved = self.workflow.actual_destination(action) if self.workflow else action.path
            except ValueError:
                resolved = ""
            destinations.append(RouteDestination(
                action.storage, action.action, action.path, action.node_key,
                bool(item.get("manual", False)), resolved,
            ))
        runs = self.workflow.direction_preview(job)
        return DeliveryPdf(
            file_name=job.file_name,
            source_path=job.source_path,
            marketplace=job.marketplace,
            store=job.store,
            suggested_paths=tuple(item.path for item in destinations),
            selected_paths=[item.path for item in destinations],
            status=job.status,
            article_count=len(job.articles),
            processing_path=" · ".join(dict.fromkeys(ROUTE_STAGE_LABELS[run.stage] for run in runs)),
            articles=job.articles,
            parse_error=job.error,
            route=" · ".join(run.name for run in runs) or "Ожидает состава",
            destinations=destinations,
            workflow_id=job.job_id,
            workflow_stage=job.stage.value,
        )

    def _workflow_items(self) -> list[DeliveryPdf]:
        if not self.workflow:
            return []
        return [self._delivery_from_job(job) for job in self.workflow.repository.active_jobs()]

    def refresh_workflow_jobs(self) -> None:
        if not self.workflow:
            return
        previous = self.items[self.current_index] if self.items else None
        pending = [item for item in self.items if not item.workflow_id and item.status == "Разбор PDF"]
        self.items[:] = self._workflow_items() + pending
        selected = next((
            index for index, item in enumerate(self.items)
            if previous and item.workflow_id == previous.workflow_id and item.source_path == previous.source_path
        ), None)
        self.rebuild_queue(selected)

    def _selected_job(self):
        if not self.workflow or not self.items:
            return None
        return self.workflow.repository.get_job(self.items[self.current_index].workflow_id)

    def select_delivery(self, index: int) -> None:
        destinations = self.destination_list
        self.setUpdatesEnabled(False)
        try:
            destinations._new_container()
            super().select_delivery(index)
            self._update_batch_state()
        finally:
            destinations.setWidget(destinations.container)
            self.layout().activate()
            self.setUpdatesEnabled(True)

    def _render_destinations(self) -> None:
        super()._render_destinations()
        job = self._selected_job()
        if not job:
            return
        runs = self.workflow.direction_preview(job)
        editable = job.stage in {WorkflowStage.PDF_REVIEW, WorkflowStage.ARTICLES_REVIEW}
        folder_name = self.workflow.destination_folder_name(job)
        if not editable and len(runs) == 1 and runs[0].final_path and not runs[0].loose_files:
            folder_name = Path(runs[0].final_path).name
        field = QLineEdit(folder_name)
        field.setObjectName("destinationFolderName")
        field.setReadOnly(not editable)
        caption = label("Итоговое название папки", "sectionTitle")
        caption.setBuddy(field)
        panel = QWidget(self.destination_list.container)
        panel_layout = QVBoxLayout(panel)
        inset(panel_layout, t.PANEL_INSET)
        panel_layout.setSpacing(t.LABEL_GAP)
        panel_layout.addWidget(caption)
        controls = QHBoxLayout()
        controls.setSpacing(t.ACTION_GAP)
        controls.addWidget(field, 1)
        if editable:
            save = button("Сохранить", "secondaryButton")
            save.clicked.connect(lambda: self._save_folder_name(job.job_id, field.text()))
            field.returnPressed.connect(lambda: self._save_folder_name(job.job_id, field.text()))
            controls.addWidget(save)
        panel_layout.addLayout(controls)
        self.destination_list.blocks_layout.insertWidget(0, panel)
        for run in runs:
            stages = " → ".join(ROUTE_STAGE_LABELS[WorkflowStage(stage)] for stage in run.stages)
            current = {
                WorkflowStage.PDF_REVIEW: "Проверка PDF",
                WorkflowStage.ARTICLES_REVIEW: "Проверка в RexArticles",
            }.get(job.stage, ROUTE_STAGE_LABELS[run.stage])
            self.destination_list.add_details(
                run.name, (
                    f"{', '.join(run.categories)} · {run.position_count} шт.",
                    stages, f"Сейчас: {current}", run.error,
                ),
                (
                    ("Передача в ручную раскладку", run.manual_inbox),
                    ("Готовая ручная раскладка", run.manual_outbox),
                    ("Отдельные файлы" if run.loose_files else "Финальная папка", run.final_path),
                ),
                action=partial(self.open_stage.emit, run.stage.value, job.job_id, run.key)
                if job.stage == WorkflowStage.ROUTING and len(runs) > 1 and run.stage != WorkflowStage.COMPLETED
                else None,
            )

    def _save_folder_name(self, job_id: str, name: str) -> None:
        try:
            self.workflow.rename_destination_folder(job_id, name)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Итоговое название папки", str(error))
            return
        self.refresh_workflow_jobs()

    def review_items(self):
        if not self.workflow:
            return super().review_items()
        return [item for item in self.items if item.workflow_stage == WorkflowStage.PDF_REVIEW.value]

    def _update_batch_state(self) -> None:
        if not self.workflow or not hasattr(self, "stage_button"):
            super()._update_batch_state()
            return
        job = self._selected_job()
        pdf = bool(job and job.stage == WorkflowStage.PDF_REVIEW)
        self.add_button.setVisible(pdf)
        self.setup_store_button.setVisible(pdf)
        self.remove_supply_button.setEnabled(bool(self.items))
        self.confirm_button.setVisible(pdf)
        reviews = self.review_items()
        ready = pdf and bool(reviews) and all(
            item.status not in {"Требует проверки", "Ошибка"}
            and item.destinations and all(destination.is_valid() for destination in item.destinations)
            for item in reviews
        )
        self.confirm_button.setEnabled(ready)
        self.confirm_button.setToolTip("" if ready else "Для каждого PDF требуется корректное назначение")
        self.stage_button.setVisible(bool(job and not pdf))
        self.manual_note.setVisible(pdf)

    def open_current_stage(self):
        job = self._selected_job()
        if not job:
            return
        if job.stage == WorkflowStage.ROUTING:
            run = next((value for value in job.direction_runs if value.stage != WorkflowStage.COMPLETED), None)
            if run:
                self.open_stage.emit(run.stage.value, job.job_id, run.key)
        else:
            self.open_stage.emit(job.stage.value, job.job_id, "")

    def route_stage_flags(self, item) -> tuple[bool, bool]:
        if not self.workflow or not getattr(item, "workflow_id", ""):
            return False, False
        job = self.workflow.repository.get_job(item.workflow_id)
        if job is None:
            return False, False
        return job.stage in {WorkflowStage.PDF_REVIEW, WorkflowStage.ARTICLES_REVIEW}, False

    def add_pdf_paths(self, paths) -> int:
        target_items = self.items
        existing = {str(Path(delivery.source_path).resolve()) for delivery in target_items}
        added_paths = []
        for path_text in collect_pdf_paths(paths):
            path = Path(path_text)
            resolved = str(path.resolve())
            if resolved in existing:
                continue
            self.dismissed_paths.discard(resolved)
            target_items.append(
                DeliveryPdf(
                    file_name=path.name,
                    source_path=resolved,
                    marketplace="—",
                    store="Разбор PDF",
                    suggested_paths=(),
                    selected_paths=[],
                    status="Разбор PDF",
                    route="Ожидает разбора",
                    destinations=[],
                )
            )
            added_paths.append(resolved)
            existing.add(resolved)
        if added_paths:
            self.rebuild_queue(select_index=len(target_items) - 1)
            if self.ingestion:
                self.ingestion.enqueue(added_paths, "supplies")
        return len(added_paths)

    def _parser_result(self, path: str, target: str, result: ParsedDelivery) -> None:
        if target != "supplies":
            return
        resolved_path = str(Path(path).resolve())
        if resolved_path in self.dismissed_paths:
            return
        if self.workflow:
            self.pending_results[path] = result
            configured = result
            if not store_is_configured(result.store, result.marketplace):
                dialog = StoreSetupDialog(result.store, result.marketplace, self)
                if dialog.exec() == QDialog.DialogCode.Accepted:
                    store_name, print_folder = dialog.value()
                    register_store(store_name, result.marketplace, print_folder)
                    configured = ParsedDelivery(result.source_path, result.marketplace, store_name, result.articles, result.status, result.error)
                else:
                    self.pending_results.pop(path, None)
                    self._remove_path_from_queue(resolved_path, remember=True)
                    return
            job = self.workflow.create_job(configured)
            selected_index = None
            for index, delivery in enumerate(self.items):
                if str(Path(delivery.source_path).resolve()) == path:
                    self.items[index] = self._delivery_from_job(job)
                    selected_index = index
                    break
            if selected_index is None:
                self.items.append(self._delivery_from_job(job))
                selected_index = len(self.items) - 1
            self.pending_results.pop(path, None)
            self.rebuild_queue(select_index=selected_index)
            return
        for index, delivery in enumerate(self.items):
            if str(Path(delivery.source_path).resolve()) != path:
                continue
            delivery.marketplace = result.marketplace
            delivery.store = result.store
            delivery.article_count = len(result.articles)
            delivery.articles = tuple((item.article, item.size, item.location) for item in result.articles)
            delivery.parse_error = result.error
            example = next(
                (candidate for candidate in DEMO_DELIVERIES if candidate is not delivery and candidate.store.casefold() == result.store.casefold() and candidate.destinations),
                None,
            )
            delivery.destinations[:] = copy.deepcopy(example.destinations) if example else []
            delivery.route = example.route if example else "Фиксированный маршрут"
            delivery.status = "Готово" if delivery.destinations and result.status == "Готово" else "Требует проверки"
            self.rebuild_queue(select_index=index)
            return

    def _remove_path_from_queue(self, path: str, *, remember: bool) -> None:
        resolved = str(Path(path).resolve())
        if remember:
            self.dismissed_paths.add(resolved)
        self.pending_results.pop(resolved, None)
        self.items[:] = [item for item in self.items if str(Path(item.source_path).resolve()) != resolved]
        self.current_index = max(0, min(self.current_index, len(self.items) - 1))
        self.rebuild_queue(select_index=self.current_index if self.items else None)

    def remove_current_supply(self) -> None:
        with operation("UI", "Удаление поставки из очереди") as diagnostic:
            if not self.items:
                return
            if hasattr(self, "can_remove") and not self.can_remove():
                diagnostic.update(status="blocked", reason="processing")
                QMessageBox.information(self, "Удаление поставки", "Дождитесь завершения текущей обработки.")
                return
            item = self.items[self.current_index]
            diagnostic["job_id"] = item.workflow_id
            if self.workflow and item.workflow_id:
                self.workflow.repository.delete_job(item.workflow_id)
                self.refresh_workflow_jobs()
            else:
                self._remove_path_from_queue(item.source_path, remember=True)
            self.removed.emit()

    def configure_current_store(self) -> None:
        if not self.workflow or not self.items:
            return
        item = self.items[self.current_index]
        if not item.workflow_id:
            return
        dialog = StoreSetupDialog(item.store, item.marketplace, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        store_name, print_folder = dialog.value()
        register_store(store_name, item.marketplace, print_folder)
        self.workflow.reconfigure_store(item.workflow_id, store_name)
        self.refresh_workflow_jobs()

    def _mark_manual(self) -> None:
        if self.workflow and self.items:
            for destination in self.items[self.current_index].destinations:
                try:
                    destination.resolved_path = self.workflow.actual_destination(
                        PlannedAction("pdf", "pdf", destination.storage, destination.action, destination.path, destination.node)
                    )
                except ValueError:
                    destination.resolved_path = ""
        super()._mark_manual()

    def persist_review_state(self) -> None:
        if not self.workflow or not self.items:
            return
        item = self.items[self.current_index]
        job = self.workflow.repository.get_job(item.workflow_id) if item.workflow_id else None
        if job is None or job.stage != WorkflowStage.PDF_REVIEW:
            return
        plan = ExecutionPlan.from_dict(job.execution_plan)
        plan.pdf_actions = [
            PlannedAction("pdf", "pdf", value.storage, value.action, value.path, value.node or "manual")
            for value in item.destinations
        ]
        job.execution_plan = plan.to_dict()
        job.destinations = [dict(value) for value in job.execution_plan["pdf_actions"]]
        job.status = item.status if job.parse_status == "Готово" else "Требует проверки"
        self.workflow.repository.save_job(job)

    def confirm_batch(self) -> None:
        if not self.workflow:
            return
        for item in self.review_items():
            if not item.workflow_id:
                continue
            job = self.workflow.repository.get_job(item.workflow_id)
            if job is None or job.stage != WorkflowStage.PDF_REVIEW:
                continue
            plan = ExecutionPlan.from_dict(job.execution_plan)
            plan.pdf_actions = [
                PlannedAction("pdf", "pdf", value.storage, value.action, value.path, value.node or "manual")
                for value in item.destinations
            ]
            job.execution_plan = plan.to_dict()
            job.destinations = [dict(value) for value in job.execution_plan["pdf_actions"]]
            job.status = (
                "Готово"
                if job.parse_status == "Готово" and plan.pdf_actions
                else "Требует проверки"
            )
            self.workflow.repository.save_job(job)
            self.workflow.confirm_pdf(job.job_id)
        self.refresh_workflow_jobs()


class ToolPage(QWidget):
    def __init__(self, title: str, subtitle: str, action: str, stages: tuple[str, ...], parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(t.PAGE_INSET, t.PAGE_INSET, t.PAGE_INSET, t.PAGE_INSET)
        root.setSpacing(t.SECTION_GAP)
        root.addWidget(label(title, "pageTitle"))
        panel = QFrame()
        panel.setObjectName("panel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(t.LARGE_GAP, t.LARGE_GAP, t.LARGE_GAP, t.LARGE_GAP)
        panel_layout.setSpacing(t.SECTION_GAP)
        panel_layout.addWidget(label("РАБОЧАЯ ОБЛАСТЬ", "eyebrow"))
        panel_layout.addWidget(label("Инструмент пока работает как самостоятельный раздел макета.", "sectionTitle"))
        panel_layout.addWidget(label("На следующем этапе здесь будет подключена логика существующего приложения без изменения её поведения.", "muted"))
        flow = QHBoxLayout()
        flow.setSpacing(t.ITEM_GAP)
        for index, stage in enumerate(stages):
            flow.addWidget(StepCard(str(index + 1), stage, "Будет подключено", "current" if index == 0 else "idle"), 1)
        panel_layout.addLayout(flow)
        launch = button(action, "primaryButton")
        launch.clicked.connect(lambda: QMessageBox.information(self, "Макет", "Функциональность этого раздела будет подключена позже."))
        panel_layout.addWidget(launch, 0, Qt.AlignmentFlag.AlignLeft)
        panel_layout.addStretch()
        root.addWidget(panel, 1)


def describe_articles_next_step(plan: ExecutionPlan) -> tuple[str, str]:
    """The fixed workflow always continues to final processing."""
    return "Финальная обработка", "Финальная обработка"


from .articles_page import ArticlesPage, ArticlesSettingsWidget


class FinalProcessingPage(RouteReviewPage):
    back_requested = Signal()

    def __init__(self, workflow: WorkflowCoordinator | None = None, parent=None):
        self.workflow = workflow
        items = self._workflow_items() if workflow else DEMO_FINAL_RESULTS
        super().__init__("Финальная обработка", "Конечные результаты", items, parent)
        if workflow:
            root = self.layout()
            title = root.takeAt(0).widget()
            header = QHBoxLayout()
            header.setSpacing(t.ITEM_GAP)
            back = equip_icon(button("Назад", "ghostButton"), "chevron-left", "Назад")
            back.clicked.connect(self.back_requested)
            header.addWidget(back)
            header.addWidget(title, 1)
            root.insertLayout(0, header)
            self.open_folder = button("Открыть папку", "secondaryButton")
            self.open_folder.clicked.connect(self._open_result_folder)
            self.reload_results = button("Обновить файлы", "secondaryButton")
            self.reload_results.clicked.connect(self.refresh_workflow_jobs)
            self.footer_layout.insertWidget(1, self.open_folder)
            self.footer_layout.insertWidget(2, self.reload_results)
            self._update_batch_state()

    def _setup_destinations(self, layout):
        self.destination_tabs = QTabWidget()
        self.comparison = FinalComparison()
        self.destination_tabs.addTab(self.destination_list, "Рассчитанные назначения")
        self.destination_tabs.addTab(self.comparison, "Проверка")
        self.destination_tabs.setCornerWidget(self.add_button)
        self.destination_tabs.currentChanged.connect(self._update_batch_state)
        layout.addWidget(self.destination_tabs, 1)

    def _workflow_items(self) -> list:
        if not self.workflow:
            return []
        values = []
        for job in self.workflow.jobs_for(WorkflowStage.FINAL_REVIEW):
            plan = ExecutionPlan.from_dict(job.execution_plan)
            actions = [item for item in plan.final_actions if item.artifact_kind == "prints"]
            if actions and job.print_folder:
                values.append(FinalRouteReview(
                    title=Path(job.print_folder).name or "Папка принтов",
                    source_path=job.print_folder,
                    result_type="Папка принтов",
                    source_delivery=job.file_name,
                    store=job.store,
                    route="Фиксированный маршрут",
                    destinations=[self._destination_model(item) for item in actions],
                    status="Готово",
                    workflow_id=job.job_id,
                    artifact_kind="prints",
                ))
        for job, run in self.workflow.directions_for(
            WorkflowStage.MANUAL_SEND, WorkflowStage.MANUAL_WAIT, WorkflowStage.FINAL_REVIEW,
        ):
            error = run.error
            files = run.files
            destination = run.final_path
            source = str(Path(files[0]).parent) if files else run.root
            if run.stage == WorkflowStage.MANUAL_SEND:
                destination = run.manual_inbox
            if run.stage == WorkflowStage.MANUAL_WAIT:
                source = run.manual_outbox
                try:
                    files = self.workflow.manual_results(run)
                except (OSError, ValueError) as problem:
                    files = []
                    error = str(problem)
            summary = f"{len(files)} файл(ов) · {source}\n→ {destination}"
            values.append(FinalRouteReview(
                title=f"{job.file_name} · {run.name}", source_path=source,
                result_type=ROUTE_STAGE_LABELS[run.stage], source_delivery=job.file_name,
                store=job.store, route=run.name, destinations=[],
                status="Ошибка" if error else "Готово к проверке" if files else "Ожидает файлы",
                error=error, workflow_id=job.job_id, source_node=run.key,
                stage=run.stage.value, file_paths=tuple(files), review_summary=summary,
            ))
        return values

    def _destination_model(self, action: PlannedAction) -> RouteDestination:
        try:
            resolved = self.workflow.actual_destination(action) if self.workflow else action.path
        except ValueError:
            resolved = ""
        return RouteDestination(action.storage, action.action, action.path, action.node_key, False, resolved)

    def refresh_workflow_jobs(self) -> None:
        if not self.workflow:
            return
        previous = self.items[self.current_index] if self.items else None
        self.items[:] = self._workflow_items()
        selected = next((
            index for index, item in enumerate(self.items)
            if previous and (item.workflow_id, item.source_node) == (previous.workflow_id, previous.source_node)
        ), None)
        self.rebuild_queue(selected)
        if not self.items:
            self.comparison.set_rows(None, [])

    def select_direction(self, job_id, key):
        for index, item in enumerate(self.items):
            if item.workflow_id == job_id and (item.source_node or "") == key:
                self.queue_search.clear()
                self.select_delivery(index)
                break

    def _current_review(self):
        return self.items[self.current_index] if self.items else None

    def select_delivery(self, index):
        super().select_delivery(index)
        current = self._current_review()
        if current and current.stage:
            self.footer_status.setText(f"Файлов: {len(current.file_paths)}")
        self._update_batch_state()

    def _render_destinations(self) -> None:
        super()._render_destinations()
        current = self._current_review()
        if not current or not self.workflow:
            return
        job = self.workflow.repository.get_job(current.workflow_id)
        run = next((item for item in job.direction_runs if item.key == current.source_node), None) if job else None
        self.comparison.set_rows(
            (current.workflow_id, current.source_node), comparison_rows(job, run) if job else [],
        )
        if not run:
            return
        destination = run.manual_inbox if run.stage == WorkflowStage.MANUAL_SEND else run.final_path
        paths = [
            ("Назначение", destination),
            ("Файлы", "\n".join(current.file_paths)) if current.file_paths else ("", ""),
        ]
        if run.stage in {WorkflowStage.MANUAL_SEND, WorkflowStage.MANUAL_WAIT}:
            paths.insert(0, ("Папка готовой ручной раскладки", run.manual_outbox))
        self.destination_list.add_details(current.result_type, (), paths)
        self.footer_status.setText(f"Файлов: {len(current.file_paths)}")

    def _open_result_folder(self):
        current = self._current_review()
        if current and Path(current.source_path).is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(current.source_path))

    def review_items(self):
        current = self._current_review()
        if current and current.stage:
            return [current]
        return [item for item in self.items if not item.stage]

    def _update_batch_state(self) -> None:
        current = self._current_review()
        routed = bool(current and current.stage)
        self.add_button.setVisible(bool(current) and not routed and self.destination_tabs.currentIndex() == 0)
        if not self.workflow or not hasattr(self, "reload_results"):
            super()._update_batch_state()
            return
        self.manual_note.setVisible(bool(current) and not routed)
        self.open_folder.setVisible(bool(current))
        self.open_folder.setEnabled(bool(current and Path(current.source_path).is_dir()))
        self.reload_results.setVisible(bool(current and current.stage == WorkflowStage.MANUAL_WAIT.value))
        self.confirm_button.setText({
            WorkflowStage.MANUAL_SEND.value: "Проверить и передать",
            WorkflowStage.MANUAL_WAIT.value: "Принять раскладку",
        }.get(current.stage if routed else "", "Проверить и отправить"))
        if routed:
            self.confirm_button.setEnabled(bool(current.file_paths))
            self.confirm_button.setToolTip("")
        else:
            reviews = self.review_items()
            self.confirm_button.setEnabled(bool(reviews) and all(
                item.destinations and all(destination.is_valid() for destination in item.destinations)
                for item in reviews
            ))
            self.confirm_button.setToolTip("")

    def _mark_manual(self) -> None:
        if self.workflow and self.items:
            item = self.items[self.current_index]
            for destination in item.destinations:
                try:
                    destination.resolved_path = self.workflow.actual_destination(
                        PlannedAction("final", item.artifact_kind, destination.storage, destination.action, destination.path, destination.node)
                    )
                except ValueError:
                    destination.resolved_path = ""
        super()._mark_manual()

    def persist_review_state(self) -> None:
        if not self.workflow or not self.items:
            return
        current = self.items[self.current_index]
        job = self.workflow.repository.get_job(current.workflow_id) if current.workflow_id else None
        if job is None:
            return
        plan = ExecutionPlan.from_dict(job.execution_plan)
        plan.final_actions = [
            PlannedAction(
                "final", item.artifact_kind, destination.storage, destination.action,
                destination.path, destination.node or "manual", item.source_node,
            )
            for item in self.items if item.workflow_id == current.workflow_id
            for destination in item.destinations
        ]
        job.execution_plan = plan.to_dict()
        self.workflow.repository.save_job(job)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh_workflow_jobs()

    def confirm_batch(self) -> None:
        if not self.workflow:
            return
        current = self._current_review()
        if current and current.stage:
            stage = WorkflowStage(current.stage)
            try:
                if stage == WorkflowStage.FINAL_REVIEW:
                    self.workflow.confirm_direction_final(current.workflow_id, current.source_node)
                else:
                    self.workflow.confirm_manual(current.workflow_id, current.source_node, stage, current.file_paths)
            finally:
                self.refresh_workflow_jobs()
            return
        reviews = self.review_items()
        for job_id in dict.fromkeys(item.workflow_id for item in reviews if item.workflow_id):
            job = self.workflow.repository.get_job(job_id)
            if job is None:
                continue
            plan = ExecutionPlan.from_dict(job.execution_plan)
            plan.final_actions = [
                PlannedAction(
                    "final", item.artifact_kind, destination.storage, destination.action,
                    destination.path, destination.node or "manual", item.source_node,
                )
                for item in reviews if item.workflow_id == job_id
                for destination in item.destinations
            ]
            job.execution_plan = plan.to_dict()
            self.workflow.repository.save_job(job)
            self.workflow.confirm_final(job_id)
        self.refresh_workflow_jobs()

    def show_preview(self) -> None:
        self.open_review()


@dataclass
class MugLayoutGroup:
    key: str
    title: str
    root_path: str = ""
    paths: list[str] = field(default_factory=list)
    base_name: str = "Автораскладка"
    result: LayoutResult | None = None
    preview_index: int = 0
    generation: int = 0
    calculating: bool = False
    forced_solo_paths: set[str] = field(default_factory=set)
    undo_stack: list[object] = field(default_factory=list)
    redo_stack: list[object] = field(default_factory=list)
    manually_edited: bool = False
    workflow_id: str = ""
    source_node: str = ""
    export_path: str = ""
    unsupported_paths: tuple[str, ...] = ()
    photo_urls: dict[str, str] = field(default_factory=dict)

    @property
    def print_count(self):
        counts = getattr(self.result, "page_counts", {})
        return sum(counts.get(path, 1) for path in self.paths) if counts else len(self.paths)


@dataclass(frozen=True)
class MugLayoutEdit:
    kind: str
    entries: tuple[tuple[int, str, bool], ...]
    before: LayoutResult | None = None
    after: LayoutResult | None = None
    previously_edited: bool = False
    solo_before: frozenset[str] = frozenset()
    solo_after: frozenset[str] = frozenset()


class MugLayoutWorkerSignals(QObject):
    finished = Signal(str, int, object)
    failed = Signal(str, int, str)


class MugLayoutWorker(QRunnable):
    def __init__(self, group_key: str, generation: int, paths: list[str], preset: CanvasPreset, margins: CanvasMargins, gap_mm: float, forced_solo_paths=()):
        super().__init__()
        self.group_key = group_key
        self.generation = generation
        self.paths = paths
        self.preset = preset
        self.margins = margins
        self.gap_mm = gap_mm
        self.forced_solo_paths = set(forced_solo_paths)
        self.signals = MugLayoutWorkerSignals()
        self.queued_at = perf_counter()

    def run(self) -> None:
        with operation("MUG", "Расчёт раскладки", queued_at=self.queued_at, files=len(self.paths), group=self.group_key, generation=self.generation) as diagnostic:
            try:
                with operation("MUG", "Анализ изображений", files=len(self.paths)):
                    prints = analyze_prints(self.paths)
                result = pack_prints(
                    prints, self.preset, self.margins,
                    gap_mm=self.gap_mm,
                    forced_solo_paths=self.forced_solo_paths,
                )
            except Exception as error:
                diagnostic.update(status="error", error=error)
                self.signals.failed.emit(self.group_key, self.generation, str(error))
            else:
                diagnostic.update(sheets=len(result.sheets), errors=len(result.errors), status="partial" if result.errors else "ok")
                self.signals.finished.emit(self.group_key, self.generation, result)


class MugExportWorkerSignals(QObject):
    finished = Signal(object)
    failed = Signal(str)


class MugExportWorker(QRunnable):
    def __init__(self, tasks, output_format="PNG", exporter=export_layout):
        super().__init__()
        self.tasks = tasks
        self.output_format = output_format
        self.exporter = exporter
        self.signals = MugExportWorkerSignals()
        self.parent_id = current_operation_id()
        self.queued_at = perf_counter()

    def run(self) -> None:
        tool = "MUG" if self.exporter is export_layout else "PRINT"
        with operation(tool, f"Экспорт {self.output_format}", queued_at=self.queued_at,
                       groups=len(self.tasks), parent_id=self.parent_id) as diagnostic:
            try:
                outputs = []
                for result, directory, base_name in self.tasks:
                    outputs.extend(self.exporter(result, directory, base_name))
            except Exception as error:
                diagnostic.update(status="error", error=error, files=len(outputs))
                self.signals.failed.emit(str(error))
            else:
                diagnostic["files"] = len(outputs)
                self.signals.finished.emit(outputs)


class MugPresetDialog(QDialog):
    def __init__(self, preset: CanvasPreset | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Пресет холста")
        self.setMinimumWidth(t.PRESET_WIDTH)
        root = QVBoxLayout(self)
        root.setContentsMargins(t.DIALOG_INSET, t.DIALOG_INSET, t.DIALOG_INSET, t.DIALOG_INSET)
        root.setSpacing(t.PANEL_INSET)
        root.addWidget(label("Пресет холста", "dialogTitle"))
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form.setSpacing(t.ITEM_GAP)
        self.name = QLineEdit(preset.name if preset else "")
        self.name.setPlaceholderText("Например, Лист 30 × 40")
        self.width = QDoubleSpinBox()
        self.height = QDoubleSpinBox()
        for field in (self.width, self.height):
            field.setRange(1.0, 200.0)
            field.setDecimals(2)
            field.setSuffix(" см")
        self.width.setValue(preset.width_cm if preset else 21.0)
        self.height.setValue(preset.height_cm if preset else 29.7)
        form.addRow("Название", self.name)
        form.addRow("Ширина", self.width)
        form.addRow("Высота", self.height)
        root.addLayout(form)
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = button("Отмена", "ghostButton")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        self.save_button = button("Сохранить", "primaryButton")
        self.save_button.clicked.connect(self.accept)
        actions.addWidget(self.save_button)
        root.addLayout(actions)
        self.name.textChanged.connect(lambda text: self.save_button.setEnabled(bool(text.strip())))
        self.save_button.setEnabled(bool(self.name.text().strip()))

    def values(self) -> tuple[str, float, float]:
        return self.name.text().strip(), self.width.value(), self.height.value()


class MugCanvasSettingsDialog(QDialog):
    settings_changed = Signal()

    def __init__(self, preset_store: MugLayoutPresetStore, parent=None, preferences: MugLayoutPreferences | None = None):
        super().__init__(parent)
        self.preset_store = preset_store
        self.confirm_repack = lambda: True
        self.repack_confirmed = False
        preferences = preferences or MugLayoutPreferences()
        self.setWindowTitle("Настройки холста")
        self.setModal(False)
        self.setMinimumWidth(t.FORM_WIDTH)

        root = QVBoxLayout(self)
        root.setContentsMargins(t.DIALOG_INSET, t.DIALOG_INSET, t.DIALOG_INSET, t.DIALOG_INSET)
        root.setSpacing(t.PANEL_INSET)
        root.addWidget(label("Настройки холста", "dialogTitle"))

        root.addWidget(label("ПРЕСЕТ", "eyebrow"))
        preset_row = QHBoxLayout()
        self.preset_combo = QComboBox()
        self.preset_combo.currentIndexChanged.connect(self._preset_changed)
        preset_row.addWidget(self.preset_combo, 1)
        self.add_preset_button = equip_icon(button("", "compactButton"), "add", "Добавить пресет", icon_only=True)
        self.add_preset_button.setToolTip("Создать пресет")
        self.add_preset_button.clicked.connect(self.create_preset)
        preset_row.addWidget(self.add_preset_button)
        self.edit_preset_button = equip_icon(button("", "compactButton"), "edit", "Изменить пресет", icon_only=True)
        self.edit_preset_button.setToolTip("Изменить пресет")
        self.edit_preset_button.clicked.connect(self.edit_preset)
        preset_row.addWidget(self.edit_preset_button)
        self.delete_preset_button = equip_icon(button("", "compactButton"), "trash", "Удалить пресет", icon_only=True)
        self.delete_preset_button.setToolTip("Удалить пресет")
        self.delete_preset_button.clicked.connect(self.delete_preset)
        preset_row.addWidget(self.delete_preset_button)
        root.addLayout(preset_row)
        self.preset_detail = label("", "muted")
        root.addWidget(self.preset_detail)

        root.addWidget(label("РАСКЛАДКА", "eyebrow"))
        gap_row = QFormLayout()
        gap_row.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        gap_row.setSpacing(t.ITEM_GAP)
        self.gap = QDoubleSpinBox()
        self.gap.setRange(0.0, 50.0)
        self.gap.setDecimals(1)
        self.gap.setKeyboardTracking(False)
        self.gap.setSingleStep(0.5)
        self.gap.setSuffix(" мм")
        self.gap.setValue(preferences.gap_mm)
        self.gap.valueChanged.connect(lambda _value: self.settings_changed.emit())
        gap_row.addRow("Зазор между принтами", self.gap)
        self.layout_form = gap_row
        root.addLayout(gap_row)

        root.addWidget(label("ПОЛЯ ХОЛСТА", "eyebrow"))
        margins = QGridLayout()
        margins.setHorizontalSpacing(t.ITEM_GAP)
        margins.setVerticalSpacing(t.ITEM_GAP)
        self.margin_fields = {}
        for index, (key, title) in enumerate((("left", "Слева"), ("top", "Сверху"), ("right", "Справа"), ("bottom", "Снизу"))):
            field_widget = QDoubleSpinBox()
            field_widget.setRange(0.0, 100.0)
            field_widget.setDecimals(2)
            field_widget.setKeyboardTracking(False)
            field_widget.setSingleStep(0.1)
            field_widget.setSuffix(" см")
            field_widget.setValue(getattr(preferences.margins, f"{key}_cm"))
            field_widget.valueChanged.connect(lambda _value: self.settings_changed.emit())
            self.margin_fields[key] = field_widget
            row, pair = divmod(index, 2)
            column = pair * 2
            margins.addWidget(label(title, "muted"), row, column)
            margins.addWidget(field_widget, row, column + 1)
        root.addLayout(margins)

        actions = QHBoxLayout()
        actions.addStretch()
        close_button = button("Закрыть", "primaryButton")
        close_button.clicked.connect(self.close)
        actions.addWidget(close_button)
        root.addLayout(actions)
        self.reload_presets(preferences.preset_key)

    def current_preset(self) -> CanvasPreset | None:
        return self.preset_combo.currentData()

    def current_margins(self) -> CanvasMargins:
        return CanvasMargins(
            self.margin_fields["left"].value(), self.margin_fields["top"].value(),
            self.margin_fields["right"].value(), self.margin_fields["bottom"].value(),
        )

    def current_gap_mm(self) -> float:
        return self.gap.value()

    def reload_presets(self, selected_key: str = "") -> None:
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        selected_index = 0
        for index, preset in enumerate(self.preset_store.presets()):
            self.preset_combo.addItem(preset.name, preset)
            if preset.key == selected_key:
                selected_index = index
        self.preset_combo.setCurrentIndex(selected_index)
        self.preset_combo.blockSignals(False)
        self._update_preset_detail()

    def _preset_changed(self, _index: int = -1) -> None:
        self._update_preset_detail()
        self.settings_changed.emit()

    def _update_preset_detail(self) -> None:
        preset = self.current_preset()
        if not preset:
            self.preset_detail.clear()
            self.edit_preset_button.setEnabled(False)
            self.delete_preset_button.setEnabled(False)
            return
        self.preset_detail.setText(f"{preset.width_cm:g} × {preset.height_cm:g} см · 300 ppi")
        self.edit_preset_button.setEnabled(not preset.builtin)
        self.delete_preset_button.setEnabled(not preset.builtin)

    def create_preset(self) -> None:
        dialog = MugPresetDialog(parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if not self.confirm_repack():
            return
        preset = self.preset_store.create(*dialog.values())
        self.reload_presets(preset.key)
        self._emit_confirmed_change()

    def edit_preset(self) -> None:
        preset = self.current_preset()
        if not preset or preset.builtin:
            return
        dialog = MugPresetDialog(preset, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        name, width, height = dialog.values()
        updated = CanvasPreset(preset.key, name, width, height, False)
        if not self.confirm_repack():
            return
        self.preset_store.update(updated)
        self.reload_presets(updated.key)
        self._emit_confirmed_change()

    def delete_preset(self) -> None:
        preset = self.current_preset()
        if not preset or preset.builtin:
            return
        answer = QMessageBox.question(self, "Удаление пресета", f"Удалить пресет «{preset.name}»?")
        if answer != QMessageBox.StandardButton.Yes:
            return
        if not self.confirm_repack():
            return
        self.preset_store.delete(preset.key)
        self.reload_presets()
        self._emit_confirmed_change()

    def _emit_confirmed_change(self):
        self.repack_confirmed = True
        try:
            self.settings_changed.emit()
        finally:
            self.repack_confirmed = False

    def restore_selection(self, preset, margins, gap):
        fields = [self.preset_combo, self.gap, *self.margin_fields.values()]
        previous = [field.blockSignals(True) for field in fields]
        try:
            if preset:
                self.reload_presets(preset.key)
            self.gap.setValue(gap)
            for side, field in self.margin_fields.items():
                field.setValue(getattr(margins, f"{side}_cm"))
        finally:
            for field, blocked in zip(fields, previous):
                field.blockSignals(blocked)


class PrintCanvasSettingsDialog(MugCanvasSettingsDialog):
    def __init__(self, preset_store, parent, preferences):
        super().__init__(preset_store, parent, preferences)
        self.max_width = self._limit("Макс. ширина принта", preferences.max_width_cm)
        self.max_height = self._limit("Макс. высота принта", preferences.max_height_cm)

    def _limit(self, title, value):
        control = QDoubleSpinBox()
        control.setRange(0, 200)
        control.setDecimals(2)
        control.setSuffix(" см")
        control.setSpecialValueText("По размеру листа")
        control.setSingleStep(.1)
        control.setValue(value)
        control.setKeyboardTracking(False)
        control.valueChanged.connect(lambda _value: self.settings_changed.emit())
        self.layout_form.addRow(title, control)
        return control


class MugLayoutPage(QWidget):
    TITLE = "Автораскладка принтов кружек"
    IDLE_MESSAGE = "Рамка принта: 21,6 × 9,7 см · 300 ppi"
    WORKFLOW_STAGE = WorkflowStage.MUG_LAYOUT_REVIEW
    EXTENSIONS = MUG_IMAGE_EXTENSIONS
    FILE_FILTER = "Изображения (*.png *.jpg *.jpeg)"
    CANVAS = MugLayoutCanvas
    SETTINGS = MugCanvasSettingsDialog
    EDITABLE = True
    OUTPUT_FORMATS = ("PNG",)

    LOOSE_GROUP_KEY = "__loose_files__"

    def __init__(self, preset_store: MugLayoutPresetStore | None = None, parent=None, preferences_store: MugLayoutPreferencesStore | None = None, workflow: WorkflowCoordinator | None = None):
        super().__init__(parent)
        self.workflow = workflow
        self.preset_store = preset_store or MugLayoutPresetStore()
        self.preferences_store = preferences_store or MugLayoutPreferencesStore()
        self.preferences = self.preferences_store.load()
        self.groups: list[MugLayoutGroup] = []
        self._generation_counter = 0
        self.preview_mode = "single"
        self.thread_pool = QThreadPool.globalInstance()
        self._workers = []
        self._export_context = None

        root = QVBoxLayout(self)
        root.setContentsMargins(t.PAGE_INSET, t.SECTION_GAP, t.PAGE_INSET, t.PAGE_INSET)
        root.setSpacing(t.ITEM_GAP)
        header = QHBoxLayout()
        page_title = label(self.TITLE, "pageTitle")
        page_title.setWordWrap(False)
        header.addWidget(page_title)
        header.addStretch()
        self.canvas_settings_button = button("Настройки холста", "secondaryButton")
        self.canvas_settings_button.clicked.connect(self.show_canvas_settings)
        header.addWidget(self.canvas_settings_button)
        self.summary = set_ui(label("", "tag"), tone="info")
        self.summary.hide()
        header.addWidget(self.summary)
        root.addLayout(header)

        body = QHBoxLayout()
        body.setSpacing(t.PANEL_INSET)
        controls = QFrame()
        controls.setObjectName("panel")
        controls.setFixedWidth(t.MUG_CONTROLS_WIDTH)
        controls_layout = QVBoxLayout(controls)
        controls_layout.setContentsMargins(t.PANEL_INSET, t.PANEL_INSET, t.PANEL_INSET, t.PANEL_INSET)
        controls_layout.setSpacing(t.LABEL_GAP)
        controls_layout.addWidget(label("Папки поставки", "sectionTitle"))
        group_actions = QHBoxLayout()
        self.load_button = button("Загрузить", "secondaryButton")
        load_menu = QMenu(self.load_button)
        load_menu.addAction("Файлы", self.choose_files)
        load_menu.addAction("Папку", self.choose_folder)
        self.load_button.setMenu(load_menu)
        group_actions.addWidget(self.load_button, 1)
        self.remove_group_button = button("Удалить", "ghostButton")
        self.remove_group_button.setToolTip("Удалить выделенную папку")
        self.remove_group_button.clicked.connect(self.remove_current_group)
        group_actions.addWidget(self.remove_group_button)
        controls_layout.addLayout(group_actions)
        self.group_list = QListWidget()
        self.group_list.setObjectName("mugGroupList")
        self.group_list.setAccessibleName("Папки поставки")
        self.group_list.setMinimumHeight(t.MUG_LIST_MINIMUM)
        self.group_list.currentItemChanged.connect(self._group_selected)
        controls_layout.addWidget(self.group_list, 1)
        controls_layout.addWidget(label("ПРИНТЫ В ПАПКЕ", "eyebrow"))
        self.print_list = QListWidget()
        self.print_list.setObjectName("mugPrintList")
        self.print_list.setAccessibleName("Принты в папке")
        self.print_list.setMinimumHeight(t.MUG_LIST_MINIMUM)
        self.print_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.print_list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.print_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        controls_layout.addWidget(self.print_list, 1)
        controls_layout.addWidget(label("ИТОГОВОЕ ИМЯ", "eyebrow"))
        self.base_name = QLineEdit("Автораскладка")
        self.base_name.setAccessibleName("Итоговое имя")
        self.base_name.setAccessibleName("Итоговое имя")
        self.base_name.setPlaceholderText("Автораскладка")
        self.base_name.textChanged.connect(self._base_name_changed)
        controls_layout.addWidget(self.base_name)
        controls_layout.addWidget(label("ПАПКА РЕЗУЛЬТАТА", "eyebrow"))
        output_row = QHBoxLayout()
        self.output_path = QLineEdit()
        self.output_path.setAccessibleName("Папка результата")
        self.output_path.setAccessibleName("Папка результата")
        self.output_path.setReadOnly(True)
        self.output_path.setPlaceholderText("Выберите папку")
        self.output_path.setText(self.preferences.output_path)
        output_row.addWidget(self.output_path, 1)
        self.choose_output_button = equip_icon(button("", "compactButton"), "more", "Выбрать папку результата", icon_only=True)
        self.choose_output_button.clicked.connect(self.choose_output)
        output_row.addWidget(self.choose_output_button)
        controls_layout.addLayout(output_row)
        self.export_format = QComboBox()
        self.export_format.setAccessibleName("Формат экспорта")
        self.export_format.addItems(self.OUTPUT_FORMATS)
        self.export_format.setCurrentText(getattr(self.preferences, "output_format", "PNG"))
        self.export_button = button(f"Экспортировать {self.export_format.currentText()}", "primaryButton")
        self.export_button.setEnabled(False)
        self.export_button.clicked.connect(self.export)
        if len(self.OUTPUT_FORMATS) > 1:
            export_row = QHBoxLayout()
            export_row.addWidget(self.export_format)
            export_row.addWidget(self.export_button, 1)
            controls_layout.addLayout(export_row)
            self.export_format.currentTextChanged.connect(self._format_changed)
        else:
            self.export_format.setParent(self)
            self.export_format.hide()
            controls_layout.addWidget(self.export_button)
        self.confirm_workflow_button = button("Подтвердить и продолжить", "primaryButton")
        self.confirm_workflow_button.clicked.connect(self.confirm_workflow_export)
        self.confirm_workflow_button.hide()
        controls_layout.addWidget(self.confirm_workflow_button)
        self.open_export_button = button("Открыть экспорт", "secondaryButton")
        self.open_export_button.clicked.connect(self._open_workflow_export)
        self.open_export_button.hide()
        controls_layout.addWidget(self.open_export_button)
        body.addWidget(controls)

        self.preview_panel = QFrame()
        self.preview_panel.setObjectName("panel")
        self.preview_panel.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        preview_layout = QVBoxLayout(self.preview_panel)
        preview_layout.setContentsMargins(t.PANEL_INSET, t.PANEL_INSET, t.PANEL_INSET, t.PANEL_INSET)
        preview_layout.setSpacing(t.ITEM_GAP)
        preview_header = QHBoxLayout()
        preview_header.addWidget(label("Холст", "sectionTitle"))
        recalculate = button("Пересчитать")
        recalculate.clicked.connect(self.recalculate_current_group)
        preview_header.addWidget(recalculate)
        preview_header.addStretch()
        self.rotation_buttons = []
        rotations = ((-90, "mug-rotate-left", "Повернуть на 90° влево"),
                     (90, "mug-rotate-right", "Повернуть на 90° вправо"))
        for angle, icon, title in rotations if self.EDITABLE else ():
            rotate = equip_icon(button("", "compactButton"), icon, title, icon_only=True)
            rotate.setEnabled(False)
            rotate.clicked.connect(lambda _checked=False, delta=angle: self.canvas.rotate_selection(delta))
            self.rotation_buttons.append(rotate)
            preview_header.addWidget(rotate)
        self.single_view_button = button("", "compactButton")
        self.single_view_button.setCheckable(True)
        self.single_view_button.setChecked(True)
        equip_icon(self.single_view_button, "mug-view-single", "По одной", icon_only=True)
        self.single_view_button.clicked.connect(lambda: self.set_preview_mode("single"))
        preview_header.addWidget(self.single_view_button)
        self.tiles_view_button = button("", "compactButton")
        self.tiles_view_button.setCheckable(True)
        equip_icon(self.tiles_view_button, "mug-view-tiles", "Плитки", icon_only=True)
        self.tiles_view_button.clicked.connect(lambda: self.set_preview_mode("tiles"))
        preview_header.addWidget(self.tiles_view_button)
        self.preview_mode_buttons = QButtonGroup(self)
        self.preview_mode_buttons.setExclusive(True)
        self.preview_mode_buttons.addButton(self.single_view_button)
        self.preview_mode_buttons.addButton(self.tiles_view_button)
        self.previous_button = equip_icon(button("", "compactButton"), "chevron-left", "Предыдущий лист", icon_only=True)
        self.previous_button.clicked.connect(lambda: self.change_sheet(-1))
        preview_header.addWidget(self.previous_button)
        self.sheet_label = label("Нет листов", "muted")
        self.sheet_label.setWordWrap(False)
        preview_header.addWidget(self.sheet_label)
        self.next_button = equip_icon(button("", "compactButton"), "chevron-right", "Следующий лист", icon_only=True)
        self.next_button.clicked.connect(lambda: self.change_sheet(1))
        preview_header.addWidget(self.next_button)
        preview_layout.addLayout(preview_header)
        self.canvas = self.CANVAS()
        self.print_hover = LayoutHover(self)
        if self.EDITABLE:
            self.canvas.remove_requested.connect(self.remove_path_from_current_group)
            self.canvas.solo_requested.connect(self.move_path_to_separate_sheet)
            self.canvas.pose_requested.connect(self.commit_pose)
            self.canvas.selection_changed.connect(self._canvas_selection_changed)
        self.canvas.active_changed.connect(self._canvas_sheet_selected)
        preview_layout.addWidget(self.canvas, 1)
        self.status = label(self.IDLE_MESSAGE, "muted")
        self.canvas.feedback.connect(self._canvas_feedback)
        preview_layout.addWidget(self.status)
        body.addWidget(self.preview_panel, 1)
        root.addLayout(body, 1)

        self.canvas_settings = self.SETTINGS(self.preset_store, self, preferences=self.preferences)
        self.canvas_settings.confirm_repack = lambda: self._confirm_repack(self.groups)
        self.canvas_settings.settings_changed.connect(self._canvas_settings_changed)
        self.preset_combo = self.canvas_settings.preset_combo
        self.preset_detail = self.canvas_settings.preset_detail
        self.margin_fields = self.canvas_settings.margin_fields
        self.add_preset_button = self.canvas_settings.add_preset_button
        self.edit_preset_button = self.canvas_settings.edit_preset_button
        self.delete_preset_button = self.canvas_settings.delete_preset_button
        if self.EDITABLE:
            self.undo_shortcut = QShortcut(QKeySequence("Ctrl+Z"), self)
            self.undo_shortcut.activated.connect(self.undo_print_edit)
            self.redo_shortcut = QShortcut(QKeySequence("Ctrl+Shift+Z"), self)
            self.redo_shortcut.activated.connect(self.redo_print_edit)
        self.previous_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Left), self.preview_panel)
        self.previous_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.previous_shortcut.activated.connect(lambda: self.change_sheet(-1))
        self.next_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Right), self.preview_panel)
        self.next_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.next_shortcut.activated.connect(lambda: self.change_sheet(1))
        if self.current_preset() and self.current_preset().key != self.preferences.preset_key:
            self._save_preferences()
        self._accepted_canvas_settings = (self.current_preset(), self.current_margins(), self.current_gap_mm())
        self._update_preview()

    def refresh_workflow_jobs(self) -> None:
        if not self.workflow:
            return
        selected = self.current_group().key if self.current_group() else ""
        jobs = self.workflow.directions_for(self.WORKFLOW_STAGE)
        # A previously opened supply can return with resized source prints.
        wanted = {f"workflow:{job.job_id}:{run.key}": str(Path(run.files[0]).parent) for job, run in jobs}
        self.groups[:] = [group for group in self.groups if not group.workflow_id or wanted.get(group.key) == group.root_path]
        existing = {group.key for group in self.groups}
        for job, run in jobs:
            key = f"workflow:{job.job_id}:{run.key}"
            if key in existing:
                continue
            candidates = list(map(Path, run.files))
            supported = [path for path in candidates if path.suffix.casefold() in self.EXTENSIONS]
            unsupported = tuple(str(path) for path in candidates if path.suffix.casefold() not in self.EXTENSIONS)
            try:
                export_path = str(self.workflow.tool_directory(job, run, self.WORKFLOW_STAGE))
            except (OSError, ValueError):
                export_path = ""
            base_name = job.destination_folder_name
            if not base_name:
                source = Path(job.print_folder).name if job.print_folder else job.file_name
                base_name = self._suggest_export_name(
                    source, pdf=not job.print_folder and not job.articles_state.get("trigu_number"),
                )
            group = MugLayoutGroup(
                key=key,
                title=f"{job.file_name} · {run.name}",
                root_path=str(candidates[0].parent),
                base_name=base_name,
                workflow_id=job.job_id,
                source_node=run.key,
                export_path=export_path,
                unsupported_paths=unsupported,
                photo_urls=layout_photo_urls(job, run),
            )
            self.groups.append(group)
            self._add_files_to_group(group, supported)
            if group.paths:
                self.schedule_layout(group.key, invalidate=False)
        self._refresh_group_list(selected)

    def select_direction(self, job_id, key):
        self._refresh_group_list(f"workflow:{job_id}:{key}")

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh_workflow_jobs()

    def current_preset(self) -> CanvasPreset | None:
        return self.canvas_settings.current_preset()

    def reload_presets(self, selected_key: str = "") -> None:
        self.canvas_settings.reload_presets(selected_key)
        self._canvas_settings_changed()

    def _preset_changed(self, _index: int = -1) -> None:
        self.canvas_settings._preset_changed(_index)

    def current_margins(self) -> CanvasMargins:
        return self.canvas_settings.current_margins()

    def current_gap_mm(self) -> float:
        return self.canvas_settings.current_gap_mm()

    def _format_changed(self, value):
        self.export_button.setText(f"Экспортировать {value}")
        self._save_preferences()

    def _save_preferences(self) -> None:
        preset = self.current_preset()
        routed = self.current_group() and self.current_group().workflow_id
        self.preferences = MugLayoutPreferences(
            preset.key if preset else "a4-portrait",
            self.current_gap_mm(),
            self.current_margins(),
            self.preferences.output_path if routed else self.output_path.text(),
        )
        self.preferences_store.save(self.preferences)

    def _canvas_settings_changed(self) -> None:
        settings = self.current_preset(), self.current_margins(), self.current_gap_mm()
        if settings == self._accepted_canvas_settings:
            self._save_preferences()
            return
        if not self.canvas_settings.repack_confirmed and not self._confirm_repack(self.groups):
            self.canvas_settings.restore_selection(*self._accepted_canvas_settings)
            return
        self._accepted_canvas_settings = settings
        self._save_preferences()
        self.schedule_layout()

    def _margins_changed(self, _value: float) -> None:
        self._canvas_settings_changed()

    def _confirm_repack(self, groups) -> bool:
        if not any(group.manually_edited for group in groups):
            return True
        with operation("UI", "Решение о сбросе позиций на холсте") as decision:
            accepted = QMessageBox.question(
                self, "Пересчёт раскладки", "Пересчитать раскладку и сбросить ручные позиции?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            ) == QMessageBox.StandardButton.Yes
            decision["status"] = "accepted" if accepted else "cancelled"
            return accepted

    def recalculate_current_group(self):
        group = self.current_group()
        if group and self._confirm_repack((group,)):
            self.schedule_layout(group.key)

    def show_canvas_settings(self) -> None:
        self.canvas_settings.show()
        self.canvas_settings.raise_()
        self.canvas_settings.activateWindow()

    def choose_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Выберите принты", "", self.FILE_FILTER)
        self.add_paths(paths)

    def choose_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Выберите папку с принтами")
        if path:
            self.add_paths([path])

    def _suggest_export_name(self, name: str, *, pdf: bool = False) -> str:
        corrections = self.workflow.repository.folder_word_corrections() if self.workflow else {}
        return suggested_name(name, pdf=pdf, corrections=corrections)

    def add_paths(self, paths) -> int:
        with operation("MUG" if self.EDITABLE else "PRINT", "Импорт принтов") as diagnostic:
            added = 0
            select_key = ""
            imports = {}
            for raw_path in paths:
                path = Path(raw_path)
                if path.is_dir():
                    try:
                        root = str(path.resolve())
                    except OSError:
                        root = str(path.absolute())
                    key = f"folder:{root.casefold()}"
                    group = self._group(key)
                    if group is None:
                        group = MugLayoutGroup(
                            key, path.name or root, root,
                            base_name=self._suggest_export_name(path.name or Path(root).name),
                        )
                        self.groups.append(group)
                    try:
                        candidates = sorted(
                            (item for item in path.rglob("*") if item.is_file() and item.suffix.casefold() in self.EXTENSIONS),
                            key=lambda item: str(item).casefold(),
                        )
                    except OSError:
                        candidates = []
                    imports.setdefault(group.key, []).extend(candidates)
                    select_key = key
                elif path.is_file() and path.suffix.casefold() in self.EXTENSIONS:
                    group = self._group(self.LOOSE_GROUP_KEY)
                    if group is None:
                        group = MugLayoutGroup(self.LOOSE_GROUP_KEY, "Отдельные файлы")
                        self.groups.append(group)
                    imports.setdefault(group.key, []).append(path)
                    select_key = self.LOOSE_GROUP_KEY
            changed_keys = []
            for key, candidates in imports.items():
                group = self._group(key)
                count = self._add_files_to_group(group, candidates)
                if count:
                    added += count
                    group.undo_stack.clear()
                    group.redo_stack.clear()
                    changed_keys.append(key)
            self._refresh_group_list(select_key)
            for key in dict.fromkeys(changed_keys):
                self.schedule_layout(key)
            if changed_keys:
                self._refresh_group_list(select_key)
            diagnostic.update(added=added, groups=len(changed_keys))
            return added

    def _add_files_to_group(self, group: MugLayoutGroup, candidates) -> int:
        existing = {path.casefold() for path in group.paths}
        additions = []
        for path in candidates:
            try:
                resolved = str(path.resolve())
            except OSError:
                resolved = str(path.absolute())
            key = resolved.casefold()
            if key in existing:
                continue
            existing.add(key)
            additions.append(resolved)
        if additions and self._confirm_repack((group,)):
            group.paths.extend(additions)
            return len(additions)
        return 0

    def _group(self, key: str) -> MugLayoutGroup | None:
        return next((group for group in self.groups if group.key == key), None)

    def current_group(self) -> MugLayoutGroup | None:
        item = self.group_list.currentItem()
        return self._group(item.data(Qt.ItemDataRole.UserRole)) if item else None

    @property
    def result(self) -> LayoutResult | None:
        group = self.current_group()
        return group.result if group else None

    @property
    def paths(self) -> list[str]:
        group = self.current_group()
        return list(group.paths) if group else []

    def _refresh_group_list(self, selected_key: str = "") -> None:
        selected_key = selected_key or (self.current_group().key if self.current_group() else "")
        self.group_list.blockSignals(True)
        self.group_list.clear()
        selected_row = 0
        for row, group in enumerate(self.groups):
            sheets = len(group.result.sheets) if group.result else 0
            errors = len(group.result.errors) if group.result else 0
            state = "расчёт…" if group.calculating else f"принтов: {group.print_count} · листов: {sheets}"
            if errors:
                state += f" · ошибок: {errors}"
            if group.workflow_id:
                state = f"задание конвейера · {state}"
            if group.unsupported_paths:
                state += f" · неподдерживаемых: {len(group.unsupported_paths)}"
            item = StatusListItem(f"{group.title}\n{state}")
            item.setData(Qt.ItemDataRole.UserRole, group.key)
            item.setToolTip(group.root_path or "Файлы, выбранные отдельно")
            if errors:
                item.tone = "DANGER"
            self.group_list.addItem(item)
            if group.key == selected_key:
                selected_row = row
        if self.groups:
            self.group_list.setCurrentRow(selected_row)
        self.group_list.blockSignals(False)
        self._group_selected(self.group_list.currentItem(), None)

    def _group_selected(self, current, _previous) -> None:
        group = self._group(current.data(Qt.ItemDataRole.UserRole)) if current else None
        self.print_hover.dismiss()
        self.print_hover.photos.retain_routes({(group.workflow_id, group.source_node)} if group else set())
        self.remove_group_button.setEnabled(group is not None and not group.workflow_id)
        self.print_list.clear()
        self.base_name.blockSignals(True)
        self.base_name.setText(group.base_name if group else "Автораскладка")
        self.base_name.setEnabled(group is not None)
        self.base_name.blockSignals(False)
        if group:
            errors = {}
            for issue in group.result.errors if group.result else ():
                errors.setdefault(issue.path, []).append(issue.error)
            counts = getattr(group.result, "page_counts", {})
            for path in group.paths:
                error = " · ".join(errors.get(path, ()))
                suffix = " · отдельно" if path in group.forced_solo_paths else ""
                if counts.get(path, 1) > 1:
                    suffix += f" · страниц: {counts[path]}"
                item = StatusListItem(f"⚠ {Path(path).name}{suffix} · {error}" if error else f"{Path(path).name}{suffix}")
                item.setData(Qt.ItemDataRole.UserRole, path)
                item.setToolTip(f"{path}\n{error}" if error else path)
                if error:
                    item.tone = "DANGER"
                self.print_list.addItem(item)
        self._update_preview()
        self._update_summary_and_export()
        self._update_workflow_controls()

    def _update_workflow_controls(self) -> None:
        group = self.current_group()
        workflow_group = bool(group and group.workflow_id)
        self.confirm_workflow_button.setVisible(workflow_group)
        run = self._workflow_run(group) if workflow_group else None
        exported = bool(run and self.workflow.outputs_ready(run))
        self.confirm_workflow_button.setEnabled(exported)
        self.open_export_button.setVisible(exported)
        self.choose_output_button.setEnabled(not workflow_group)
        set_ui(self.export_button, role="secondary" if exported else "primary")
        set_ui(self.confirm_workflow_button, role="primary" if exported else "secondary")
        self.output_path.setText(group.export_path if workflow_group else self.preferences.output_path)
        self.output_path.setToolTip(group.root_path if workflow_group else "")
        if workflow_group and group.unsupported_paths:
            files = ", ".join(Path(path).name for path in group.unsupported_paths)
            self.status.setText(f"Неподдерживаемые файлы: {files}")

    def _workflow_run(self, group):
        job = self.workflow.repository.get_job(group.workflow_id)
        return next((run for run in job.direction_runs
                     if run.key == group.source_node and run.stage == self.WORKFLOW_STAGE), None) if job else None

    def _open_workflow_export(self):
        group = self.current_group()
        run = self._workflow_run(group) if group and group.workflow_id else None
        if run and self.workflow.outputs_ready(run):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(next(iter(run.tool_outputs))).parent)))

    def _invalidate_workflow_export(self, group):
        if group.workflow_id:
            self.workflow.clear_tool_outputs(group.workflow_id, group.source_node, self.WORKFLOW_STAGE)

    def remove_selected_files(self) -> None:
        group = self.current_group()
        if not group or group.workflow_id:
            return
        selected = {item.data(Qt.ItemDataRole.UserRole) for item in self.print_list.selectedItems()}
        if not selected:
            return
        entries = tuple((index, path, path in group.forced_solo_paths) for index, path in enumerate(group.paths) if path in selected)
        self._apply_remove_edit(group, MugLayoutEdit("remove", entries), record=True)

    def remove_path_from_current_group(self, path: str) -> None:
        group = self.current_group()
        if not group or group.workflow_id or path not in group.paths:
            return
        entry = (group.paths.index(path), path, path in group.forced_solo_paths)
        self._apply_remove_edit(group, MugLayoutEdit("remove", (entry,)), record=True)

    def move_path_to_separate_sheet(self, path: str) -> None:
        group = self.current_group()
        if not group or path not in group.paths or path in group.forced_solo_paths:
            return
        edit = MugLayoutEdit("solo", ((group.paths.index(path), path, False),))
        if group.result is not None:
            for sheet in group.result.sheets:
                placement = next((item for item in sheet.placements if item.item.path == path), None)
                if placement is None:
                    continue
                result = group.result
                remaining = tuple(item for item in sheet.placements if item.item.path != path)
                sheets = tuple(
                    candidate if candidate is not sheet else LayoutSheet(remaining)
                    for candidate in result.sheets
                )
                updated = replace(result, sheets=tuple(value for value in sheets if value.placements)
                                  + (LayoutSheet((placement,)),))
                edit = replace(edit, before=result, after=updated, previously_edited=group.manually_edited)
                break
        group.forced_solo_paths.add(path)
        self._record_print_edit(group, edit)
        if edit.after is None:
            if group.result is None:
                self.schedule_layout(group.key)
        else:
            self._set_edited_result(group, edit.after, True, path)

    def _record_print_edit(self, group: MugLayoutGroup, edit: MugLayoutEdit) -> None:
        group.undo_stack.append(edit)
        group.redo_stack.clear()

    def _apply_remove_edit(self, group: MugLayoutGroup, edit: MugLayoutEdit, *, record: bool) -> None:
        removed = {path for _index, path, _forced in edit.entries}
        if group.result is not None:
            result = group.result
            sheets = tuple(LayoutSheet(tuple(item for item in sheet.placements if item.item.path not in removed))
                           for sheet in result.sheets)
            updated = replace(result, sheets=tuple(sheet for sheet in sheets if sheet.placements),
                              errors=tuple(item for item in result.errors if item.path not in removed))
            edit = replace(edit, before=result, after=updated, previously_edited=group.manually_edited)
        group.paths = [path for path in group.paths if path not in removed]
        group.forced_solo_paths.difference_update(removed)
        if record:
            self._record_print_edit(group, edit)
        if edit.after is None:
            self.schedule_layout(group.key)
        else:
            self._set_edited_result(group, edit.after, True)

    def commit_pose(self, source, target, placement):
        group = self.current_group()
        if not group or not group.result or group.calculating:
            return
        result = group.result
        try:
            updated = move_placement(result, source, target, placement)
        except ValueError as error:
            log_event("MUG", "Позиция принта отклонена", level="WARNING", error=error, generation=group.generation)
            self._canvas_feedback(str(error))
            return
        if updated == result:
            return
        solo_after = group.forced_solo_paths.intersection(
            sheet.placements[0].item.path for sheet in updated.sheets if len(sheet.placements) == 1
        )
        self._record_print_edit(group, MugLayoutEdit(
            "pose", (), result, updated, group.manually_edited,
            frozenset(group.forced_solo_paths), frozenset(solo_after),
        ))
        group.forced_solo_paths = solo_after
        log_event("MUG", "Изменена позиция принта", group=group.key, generation=group.generation,
                  file=Path(placement.item.path).name)
        self._set_edited_result(group, updated, True, placement.item.path)

    def _set_edited_result(self, group, result, manually_edited, path=None):
        self._invalidate_workflow_export(group)
        if group.workflow_id:
            self._generation_counter += 1
            group.generation = self._generation_counter
        group.result = result
        group.manually_edited = manually_edited
        if path:
            group.preview_index = next(i for i, sheet in enumerate(result.sheets)
                                       if any(item.item.path == path for item in sheet.placements))
        self.canvas_select_path = path
        try:
            self._refresh_group_list(group.key)
        finally:
            self.canvas_select_path = None
        self._canvas_feedback("")
        self._update_summary_and_export()

    def undo_print_edit(self) -> None:
        focus = QApplication.focusWidget()
        if isinstance(focus, QLineEdit) and not focus.isReadOnly():
            focus.undo()
            return
        group = self.current_group()
        if not group or not group.undo_stack:
            return
        edit = group.undo_stack.pop()
        if edit.kind == "remove":
            for index, path, was_forced in sorted(edit.entries):
                if path not in group.paths:
                    group.paths.insert(min(index, len(group.paths)), path)
                if was_forced:
                    group.forced_solo_paths.add(path)
        elif edit.kind == "solo":
            for _index, path, was_forced in edit.entries:
                if was_forced:
                    group.forced_solo_paths.add(path)
                else:
                    group.forced_solo_paths.discard(path)
        elif edit.kind == "pose":
            group.forced_solo_paths = set(edit.solo_before)
        group.redo_stack.append(edit)
        if edit.before is not None:
            self._set_edited_result(group, edit.before, edit.previously_edited)
        else:
            self.schedule_layout(group.key)

    def redo_print_edit(self) -> None:
        focus = QApplication.focusWidget()
        if isinstance(focus, QLineEdit) and not focus.isReadOnly():
            focus.redo()
            return
        group = self.current_group()
        if not group or not group.redo_stack:
            return
        edit = group.redo_stack.pop()
        if edit.kind == "remove":
            removed = {path for _index, path, _forced in edit.entries}
            group.paths = [path for path in group.paths if path not in removed]
            group.forced_solo_paths.difference_update(removed)
        elif edit.kind == "solo":
            group.forced_solo_paths.update(path for _index, path, _forced in edit.entries if path in group.paths)
        elif edit.kind == "pose":
            group.forced_solo_paths = set(edit.solo_after)
        group.undo_stack.append(edit)
        if edit.after is not None:
            self._set_edited_result(group, edit.after, True)
        else:
            self.schedule_layout(group.key)

    def remove_current_group(self) -> None:
        group = self.current_group()
        if not group or group.workflow_id:
            return
        self.groups = [value for value in self.groups if value.key != group.key]
        self._refresh_group_list()
        self._update_summary_and_export()

    def clear(self) -> None:
        self.groups[:] = [group for group in self.groups if group.workflow_id]
        self._refresh_group_list()
        self._update_preview()
        self._update_summary_and_export()

    def schedule_layout(self, group_key: str = "", *, invalidate=True) -> None:
        targets = [self._group(group_key)] if group_key else list(self.groups)
        for group in (value for value in targets if value is not None):
            if invalidate:
                self._invalidate_workflow_export(group)
            if any(edit.before is not None for edit in (*group.undo_stack, *group.redo_stack)):
                group.undo_stack.clear()
                group.redo_stack.clear()
            group.manually_edited = False
            self._generation_counter += 1
            group.generation = self._generation_counter
            group.result = None
            group.calculating = bool(group.paths and self.current_preset())
            if not group.paths or not self.current_preset():
                group.calculating = False
                continue
            generation = group.generation
            QTimer.singleShot(120, lambda key=group.key, value=generation: self._start_layout(key, value))
        self.status.setText("Анализ прозрачности и подбор комбинаций…" if any(group.calculating for group in self.groups) else self.IDLE_MESSAGE)
        self._refresh_group_list(group_key)
        self._update_summary_and_export()

    def _layout_worker(self, group):
        return MugLayoutWorker(
            group.key, group.generation, list(group.paths), self.current_preset(), self.current_margins(),
            self.current_gap_mm(), group.forced_solo_paths,
        )

    def _start_layout(self, group_key: str, generation: int) -> None:
        group = self._group(group_key)
        if not group or generation != group.generation or not group.paths or not self.current_preset():
            return
        worker = self._layout_worker(group)
        worker.signals.finished.connect(self._layout_finished)
        worker.signals.failed.connect(self._layout_failed)
        self._workers.append(worker)
        self.thread_pool.start(worker)

    def _layout_finished(self, group_key: str, generation: int, result) -> None:
        self._workers = [worker for worker in self._workers if not (getattr(worker, "group_key", None) == group_key and getattr(worker, "generation", None) == generation)]
        group = self._group(group_key)
        if not group or generation != group.generation:
            return
        group.result = result
        group.calculating = False
        if result is None:
            return
        group.preview_index = min(group.preview_index, max(0, len(result.sheets) - 1))
        self.status.setText("Экспорт заблокирован · исправьте отмеченные файлы" if result.errors else "Раскладка готова · рамки и поля не экспортируются")
        self._refresh_group_list(group.key if self.current_group() and self.current_group().key == group.key else "")
        self._update_summary_and_export()

    def _layout_failed(self, group_key: str, generation: int, error: str) -> None:
        self._workers = [worker for worker in self._workers if not (getattr(worker, "group_key", None) == group_key and getattr(worker, "generation", None) == generation)]
        group = self._group(group_key)
        if not group or generation != group.generation:
            return
        group.calculating = False
        set_ui(self.summary, tone="danger")
        self.summary.setText("Ошибка расчёта")
        self.status.setText(error)
        self.export_button.setEnabled(False)

    def _update_preview(self):
        group = self.current_group()
        self.canvas.allow_remove = not (group and group.workflow_id)
        result = group.result if group else None
        count = len(result.sheets) if result else 0
        message = "Добавьте папки или отдельные принты"
        if group:
            message = ("Расчёт раскладки…" if group.calculating else
                       "Исправьте ошибки отмеченных файлов" if result and result.errors else
                       "В папке нет принтов для раскладки")
            group.preview_index = max(0, min(group.preview_index, count - 1))
        self.canvas.set_result(
            result, (group.key, group.generation) if group else None,
            group.preview_index if group else 0, group.forced_solo_paths if group else (),
            message, getattr(self, "canvas_select_path", None),
        )
        self._update_sheet_controls(group, count)

    def _update_sheet_controls(self, group, count):
        index = group.preview_index if group else 0
        self.sheet_label.setText(f"Лист {index + 1} из {count}" if count else "Нет листов")
        self.previous_button.setEnabled(index > 0)
        self.next_button.setEnabled(index + 1 < count)

    def _canvas_sheet_selected(self, index):
        group = self.current_group()
        if group and group.result:
            group.preview_index = index
            self.canvas._set_active(index)
            self._update_sheet_controls(group, len(group.result.sheets))

    def _canvas_selection_changed(self, selected):
        for control in self.rotation_buttons:
            control.setEnabled(selected)

    def _canvas_feedback(self, message):
        group = self.current_group()
        if not message and group and group.result:
            message = ("Экспорт заблокирован · исправьте отмеченные файлы" if group.result.errors else
                       "Перетащите принт или воспользуйтесь кнопками поворота")
        self.status.setText(message)

    def change_sheet(self, offset: int) -> None:
        group = self.current_group()
        if not group or not group.result or not group.result.sheets:
            return
        index = max(0, min(group.preview_index + offset, len(group.result.sheets) - 1))
        self._canvas_sheet_selected(index)
        self.canvas.focus_sheet(index, "single")

    def set_preview_mode(self, mode: str) -> None:
        self.preview_mode = mode if mode in {"single", "tiles"} else "single"
        self.single_view_button.setChecked(self.preview_mode == "single")
        self.tiles_view_button.setChecked(self.preview_mode == "tiles")
        group = self.current_group()
        self.canvas.focus_sheet(group.preview_index if group else 0, self.preview_mode)

    def _base_name_changed(self, value: str) -> None:
        group = self.current_group()
        if group:
            if value != group.base_name:
                self._invalidate_workflow_export(group)
            group.base_name = value
            try:
                validate_output_basename(value)
            except ValueError as error:
                self.status.setText(str(error))
            else:
                if group.result:
                    self.status.setText("Экспорт заблокирован · исправьте отмеченные файлы" if group.result.errors else "Раскладка готова · рамки и поля не экспортируются")
        self._update_summary_and_export()
        self._update_workflow_controls()

    def _valid_base_names(self) -> bool:
        try:
            for group in self.groups:
                if group.paths and not group.workflow_id:
                    validate_output_basename(group.base_name)
        except ValueError:
            return False
        return True

    def _update_summary_and_export(self) -> None:
        total_prints = sum(group.print_count for group in self.groups)
        total_sheets = sum(len(group.result.sheets) for group in self.groups if group.result)
        total_errors = sum(len(group.result.errors) for group in self.groups if group.result)
        calculating = any(group.calculating for group in self.groups if not group.workflow_id)
        set_ui(self.summary, tone="danger" if total_errors else "success" if total_sheets else "info")
        self.summary.setVisible(bool(self.groups))
        set_ui(self.load_button, role="secondary" if self.groups else "primary")
        self.summary.setText(f"Папок: {len(self.groups)} · листов: {total_sheets} · принтов: {total_prints}")
        ready_groups = [group for group in self.groups if group.paths and not group.workflow_id]
        ready = bool(ready_groups) and not calculating and all(
            group.result and group.result.sheets and not group.result.errors and not group.unsupported_paths
            for group in ready_groups
        ) and self._valid_base_names()
        current = self.current_group()
        if current and current.workflow_id:
            try:
                validate_output_basename(current.base_name)
                current_name_valid = True
            except ValueError:
                current_name_valid = False
            ready = bool(
                current.paths and current.result and current.result.sheets and current_name_valid
                and not current.result.errors and not current.unsupported_paths and not current.calculating
            )
        self.export_button.setEnabled(ready and not any(isinstance(worker, MugExportWorker) for worker in self._workers))
        if total_errors:
            self.summary.setText(f"Ошибок: {total_errors} · папок: {len(self.groups)}")

    def create_preset(self) -> None:
        self.canvas_settings.create_preset()

    def edit_preset(self) -> None:
        self.canvas_settings.edit_preset()

    def delete_preset(self) -> None:
        self.canvas_settings.delete_preset()

    def choose_output(self) -> None:
        group = self.current_group()
        if group and group.workflow_id:
            return
        selected = QFileDialog.getExistingDirectory(self, "Выберите папку результата", self.output_path.text())
        if selected:
            self.output_path.setText(selected)
            self._save_preferences()

    def _export_worker(self, tasks):
        return MugExportWorker(tasks)

    def _standalone_export_directories(self, groups):
        if not self.output_path.text():
            self.choose_output()
        if not self.output_path.text():
            return []
        return [Path(self.output_path.text()) / folder for folder in self._export_folder_names(groups)]

    def _workflow_export_directory(self, job, run):
        return self.workflow.tool_directory(job, run, self.WORKFLOW_STAGE) / uuid4().hex

    def _export_filenames(self, result, base_name, output_format):
        return [f"{base_name}_{index:03d}.{output_format.lower()}" for index in range(1, len(result.sheets) + 1)]

    def export(self) -> None:
        with operation("UI", "Запуск экспорта автораскладки") as diagnostic:
            if any(isinstance(worker, MugExportWorker) for worker in self._workers):
                return
            current = self.current_group()
            routed = bool(current and current.workflow_id)
            candidates = [current] if routed else [group for group in self.groups if not group.workflow_id]
            ready_groups = [
                group for group in candidates
                if group and group.paths and group.result and group.result.sheets
                and not group.result.errors and not group.unsupported_paths
            ]
            if not ready_groups or len(ready_groups) != len([group for group in candidates if group and group.paths]):
                diagnostic.update(status="blocked", reason="groups_not_ready")
                return
            context = None
            if routed:
                try:
                    run = self._workflow_run(current)
                    if not run:
                        raise ValueError("Направление уже перешло на другой этап")
                    job = self.workflow.repository.get_job(current.workflow_id)
                    validate_output_basename(current.base_name)
                    directories = [self._workflow_export_directory(job, run)]
                except (OSError, ValueError) as error:
                    QMessageBox.warning(self, "Экспорт", str(error))
                    return
                context = (current.key, current.generation, current.base_name)
            else:
                try:
                    directories = self._standalone_export_directories(ready_groups)
                except (OSError, ValueError) as error:
                    QMessageBox.warning(self, "Экспорт", str(error))
                    return
                if not directories:
                    return
            output_format = self.export_format.currentText()
            tasks = []
            targets = []
            for group, target_directory in zip(ready_groups, directories, strict=True):
                base_name = validate_output_basename(group.base_name)
                tasks.append((group.result, str(target_directory), base_name))
                filenames = self._export_filenames(group.result, base_name, output_format)
                targets.extend(target_directory / filename for filename in filenames)
            source_keys = {str(Path(path).resolve()).casefold() for group in self.groups for path in group.paths}
            if len({str(path.resolve()).casefold() for path in targets}) != len(targets):
                QMessageBox.warning(self, "Экспорт", "Совпадают имена выходных файлов. Измените итоговые имена.")
                return
            if any(str(path.resolve()).casefold() in source_keys for path in targets):
                QMessageBox.warning(self, "Экспорт", "Папка результата содержит один из исходных файлов под именем автораскладки.")
                return
            existing = [path for path in targets if path.exists()]
            if existing:
                with operation("UI", "Подтверждение замены файлов", files=len(existing)) as decision:
                    answer = QMessageBox.question(
                        self, "Замена файлов",
                        f"Будут заменены существующие файлы: {len(existing)}. Продолжить?",
                    )
                    decision["status"] = "accepted" if answer == QMessageBox.StandardButton.Yes else "cancelled"
                if answer != QMessageBox.StandardButton.Yes:
                    return
            if routed:
                try:
                    self._invalidate_workflow_export(current)
                except (OSError, ValueError) as error:
                    QMessageBox.warning(self, "Экспорт", str(error))
                    return
            self.export_button.setEnabled(False)
            self.export_format.setEnabled(False)
            self.export_button.setText(f"Экспорт {output_format}…")
            self.status.setText(f"Экспорт {output_format}…")
            worker = self._export_worker(tasks)
            self._export_context = context
            worker.signals.finished.connect(self._export_finished)
            worker.signals.failed.connect(self._export_failed)
            self._workers.append(worker)
            self._update_workflow_controls()
            self.thread_pool.start(worker)

    def exporting_direction(self, key) -> bool:
        return bool(self._export_context and self._export_context[0] == f"workflow:{key[0]}:{key[1]}")

    def _export_finished(self, outputs) -> None:
        context, self._export_context = self._export_context, None
        self._workers = [worker for worker in self._workers if not isinstance(worker, MugExportWorker)]
        self.export_format.setEnabled(True)
        self.export_button.setText(f"Экспортировать {self.export_format.currentText()}")
        self._update_summary_and_export()
        if context:
            key, generation, base_name = context
            group = self._group(key)
            if not group or (group.generation, group.base_name) != (generation, base_name):
                self.status.setText("Раскладка изменилась · экспортируйте заново")
                self._update_workflow_controls()
                return
            try:
                self.workflow.record_tool_outputs(
                    group.workflow_id, group.source_node, self.WORKFLOW_STAGE, outputs,
                )
            except (OSError, ValueError) as error:
                self._export_context = context
                self._export_failed(str(error))
                return
        self.status.setText(f"Экспорт завершён · файлов: {len(outputs)}")
        self._update_workflow_controls()
        QMessageBox.information(self, "Автораскладка", f"Сохранено файлов: {len(outputs)}")

    def confirm_workflow_export(self) -> None:
        group = self.current_group()
        if not self.workflow or not group or not group.workflow_id:
            return
        try:
            self.workflow.confirm_tool(group.workflow_id, group.source_node, self.WORKFLOW_STAGE)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Автораскладка", str(error))
            return
        self.refresh_workflow_jobs()

    def _export_failed(self, error: str) -> None:
        context, self._export_context = self._export_context, None
        if context:
            group = self._group(context[0])
            if group and (group.generation, group.base_name) == context[1:]:
                self.workflow.record_tool_error(
                    group.workflow_id, group.source_node, self.WORKFLOW_STAGE, ValueError(error),
                )
        self._workers = [worker for worker in self._workers if not isinstance(worker, MugExportWorker)]
        self.export_format.setEnabled(True)
        self.export_button.setText(f"Экспортировать {self.export_format.currentText()}")
        self._update_summary_and_export()
        self.status.setText("Ошибка экспорта")
        self._update_workflow_controls()
        QMessageBox.critical(self, "Автораскладка", error)

    def _export_folder_names(self, groups: list[MugLayoutGroup]) -> list[str]:
        counts = {}
        result = []
        for group in groups:
            base = re.sub(r'[\\/:*?"<>|]+', "_", group.title).strip(" .") or "Папка"
            key = base.casefold()
            counts[key] = counts.get(key, 0) + 1
            result.append(base if counts[key] == 1 else f"{base} ({counts[key]})")
        return result


class PrintLayoutPage(MugLayoutPage):
    TITLE = "Раскладка принтов"
    IDLE_MESSAGE = "PNG, TIFF, PDF, JPEG, WebP, BMP · 300 DPI"
    WORKFLOW_STAGE = WorkflowStage.PRINT_LAYOUT_REVIEW
    EXTENSIONS = PRINT_EXTENSIONS
    FILE_FILTER = "Принты (" + " ".join(f"*{ext} *{ext.upper()}" for ext in EXTENSIONS) + ")"
    CANVAS = PrintCanvas
    SETTINGS = PrintCanvasSettingsDialog
    EDITABLE = False
    OUTPUT_FORMATS = ("PNG", "TIFF", "PDF")

    def __init__(self, preset_store=None, parent=None, preferences_store=None, workflow=None):
        self._settings = None if workflow else load_workspace_settings()
        super().__init__(preset_store or MugLayoutPresetStore(APP_DIR / "print_layout_presets.json"),
                         parent, preferences_store or PrintPreferencesStore(), workflow)
        self.choose_output_button.hide()
        self.confirm_workflow_button.setText("Подтвердить раскладку")
        self.thread_pool = QThreadPool(self)
        self.thread_pool.setMaxThreadCount(1)
        self.print_list.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)
        self.remove_action = self.print_list.addAction("Убрать из списка")
        self.remove_action.setShortcut(QKeySequence.StandardKey.Delete)
        self.remove_action.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
        self.remove_action.triggered.connect(self.remove_selected_files)
        self._update_workflow_controls()

    def _working_root(self):
        return (self.workflow.settings if self.workflow else self._settings).working_root

    def _update_workflow_controls(self):
        super()._update_workflow_controls()
        group = self.current_group()
        self.remove_action.setEnabled(bool(group and not group.workflow_id))
        if not group or not group.workflow_id:
            self.output_path.setText(str(self._working_root() / PRINT_LAYOUT_FOLDER))
        self.output_path.setToolTip(self.output_path.text())

    def _standalone_export_directories(self, groups):
        return [print_layout_directory(self._working_root())] * len(groups)

    def _workflow_export_directory(self, job, run):
        return self.workflow.tool_directory(job, run, self.WORKFLOW_STAGE)

    def _format_changed(self, value):
        super()._format_changed(value)
        group = self.current_group()
        if group and group.workflow_id:
            self._invalidate_workflow_export(group)
            self._update_workflow_controls()

    def remove_selected_files(self):
        group = self.current_group()
        selected = {item.data(Qt.ItemDataRole.UserRole) for item in self.print_list.selectedItems()}
        if group and not group.workflow_id and selected:
            group.paths = [path for path in group.paths if path not in selected]
            self.schedule_layout(group.key)

    def _save_preferences(self):
        preset = self.current_preset()
        self.preferences = PrintPreferences(
            preset.key, self.current_gap_mm(), self.current_margins(), "",
            self.canvas_settings.max_width.value(), self.canvas_settings.max_height.value(),
            self.export_format.currentText(),
        )
        self.preferences_store.save(self.preferences)

    def _canvas_settings_changed(self):
        self._save_preferences()
        self.schedule_layout()

    def _layout_failed(self, group_key, generation, error):
        group = self._group(group_key)
        if group and generation == group.generation:
            group.result = LayoutResult(self.current_preset(), (), tuple(
                PrintItem(path, Path(path).name, error=error) for path in group.paths
            ))
            group.calculating = False
            self._refresh_group_list()
        super()._layout_failed(group_key, generation, error)

    def _layout_worker(self, group):
        return PrintLayoutWorker(group, self.current_preset(), self.preferences)

    def _export_filenames(self, result, base_name, output_format):
        return result.export_filenames(base_name, output_format)

    def _export_worker(self, tasks):
        from .print_layout_engine import export_layout as export_prints
        fmt = self.export_format.currentText()
        return MugExportWorker(tasks, fmt, partial(export_prints, output_format=fmt))

    def cancel_calculations(self, key=""):
        for worker in self._workers:
            if isinstance(worker, PrintLayoutWorker) and (not key or worker.group_key == key):
                worker.cancel.set()

    def schedule_layout(self, group_key="", *, invalidate=True):
        self.cancel_calculations(group_key)
        super().schedule_layout(group_key, invalidate=invalidate)

    def remove_current_group(self):
        if group := self.current_group():
            self.cancel_calculations(group.key)
        super().remove_current_group()

    def clear(self):
        self.cancel_calculations()
        super().clear()

    def _update_preview(self):
        super()._update_preview()
        group = self.current_group()
        if group and group.calculating:
            self.status.setText("Анализ прозрачности и подбор комбинаций…")
        elif group and group.result and group.result.errors:
            self.status.setText("Экспорт заблокирован · исправьте отмеченные файлы")
        elif group and group.result and group.result.sheets:
            self.status.setText("Раскладка готова · исходный размер · 300 DPI")
        else:
            self.status.setText(self.IDLE_MESSAGE)


class RoutePreviewDialog(DeliveryReviewDialog):
    def __init__(self, parent=None):
        super().__init__(DEMO_FINAL_RESULTS, parent)


class HistoryModel(QAbstractTableModel):
    headers = ("Поставка", "Магазин", "Маркетплейс", "Результат", "Завершено")

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []
        self.visible_rows = []
        self.query = ""

    def update_rows(self, rows, query):
        query = query.strip().casefold()
        if self.rows == rows and self.query == query:
            return
        self.beginResetModel()
        self.rows = rows
        self.query = query
        self.visible_rows = [row for row in rows if query in " ".join(row).casefold()] if query else rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.visible_rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.headers[section]

    def data(self, index, role):
        if index.isValid() and role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return self.visible_rows[index.row()][index.column()]


class HistoryPage(QWidget):
    def __init__(self, workflow: WorkflowCoordinator | None = None, parent=None):
        super().__init__(parent)
        self.workflow = workflow
        root = QVBoxLayout(self)
        inset(root, t.PAGE_INSET)
        root.setSpacing(t.ITEM_GAP)
        header = QHBoxLayout()
        header.addWidget(label("История", "pageTitle"), 1)
        self.search = SearchField("Найти в истории", self)
        self.search.setMinimumWidth(t.SEARCH_WIDTH)
        self.search.textChanged.connect(self._filter_rows)
        header.addWidget(self.search)
        root.addLayout(header)
        self.table = QTableView()
        self.model = HistoryModel(self.table)
        self.table.setModel(self.model)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setAccessibleName("История поставок")
        root.addWidget(self.table, 1)
        self.empty_message = EmptyState("history", "Завершённых поставок пока нет",
                                        "Здесь появятся результаты обработки и даты завершения.")
        root.addWidget(self.empty_message, 1)

    def refresh(self) -> None:
        jobs = self.workflow.repository.completed_jobs() if self.workflow else ()
        rows = []
        for job in jobs:
            result = "Завершено" if job.stage == WorkflowStage.COMPLETED else (job.error or "Ошибка")
            rows.append((job.file_name, job.store, job.marketplace, result, job.updated_at.replace("T", " ")[:16]))
        self._filter_rows(self.search.text(), rows)

    def _filter_rows(self, text, rows=None):
        self.model.update_rows(self.model.rows if rows is None else rows, text)
        self.table.setVisible(bool(self.model.visible_rows))
        self.empty_message.setVisible(not self.model.visible_rows)
        if self.model.rows:
            self.empty_message.title.setText("Совпадений нет")
            self.empty_message.hint.setText("Измените запрос или очистите поиск.")
        else:
            self.empty_message.title.setText("Завершённых поставок пока нет")
            self.empty_message.hint.setText("Здесь появятся результаты обработки и даты завершения.")

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()


class SettingsPage(QWidget):
    settings_changed = Signal(object)

    def __init__(self, workspace_settings: WorkspaceSettings | None = None, parent=None, *, workflow=None):
        super().__init__(parent)
        self.workspace_settings = workspace_settings or load_workspace_settings()
        self.workflow = workflow
        self.trigu_catalog = ()
        self._catalog = None
        self._catalog_key = None
        root = QVBoxLayout(self)
        root.setContentsMargins(t.PAGE_INSET, t.SECTION_GAP, t.PAGE_INSET, t.PAGE_INSET)
        root.setSpacing(t.ITEM_GAP)
        root.addWidget(label("Настройки", "pageTitle"))
        tabs = QTabWidget()
        tabs.addTab(scroll_content(self._general_tab()), "Общее")
        self.articles_settings = ArticlesSettingsWidget()
        tabs.addTab(self.articles_settings, "RexArticles")
        self.resizer_settings = ResizerSettingsWidget(trigu_shops=lambda: (
            supply.shop for supply in self.trigu_catalog if supply.shop
        ))
        tabs.addTab(scroll_content(self.resizer_settings), "RexResizer")
        self.api_settings = self.articles_settings.api_tab
        self.articles_settings.tabs.removeTab(self.articles_settings.tabs.indexOf(self.api_settings))
        tabs.addTab(self.api_settings, "API")
        self.directions_settings = DirectionsSettings(self.workspace_settings, self._direction_choices, workflow=self.workflow)
        self.directions_settings.changed.connect(self._save_directions)
        tabs.addTab(self.directions_settings, "Направления")
        tabs.currentChanged.connect(self._settings_tab_changed)
        self.tabs = tabs
        root.addWidget(tabs, 1)

    def _settings_tab_changed(self, index):
        with operation("UI", "Переключение вкладки настроек", tab=self.tabs.tabText(index)):
            self._refresh_api(index)

    def _refresh_api(self, index):
        if self.tabs.widget(index) is self.api_settings:
            self.articles_settings.refresh_api_settings()
        elif self.tabs.widget(index) is self.directions_settings and self._catalog and self._catalog.key is not None:
            self._catalog.ensure_loaded()
            self._sync_route_catalog()

    def bind_trigu_catalog(self, catalog):
        self._catalog = catalog
        catalog.changed.connect(self._sync_route_catalog)
        self.directions_settings.table.refresh_requested.connect(catalog.refresh)
        if catalog.key is not None:
            self._sync_route_catalog()

    def _sync_route_catalog(self):
        catalog = self._catalog
        self.directions_settings.table.refresh.setEnabled(catalog.worker is None)
        self.set_trigu_catalog(catalog.rows or ())

    def _direction_choices(self):
        categories = set(load_category_order())
        shops_by_marketplace = {"WB": set(), "OZON": set()}

        def remember_shop(shop, marketplace):
            if shop and marketplace:
                shops_by_marketplace.setdefault(marketplace.strip().upper(), set()).add(shop.strip())

        for shop, profiles in load_stores().items():
            if isinstance(profiles, dict):
                for marketplace, profile in profiles.items():
                    if isinstance(profile, dict):
                        remember_shop(shop, marketplace)
        for supply in self.trigu_catalog:
            remember_shop(supply.shop, supply.marketplace)
            categories.update(supply.categories)
        for market, shop in self.directions_settings.table.catalog.values():
            remember_shop(shop, market)
        if self.workflow:
            for job in self.workflow.repository.jobs():
                remember_shop(
                    job.articles_state.get("trigu_shop") or job.store,
                    job.articles_state.get("trigu_marketplace") or job.marketplace,
                )
                categories.update(
                    position.get("category", "") for position in job.articles_state.get("positions", ())
                )
        # Keep explicitly saved shops editable if the catalog has not seen them yet.
        known = {shop.casefold() for shops in shops_by_marketplace.values() for shop in shops}
        for rule in self.workspace_settings.directions:
            platforms = condition_values(rule.marketplace) or ("",)
            selections = [(condition_values(rule.shop), platforms)]
            selections.append((rule.default_shops, rule.default_marketplaces or platforms))
            selections.extend((branch.shops, branch.marketplaces or platforms) for branch in rule.shop_destinations)
            for shops, markets in selections:
                for market in markets:
                    shops_by_marketplace.setdefault(market.upper(), set()).update(
                        shop for shop in shops if shop.casefold() not in known
                    )
        return (
            sorted(filter(None, categories), key=str.casefold),
            shops_by_marketplace,
            sorted(filter(None, shops_by_marketplace), key=str.casefold),
        )

    def set_trigu_catalog(self, supplies):
        self.trigu_catalog = supplies
        active = shop_pairs(supplies)
        categories = set(load_category_order())
        for supply in supplies:
            categories.update(supply.categories)
        catalog = self._catalog
        key = catalog.key if catalog else None
        self.directions_settings.table.set_catalog(
            active | (catalog.shops if catalog else set()), active, categories, load_excluded_shops(),
            reset=key != self._catalog_key, message=catalog.message if catalog else "",
        )
        self._catalog_key = key

    def _save_directions(self, directions):
        self._save_settings(replace(self.workspace_settings, directions=directions))

    def save_sheets_settings(self, sheets: SheetsSettings):
        self._save_settings(replace(self.workspace_settings, google_sheets=sheets))

    def _save_settings(self, settings):
        with operation("SETTINGS", "Сохранение настроек Workspace", directions=len(settings.directions)) as diagnostic:
            try:
                save_workspace_settings(settings)
            except OSError as error:
                diagnostic.update(status="error", error=error)
                QMessageBox.warning(self, "Настройки", str(error))
                return
            self.workspace_settings = settings
            self.directions_settings.set_settings(settings)
            self.working_parent_path.setText(settings.working_parent)
            self.working_folder_path.setText(str(settings.working_root))
            self.settings_changed.emit(settings)

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_api(self.tabs.currentIndex())

    def _general_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(t.SECTION_GAP, t.SECTION_GAP, t.SECTION_GAP, t.SECTION_GAP)
        layout.setSpacing(t.PANEL_INSET)

        appearance = QHBoxLayout()
        caption = label("Тема оформления", "sectionTitle")
        appearance.addWidget(caption)
        self.theme_choice = QComboBox()
        caption.setBuddy(self.theme_choice)
        self.theme_choice.addItem("Как в системе", "system")
        self.theme_choice.addItem("Светлая", "light")
        self.theme_choice.addItem("Тёмная", "dark")
        mode = appearance_settings().value("theme", "system")
        self.theme_choice.setCurrentIndex(max(0, self.theme_choice.findData(mode)))
        self.theme_choice.currentIndexChanged.connect(lambda _: choose_theme(self.theme_choice.currentData()))
        appearance.addWidget(self.theme_choice)
        appearance.addStretch()
        layout.addLayout(appearance)

        panel = QFrame()
        panel.setObjectName("softPanel")
        panel.setMaximumWidth(t.READING_WIDTH)
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(t.PAGE_INSET, t.SECTION_GAP, t.PAGE_INSET, t.PAGE_INSET)
        panel_layout.setSpacing(t.ITEM_GAP)
        panel_layout.addWidget(label("Рабочий путь", "sectionTitle"))
        panel_layout.addWidget(label("Общая папка для найденных принтов и результатов обработки.", "muted"))

        parent_row = QHBoxLayout()
        self.working_parent_path = QLineEdit(self.workspace_settings.working_parent)
        self.working_parent_path.setObjectName("workingParentPath")
        self.working_parent_path.setReadOnly(True)
        self.working_parent_path.setAccessibleName("Рабочий путь")
        parent_row.addWidget(self.working_parent_path, 1)
        choose = button("Выбрать папку", "secondaryButton")
        choose.clicked.connect(self._choose_working_parent)
        parent_row.addWidget(choose)
        panel_layout.addLayout(parent_row)

        panel_layout.addWidget(label("ИТОГОВАЯ РАБОЧАЯ ПАПКА", "eyebrow"))
        self.working_folder_path = QLineEdit(str(self.workspace_settings.working_root))
        self.working_folder_path.setObjectName("workingFolderPath")
        self.working_folder_path.setReadOnly(True)
        self.working_folder_path.setAccessibleName("Итоговая рабочая папка")
        panel_layout.addWidget(self.working_folder_path)

        usage = QFrame()
        usage.setObjectName("workingPathUsage")
        usage.setMinimumHeight(76)
        usage_layout = QHBoxLayout(usage)
        usage_layout.setContentsMargins(t.PANEL_INSET, t.ITEM_GAP, t.PANEL_INSET, t.ITEM_GAP)
        usage_layout.setSpacing(t.SECTION_GAP)
        for title, detail in (
            ("RexArticles", "Сохраняет найденные принты"),
            ("RexResizer", "Читает содержимое папки"),
            ("Результаты", "Используются на следующих этапах"),
        ):
            item = QVBoxLayout()
            item.setSpacing(t.LABEL_GAP)
            item.addWidget(label(title, "sectionTitle"))
            item.addWidget(label(detail, "muted"))
            usage_layout.addLayout(item, 1)
        panel_layout.addWidget(usage)

        layout.addWidget(panel, 0, Qt.AlignmentFlag.AlignTop)
        self.logs_button = button("Логи")
        self.logs_button.clicked.connect(self._open_logs)
        layout.addWidget(self.logs_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addStretch()
        return page

    def _open_logs(self):
        with operation("UI", "Открытие журнала"):
            dialog = self.findChild(LogWindow)
            if dialog is None:
                dialog = LogWindow(self)
                dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()

    def _choose_working_parent(self) -> None:
        with operation("UI", "Выбор рабочей папки") as decision:
            selected = QFileDialog.getExistingDirectory(self, "Выберите рабочую папку", self.workspace_settings.working_parent)
            decision["status"] = "accepted" if selected else "cancelled"
        if not selected:
            return
        self._save_settings(replace(self.workspace_settings, working_parent=selected))

class NavigationButton(QPushButton):
    def __init__(self, icon: str, title: str, parent=None):
        super().__init__(parent)
        self.setObjectName("navButton")
        self.setCheckable(True)
        self.setAccessibleName(title)
        self.setToolTip(title)
        self.setFixedHeight(t.NAV_TARGET)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(t.ITEM_GAP)
        self.icon_label = Symbol(icon, t.NAV_ICON_SIZE)
        self.icon_label.setObjectName("navIcon")
        self.icon_label.setFixedSize(t.NAV_TARGET, t.NAV_TARGET)
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label = label(title, "navText")
        layout.addWidget(self.icon_label)
        layout.addWidget(self.title_label, 1)

    def set_expanded(self, expanded: bool) -> None:
        self.title_label.setVisible(expanded)


class Sidebar(QFrame):
    page_selected = Signal(int)

    NAVIGATION = (
        ("supplies", "Маршруты поставок"),
        ("search", "RexArticles"),
        ("resizer", "RexResizer"),
        ("counts", "Подсчет"),
        ("mug-layout", "Автораскладка принтов кружек"),
        ("history", "История"),
        ("settings", "Настройки"),
        ("print-layout", "Раскладка принтов"),
        ("final-processing", "Финальная обработка"),
    )
    # Keep existing page IDs and keyboard shortcuts, group both layout tools together.
    DISPLAY_ORDER = (0, 1, 2, 8, 3, 4, 7, 5, 6)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("sidebar")
        self._expanded = False
        self.setFixedWidth(t.NAV_WIDTH)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(t.ITEM_GAP, t.SECTION_GAP, t.ITEM_GAP, t.SECTION_GAP)
        layout.setSpacing(t.ITEM_GAP)
        mark = QPushButton("R")
        mark.setObjectName("brandMark")
        mark.setAccessibleName("Все разделы Rex Workspace")
        mark.setToolTip("Все разделы Rex Workspace")
        mark.setFixedSize(t.NAV_TARGET, t.NAV_TARGET)
        self.menu = QMenu(mark)
        mark.clicked.connect(self._show_sections)
        layout.addWidget(mark)
        layout.addSpacing(t.SECTION_GAP)
        group = QButtonGroup(self)
        group.setExclusive(True)
        self.buttons = [None] * len(self.NAVIGATION)
        self.navigation_dividers = []
        for index in self.DISPLAY_ORDER:
            asset, title = self.NAVIGATION[index]
            if index in (4, 5):
                layout.addSpacing(t.LABEL_GAP)
                divider = QFrame()
                divider.setObjectName("navDivider")
                divider.setFixedHeight(t.BORDER)
                layout.addWidget(divider)
                self.navigation_dividers.append(divider)
                layout.addSpacing(t.LABEL_GAP)
            if index == 5:
                layout.addStretch()
            nav = NavigationButton(asset, title)
            key = QKeySequence(f"Ctrl+{index + 1}")
            nav.setShortcut(key)
            shortcut = key.toString(QKeySequence.SequenceFormat.NativeText)
            action = self.menu.addAction(icon(asset), f"{title}\t{shortcut}")
            action.triggered.connect(nav.click)
            nav.clicked.connect(partial(self.page_selected.emit, index))
            group.addButton(nav)
            self.buttons[index] = nav
            layout.addWidget(nav)
        self.buttons[0].setChecked(True)
        self.set_expanded(False)

    def _show_sections(self):
        mark = self.menu.parentWidget()
        self.menu.popup(mark.mapToGlobal(mark.rect().topRight()))

    def set_expanded(self, expanded: bool, *, animate: bool = True) -> None:
        self.setFixedWidth(t.NAV_WIDTH)
        for nav in self.buttons:
            nav.set_expanded(False)


class MainWindow(QMainWindow):
    def __init__(self, workflow_repository: WorkflowRepository | None = None, workspace_settings: WorkspaceSettings | None = None, mug_preset_store: MugLayoutPresetStore | None = None, mug_preferences_store: MugLayoutPreferencesStore | None = None):
        super().__init__()
        self.setWindowTitle("Rex Workspace")
        minimum_width, minimum_height = t.WINDOW_MINIMUM
        width, height = t.WINDOW_DEFAULT
        screen = self.screen()
        if screen is not None and QApplication.platformName() not in ("offscreen", "minimal"):
            available = screen.availableGeometry()
            width = max(minimum_width, min(width, available.width()))
            height = max(minimum_height, min(height, available.height() - t.ROW_HEIGHT))
        self.resize(width, height)
        self.setMinimumSize(minimum_width, minimum_height)
        self.setAcceptDrops(True)
        root = QWidget()
        root.setObjectName("appRoot")
        self.setCentralWidget(root)
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.sidebar = Sidebar()
        self.ingestion = PdfIngestionService(parent=self)
        self.cleanup_warnings = cleanup_removed_yandex_state() if workspace_settings is None else ()
        self.workspace_settings = workspace_settings or load_workspace_settings()
        self.workflow_repository = workflow_repository or WorkflowRepository(WORKFLOW_DATABASE_FILE)
        self.workflow = WorkflowCoordinator(self.workflow_repository, self.workspace_settings)
        self.pages = QStackedWidget()
        self.pages.addWidget(SuppliesPage(self.ingestion, self.workflow))
        self.pages.addWidget(ArticlesPage(self.ingestion, self.workflow))
        self.pages.addWidget(ResizerPage(workflow=self.workflow))
        self.order_counts_page = OrderCountsPage(self.workflow)
        self.pages.addWidget(self.order_counts_page)
        self.pages.addWidget(MugLayoutPage(mug_preset_store, preferences_store=mug_preferences_store, workflow=self.workflow))
        self.pages.addWidget(HistoryPage(self.workflow))
        self.pages.addWidget(SettingsPage(self.workspace_settings, workflow=self.workflow))
        self.print_layout_page = PrintLayoutPage(workflow=self.workflow)
        self.pages.addWidget(self.print_layout_page)
        self.final_processing_page = FinalProcessingPage(self.workflow)
        self.pages.addWidget(self.final_processing_page)
        self.final_processing_page.back_requested.connect(self.sidebar.buttons[0].click)
        self.articles_page = self.pages.widget(1)
        self.resizer_page = self.pages.widget(2)
        self.mug_layout_page = self.pages.widget(4)
        self.resizer_page.mug_export_running = lambda key: (
            self.mug_layout_page.exporting_direction(key) or self.print_layout_page.exporting_direction(key)
        )
        self.settings_page = self.pages.widget(6)
        self.settings_page.bind_trigu_catalog(TriguCatalog.for_window(self))
        self.order_counts_page.sheets_settings_changed.connect(self.settings_page.save_sheets_settings)
        self.articles_page.busy_changed.connect(lambda busy: self.settings_page.articles_settings.setEnabled(not busy))
        self.articles_page.pdf_import_requested.connect(self.open_pdf_import)
        self.articles_page.trigu_catalog_changed.connect(self.order_counts_page.remember_catalog)
        self.pages.widget(0).open_stage.connect(self._open_workflow_stage)
        self.pages.widget(0).load_requested.connect(self._load_supplies_from_routes)
        self.pages.widget(0).removed.connect(self._refresh_after_removal)
        self.pages.widget(0).can_remove = lambda: not (
            self.articles_page.is_searching or self.articles_page.active_parse_workers
            or (self.resizer_page.worker and self.resizer_page.worker.isRunning())
            or self.resizer_page._running_direction
            or any(isinstance(worker, MugExportWorker) for page in (self.mug_layout_page, self.print_layout_page)
                   for worker in page._workers)
        )
        self.articles_page.imported.connect(self.pages.widget(0).refresh_workflow_jobs)
        self.articles_page.load_button.hide()
        self.sidebar.page_selected.connect(self._navigate)
        open_supplies = QShortcut(QKeySequence.StandardKey.Open, self.pages.widget(0))
        open_supplies.activated.connect(self._load_supplies_from_routes)
        preferences = QShortcut(QKeySequence("Ctrl+,"), self)
        preferences.activated.connect(self.sidebar.buttons[6].click)
        self.pages.currentChanged.connect(self._refresh_page)
        self.settings_page.settings_changed.connect(self._workspace_settings_changed)
        layout.addWidget(self.sidebar)
        layout.addWidget(self.pages, 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        available = event.size().width() - t.NAV_WIDTH
        margin = t.SECTION_GAP if available < t.COMPACT_BREAKPOINT else t.PAGE_INSET
        for layout in (
            self.articles_page.work_area.layout(), self.resizer_page.work_area.layout(),
            self.mug_layout_page.layout(), self.print_layout_page.layout(), self.order_counts_page.layout(),
            self.pages.widget(5).layout(), self.settings_page.layout(),
        ):
            inset(layout, margin)

    def _workspace_settings_changed(self, settings: WorkspaceSettings) -> None:
        sheets_changed = self.workspace_settings.google_sheets != settings.google_sheets
        self.workspace_settings = settings
        self.workflow.settings = settings
        self.print_layout_page._update_workflow_controls()
        if sheets_changed:
            self.order_counts_page.connect_book()
        self.articles_page._sync_output_folder()
        self.articles_page.refresh_directions()
        self.pages.widget(0).refresh_workflow_jobs()

    def _open_workflow_stage(self, stage: str, job_id: str, key: str) -> None:
        if stage in {WorkflowStage.MANUAL_SEND.value, WorkflowStage.MANUAL_WAIT.value, WorkflowStage.FINAL_REVIEW.value}:
            self.sidebar.buttons[8].click()
            self.final_processing_page.select_direction(job_id, key)
            return
        index = {
            WorkflowStage.ARTICLES_REVIEW.value: 1,
            WorkflowStage.RESIZER_REVIEW.value: 2,
            WorkflowStage.MUG_LAYOUT_REVIEW.value: 4,
            WorkflowStage.PRINT_LAYOUT_REVIEW.value: 7,
        }.get(stage)
        if index is not None:
            self.sidebar.buttons[index].click()
            select = getattr(self.pages.widget(index), "select_direction", None)
            if select:
                select(job_id, key)

    def closeEvent(self, event) -> None:
        # Late parser results must not reopen setup dialogs after the window closes.
        try:
            self.ingestion.result_ready.disconnect()
        except RuntimeError:
            pass
        self.articles_page.stop_workers()
        self.resizer_page.stop_worker()
        self.print_layout_page.cancel_calculations()
        super().closeEvent(event)

    def _navigate(self, index: int) -> None:
        previous = Sidebar.NAVIGATION[self.pages.currentIndex()][1]
        with operation("UI", "Навигация", page=Sidebar.NAVIGATION[index][1], previous=previous):
            self.pages.setCurrentIndex(index)

    def _refresh_page(self, index: int) -> None:
        page = self.pages.widget(index)
        refresh = getattr(page, "refresh_workflow_jobs", None)
        if callable(refresh):
            refresh()
        elif page is self.resizer_page:
            page.refresh_settings()

    def dragEnterEvent(self, event) -> None:
        if self.pages.currentIndex() not in (0, 1, 2, 4, 7):
            event.ignore()
            return
        if event.mimeData().hasUrls():
            paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
            if self.pages.currentIndex() == 2:
                valid = any(Path(path).is_dir() or Path(path).suffix.casefold() in IMAGE_EXTENSIONS for path in paths)
            elif isinstance(self.pages.currentWidget(), MugLayoutPage):
                extensions = self.pages.currentWidget().EXTENSIONS
                valid = any(Path(path).is_dir() or Path(path).suffix.casefold() in extensions for path in paths)
            else:
                valid = any(Path(path).is_dir() or Path(path).suffix.casefold() == ".pdf" for path in paths)
            if valid:
                event.acceptProposedAction()
                return
        event.ignore()

    def dropEvent(self, event) -> None:
        if self.pages.currentIndex() not in (0, 1, 2, 4, 7):
            event.ignore()
            return
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if self.pages.currentIndex() == 2:
            if self.resizer_page.add_paths(paths):
                event.acceptProposedAction()
            else:
                event.ignore()
            return
        if isinstance(self.pages.currentWidget(), MugLayoutPage):
            if self.pages.currentWidget().add_paths(paths):
                event.acceptProposedAction()
            else:
                event.ignore()
            return
        if collect_pdf_paths(paths):
            event.acceptProposedAction()
            if self.pages.currentIndex() == 1:
                self.articles_page.add_pdf_paths(paths)
            else:
                self.open_pdf_import(paths)
        else:
            event.ignore()

    def open_pdf_import(self, paths) -> None:
        self.pages.setCurrentIndex(0)
        self.sidebar.buttons[0].setChecked(True)
        self.articles_page.add_pdf_paths(paths)

    def _load_supplies_from_routes(self):
        if self.articles_page.is_searching or self.articles_page.active_parse_workers:
            return
        if not hasattr(self, "_routes_import"):
            self._routes_import = LoadSuppliesDialog(self.pages.widget(0))
        dialog = self._routes_import
        with operation("UI", "Выбор поставок") as decision:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            decision.update(status="accepted" if accepted else "cancelled", trigu=len(dialog.selected_supplies), pdf=len(dialog.local_files))
        if accepted:
            if dialog.selected_supplies:
                self.articles_page.add_trigu_supplies(dialog.selected_supplies)
            if dialog.local_files:
                self.articles_page.add_pdf_paths(dialog.local_files)
            dialog.clear_imported_selection()

    def _refresh_after_removal(self):
        self.articles_page.refresh_workflow_jobs()
        self.resizer_page.refresh_directions()
        self.mug_layout_page.refresh_workflow_jobs()
        self.print_layout_page.refresh_workflow_jobs()
        self.final_processing_page.refresh_workflow_jobs()


def create_application(argv=None) -> QApplication:
    app = QApplication.instance() or QApplication(argv or sys.argv)
    app.setApplicationName("Rex Workspace")
    app.setOrganizationName("Rex")
    apply_theme(app)
    return app


def run(*, smoke_test: bool = False) -> int:
    setup_logging()
    try:
        with operation("APP", "Подготовка приложения"):
            migrate_legacy_settings()
            prepare_resizer_data()
            initialize_resizer_history()
            app = create_application()
        with operation("APP", "Открытие главного окна"):
            window = MainWindow()
            window.show()

        last_tick = perf_counter()

        def check_ui_delay():
            nonlocal last_tick
            delay = elapsed_ms(last_tick) - 1000
            last_tick = perf_counter()
            if delay >= 500:
                log_event("UI", "Задержка событий Qt", level="WARNING", delay_ms=round(delay, 1),
                          page=Sidebar.NAVIGATION[window.pages.currentIndex()][1])

        monitor = QTimer(window)
        monitor.setInterval(1000)
        monitor.timeout.connect(check_ui_delay)
        monitor.start()
        if smoke_test:
            QTimer.singleShot(0, app.quit)
        else:
            catalog = TriguCatalog.for_window(window)
            catalog.fresh_list.connect(window.articles_page.start_daily_supply_export)
            QTimer.singleShot(0, catalog.ensure_loaded)
        app.aboutToQuit.connect(window.articles_page.stop_workers)
        exit_code = app.exec()
        log_event("APP", "Приложение закрыто", exit_code=exit_code)
        return exit_code
    finally:
        shutdown_logging()
