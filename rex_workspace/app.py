import copy
import math
import re
import sys
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QRunnable, QSize, Qt, QThreadPool, Signal, QTimer
from PySide6.QtGui import QColor, QIcon, QImage, QKeySequence, QPainter, QPixmap, QShortcut, QTextDocument, QTextOption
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
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QSizePolicy,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QToolTip,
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
from .parsing import ParsedArticle, ParsedDelivery, PdfIngestionService, parse_delivery
from .mug_layout_engine import (
    SUPPORTED_EXTENSIONS as MUG_IMAGE_EXTENSIONS,
    CanvasMargins,
    CanvasPreset,
    LayoutResult,
    analyze_prints,
    export_layout,
    pack_prints,
    render_sheet_preview,
    validate_output_basename,
)
from .mug_layout_settings import MugLayoutPreferences, MugLayoutPreferencesStore, MugLayoutPresetStore
from .rexarticles_engine import DeliverySearchResult, RexArticlesSearchService, apply_manual_override
from .rexarticles_settings import load_config as load_rex_config, load_overrides, load_stores, migrate_legacy_settings, rebuild_local_index, save_overrides, save_stores
from .rexresizer_engine import (
    BLOCKED_EXTENSIONS,
    IMAGE_EXTENSIONS,
    OUTPUT_FOLDER,
    ResizeService,
    apply_preset,
    build_image_data,
    calculate_special_sizes,
    consolidate_print_ranges,
    print_names,
    print_preview,
    print_sizes,
    range_deltas,
    reference_candidates,
    save_history,
    sync_article_range_dimensions,
    sync_database_range_dimensions,
    update_print_size,
)
from .rexresizer_settings import (
    load_config as load_resizer_config,
    migrate_legacy_data as migrate_resizer_data,
    new_size_range,
    normalise_size as normalise_resizer_size,
    range_for_size as resizer_range_for_size,
    range_preset_info,
    save_config as save_resizer_config,
    save_preset as save_resizer_preset,
    save_range_presets,
    save_store_ranges,
    store_placements as resizer_store_placements,
    store_ranges as resizer_store_ranges,
    store_types as resizer_store_types,
    stores as resizer_stores,
)
from . import design_tokens as t
from .theme import ActionBar, WrappedText, apply_theme, equip_icon, inset, scroll_content, set_ui
from .workflow import DATABASE_FILE as WORKFLOW_DATABASE_FILE, ExecutionPlan, PlannedAction, WorkflowArtifact, WorkflowJob, WorkflowRepository, WorkflowStage
from .workflow_service import WorkflowCoordinator, register_store, store_is_configured
from .workspace_settings import WorkspaceSettings, cleanup_removed_yandex_state, load_workspace_settings, save_workspace_settings


def label(text: str, name: str = "") -> QLabel:
    widget = QLabel(text)
    if name:
        widget.setObjectName(name)
    widget.setWordWrap(True)
    return widget


def button(text: str, name: str = "secondaryButton") -> QPushButton:
    widget = QPushButton(text)
    widget.setObjectName(name)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    roles = {
        "primaryButton": "primary", "secondaryButton": "secondary",
        "ghostButton": "ghost", "dangerButton": "destructive",
        "dangerCompactButton": "destructive", "compactButton": "icon",
        "articlesToolButton": "secondary", "articlesInlineButton": "tertiary",
        "thumbnailButton": "icon",
    }
    set_ui(widget, role=roles.get(name, "secondary"))
    if name in ("compactButton", "thumbnailButton", "dangerCompactButton"):
        size = t.ICON_TARGET if name == "compactButton" else t.DENSE_TARGET
        widget.setFixedSize(size, size)
        set_ui(widget, density="dense" if size == t.DENSE_TARGET else "icon")
    return widget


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
    def __init__(self, title: str, metadata: str, route: str, status: str, parent=None):
        super().__init__(parent)
        self.setObjectName("deliveryQueueRow")
        self.setCheckable(True)
        self.setMinimumHeight(t.ROW_HEIGHT)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(t.PANEL_INSET, t.ITEM_GAP, t.PANEL_INSET, t.ITEM_GAP)
        layout.setSpacing(t.LABEL_GAP)
        name = label(title)
        self.title_label = name
        set_ui(name, role="emphasis")
        name.setMinimumWidth(0)
        name.setToolTip(title)
        name.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        layout.addWidget(name)
        tone = {"Требует проверки": "warning", "Ошибка": "danger"}.get(status)
        status_label = set_ui(label(status, "tag"), tone=tone)
        status_label.setWordWrap(False)
        layout.addWidget(status_label, 0, Qt.AlignmentFlag.AlignLeft)
        metadata_label = label(metadata, "cardMeta")
        route_label = label(f"Маршрут: {route}", "cardMeta")
        layout.addWidget(metadata_label)
        layout.addWidget(route_label)
        self._wrapped_labels = (name, metadata_label, route_label)
        self.setAccessibleName(title)
        self.setAccessibleDescription(f"{metadata}. {route}. {status}")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self):
        layout = self.layout()
        return QSize(0, layout.sizeHint().height()) if layout else super().sizeHint()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = max(1, event.size().width() - 2 * t.PANEL_INSET)
        for caption in self._wrapped_labels:
            caption.setFixedHeight(max(caption.fontMetrics().height(), caption.heightForWidth(width)))
        self.updateGeometry()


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
        self.container = QWidget()
        self.blocks_layout = QVBoxLayout(self.container)
        self.blocks_layout.setContentsMargins(t.LABEL_GAP, t.LABEL_GAP, t.LABEL_GAP, t.LABEL_GAP)
        self.blocks_layout.setSpacing(t.ITEM_GAP)
        self.setWidget(self.container)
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


class DestinationEditorDialog(QDialog):
    def __init__(self, destination: RouteDestination | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Назначение")
        self.deleted = False
        self.setFixedWidth(440)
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
        self.setFixedWidth(520)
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
        self.resize(880, 430)
        root = QVBoxLayout(self)
        root.setContentsMargins(t.DIALOG_INSET, t.DIALOG_INSET, t.DIALOG_INSET, t.DIALOG_INSET)
        root.addWidget(label("Проверка отправки", "dialogTitle"))
        root.addWidget(label("Итоговое сопоставление объектов и рассчитанных назначений", "muted"))
        table = QTableWidget(len(reviews), 2)
        table.setHorizontalHeaderLabels(("Объект", "Назначения"))
        for row, review in enumerate(reviews):
            title = getattr(review, "file_name", getattr(review, "title", "—"))
            destinations = getattr(review, "destinations", ())
            mapping = "\n".join(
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
        queue_header.addWidget(self.queue_count)
        queue_layout.addLayout(queue_header)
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
        destination_panel.setObjectName("panel")
        destination_panel.setMinimumWidth(t.ROUTE_CENTER_MINIMUM)
        destination_layout = QVBoxLayout(destination_panel)
        destination_layout.setContentsMargins(t.PANEL_INSET, t.PANEL_INSET, t.PANEL_INSET, t.PANEL_INSET)
        destination_header = QHBoxLayout()
        destination_header.addWidget(label("Рассчитанные назначения", "sectionTitle"), 1)
        self.add_button = equip_icon(button("", "compactButton"), "add", "Добавить назначение", icon_only=True)
        self.add_button.clicked.connect(self.add_destination)
        destination_header.addWidget(self.add_button)
        destination_layout.addLayout(destination_header)
        self.destination_list = RouteDestinationBlocks()
        self.destination_list.edit_requested.connect(self.edit_destination)
        destination_layout.addWidget(self.destination_list, 1)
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
        root.addLayout(content, 1)

        footer = QHBoxLayout()
        self.footer_layout = footer
        self.footer_status = label("", "muted")
        footer.addWidget(self.footer_status)
        footer.addStretch()
        self.confirm_button = button("Проверить и отправить", "primaryButton")
        self.confirm_button.setObjectName("routeBatchConfirm")
        self.confirm_button.clicked.connect(self.open_review)
        footer.addWidget(self.confirm_button)
        root.addLayout(footer)
        self.rebuild_queue()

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
            row = RouteQueueRow(self.item_title(item), self.item_metadata(item), item.route, item.status)
            row.clicked.connect(partial(self.select_delivery, index))
            self.queue_rows[index] = row
            self.queue_items_layout.addWidget(row)
        if not self.items:
            empty_message = "Добавьте PDF поставки" if isinstance(self, SuppliesPage) else "Нет результатов для отправки"
            self.queue_items_layout.addWidget(label(empty_message, "muted"))
        self.queue_items_layout.addStretch()
        self.queue_count.setText(str(len(self.items)))
        if self.items:
            target = self.current_index if select_index is None else select_index
            self.select_delivery(max(0, min(target, len(self.items) - 1)))
        else:
            self.destination_list.clear()
            self.detail_title.clear()
            clear_layout(self.detail_fields)
            self.footer_status.clear()
        self._update_batch_state()

    def select_delivery(self, index: int) -> None:
        if not self.items:
            return
        self.current_index = index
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
            dialog = DeliveryReviewDialog(self.items, self)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                try:
                    self.confirm_batch()
                except Exception as error:
                    QMessageBox.critical(self, "Выполнение маршрута", str(error))

    def confirm_batch(self) -> None:
        """Subclasses execute the reviewed batch."""


class SuppliesPage(RouteReviewPage):
    def __init__(self, ingestion: PdfIngestionService | None = None, workflow: WorkflowCoordinator | None = None, parent=None):
        self.ingestion = ingestion
        self.workflow = workflow
        self.pending_results: dict[str, ParsedDelivery] = {}
        self.dismissed_paths: set[str] = set()
        items = self._workflow_items() if workflow else DEMO_DELIVERIES
        super().__init__("Маршруты поставок", "PDF", items, parent)
        if workflow:
            self.setup_store_button = button("Настроить магазин", "secondaryButton")
            self.setup_store_button.clicked.connect(self.configure_current_store)
            self.footer_layout.insertWidget(1, self.setup_store_button)
            self.remove_supply_button = button("Удалить из списка", "ghostButton")
            self.remove_supply_button.clicked.connect(self.remove_current_supply)
            self.footer_layout.insertWidget(2, self.remove_supply_button)
        if self.ingestion:
            self.ingestion.result_ready.connect(self._parser_result)

    def _delivery_from_job(self, job: WorkflowJob) -> DeliveryPdf:
        destinations = []
        for item in job.destinations:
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
        return DeliveryPdf(
            file_name=job.file_name,
            source_path=job.source_path,
            marketplace=job.marketplace,
            store=job.store,
            suggested_paths=tuple(item.path for item in destinations),
            selected_paths=[item.path for item in destinations],
            status=job.status,
            article_count=len(job.articles),
            processing_path="RexArticles → Финальная обработка",
            articles=job.articles,
            parse_error=job.error,
            route="Фиксированный маршрут",
            destinations=destinations,
            workflow_id=job.job_id,
        )

    def _workflow_items(self) -> list[DeliveryPdf]:
        if not self.workflow:
            return []
        return [self._delivery_from_job(job) for job in self.workflow.jobs_for(WorkflowStage.PDF_REVIEW)]

    def refresh_workflow_jobs(self) -> None:
        if not self.workflow:
            return
        self.items[:] = self._workflow_items()
        self.rebuild_queue()

    def route_stage_flags(self, item) -> tuple[bool, bool]:
        if not self.workflow or not getattr(item, "workflow_id", ""):
            return False, False
        job = self.workflow.repository.get_job(item.workflow_id)
        if job is None:
            return False, False
        return True, False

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
        if not self.items:
            return
        item = self.items[self.current_index]
        answer = QMessageBox.question(
            self,
            "Удалить поставку",
            "Удалить поставку из списка? Исходный PDF и остальные файлы на диске останутся.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if self.workflow and item.workflow_id:
            self.workflow.repository.delete_job(item.workflow_id)
        self._remove_path_from_queue(item.source_path, remember=True)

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
        if job is None:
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
        for item in list(self.items):
            if not item.workflow_id:
                continue
            job = self.workflow.repository.get_job(item.workflow_id)
            if job is None:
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
                if job.parse_status == "Готово" and not plan.errors and plan.pdf_actions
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


class AspectImageLabel(QLabel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._source_pixmap = QPixmap()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setObjectName("printDatabasePreview")
        self.setMinimumHeight(190)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)

    def set_preview(self, path: str = "", missing_text: str = "Изображение появится после обработки артикула") -> bool:
        self._source_pixmap = QPixmap(path) if path else QPixmap()
        if self._source_pixmap.isNull():
            self.clear()
            self.setText("Миниатюра недоступна" if path else missing_text)
            return False
        self.setText("")
        self._update_pixmap()
        return True

    def _update_pixmap(self) -> None:
        if self._source_pixmap.isNull():
            return
        target = self.size() - QSize(t.PAGE_INSET, t.PAGE_INSET)
        if target.width() > 0 and target.height() > 0:
            self.setPixmap(self._source_pixmap.scaled(
                target, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            ))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_pixmap()


class PrintDatabaseDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("База принтов RexResizer")
        self.resize(1180, 760)
        self.current_article = ""
        self.rows: list[dict] = []
        self._loading_rows = False
        root = QVBoxLayout(self)
        splitter = QSplitter(Qt.Orientation.Horizontal)

        sidebar = QFrame()
        sidebar.setObjectName("softPanel")
        sidebar.setMinimumWidth(260)
        sidebar.setMaximumWidth(330)
        side = QVBoxLayout(sidebar)
        side.addWidget(label("Артикулы", "sectionTitle"))
        self.store_filter = QComboBox()
        self.store_filter.addItem("Все магазины", "")
        for store in resizer_stores():
            self.store_filter.addItem(store, store)
        self.store_filter.currentIndexChanged.connect(self.refresh_names)
        side.addWidget(self.store_filter)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск артикула…")
        self.search.textChanged.connect(self.filter_names)
        side.addWidget(self.search)
        self.names = QListWidget()
        self.names.setObjectName("printArticleList")
        self.names.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.names.currentItemChanged.connect(self._article_selected)
        side.addWidget(self.names, 1)
        self.count = label("", "muted")
        side.addWidget(self.count)
        splitter.addWidget(sidebar)

        details = QFrame()
        details.setObjectName("softPanel")
        detail_layout = QVBoxLayout(details)
        self.title = label("Выберите артикул слева", "detailTitle")
        detail_layout.addWidget(self.title)
        self.hint = label("Здесь будут показаны сохранённые размеры принта.", "muted")
        detail_layout.addWidget(self.hint)
        self.sizes = QTableWidget(0, 6)
        self.sizes.setObjectName("printSizesTable")
        self.sizes.setHorizontalHeaderLabels(("Размер", "Ширина", "Высота", "Магазин", "Тип", "Расположение"))
        self.sizes.verticalHeader().setVisible(False)
        self.sizes.verticalHeader().setDefaultSectionSize(36)
        self.sizes.verticalHeader().setMinimumSectionSize(36)
        self.sizes.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.sizes.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.sizes.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.sizes.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.sizes.setAlternatingRowColors(True)
        self.sizes.setShowGrid(False)
        table_header = self.sizes.horizontalHeader()
        for column in (0, 1, 2):
            table_header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        for column in (3, 4, 5):
            table_header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        table_header.setMinimumSectionSize(90)
        self.sizes.currentCellChanged.connect(self._selected_database_row)
        detail_splitter = QSplitter(Qt.Orientation.Vertical)
        detail_splitter.addWidget(self.sizes)
        preview_panel = QFrame()
        preview_panel.setObjectName("databasePreviewPanel")
        preview_layout = QVBoxLayout(preview_panel)
        preview_layout.setContentsMargins(t.PANEL_INSET, t.PANEL_INSET, t.PANEL_INSET, t.ITEM_GAP)
        self.preview = AspectImageLabel()
        preview_layout.addWidget(self.preview, 1)
        self.preview_meta = label("", "muted")
        self.preview_meta.setAlignment(Qt.AlignmentFlag.AlignCenter)
        preview_layout.addWidget(self.preview_meta)
        detail_splitter.addWidget(preview_panel)
        detail_splitter.setStretchFactor(0, 1)
        detail_splitter.setStretchFactor(1, 1)
        detail_splitter.setSizes([310, 300])
        detail_layout.addWidget(detail_splitter, 1)
        splitter.addWidget(details)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        root.addWidget(splitter)
        self.refresh_names()
        self.names.setFocus(Qt.FocusReason.OtherFocusReason)

    def refresh_names(self) -> None:
        selected = self.names.currentItem().data(Qt.ItemDataRole.UserRole) if self.names.currentItem() else ""
        names = print_names(self.store_filter.currentData())
        self.names.blockSignals(True)
        self.names.clear()
        selected_item = None
        for article in names:
            item = QListWidgetItem(article)
            item.setData(Qt.ItemDataRole.UserRole, article)
            item.setToolTip(article)
            self.names.addItem(item)
            if article == selected:
                selected_item = item
        self.names.blockSignals(False)
        self.count.setText(f"Артикулов: {len(names)}")
        self.filter_names()
        if selected_item:
            self.names.setCurrentItem(selected_item)
        elif self.names.count():
            self.names.setCurrentRow(0)
        else:
            self.show_sizes("")

    def _article_selected(self, current: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        self.show_sizes(current.data(Qt.ItemDataRole.UserRole) if current else "")

    def filter_names(self) -> None:
        query = self.search.text().strip().casefold()
        visible = 0
        for index in range(self.names.count()):
            item = self.names.item(index)
            article = str(item.data(Qt.ItemDataRole.UserRole) or "")
            hidden = query not in article.casefold()
            item.setHidden(hidden)
            visible += not hidden
        total = self.names.count()
        self.count.setText(f"Артикулов: {visible}" if visible == total else f"Показано: {visible} из {total}")

    def show_sizes(self, article: str) -> None:
        self.current_article = article
        self._loading_rows = True
        self.sizes.setRowCount(0)
        if not article:
            self.rows = []
            self.title.setText("Выберите артикул слева")
            self.hint.setText("Здесь будут показаны сохранённые размеры принта.")
            self.preview.set_preview()
            self.preview_meta.setText("")
            self._loading_rows = False
            return
        rows = print_sizes(article)
        self.rows = [dict(row) for row in rows]
        self.title.setText(article)
        self.hint.setText(f"Сохранённых диапазонов и размеров: {len(rows)}")
        self.sizes.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            self._build_database_row(row_index, row)
        self._resize_database_choice_columns()
        self._loading_rows = False
        if rows:
            self.sizes.setCurrentCell(0, 0)
            self._show_database_preview(0)
        else:
            self.preview.set_preview()
            self.preview_meta.setText("")

    @staticmethod
    def _database_input(value) -> QLineEdit:
        field = QLineEdit("" if value is None else str(value))
        field.setObjectName("resizerCellInput")
        field.setAlignment(Qt.AlignmentFlag.AlignCenter)
        field.setFixedHeight(t.DENSE_TARGET)
        field.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        field.setToolTip(field.text())
        return field

    @staticmethod
    def _database_combo(values: list[str], current: str, allow_empty: bool = False) -> QComboBox:
        combo = QComboBox()
        combo.setObjectName("resizerCellCombo")
        combo.setFixedHeight(t.DENSE_TARGET)
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        choices = ([""] if allow_empty else []) + list(values)
        if current and current not in choices:
            choices.append(current)
        combo.addItems(choices)
        for index, value in enumerate(choices):
            combo.setItemData(index, value, Qt.ItemDataRole.ToolTipRole)
        combo.setCurrentText(current)
        combo.setToolTip(current)
        return combo

    @staticmethod
    def _centered_database_editor(editor: QWidget) -> QWidget:
        container = QWidget()
        container.setObjectName("databaseCellContainer")
        layout = QHBoxLayout(container)
        inset(layout, t.RESIZER_EDITOR_INSET)
        layout.setSpacing(0)
        layout.addWidget(editor)
        return container

    def _resize_database_choice_columns(self) -> None:
        for column in (3, 4, 5):
            for row in range(self.sizes.rowCount()):
                combo = self._database_editor(row, column, QComboBox)
                if isinstance(combo, QComboBox):
                    combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
                    combo.updateGeometry()
        self.sizes.horizontalHeader().resizeSections()

    def _database_editor(self, row: int, column: int, editor_type):
        container = self.sizes.cellWidget(row, column)
        if isinstance(container, editor_type):
            return container
        return container.findChild(editor_type) if container else None

    def _build_database_row(self, row_index: int, row: dict) -> None:
        config = load_resizer_config()
        store = str(row.get("store") or "")
        values = (row["size"], row["width"], row["height"], store, row["type"], row["placement"])
        for column, value in enumerate(values):
            hidden_item = QTableWidgetItem("" if value is None else str(value))
            hidden_item.setFlags(hidden_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.sizes.setItem(row_index, column, hidden_item)
        for column, key in ((0, "size"), (1, "width"), (2, "height")):
            field = self._database_input(row.get(key))
            field.editingFinished.connect(lambda current_row=row_index: self._commit_database_row(current_row))
            self.sizes.setCellWidget(row_index, column, self._centered_database_editor(field))
        store_combo = self._database_combo(resizer_stores(config), store, allow_empty=True)
        type_combo = self._database_combo(resizer_store_types(store, config), str(row.get("type") or ""), allow_empty=True)
        placement_combo = self._database_combo(resizer_store_placements(store, config), str(row.get("placement") or ""), allow_empty=True)
        for column, combo in ((3, store_combo), (4, type_combo), (5, placement_combo)):
            self.sizes.setCellWidget(row_index, column, self._centered_database_editor(combo))
            combo.currentTextChanged.connect(lambda _value, current_row=row_index: self._commit_database_row(current_row))

    def _database_values(self, row: int) -> dict:
        def text(column: int) -> str:
            widget = self._database_editor(row, column, QLineEdit)
            if not widget:
                widget = self._database_editor(row, column, QComboBox)
            if isinstance(widget, QLineEdit):
                return widget.text().strip()
            if isinstance(widget, QComboBox):
                return widget.currentText().strip()
            return ""
        return {
            "size": text(0), "width": text(1), "height": text(2), "store": text(3),
            "type": text(4), "placement": text(5),
        }

    def _commit_database_row(self, row: int) -> None:
        if self._loading_rows or row >= len(self.rows):
            return
        previous = self.rows[row]
        values = self._database_values(row)
        values["reference_type"] = str(previous.get("reference_type") or "")
        values["range_id"] = str(previous.get("range_id") or "")
        values["range_members"] = list(previous.get("range_members") or [])
        values["original_store"] = str(previous.get("store") or "")
        values["original_type"] = str(previous.get("type") or "")
        values["original_placement"] = str(previous.get("placement") or "")
        if values["store"] != previous.get("store", ""):
            config = load_resizer_config()
            available_types = resizer_store_types(values["store"], config)
            available_placements = resizer_store_placements(values["store"], config)
            if values["type"] not in available_types:
                values["type"] = ""
            if values["placement"] not in available_placements:
                values["placement"] = ""
        editable_keys = ("size", "width", "height", "store", "type", "placement", "reference_type", "range_id")
        comparable = {key: "" if previous.get(key) is None else str(previous.get(key)) for key in editable_keys}
        submitted = {key: "" if values.get(key) is None else str(values.get(key)) for key in editable_keys}
        if comparable == submitted:
            return
        try:
            updated = update_print_size(self.current_article, previous["size"], values)
        except (OSError, ValueError) as error:
            point = self.sizes.mapToGlobal(self.sizes.rect().center())
            self.show_sizes(self.current_article)
            QToolTip.showText(point, str(error), self.sizes)
            return
        config = load_resizer_config()
        size_range = resizer_range_for_size(updated["store"], updated["size"], config)
        synced = 0
        if size_range:
            synced = sync_article_range_dimensions(
                self.current_article,
                updated["store"],
                updated["type"],
                updated["placement"],
                size_range["sizes"],
                updated["width"],
                updated["height"],
            )
        old_store = previous.get("store", "")
        if synced:
            self.show_sizes(self.current_article)
            selected_row = next(
                (index for index, item in enumerate(self.rows) if normalise_resizer_size(item["size"]) == normalise_resizer_size(updated["size"])),
                min(row, max(0, len(self.rows) - 1)),
            )
            if self.rows:
                self.sizes.setCurrentCell(selected_row, 0)
                self._show_database_preview(selected_row)
        else:
            self.rows[row] = updated
            self._sync_database_row(row, updated, store_changed=old_store != updated["store"])
            self.sizes.setCurrentCell(row, 0)
            self._show_database_preview(row)
        if self.store_filter.currentData() and old_store != updated["store"]:
            QTimer.singleShot(0, self.refresh_names)

    def _sync_database_row(self, row: int, data: dict, store_changed: bool = False) -> None:
        self._loading_rows = True
        try:
            values = (data["size"], data["width"], data["height"], data["store"], data["type"], data["placement"])
            for column, value in enumerate(values):
                item = self.sizes.item(row, column)
                if item:
                    item.setText("" if value is None else str(value))
            for column, key in ((0, "size"), (1, "width"), (2, "height")):
                field = self._database_editor(row, column, QLineEdit)
                if isinstance(field, QLineEdit):
                    field.setText("" if data.get(key) is None else str(data.get(key)))
                    field.setToolTip(field.text())
            config = load_resizer_config()
            combos = {
                3: (resizer_stores(config), data["store"]),
                4: (resizer_store_types(data["store"], config), data["type"]),
                5: (resizer_store_placements(data["store"], config), data["placement"]),
            }
            for column, (choices, current) in combos.items():
                combo = self._database_editor(row, column, QComboBox)
                if not isinstance(combo, QComboBox):
                    continue
                combo.blockSignals(True)
                if store_changed or column == 3:
                    values = [""] + list(choices)
                    if current and current not in values:
                        values.append(current)
                    combo.clear()
                    combo.addItems(values)
                    for index, value in enumerate(values):
                        combo.setItemData(index, value, Qt.ItemDataRole.ToolTipRole)
                combo.setCurrentText(current)
                combo.setToolTip(current)
                combo.blockSignals(False)
        finally:
            self._loading_rows = False
        self._resize_database_choice_columns()

    def _selected_database_row(self, row: int, _column: int, _previous_row: int, _previous_column: int) -> None:
        if row >= 0:
            self._show_database_preview(row)

    def _show_database_preview(self, row: int) -> None:
        if row < 0 or row >= len(self.rows) or not self.current_article:
            self.preview.set_preview()
            self.preview_meta.setText("")
            return
        store = str(self.rows[row].get("store") or "")
        data = print_preview(self.current_article, store)
        if not data:
            self.preview.set_preview()
            self.preview_meta.setText(store)
            return
        available = self.preview.set_preview(data["path"])
        self.preview_meta.setText(
            f"{store} · {data['source_name']}" if available else f"{store} · файл миниатюры недоступен"
        )


class ResizerPreviewDialog(QDialog):
    def __init__(self, data: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Предпросмотр: {data['name']}")
        self.resize(900, 560)
        root = QHBoxLayout(self)
        inset(root, t.DIALOG_INSET)
        root.setSpacing(t.PANEL_INSET)
        preview = AspectImageLabel()
        preview.setObjectName("imagePreview")
        preview.setMinimumSize(240, 240)
        available = preview.set_preview(data["path"])
        if not available:
            preview.setText("Не удалось открыть изображение")
        pixmap = QPixmap(data["path"]) if available else QPixmap()
        root.addWidget(preview, 1)
        info = QFrame()
        info.setObjectName("softPanel")
        info.setMinimumWidth(t.ROUTE_CENTER_MINIMUM)
        info.setMaximumWidth(440)
        info_layout = QVBoxLayout(info)
        inset(info_layout)
        info_layout.addWidget(label(data["name"], "detailTitle"))
        if not pixmap.isNull():
            info_layout.addWidget(label(f"{pixmap.width()} × {pixmap.height()} px", "muted"))
            info_layout.addWidget(label(f"При 300 PPI: {pixmap.width() / 300 * 2.54:.1f} × {pixmap.height() / 300 * 2.54:.1f} см", "muted"))
        info_layout.addWidget(label("Данные из базы принтов", "sectionTitle"))
        database_rows = print_sizes(data["base"])
        database_table = QTableWidget(len(database_rows), 6)
        database_table.setObjectName("previewDatabaseTable")
        database_table.setHorizontalHeaderLabels(("Размер", "Ш", "В", "Магазин", "Тип", "Расп."))
        database_table.verticalHeader().setVisible(False)
        database_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        database_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        database_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for row_index, row in enumerate(database_rows):
            for column, value in enumerate((row["size"], row["width"], row["height"], row["store"], row["type"], row["placement"])):
                database_table.setItem(row_index, column, QTableWidgetItem("" if value is None else str(value)))
        if database_rows:
            info_layout.addWidget(database_table, 1)
        else:
            database_table.hide()
            info_layout.addWidget(label("Для этого принта в базе пока нет сохранённых данных.", "muted"))
            info_layout.addStretch()
        root.addWidget(info, 1)


class ResizerFileTable(QTableWidget):
    """Let the file column absorb free space while keeping its title readable."""

    def fit_file_column(self, column=None, *_):
        if column == 1:
            return
        others = sum(self.columnWidth(i) for i in range(self.columnCount()) if i != 1)
        self.setColumnWidth(1, max(t.RESIZER_FILE_MINIMUM, self.viewport().width() - others))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_file_column()


class ResizerPage(QWidget):
    settings_requested = Signal()
    ALL_SCOPE = ("all", "")
    SINGLE_SCOPE = ("single", "")

    def __init__(self, workflow: WorkflowCoordinator | None = None, parent=None):
        super().__init__(parent)
        self.workflow = workflow
        self.workflow_jobs: dict[str, str] = {}
        self.folder_display_names: dict[str, str] = {}
        self.files: list[dict] = []
        self.folder_paths: list[str] = []
        self.visible_files: list[dict] = []
        self.active_scope = self.ALL_SCOPE
        self.excluded_folder_paths: set[str] = set()
        self.force_reprocess_paths: set[str] = set()
        self._processing = False
        self.resize_service = ResizeService(self)
        self.resize_service.item_finished.connect(self._item_finished)
        self.resize_service.batch_finished.connect(self._batch_finished)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.views = QStackedWidget()
        root.addWidget(self.views)

        workspace = QWidget()
        workspace_root = QVBoxLayout(workspace)
        workspace_root.setContentsMargins(t.PAGE_INSET, t.SECTION_GAP, t.PAGE_INSET, t.PAGE_INSET)
        workspace_root.setSpacing(t.ITEM_GAP)
        self.workspace_root = workspace_root
        self.views.addWidget(workspace)

        heading = QVBoxLayout()
        heading.setSpacing(t.LABEL_GAP)
        heading.addWidget(label("RexResizer", "pageTitle"))
        workspace_root.addLayout(heading)

        toolbar = ActionBar()
        self.toolbar = toolbar
        toolbar.setObjectName("articlesToolbar")
        toolbar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        for text, asset, callback in (
            ("База принтов", "database", self.show_database),
            ("Загрузить файлы", "folder", self.load_files),
            ("Очистить", "trash", self.clear),
        ):
            action = equip_icon(button(text, "articlesToolButton"), asset, text)
            action.clicked.connect(callback)
            toolbar.leading.addWidget(action)
        self.process_action = button("Обработать пачку")
        self.process_action.clicked.connect(self.process)
        toolbar.trailing.addWidget(self.process_action)
        self.process_all_action = button("Обработать все", "primaryButton")
        self.process_all_action.clicked.connect(self.process_all)
        toolbar.trailing.addWidget(self.process_all_action)
        self.continue_action = button("Подтвердить результаты")
        self.continue_action.setEnabled(False)
        self.continue_action.clicked.connect(self.complete_workflow_results)
        self.continue_action.installEventFilter(self)
        toolbar.trailing.addWidget(self.continue_action)
        workspace_root.addWidget(toolbar)

        self.body_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.body_splitter.setObjectName("resizerBodySplitter")
        self.body_splitter.setChildrenCollapsible(False)
        folders = QFrame()
        folders.setObjectName("panel")
        folders.setMinimumWidth(140)
        folders_layout = QVBoxLayout(folders)
        folders_layout.addWidget(label("Папки", "sectionTitle"))
        self.folder_list = QListWidget()
        self.folder_list.addItem("Все файлы · 0")
        self.folder_list.setCurrentRow(0)
        folders_layout.addWidget(self.folder_list)
        self.remove_folder_action = button("Убрать выбранную", "ghostButton")
        self.remove_folder_action.clicked.connect(self.remove_selected_folder)
        folders_layout.addWidget(self.remove_folder_action)
        self.body_splitter.addWidget(folders)
        files = QFrame()
        files.setObjectName("panel")
        files_layout = QVBoxLayout(files)
        group_defaults = QHBoxLayout()
        group_defaults.setSpacing(t.ITEM_GAP)
        group_defaults.addWidget(label("Для выбранной группы:", "muted"))
        store_label = label("Магазин", "muted")
        group_defaults.addWidget(store_label)
        self.global_store = QComboBox()
        self.global_store.setObjectName("resizerGlobalStore")
        self.global_store.currentTextChanged.connect(self.apply_global_store)
        store_label.setBuddy(self.global_store)
        group_defaults.addWidget(self.global_store)
        type_label = label("Тип", "muted")
        group_defaults.addWidget(type_label)
        self.global_type = QComboBox()
        self.global_type.setObjectName("resizerGlobalType")
        self.global_type.currentTextChanged.connect(self.apply_global_type)
        type_label.setBuddy(self.global_type)
        group_defaults.addWidget(self.global_type)
        group_defaults.addStretch()
        files_layout.addLayout(group_defaults)
        self.table = ResizerFileTable(0, 9)
        self.table.setObjectName("resizerTable")
        self.table.setHorizontalHeaderLabels(("", "Файл", "Размер", "Магазин", "Тип", "Расположение", "Ширина", "Высота", ""))
        self.table.verticalHeader().setVisible(False)
        table_header = self.table.horizontalHeader()
        table_header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        table_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        table_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        table_header.setSectionResizeMode(8, QHeaderView.ResizeMode.Fixed)
        for column in (3, 4, 5):
            table_header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        table_header.resizeSection(0, 42)
        table_header.resizeSection(8, 38)
        for column, width in ((2, 76), (3, 125), (4, 125), (5, 135), (6, 80), (7, 80)):
            table_header.resizeSection(column, width)
        table_header.sectionResized.connect(self.table.fit_file_column)
        self.table.verticalHeader().setDefaultSectionSize(t.ACTION_HEIGHT)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.itemChanged.connect(self._cell_changed)
        self.folder_list.currentItemChanged.connect(self._folder_selected)
        self.folder_list.itemChanged.connect(self._folder_check_changed)
        files_layout.addWidget(self.table)
        self.body_splitter.addWidget(files)
        self.body_splitter.setStretchFactor(0, 0)
        self.body_splitter.setStretchFactor(1, 1)
        workspace_root.addWidget(self.body_splitter, 1)
        QTimer.singleShot(0, self._set_initial_folder_width)
        self.status = label("Загрузите изображения или папку", "muted")
        workspace_root.addWidget(self.status)

        database_page = QWidget()
        database_root = QVBoxLayout(database_page)
        database_root.setContentsMargins(t.PAGE_INSET, t.SECTION_GAP, t.PAGE_INSET, t.PAGE_INSET)
        database_root.setSpacing(t.ITEM_GAP)
        database_header = QHBoxLayout()
        back = button("←  Назад", "articlesToolButton")
        self.database_back = back
        back.clicked.connect(lambda: self.views.setCurrentIndex(0))
        database_header.addWidget(back)
        database_header.addWidget(label("База принтов", "pageTitle"))
        database_header.addStretch()
        database_root.addLayout(database_header)
        self.database_root = database_root
        self.database = None
        self.views.addWidget(database_page)
        if self.workflow:
            self.refresh_workflow_jobs()

    def eventFilter(self, watched, event):
        if watched is self.continue_action and event.type() == QEvent.Type.EnabledChange:
            self._style_process_actions()
        return super().eventFilter(watched, event)

    def _style_process_actions(self):
        primary = self.continue_action if self.continue_action.isEnabled() else (
            self.process_action if self.active_scope[0] == "folder" and self.process_action.isEnabled()
            else self.process_all_action
        )
        for action in (self.process_action, self.process_all_action, self.continue_action):
            set_ui(action, role="primary" if action is primary else "secondary")

    def _set_initial_folder_width(self) -> None:
        try:
            available = self.body_splitter.width() - self.body_splitter.handleWidth()
        except RuntimeError:
            return
        if available > t.RESIZER_SPLIT:
            self.body_splitter.setSizes([t.RESIZER_SPLIT, available - t.RESIZER_SPLIT])

    @staticmethod
    def _natural_key(value: str) -> list:
        return [int(part) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", value)]

    @staticmethod
    def _folder_scope(path: str) -> tuple[str, str]:
        return ("folder", str(Path(path).resolve()))

    def _registered_folders(self) -> list[str]:
        return list(dict.fromkeys(str(Path(path).resolve()) for path in self.folder_paths))

    def _folder_display_name(self, path: str) -> str:
        resolved = str(Path(path).resolve())
        return self.folder_display_names.get(resolved, Path(path).name)

    def _folder_files(self, path: str) -> list[dict]:
        root = Path(path).resolve()
        return [data for data in self.files if Path(data["path"]).resolve().parent == root]

    def _single_files(self) -> list[dict]:
        folders = {Path(path).resolve() for path in self._registered_folders()}
        return [data for data in self.files if Path(data["path"]).resolve().parent not in folders]

    def _files_for_scope(self, scope=None) -> list[dict]:
        kind, value = scope or self.active_scope
        if kind == "folder":
            return self._folder_files(value)
        if kind == "single":
            return self._single_files()
        return list(self.files)

    @staticmethod
    def _output_for(data: dict) -> Path:
        path = Path(data["path"])
        return path.parent / OUTPUT_FOLDER / f"{path.stem}_print_300dpi{path.suffix}"

    def _folder_processed(self, path: str) -> bool:
        supported = [data for data in self._folder_files(path) if not data.get("unsupported")]
        return bool(supported) and all(self._output_for(data).is_file() for data in supported)

    def _scope_is_available(self, scope=None) -> bool:
        kind, value = scope or self.active_scope
        if kind == "all":
            return False
        if kind == "single":
            return bool(self._single_files())
        return (
            bool(self._folder_files(value))
            and value not in self.excluded_folder_paths
            and (not self._folder_processed(value) or value in self.force_reprocess_paths)
        )

    def _eligible_all_files(self) -> list[dict]:
        selected = list(self._single_files())
        for path in self._registered_folders():
            if path in self.excluded_folder_paths:
                continue
            if self._folder_processed(path) and path not in self.force_reprocess_paths:
                continue
            selected.extend(self._folder_files(path))
        return selected

    def _sync_global_controls(self, config: dict | None = None) -> None:
        config = config or load_resizer_config()
        supported = [data for data in self.visible_files if not data.get("unsupported")]
        stores = {str(data.get("store", "")) for data in supported}
        current_store = stores.pop() if len(stores) == 1 else ""
        types = {str(data.get("type", "")) for data in supported}
        current_type = types.pop() if len(types) == 1 else ""
        self.global_store.blockSignals(True)
        self.global_store.clear()
        self.global_store.addItems([""] + resizer_stores(config))
        self.global_store.setCurrentText(current_store)
        self.global_store.blockSignals(False)
        self.global_type.blockSignals(True)
        self.global_type.clear()
        if current_store:
            self.global_type.addItems([""] + resizer_store_types(current_store, config))
            self.global_type.setCurrentText(current_type)
        else:
            self.global_type.addItem("")
        self.global_type.setEnabled(bool(current_store and supported))
        self.global_type.blockSignals(False)
        self.global_store.setEnabled(bool(supported))

    def _update_action_states(self) -> None:
        if self._processing:
            self.process_action.setEnabled(False)
            self.process_all_action.setEnabled(False)
            active_action = self.process_action if self.process_action.property("uiRole") == "primary" else self.process_all_action
            active_action.setText("Обработка…")
            return
        self.process_action.setEnabled(self._scope_is_available())
        self.process_all_action.setEnabled(bool(self._eligible_all_files()))
        self.process_action.setText("Обработать пачку")
        self.process_all_action.setText("Обработать все")
        self.remove_folder_action.setEnabled(self.active_scope[0] == "folder")
        self._style_process_actions()

    def _resize_choice_columns(self, config: dict | None = None) -> None:
        for column in (3, 4, 5):
            for row in range(self.table.rowCount()):
                combo = self.table.cellWidget(row, column)
                if isinstance(combo, QComboBox):
                    combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
                    combo.setMinimumWidth(0)
                    combo.updateGeometry()
                    combo.setMinimumWidth(combo.sizeHint().width() + 6)
        self.table.horizontalHeader().resizeSections()

    def load_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Выберите изображения", "", "Images (*.png *.jpg *.jpeg *.bmp *.webp)")
        self.add_paths(paths)

    def add_paths(self, paths) -> int:
        candidates = []
        added_folder = ""
        for raw in paths:
            path = Path(raw)
            if path.is_dir():
                try:
                    folder_candidates = sorted(
                        (
                            item for item in path.iterdir()
                            if item.is_file() and item.suffix.casefold() in IMAGE_EXTENSIONS | BLOCKED_EXTENSIONS
                        ),
                        key=lambda item: self._natural_key(item.name),
                    )
                except OSError:
                    folder_candidates = []
                if folder_candidates:
                    added_folder = str(path.resolve())
                    if added_folder not in self.folder_paths:
                        self.folder_paths.append(added_folder)
                    candidates.extend(folder_candidates)
            else:
                candidates.append(path)
        known = {item["path"] for item in self.files}
        added = 0
        for path in candidates:
            suffix = path.suffix.casefold()
            if suffix not in IMAGE_EXTENSIONS | BLOCKED_EXTENSIONS:
                continue
            resolved = str(path.resolve())
            if resolved in known:
                continue
            if suffix in BLOCKED_EXTENSIONS:
                data = {
                    "path": resolved, "name": path.name, "base": path.stem, "size": "",
                    "store": "", "type": "", "placement": "", "width": "", "height": "",
                    "status": "Не обрабатывается RexResizer", "manual": False,
                    "manual_axes": set(), "generated_sizes": {}, "reference_type": "", "unsupported": True,
                }
            else:
                data = build_image_data(resolved)
            self.files.append(data)
            known.add(resolved)
            added += 1
        if added_folder:
            self.active_scope = self._folder_scope(added_folder)
        self._refresh_folders()
        self._render()
        self.status.setText(f"Загружено изображений: {len(self.files)}")
        return added

    def refresh_workflow_jobs(self) -> None:
        if not self.workflow:
            return
        self.files.clear()
        self.folder_paths.clear()
        self.excluded_folder_paths.clear()
        self.force_reprocess_paths.clear()
        self.active_scope = self.ALL_SCOPE
        self.workflow_jobs.clear()
        self.folder_display_names.clear()
        for job in self.workflow.jobs_for(WorkflowStage.RESIZER_REVIEW):
            if not job.print_folder or not Path(job.print_folder).is_dir():
                continue
            self.workflow_jobs[job.job_id] = job.print_folder
            folder = Path(job.print_folder)
            resolved_folder = str(folder.resolve())
            legacy_folder = folder.name == "Принты" and folder.parent.parent.name == "jobs"
            self.folder_display_names[resolved_folder] = Path(job.file_name).stem if legacy_folder else folder.name
            self.add_paths((job.print_folder,))
            root = Path(job.print_folder).resolve()
            for data in self.files:
                if Path(data["path"]).resolve().parent == root:
                    data["workflow_job_id"] = job.job_id
        self._refresh_folders()
        self._render()
        self.continue_action.setEnabled(False)

    def _refresh_folders(self) -> None:
        selected_scope = self.active_scope
        self.folder_list.blockSignals(True)
        self.folder_list.clear()
        all_item = QListWidgetItem(f"Все файлы · {len(self.files)}")
        all_item.setData(Qt.ItemDataRole.UserRole, self.ALL_SCOPE)
        self.folder_list.addItem(all_item)
        folders = sorted(self._registered_folders(), key=lambda value: self._natural_key(self._folder_display_name(value)))
        for path in folders:
            files = self._folder_files(path)
            if not files:
                continue
            processed = self._folder_processed(path)
            forced = path in self.force_reprocess_paths
            excluded = path in self.excluded_folder_paths
            blocked = sum(bool(data.get("unsupported")) for data in files)
            prefix = "✓ " if processed and not forced else ""
            item = QListWidgetItem(f"{prefix}{self._folder_display_name(path)} · {len(files)}")
            item.setData(Qt.ItemDataRole.UserRole, self._folder_scope(path))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked if excluded or (processed and not forced) else Qt.CheckState.Checked)
            if processed and not forced:
                item.setForeground(QColor(t.WARNING))
                item.setToolTip("Обработана ранее — включите, чтобы обработать повторно")
            elif excluded:
                item.setToolTip("Временно исключена из команды «Обработать все»")
            elif blocked:
                item.setToolTip(f"PDF/TIFF будут пропущены: {blocked}")
            else:
                item.setToolTip("Готова к обработке")
            self.folder_list.addItem(item)
        single_files = self._single_files()
        if single_files:
            single_item = QListWidgetItem(f"Отдельные файлы · {len(single_files)}")
            single_item.setData(Qt.ItemDataRole.UserRole, self.SINGLE_SCOPE)
            self.folder_list.addItem(single_item)
        matching = [
            self.folder_list.item(index)
            for index in range(self.folder_list.count())
            if self.folder_list.item(index).data(Qt.ItemDataRole.UserRole) == selected_scope
        ]
        if not matching:
            self.active_scope = self.ALL_SCOPE
            matching = [all_item]
        self.folder_list.setCurrentItem(matching[0])
        self.folder_list.blockSignals(False)
        self._update_action_states()

    def _folder_selected(self, current: QListWidgetItem | None, _previous=None) -> None:
        if current is None:
            return
        scope = current.data(Qt.ItemDataRole.UserRole)
        self.active_scope = tuple(scope) if isinstance(scope, (list, tuple)) else self.ALL_SCOPE
        self._render()

    def _folder_check_changed(self, item: QListWidgetItem) -> None:
        scope = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(scope, (list, tuple)) or scope[0] != "folder":
            return
        path = str(scope[1])
        if item.checkState() == Qt.CheckState.Checked:
            self.excluded_folder_paths.discard(path)
            if self._folder_processed(path):
                self.force_reprocess_paths.add(path)
        else:
            self.force_reprocess_paths.discard(path)
            if not self._folder_processed(path):
                self.excluded_folder_paths.add(path)
        self._refresh_folders()

    def _render(self) -> None:
        config = load_resizer_config()
        self.visible_files = self._files_for_scope()
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.visible_files))
        for row, data in enumerate(self.visible_files):
            preview = button("", "thumbnailButton")
            preview.setToolTip("Открыть миниатюру")
            preview.setIcon(QIcon(data["path"]))
            preview.setIconSize(QSize(28, 28))
            preview.clicked.connect(lambda _checked=False, current=data: ResizerPreviewDialog(current, self).exec())
            self.table.setCellWidget(row, 0, preview)
            name_item = QTableWidgetItem(str(data["name"]))
            name_item.setFlags(name_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if data.get("unsupported"):
                name_item.setForeground(QColor(t.DANGER))
            self.table.setItem(row, 1, name_item)
            size_input = self._cell_input(data["size"])
            size_input.editingFinished.connect(lambda current_row=row, field=size_input: self._field_edited(current_row, "size", field.text()))
            self.table.setCellWidget(row, 2, size_input)
            store_combo = QComboBox()
            store_combo.setObjectName("resizerCellCombo")
            store_combo.setProperty("resizerMainCell", True)
            store_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
            store_combo.addItems([""] + resizer_stores(config))
            store_combo.setCurrentText(data["store"])
            store_combo.currentTextChanged.connect(lambda value, current_row=row: self._combo_changed(current_row, "store", value))
            self.table.setCellWidget(row, 3, store_combo)
            type_combo = QComboBox()
            type_combo.setObjectName("resizerCellCombo")
            type_combo.setProperty("resizerMainCell", True)
            type_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
            type_combo.addItems([""] + resizer_store_types(data["store"], config))
            type_combo.setCurrentText(data["type"])
            type_combo.currentTextChanged.connect(lambda value, current_row=row: self._combo_changed(current_row, "type", value))
            self.table.setCellWidget(row, 4, type_combo)
            place_combo = QComboBox()
            place_combo.setObjectName("resizerCellCombo")
            place_combo.setProperty("resizerMainCell", True)
            place_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
            place_combo.addItems([""] + resizer_store_placements(data["store"], config))
            place_combo.setCurrentText(data["placement"])
            place_combo.currentTextChanged.connect(lambda value, current_row=row: self._combo_changed(current_row, "placement", value))
            self.table.setCellWidget(row, 5, place_combo)
            width_input = self._cell_input(data["width"])
            width_input.editingFinished.connect(lambda current_row=row, field=width_input: self._field_edited(current_row, "width", field.text()))
            self.table.setCellWidget(row, 6, width_input)
            height_input = self._cell_input(data["height"])
            height_input.editingFinished.connect(lambda current_row=row, field=height_input: self._field_edited(current_row, "height", field.text()))
            self.table.setCellWidget(row, 7, height_input)
            remove = button("×", "dangerCompactButton")
            remove.setAccessibleName("Убрать файл из списка")
            remove.setToolTip("Убрать файл из списка")
            remove.setFixedSize(28, 28)
            remove.clicked.connect(lambda _checked=False, current=data: self.remove_file(current))
            self.table.setCellWidget(row, 8, remove)
        self._resize_choice_columns(config)
        self.table.blockSignals(False)
        self._sync_global_controls(config)
        self._update_action_states()

    @staticmethod
    def _cell_input(value) -> QLineEdit:
        field = QLineEdit(str(value))
        field.setObjectName("resizerCellInput")
        field.setProperty("resizerMainCell", True)
        field.setTextMargins(6, 0, 6, 0)
        field.setAlignment(Qt.AlignmentFlag.AlignCenter)
        return field

    def _field_edited(self, row: int, key: str, value: str) -> None:
        if row >= len(self.visible_files):
            return
        source = self.visible_files[row]
        value = value.strip()
        if str(source.get(key, "")) == value:
            return
        source[key] = value
        config = load_resizer_config()
        if key == "size":
            apply_preset(source, clear_if_missing=True, config=config)
            self._sync_resizer_row(row, config)
        elif key in ("width", "height"):
            source["manual"] = True
            source.setdefault("manual_axes", set()).add(key)
            source["type"] = "Особенные"
            self._calculate_special_for_row(row)
            self._sync_resizer_base(source["base"], config)

    def _calculate_special_for_row(self, row: int) -> None:
        if row >= len(self.visible_files):
            return
        source = self.visible_files[row]
        manual_axes = source.get("manual_axes", set())
        entered_width = source["width"] if "width" in manual_axes else None
        entered_height = source["height"] if "height" in manual_axes else None
        candidates = reference_candidates(
            source["store"], source["placement"], source["size"], entered_width, entered_height
        )
        if not candidates:
            if "width" not in manual_axes:
                source["width"] = ""
            if "height" not in manual_axes:
                source["height"] = ""
            source["reference_type"] = ""
            source["generated_sizes"] = {}
            self.status.setText("Особенный размер сохранён без расчёта: не найден подходящий диапазон или тип")
            return
        minimum = candidates[0][1]
        tied = [name for name, distance in candidates if abs(distance - minimum) < 0.000001]
        reference = source.get("reference_type") if source.get("reference_type") in tied else ""
        if not reference and len(tied) > 1:
            reference, accepted = QInputDialog.getItem(
                self,
                "Тип-источник",
                "Несколько типов одинаково близки. Выберите источник расчёта:",
                tied,
                0,
                False,
            )
            if not accepted:
                source["generated_sizes"] = {}
                self.status.setText("Автоматический расчёт отменён")
                return
        elif not reference:
            reference = tied[0]
        plan = calculate_special_sizes(
            source["store"], source["placement"], source["size"], entered_width, entered_height, reference
        )
        for data in self.visible_files:
            if data["base"] != source["base"]:
                continue
            data["manual"] = True
            data["type"] = "Особенные"
            data["reference_type"] = reference
            data["generated_sizes"] = dict(plan.sizes)
            match = next((dimensions for size, dimensions in plan.sizes.items() if size.strip().casefold() == data["size"].strip().casefold()), None)
            if match:
                data["width"] = "" if match[0] is None else match[0]
                data["height"] = "" if match[1] is None else match[1]
        if plan.warnings:
            self.status.setText("Особенные · " + " · ".join(plan.warnings))
        else:
            self.status.setText(f"Особенные · источник: {reference} · рассчитано размеров: {len(plan.sizes)}")

    def _combo_changed(self, row: int, key: str, value: str) -> None:
        if row >= len(self.visible_files) or self.visible_files[row].get(key) == value:
            return
        source = self.visible_files[row]
        config = load_resizer_config()
        for data in self.visible_files:
            if data["base"] == source["base"]:
                data[key] = value
                data["manual"] = False
                data["manual_axes"] = set()
                data["reference_type"] = ""
                data["generated_sizes"] = {}
                apply_preset(data, clear_if_missing=True, config=config)
        self._sync_resizer_base(source["base"], config)

    @staticmethod
    def _sync_combo(combo: QComboBox | None, values: list[str], current: str) -> None:
        if not isinstance(combo, QComboBox):
            return
        combo.blockSignals(True)
        combo.clear()
        combo.addItems([""] + values)
        combo.setCurrentText(current)
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        combo.blockSignals(False)

    def _sync_resizer_row(self, row: int, config: dict) -> None:
        if row >= len(self.visible_files):
            return
        data = self.visible_files[row]
        self._sync_combo(self.table.cellWidget(row, 3), resizer_stores(config), data["store"])
        self._sync_combo(self.table.cellWidget(row, 4), resizer_store_types(data["store"], config), data["type"])
        self._sync_combo(self.table.cellWidget(row, 5), resizer_store_placements(data["store"], config), data["placement"])
        width_input = self.table.cellWidget(row, 6)
        height_input = self.table.cellWidget(row, 7)
        if isinstance(width_input, QLineEdit):
            width_input.setText(str(data["width"]))
        if isinstance(height_input, QLineEdit):
            height_input.setText(str(data["height"]))

    def _sync_resizer_base(self, base: str, config: dict) -> None:
        self.table.setUpdatesEnabled(False)
        try:
            for row, data in enumerate(self.visible_files):
                if data["base"] == base:
                    self._sync_resizer_row(row, config)
            self._resize_choice_columns(config)
        finally:
            self.table.setUpdatesEnabled(True)
            self.table.viewport().update()

    def _cell_changed(self, item: QTableWidgetItem) -> None:
        if item.row() >= len(self.visible_files):
            return
        keys = {1: "name"}
        key = keys.get(item.column())
        if not key:
            return
        self.visible_files[item.row()][key] = item.text().strip()

    def apply_global_store(self, value: str) -> None:
        if not value:
            return
        config = load_resizer_config()
        for data in self.visible_files:
            if data.get("unsupported"):
                continue
            data["store"] = value
            data["manual"] = False
            data["manual_axes"] = set()
            data["reference_type"] = ""
            data["generated_sizes"] = {}
            apply_preset(data, clear_if_missing=True, config=config)
        self._render()

    def apply_global_type(self, value: str) -> None:
        if not value:
            return
        config = load_resizer_config()
        for data in self.visible_files:
            if data.get("unsupported"):
                continue
            data["type"] = value
            data["manual"] = False
            data["manual_axes"] = set()
            data["reference_type"] = ""
            data["generated_sizes"] = {}
            apply_preset(data, clear_if_missing=True, config=config)
        self._render()

    def process(self) -> None:
        if not self._scope_is_available():
            return
        self._process_files(self._files_for_scope())

    def process_all(self) -> None:
        self._process_files(self._eligible_all_files())

    def _process_files(self, files: list[dict]) -> None:
        tasks = []
        task_files = []
        pending_history = []
        for data in files:
            if data.get("unsupported"):
                continue
            try:
                width = float(data["width"]) if str(data["width"]).strip() else None
                height = float(data["height"]) if str(data["height"]).strip() else None
                if not width and not height:
                    raise ValueError
            except ValueError:
                data["status"] = "Укажите размер"
                continue
            output_dir = Path(data["path"]).parent / OUTPUT_FOLDER
            output_dir.mkdir(parents=True, exist_ok=True)
            destination = output_dir / f"{Path(data['path']).stem}_print_300dpi{Path(data['path']).suffix}"
            tasks.append({
                "path": data["path"], "width": width, "height": height,
                "output": str(destination),
                "store": data.get("store", ""), "base": data.get("base", ""),
            })
            task_files.append(data)
            if data.get("manual") and data.get("generated_sizes"):
                rows = [
                    (data.get("store", ""), data["base"], size, dimensions[0], dimensions[1], data["store"], data["placement"], "Особенные", data.get("reference_type", ""))
                    for size, dimensions in data["generated_sizes"].items()
                    if dimensions[0] is not None or dimensions[1] is not None
                ]
            else:
                effective_type = "Особенные" if data.get("manual") else data["type"]
                rows = [(data.get("store", ""), data["base"], data["size"], width, height, data["store"], data["placement"], effective_type, data.get("reference_type", ""))]
            pending_history.append(rows)
            data["status"] = "Обработка…"
        if not tasks:
            self._render()
            if files and all(item.get("unsupported") for item in files):
                self._update_continue_state()
                self.status.setText("Поддерживаемых изображений нет · PDF/TIFF будут переданы без ресайза")
            else:
                QMessageBox.warning(self, "RexResizer", "Нет файлов с указанной шириной или высотой.")
            return
        self._task_files = task_files
        self._pending_history = pending_history
        self._processing = True
        self._update_action_states()
        self._render()
        self.resize_service.process(tasks)

    def _item_finished(self, task_index: int, success: bool, error: str) -> None:
        data = self._task_files[task_index]
        data["status"] = (f"Готово · {error}" if error else "Готово") if success else f"Ошибка: {error}"
        if success and task_index < len(self._pending_history):
            save_history(self._pending_history[task_index])

    def _batch_finished(self) -> None:
        self._processing = False
        for path in tuple(self.force_reprocess_paths):
            if self._folder_processed(path):
                self.force_reprocess_paths.discard(path)
        completed = sum(str(item["status"]).startswith("Готово") for item in self.files)
        self.status.setText(f"Обработка завершена · готово {completed} из {len(self.files)}")
        self._refresh_folders()
        self._render()
        self._update_continue_state()

    def _update_continue_state(self) -> None:
        supported = [item for item in self.files if not item.get("unsupported")]
        ready = all(str(item.get("status", "")).startswith("Готово") for item in supported)
        self.continue_action.setEnabled(bool(self.workflow_jobs) and bool(self.files) and ready)

    def complete_workflow_results(self) -> None:
        if not self.workflow or not self.continue_action.isEnabled():
            return
        try:
            for job_id, folder in list(self.workflow_jobs.items()):
                output = Path(folder) / OUTPUT_FOLDER
                self.workflow.complete_resize(job_id, output if output.is_dir() else folder)
        except Exception as error:
            QMessageBox.critical(self, "RexResizer", str(error))
            return
        self.refresh_workflow_jobs()

    def clear(self) -> None:
        self.files.clear()
        self.folder_paths.clear()
        self.folder_display_names.clear()
        self.excluded_folder_paths.clear()
        self.force_reprocess_paths.clear()
        self.active_scope = self.ALL_SCOPE
        self._refresh_folders()
        self._render()
        self.status.setText("Список очищен")

    def remove_selected_folder(self) -> None:
        item = self.folder_list.currentItem()
        scope = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not isinstance(scope, (list, tuple)) or scope[0] != "folder":
            return
        path = str(scope[1])
        self.files = [value for value in self.files if Path(value["path"]).parent != Path(path)]
        self.folder_paths = [value for value in self.folder_paths if value != path]
        self.folder_display_names.pop(str(Path(path).resolve()), None)
        self.excluded_folder_paths.discard(str(path))
        self.force_reprocess_paths.discard(str(path))
        self.active_scope = self.ALL_SCOPE
        self._refresh_folders()
        self._render()

    def remove_file(self, data: dict) -> None:
        self.files = [value for value in self.files if value is not data]
        parent = str(Path(data["path"]).resolve().parent)
        if parent in self.folder_paths and not self._folder_files(parent):
            self.folder_paths = [value for value in self.folder_paths if value != parent]
            self.folder_display_names.pop(parent, None)
            self.excluded_folder_paths.discard(parent)
            self.force_reprocess_paths.discard(parent)
            if self.active_scope == self._folder_scope(parent):
                self.active_scope = self.ALL_SCOPE
        self._refresh_folders()
        self._render()
        self._update_continue_state()

    def show_database(self) -> None:
        if self.database is None:
            self.database = PrintDatabaseDialog(self)
            self.database.setWindowFlags(Qt.WindowType.Widget)
            self.database_root.addWidget(self.database, 1)
        self.database.refresh_names()
        self.views.setCurrentIndex(1)


class FinalProcessingPage(RouteReviewPage):
    def __init__(self, workflow: WorkflowCoordinator | None = None, parent=None):
        self.workflow = workflow
        items = self._workflow_items(refresh_manual=True) if workflow else DEMO_FINAL_RESULTS
        super().__init__("Финальная обработка", "Конечные результаты", items, parent)

    def _workflow_items(self, refresh_manual: bool = False) -> list:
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
        self.items[:] = self._workflow_items(refresh_manual=True)
        self.rebuild_queue()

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
        for job_id in dict.fromkeys(item.workflow_id for item in self.items if item.workflow_id):
            job = self.workflow.repository.get_job(job_id)
            if job is None:
                continue
            plan = ExecutionPlan.from_dict(job.execution_plan)
            plan.final_actions = [
                PlannedAction(
                    "final", item.artifact_kind, destination.storage, destination.action,
                    destination.path, destination.node or "manual", item.source_node,
                )
                for item in self.items if item.workflow_id == job_id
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
    preview_cache: dict[tuple[str, int], object] = field(default_factory=dict)
    workflow_id: str = ""
    source_node: str = ""
    export_path: str = ""
    unsupported_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class MugLayoutEdit:
    kind: str
    entries: tuple[tuple[int, str, bool], ...]


@dataclass(frozen=True)
class MugLayoutComputed:
    result: LayoutResult
    tile_previews: tuple[object, ...]
    single_index: int
    single_preview: object | None


class MugLayoutWorkerSignals(QObject):
    finished = Signal(str, int, object)
    failed = Signal(str, int, str)


class MugLayoutWorker(QRunnable):
    def __init__(self, group_key: str, generation: int, paths: list[str], preset: CanvasPreset, margins: CanvasMargins, gap_mm: float, forced_solo_paths=(), preview_index: int = 0):
        super().__init__()
        self.group_key = group_key
        self.generation = generation
        self.paths = paths
        self.preset = preset
        self.margins = margins
        self.gap_mm = gap_mm
        self.forced_solo_paths = set(forced_solo_paths)
        self.preview_index = preview_index
        self.signals = MugLayoutWorkerSignals()

    def run(self) -> None:
        try:
            result = pack_prints(
                analyze_prints(self.paths), self.preset, self.margins,
                gap_mm=self.gap_mm,
                forced_solo_paths=self.forced_solo_paths,
            )
            tile_previews = tuple(
                render_sheet_preview(sheet, result.preset, result.margins, max_size=(360, 360))
                for sheet in result.sheets
            )
            single_index = max(0, min(self.preview_index, len(result.sheets) - 1))
            single_preview = (
                render_sheet_preview(result.sheets[single_index], result.preset, result.margins)
                if result.sheets else None
            )
            computed = MugLayoutComputed(result, tile_previews, single_index, single_preview)
        except Exception as error:
            self.signals.failed.emit(self.group_key, self.generation, str(error))
        else:
            self.signals.finished.emit(self.group_key, self.generation, computed)


class MugExportWorkerSignals(QObject):
    finished = Signal(object)
    failed = Signal(str)


class MugExportWorker(QRunnable):
    def __init__(self, tasks: list[tuple[LayoutResult, str, str]]):
        super().__init__()
        self.tasks = tasks
        self.signals = MugExportWorkerSignals()

    def run(self) -> None:
        try:
            outputs = []
            for result, directory, base_name in self.tasks:
                outputs.extend(export_layout(result, directory, base_name))
        except Exception as error:
            self.signals.failed.emit(str(error))
        else:
            self.signals.finished.emit(outputs)


class MugLayoutPreview(QLabel):
    remove_requested = Signal(str)
    solo_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("mugLayoutPreview")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(120, 120)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._source_pixmap = QPixmap()
        self._source_regions: list[tuple[tuple[int, int, int, int], str]] = []
        self._hit_regions: list[tuple[tuple[int, int, int, int], str]] = []
        self._forced_solo_paths: set[str] = set()

    def clear_preview(self, message: str) -> None:
        self._source_pixmap = QPixmap()
        self._source_regions.clear()
        self._hit_regions.clear()
        self._forced_solo_paths.clear()
        self.setPixmap(QPixmap())
        self.setText(message)

    def set_sheet(self, image, sheet, preset: CanvasPreset, forced_solo_paths=()) -> None:
        data = image.tobytes("raw", "RGBA")
        qt_image = QImage(data, image.width, image.height, QImage.Format.Format_RGBA8888).copy()
        self.setText("")
        self._source_pixmap = QPixmap.fromImage(qt_image)
        self._forced_solo_paths = set(forced_solo_paths)
        scale_x = image.width / preset.width_px
        scale_y = image.height / preset.height_px
        self._source_regions = [
            (
                (
                    round(placement.visible_bbox[0] * scale_x),
                    round(placement.visible_bbox[1] * scale_y),
                    round(placement.visible_bbox[2] * scale_x),
                    round(placement.visible_bbox[3] * scale_y),
                ),
                placement.item.path,
            )
            for placement in sheet.placements
        ]
        self._fit_sheet()

    def _fit_sheet(self) -> None:
        if self._source_pixmap.isNull():
            return
        available_width = max(1, self.width() - 24)
        available_height = max(1, self.height() - 24)
        fitted = self._source_pixmap.scaled(
            available_width,
            available_height,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.setPixmap(fitted)
        scale_x = fitted.width() / self._source_pixmap.width()
        scale_y = fitted.height() / self._source_pixmap.height()
        self._hit_regions = [
            (
                (
                    round(left * scale_x), round(top * scale_y),
                    round(right * scale_x), round(bottom * scale_y),
                ),
                path,
            )
            for (left, top, right, bottom), path in self._source_regions
        ]

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_sheet()

    def contextMenuEvent(self, event) -> None:
        pixmap = self.pixmap()
        if pixmap is None or pixmap.isNull():
            return super().contextMenuEvent(event)
        offset_x = (self.width() - pixmap.width()) // 2
        offset_y = (self.height() - pixmap.height()) // 2
        x = event.pos().x() - offset_x
        y = event.pos().y() - offset_y
        path = next((path for (left, top, right, bottom), path in reversed(self._hit_regions) if left <= x <= right and top <= y <= bottom), "")
        if not path:
            return super().contextMenuEvent(event)
        menu = QMenu(self)
        remove = menu.addAction("Удалить из раскладки")
        solo = menu.addAction("Переместить отдельно")
        solo.setEnabled(path not in self._forced_solo_paths)
        selected = menu.exec(event.globalPos())
        if selected is remove:
            self.remove_requested.emit(path)
        elif selected is solo:
            self.solo_requested.emit(path)

    def mousePressEvent(self, event) -> None:
        self.setFocus()
        super().mousePressEvent(event)


class MugLayoutTile(MugLayoutPreview):
    clicked = Signal(int)
    hovered = Signal(int, bool)

    def __init__(self, index: int, parent=None):
        super().__init__(parent)
        self.index = index
        self.setObjectName("mugLayoutTile")
        self.setMinimumSize(40, 40)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._fit_padding = 8

    def _fit_sheet(self) -> None:
        if self._source_pixmap.isNull():
            return
        available_width = max(1, self.width() - self._fit_padding)
        available_height = max(1, self.height() - self._fit_padding)
        fitted = self._source_pixmap.scaled(
            available_width, available_height,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.setPixmap(fitted)
        scale_x = fitted.width() / self._source_pixmap.width()
        scale_y = fitted.height() / self._source_pixmap.height()
        self._hit_regions = [
            ((round(left * scale_x), round(top * scale_y), round(right * scale_x), round(bottom * scale_y)), path)
            for (left, top, right, bottom), path in self._source_regions
        ]

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.index)
        super().mouseReleaseEvent(event)

    def enterEvent(self, event) -> None:
        self.hovered.emit(self.index, True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.hovered.emit(self.index, False)
        super().leaveEvent(event)


class MugLayoutTiles(QWidget):
    remove_requested = Signal(str)
    solo_requested = Signal(str)
    sheet_clicked = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("mugLayoutTiles")
        self.setMinimumSize(120, 120)
        self._result: LayoutResult | None = None
        self._forced_solo_paths: set[str] = set()
        self._tiles: list[MugLayoutTile] = []
        self._active_index = 0
        self._hovered_index = -1
        self._hover_cache: dict[int, QPixmap] = {}
        self._result_token = None
        self._hover_preview = QLabel(self)
        self._hover_preview.setObjectName("mugLayoutHoverPreview")
        self._hover_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hover_preview.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._hover_preview.hide()

    def clear_preview(self, message: str = "") -> None:
        for tile in self._tiles:
            tile.hide()
            tile.deleteLater()
        self._tiles.clear()
        self._result = None
        self._result_token = None
        self._hovered_index = -1
        self._hover_cache.clear()
        self._hover_preview.hide()

    def set_result(self, result: LayoutResult, forced_solo_paths=(), active_index: int = 0, preview_images=(), result_token=None) -> None:
        if result_token is not None and result_token == self._result_token:
            self.set_active_index(max(0, min(active_index, len(result.sheets) - 1)))
            return
        self.clear_preview()
        self._result = result
        self._result_token = result_token
        self._forced_solo_paths = set(forced_solo_paths)
        self._active_index = max(0, min(active_index, len(result.sheets) - 1))
        cached_images = list(preview_images)
        for index, sheet in enumerate(result.sheets):
            tile = MugLayoutTile(index, self)
            tile.setToolTip(f"Лист {index + 1}")
            image = cached_images[index] if index < len(cached_images) else render_sheet_preview(sheet, result.preset, result.margins, max_size=(360, 360))
            tile.set_sheet(image, sheet, result.preset, self._forced_solo_paths)
            tile.remove_requested.connect(self.remove_requested)
            tile.solo_requested.connect(self.solo_requested)
            tile.clicked.connect(self.sheet_clicked)
            tile.hovered.connect(self._tile_hovered)
            tile.show()
            self._tiles.append(tile)
        self._layout_tiles()
        self.set_active_index(self._active_index)

    def set_active_index(self, index: int) -> None:
        self._active_index = index
        for tile in self._tiles:
            tile.setProperty("active", tile.index == index)
            tile.style().unpolish(tile)
            tile.style().polish(tile)

    def _layout_tiles(self) -> None:
        count = len(self._tiles)
        if not count or not self._result:
            return
        gap = 8
        width = max(1, self.width())
        height = max(1, self.height())
        aspect = self._result.preset.width_px / self._result.preset.height_px
        best_columns = 1
        best_scale = -1.0
        for columns in range(1, count + 1):
            rows = (count + columns - 1) // columns
            cell_width = (width - gap * (columns - 1)) / columns
            cell_height = (height - gap * (rows - 1)) / rows
            scale = min(cell_width / aspect, cell_height)
            if scale > best_scale:
                best_scale = scale
                best_columns = columns
        rows = (count + best_columns - 1) // best_columns
        cell_width = max(1, (width - gap * (best_columns - 1)) // best_columns)
        cell_height = max(1, (height - gap * (rows - 1)) // rows)
        for index, tile in enumerate(self._tiles):
            row, column = divmod(index, best_columns)
            tile.setGeometry(column * (cell_width + gap), row * (cell_height + gap), cell_width, cell_height)
        self._hover_preview.raise_()

    def _tile_hovered(self, index: int, entered: bool) -> None:
        if not entered:
            if self._hovered_index == index:
                self._hovered_index = -1
                self._hover_preview.hide()
            return
        if not self._result or not (0 <= index < len(self._result.sheets)):
            return
        self._hovered_index = index
        source = self._hover_cache.get(index)
        if source is None:
            image = render_sheet_preview(
                self._result.sheets[index], self._result.preset, self._result.margins,
                max_size=(720, 560),
            )
            data = image.tobytes("raw", "RGBA")
            source = QPixmap.fromImage(QImage(data, image.width, image.height, QImage.Format.Format_RGBA8888).copy())
            self._hover_cache[index] = source
        fitted = source.scaled(
            max(1, round(self.width() * 0.72)), max(1, round(self.height() * 0.82)),
            Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation,
        )
        self._hover_preview.setPixmap(fitted)
        popup_width, popup_height = fitted.width() + 20, fitted.height() + 20
        self._hover_preview.setGeometry(
            (self.width() - popup_width) // 2, (self.height() - popup_height) // 2,
            popup_width, popup_height,
        )
        self._hover_preview.show()
        self._hover_preview.raise_()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._layout_tiles()
        if self._hovered_index >= 0:
            self._tile_hovered(self._hovered_index, True)


class MugPresetDialog(QDialog):
    def __init__(self, preset: CanvasPreset | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Пресет холста")
        self.setFixedWidth(390)
        root = QVBoxLayout(self)
        root.setContentsMargins(t.DIALOG_INSET, t.DIALOG_INSET, t.DIALOG_INSET, t.DIALOG_INSET)
        root.setSpacing(t.PANEL_INSET)
        root.addWidget(label("Пресет холста", "dialogTitle"))
        form = QFormLayout()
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
        preferences = preferences or MugLayoutPreferences()
        self.setWindowTitle("Настройки холста")
        self.setModal(False)
        self.setFixedWidth(440)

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
        self.gap = QDoubleSpinBox()
        self.gap.setRange(0.0, 50.0)
        self.gap.setDecimals(1)
        self.gap.setSingleStep(0.5)
        self.gap.setSuffix(" мм")
        self.gap.setValue(preferences.gap_mm)
        self.gap.valueChanged.connect(lambda _value: self.settings_changed.emit())
        gap_row.addRow("Зазор между принтами", self.gap)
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
        preset = self.preset_store.create(*dialog.values())
        self.reload_presets(preset.key)
        self.settings_changed.emit()

    def edit_preset(self) -> None:
        preset = self.current_preset()
        if not preset or preset.builtin:
            return
        dialog = MugPresetDialog(preset, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        name, width, height = dialog.values()
        updated = CanvasPreset(preset.key, name, width, height, False)
        self.preset_store.update(updated)
        self.reload_presets(updated.key)
        self.settings_changed.emit()

    def delete_preset(self) -> None:
        preset = self.current_preset()
        if not preset or preset.builtin:
            return
        answer = QMessageBox.question(self, "Удаление пресета", f"Удалить пресет «{preset.name}»?")
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.preset_store.delete(preset.key)
        self.reload_presets()
        self.settings_changed.emit()


class MugLayoutPage(QWidget):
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
        self.tile_detail = False
        self.thread_pool = QThreadPool.globalInstance()
        self._workers = []

        root = QVBoxLayout(self)
        root.setContentsMargins(t.PAGE_INSET, t.SECTION_GAP, t.PAGE_INSET, t.PAGE_INSET)
        root.setSpacing(t.ITEM_GAP)
        header = QHBoxLayout()
        page_title = label("Автораскладка принтов кружек", "pageTitle")
        page_title.setWordWrap(False)
        header.addWidget(page_title)
        header.addStretch()
        self.canvas_settings_button = button("Настройки холста", "secondaryButton")
        self.canvas_settings_button.clicked.connect(self.show_canvas_settings)
        header.addWidget(self.canvas_settings_button)
        self.summary = set_ui(label("Добавьте PNG или JPG", "tag"), tone="info")
        header.addWidget(self.summary)
        root.addLayout(header)

        body = QHBoxLayout()
        body.setSpacing(t.PANEL_INSET)
        controls = QFrame()
        controls.setObjectName("panel")
        controls.setFixedWidth(340)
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
        self.group_list.setMinimumHeight(t.MUG_LIST_MINIMUM)
        self.group_list.currentItemChanged.connect(self._group_selected)
        controls_layout.addWidget(self.group_list, 1)
        controls_layout.addWidget(label("ПРИНТЫ В ПАПКЕ", "eyebrow"))
        self.print_list = QListWidget()
        self.print_list.setObjectName("mugPrintList")
        self.print_list.setMinimumHeight(t.MUG_LIST_MINIMUM)
        self.print_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.print_list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.print_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        controls_layout.addWidget(self.print_list, 1)
        controls_layout.addWidget(label("ИТОГОВОЕ ИМЯ", "eyebrow"))
        self.base_name = QLineEdit("Автораскладка")
        self.base_name.setAccessibleName("Итоговое имя")
        self.base_name.setPlaceholderText("Автораскладка")
        self.base_name.textChanged.connect(self._base_name_changed)
        controls_layout.addWidget(self.base_name)
        controls_layout.addWidget(label("ПАПКА РЕЗУЛЬТАТА", "eyebrow"))
        output_row = QHBoxLayout()
        self.output_path = QLineEdit()
        self.output_path.setAccessibleName("Папка результата")
        self.output_path.setReadOnly(True)
        self.output_path.setPlaceholderText("Выберите папку")
        self.output_path.setText(self.preferences.output_path)
        output_row.addWidget(self.output_path, 1)
        choose_output = equip_icon(button("", "compactButton"), "more", "Выбрать папку результата", icon_only=True)
        choose_output.clicked.connect(self.choose_output)
        output_row.addWidget(choose_output)
        controls_layout.addLayout(output_row)
        self.export_button = button("Экспортировать PNG", "primaryButton")
        self.export_button.setEnabled(False)
        self.export_button.clicked.connect(self.export)
        controls_layout.addWidget(self.export_button)
        self.confirm_workflow_button = button("Подтвердить и продолжить", "primaryButton")
        self.confirm_workflow_button.clicked.connect(self.confirm_workflow_export)
        self.confirm_workflow_button.hide()
        controls_layout.addWidget(self.confirm_workflow_button)
        body.addWidget(controls)

        self.preview_panel = QFrame()
        self.preview_panel.setObjectName("panel")
        self.preview_panel.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        preview_layout = QVBoxLayout(self.preview_panel)
        preview_layout.setContentsMargins(t.PANEL_INSET, t.PANEL_INSET, t.PANEL_INSET, t.PANEL_INSET)
        preview_layout.setSpacing(t.ITEM_GAP)
        preview_header = QHBoxLayout()
        preview_header.addWidget(label("Предпросмотр", "sectionTitle"))
        self.back_to_tiles_button = button("← Назад", "ghostButton")
        self.back_to_tiles_button.clicked.connect(self.back_to_tiles)
        self.back_to_tiles_button.hide()
        preview_header.addWidget(self.back_to_tiles_button)
        preview_header.addStretch()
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
        self.preview_stack = QStackedWidget()
        self.preview_image = MugLayoutPreview()
        self.preview_image.remove_requested.connect(self.remove_path_from_current_group)
        self.preview_image.solo_requested.connect(self.move_path_to_separate_sheet)
        self.preview_tiles = MugLayoutTiles()
        self.preview_tiles.remove_requested.connect(self.remove_path_from_current_group)
        self.preview_tiles.solo_requested.connect(self.move_path_to_separate_sheet)
        self.preview_tiles.sheet_clicked.connect(self.open_tile_sheet)
        self.preview_stack.addWidget(self.preview_image)
        self.preview_stack.addWidget(self.preview_tiles)
        preview_layout.addWidget(self.preview_stack, 1)
        self.status = label("Рамка принта: 21,6 × 9,7 см · 300 ppi", "muted")
        preview_layout.addWidget(self.status)
        body.addWidget(self.preview_panel, 1)
        root.addLayout(body, 1)

        self.canvas_settings = MugCanvasSettingsDialog(self.preset_store, self, preferences=self.preferences)
        self.canvas_settings.settings_changed.connect(self._canvas_settings_changed)
        self.preset_combo = self.canvas_settings.preset_combo
        self.preset_detail = self.canvas_settings.preset_detail
        self.margin_fields = self.canvas_settings.margin_fields
        self.add_preset_button = self.canvas_settings.add_preset_button
        self.edit_preset_button = self.canvas_settings.edit_preset_button
        self.delete_preset_button = self.canvas_settings.delete_preset_button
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
        self._update_preview()

    def refresh_workflow_jobs(self) -> None:
        if not self.workflow:
            return
        jobs = self.workflow.jobs_for(WorkflowStage.MUG_LAYOUT_REVIEW)
        wanted = {f"workflow:{job.job_id}" for job in jobs}
        self.groups[:] = [group for group in self.groups if not group.workflow_id or group.key in wanted]
        existing = {group.key for group in self.groups}
        for job in jobs:
            key = f"workflow:{job.job_id}"
            if key in existing:
                continue
            root = Path(job.print_folder)
            candidates = sorted(path for path in root.rglob("*") if path.is_file()) if root.is_dir() else []
            supported = [path for path in candidates if path.suffix.casefold() in MUG_IMAGE_EXTENSIONS]
            unsupported = tuple(str(path) for path in candidates if path.suffix.casefold() not in MUG_IMAGE_EXTENSIONS)
            group = MugLayoutGroup(
                key=key,
                title=f"{job.store} · {Path(job.file_name).stem}",
                root_path=str(root),
                base_name=Path(job.file_name).stem,
                workflow_id=job.job_id,
                source_node="mug_layout",
                export_path=str(self.workflow.mug_layout_output(job.job_id)),
                unsupported_paths=unsupported,
            )
            self.groups.append(group)
            self._add_files_to_group(group, supported)
            if group.paths:
                self.schedule_layout(group.key)
        selected = self.current_group().key if self.current_group() else (f"workflow:{jobs[0].job_id}" if jobs else "")
        self._refresh_group_list(selected)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh_workflow_jobs()

    def current_preset(self) -> CanvasPreset | None:
        return self.canvas_settings.current_preset()

    def reload_presets(self, selected_key: str = "") -> None:
        self.canvas_settings.reload_presets(selected_key)
        self.schedule_layout()

    def _preset_changed(self, _index: int = -1) -> None:
        self.canvas_settings._preset_changed(_index)

    def current_margins(self) -> CanvasMargins:
        return self.canvas_settings.current_margins()

    def current_gap_mm(self) -> float:
        return self.canvas_settings.current_gap_mm()

    def _save_preferences(self) -> None:
        preset = self.current_preset()
        self.preferences = MugLayoutPreferences(
            preset.key if preset else "a4-portrait",
            self.current_gap_mm(),
            self.current_margins(),
            self.output_path.text(),
        )
        self.preferences_store.save(self.preferences)

    def _canvas_settings_changed(self) -> None:
        self._save_preferences()
        self.schedule_layout()

    def _margins_changed(self, _value: float) -> None:
        self.schedule_layout()

    def show_canvas_settings(self) -> None:
        self.canvas_settings.show()
        self.canvas_settings.raise_()
        self.canvas_settings.activateWindow()

    def choose_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Выберите принты", "", "Изображения (*.png *.jpg *.jpeg)")
        self.add_paths(paths)

    def choose_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Выберите папку с принтами")
        if path:
            self.add_paths([path])

    def add_paths(self, paths) -> int:
        added = 0
        select_key = ""
        changed_keys = []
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
                    group = MugLayoutGroup(key, path.name or root, root)
                    self.groups.append(group)
                try:
                    candidates = sorted(
                        (item for item in path.rglob("*") if item.is_file() and item.suffix.casefold() in MUG_IMAGE_EXTENSIONS),
                        key=lambda item: str(item).casefold(),
                    )
                except OSError:
                    candidates = []
                group_added = self._add_files_to_group(group, candidates)
                added += group_added
                if group_added:
                    group.undo_stack.clear()
                    group.redo_stack.clear()
                    changed_keys.append(group.key)
                select_key = key
            elif path.is_file() and path.suffix.casefold() in MUG_IMAGE_EXTENSIONS:
                group = self._group(self.LOOSE_GROUP_KEY)
                if group is None:
                    group = MugLayoutGroup(self.LOOSE_GROUP_KEY, "Отдельные файлы")
                    self.groups.append(group)
                group_added = self._add_files_to_group(group, [path])
                added += group_added
                if group_added:
                    group.undo_stack.clear()
                    group.redo_stack.clear()
                    changed_keys.append(group.key)
                select_key = self.LOOSE_GROUP_KEY
        self._refresh_group_list(select_key)
        for key in dict.fromkeys(changed_keys):
            self.schedule_layout(key)
        if changed_keys:
            self._refresh_group_list(select_key)
        return added

    def _add_files_to_group(self, group: MugLayoutGroup, candidates) -> int:
        existing = {path.casefold() for path in group.paths}
        added = 0
        for path in candidates:
            try:
                resolved = str(path.resolve())
            except OSError:
                resolved = str(path.absolute())
            key = resolved.casefold()
            if key in existing:
                continue
            existing.add(key)
            group.paths.append(resolved)
            added += 1
        return added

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
            state = "расчёт…" if group.calculating else f"принтов: {len(group.paths)} · листов: {sheets}"
            if errors:
                state += f" · ошибок: {errors}"
            if group.workflow_id:
                state = f"задание конвейера · {state}"
            if group.unsupported_paths:
                state += f" · неподдерживаемых: {len(group.unsupported_paths)}"
            item = QListWidgetItem(f"{group.title}\n{state}")
            item.setData(Qt.ItemDataRole.UserRole, group.key)
            item.setToolTip(group.root_path or "Файлы, выбранные отдельно")
            if errors:
                item.setForeground(QColor(t.DANGER))
            self.group_list.addItem(item)
            if group.key == selected_key:
                selected_row = row
        if self.groups:
            self.group_list.setCurrentRow(selected_row)
        self.group_list.blockSignals(False)
        self._group_selected(self.group_list.currentItem(), None)

    def _group_selected(self, current, _previous) -> None:
        group = self._group(current.data(Qt.ItemDataRole.UserRole)) if current else None
        self.remove_group_button.setEnabled(group is not None and not group.workflow_id)
        self.print_list.clear()
        self.base_name.blockSignals(True)
        self.base_name.setText(group.base_name if group else "Автораскладка")
        self.base_name.setEnabled(group is not None)
        self.base_name.blockSignals(False)
        if group:
            errors = {item.path: item.error for item in group.result.errors} if group.result else {}
            for path in group.paths:
                error = errors.get(path, "")
                suffix = " · отдельно" if path in group.forced_solo_paths else ""
                item = QListWidgetItem(f"⚠ {Path(path).name}{suffix} · {error}" if error else f"{Path(path).name}{suffix}")
                item.setData(Qt.ItemDataRole.UserRole, path)
                item.setToolTip(path)
                if error:
                    item.setForeground(QColor(t.DANGER))
                self.print_list.addItem(item)
        self._update_preview()
        self._update_summary_and_export()
        self._update_workflow_controls()

    def _update_workflow_controls(self) -> None:
        group = self.current_group()
        workflow_group = bool(group and group.workflow_id)
        self.confirm_workflow_button.setVisible(workflow_group)
        exported = bool(
            workflow_group and group.export_path and Path(group.export_path).is_dir()
            and any(Path(group.export_path).rglob("*.png"))
        )
        self.confirm_workflow_button.setEnabled(exported)
        set_ui(self.export_button, role="secondary" if exported else "primary")
        set_ui(self.confirm_workflow_button, role="primary" if exported else "secondary")
        self.output_path.setText(group.export_path if workflow_group else self.preferences.output_path)
        self.output_path.setToolTip(group.root_path if workflow_group else "")
        if workflow_group and group.unsupported_paths:
            self.status.setText(f"Неподдерживаемых файлов: {len(group.unsupported_paths)} · преобразуйте их перед раскладкой")

    def remove_selected_files(self) -> None:
        group = self.current_group()
        if not group:
            return
        selected = {item.data(Qt.ItemDataRole.UserRole) for item in self.print_list.selectedItems()}
        if not selected:
            return
        entries = tuple((index, path, path in group.forced_solo_paths) for index, path in enumerate(group.paths) if path in selected)
        self._apply_remove_edit(group, MugLayoutEdit("remove", entries), record=True)

    def remove_path_from_current_group(self, path: str) -> None:
        group = self.current_group()
        if not group or path not in group.paths:
            return
        entry = (group.paths.index(path), path, path in group.forced_solo_paths)
        self._apply_remove_edit(group, MugLayoutEdit("remove", (entry,)), record=True)

    def move_path_to_separate_sheet(self, path: str) -> None:
        group = self.current_group()
        if not group or path not in group.paths or path in group.forced_solo_paths:
            return
        edit = MugLayoutEdit("solo", ((group.paths.index(path), path, False),))
        group.forced_solo_paths.add(path)
        self._record_print_edit(group, edit)
        self.schedule_layout(group.key)

    def _record_print_edit(self, group: MugLayoutGroup, edit: MugLayoutEdit) -> None:
        group.undo_stack.append(edit)
        group.redo_stack.clear()

    def _apply_remove_edit(self, group: MugLayoutGroup, edit: MugLayoutEdit, *, record: bool) -> None:
        removed = {path for _index, path, _forced in edit.entries}
        group.paths = [path for path in group.paths if path not in removed]
        group.forced_solo_paths.difference_update(removed)
        if record:
            self._record_print_edit(group, edit)
        self.schedule_layout(group.key)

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
        group.redo_stack.append(edit)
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
        group.undo_stack.append(edit)
        self.schedule_layout(group.key)

    def remove_current_group(self) -> None:
        group = self.current_group()
        if not group:
            return
        self.groups = [value for value in self.groups if value.key != group.key]
        self._refresh_group_list()
        self._update_summary_and_export()

    def clear(self) -> None:
        self.groups.clear()
        self.group_list.clear()
        self.print_list.clear()
        self._update_preview()
        self._update_summary_and_export()

    def schedule_layout(self, group_key: str = "") -> None:
        targets = [self._group(group_key)] if group_key else list(self.groups)
        for group in (value for value in targets if value is not None):
            self._generation_counter += 1
            group.generation = self._generation_counter
            group.result = None
            group.preview_cache.clear()
            group.calculating = bool(group.paths and self.current_preset())
            if not group.paths or not self.current_preset():
                group.calculating = False
                continue
            generation = group.generation
            QTimer.singleShot(120, lambda key=group.key, value=generation: self._start_layout(key, value))
        self.status.setText("Анализ прозрачности и подбор комбинаций…" if any(group.calculating for group in self.groups) else "Рамка принта: 21,6 × 9,7 см · 300 ppi")
        self._refresh_group_list(group_key)
        self._update_summary_and_export()

    def _start_layout(self, group_key: str, generation: int) -> None:
        group = self._group(group_key)
        if not group or generation != group.generation or not group.paths or not self.current_preset():
            return
        worker = MugLayoutWorker(
            group.key, generation, list(group.paths), self.current_preset(), self.current_margins(),
            self.current_gap_mm(), group.forced_solo_paths, group.preview_index,
        )
        worker.signals.finished.connect(self._layout_finished)
        worker.signals.failed.connect(self._layout_failed)
        self._workers.append(worker)
        self.thread_pool.start(worker)

    def _layout_finished(self, group_key: str, generation: int, computed) -> None:
        self._workers = [worker for worker in self._workers if not (getattr(worker, "group_key", None) == group_key and getattr(worker, "generation", None) == generation)]
        group = self._group(group_key)
        if not group or generation != group.generation:
            return
        if isinstance(computed, MugLayoutComputed):
            result = computed.result
            for index, image in enumerate(computed.tile_previews):
                group.preview_cache[("tile", index)] = image
            if computed.single_preview is not None:
                group.preview_cache[("single", computed.single_index)] = computed.single_preview
        else:
            result = computed
        group.result = result
        group.calculating = False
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

    def _update_preview(self) -> None:
        group = self.current_group()
        result = group.result if group else None
        sheets = result.sheets if result else ()
        if not sheets:
            if group and group.calculating:
                message = "Расчёт раскладки…"
            elif result and result.errors:
                message = "Исправьте ошибки отмеченных файлов"
            elif group:
                message = "В папке нет принтов для раскладки"
            else:
                message = "Добавьте папки или отдельные принты"
            self.preview_image.clear_preview(message)
            self.preview_tiles.clear_preview(message)
            self.preview_stack.setCurrentWidget(self.preview_image)
            self.back_to_tiles_button.hide()
            self.sheet_label.setText("Нет листов")
            self.previous_button.setEnabled(False)
            self.next_button.setEnabled(False)
            return
        group.preview_index = max(0, min(group.preview_index, len(sheets) - 1))
        if self.preview_mode == "tiles" and not self.tile_detail:
            previews = [self._cached_sheet_preview(group, index, "tile", (360, 360)) for index in range(len(sheets))]
            self.preview_tiles.set_result(
                result, group.forced_solo_paths, group.preview_index,
                previews, (group.key, group.generation),
            )
            self.preview_stack.setCurrentWidget(self.preview_tiles)
            self.back_to_tiles_button.hide()
            self.sheet_label.setText(f"Листов: {len(sheets)}")
            self.previous_button.setEnabled(group.preview_index > 0)
            self.next_button.setEnabled(group.preview_index + 1 < len(sheets))
            return
        sheet = sheets[group.preview_index]
        image = self._cached_sheet_preview(group, group.preview_index, "single", (920, 680))
        self.preview_image.set_sheet(image, sheet, result.preset, group.forced_solo_paths)
        self.preview_stack.setCurrentWidget(self.preview_image)
        self.back_to_tiles_button.setVisible(self.preview_mode == "tiles" and self.tile_detail)
        self.sheet_label.setText(f"Лист {group.preview_index + 1} из {len(sheets)}")
        self.previous_button.setEnabled(group.preview_index > 0)
        self.next_button.setEnabled(group.preview_index + 1 < len(sheets))

    def _cached_sheet_preview(self, group: MugLayoutGroup, index: int, kind: str, max_size: tuple[int, int]):
        key = (kind, index)
        image = group.preview_cache.get(key)
        if image is None:
            result = group.result
            if result is None or not (0 <= index < len(result.sheets)):
                return None
            image = render_sheet_preview(result.sheets[index], result.preset, result.margins, max_size=max_size)
            group.preview_cache[key] = image
        return image

    def change_sheet(self, offset: int) -> None:
        group = self.current_group()
        if not group or not group.result:
            return
        group.preview_index = max(0, min(group.preview_index + offset, len(group.result.sheets) - 1))
        if self.preview_mode == "tiles" and not self.tile_detail:
            self.preview_tiles.set_active_index(group.preview_index)
            self.previous_button.setEnabled(group.preview_index > 0)
            self.next_button.setEnabled(group.preview_index + 1 < len(group.result.sheets))
            return
        self._update_preview()

    def set_preview_mode(self, mode: str) -> None:
        self.preview_mode = mode if mode in {"single", "tiles"} else "single"
        self.tile_detail = False
        self.single_view_button.setChecked(self.preview_mode == "single")
        self.tiles_view_button.setChecked(self.preview_mode == "tiles")
        self._update_preview()

    def open_tile_sheet(self, index: int) -> None:
        group = self.current_group()
        if not group or not group.result or not (0 <= index < len(group.result.sheets)):
            return
        group.preview_index = index
        self.preview_mode = "tiles"
        self.tile_detail = True
        self.tiles_view_button.setChecked(True)
        self._update_preview()

    def back_to_tiles(self) -> None:
        if self.preview_mode != "tiles":
            return
        self.tile_detail = False
        self._update_preview()

    def _base_name_changed(self, value: str) -> None:
        group = self.current_group()
        if group:
            group.base_name = value
            try:
                validate_output_basename(value)
            except ValueError as error:
                self.status.setText(str(error))
            else:
                if group.result:
                    self.status.setText("Экспорт заблокирован · исправьте отмеченные файлы" if group.result.errors else "Раскладка готова · рамки и поля не экспортируются")
        self._update_summary_and_export()

    def _valid_base_names(self) -> bool:
        try:
            for group in self.groups:
                if group.paths:
                    validate_output_basename(group.base_name)
        except ValueError:
            return False
        return True

    def _update_summary_and_export(self) -> None:
        total_prints = sum(len(group.paths) for group in self.groups)
        total_sheets = sum(len(group.result.sheets) for group in self.groups if group.result)
        total_errors = sum(len(group.result.errors) for group in self.groups if group.result)
        calculating = any(group.calculating for group in self.groups)
        set_ui(self.summary, tone="danger" if total_errors else "success" if total_sheets else "info")
        self.summary.setText(f"Папок: {len(self.groups)} · листов: {total_sheets} · принтов: {total_prints}" if self.groups else "Добавьте PNG или JPG")
        ready_groups = [group for group in self.groups if group.paths]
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
        self.export_button.setEnabled(ready)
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

    def export(self) -> None:
        current = self.current_group()
        candidates = [current] if current and current.workflow_id else self.groups
        ready_groups = [
            group for group in candidates
            if group and group.paths and group.result and group.result.sheets
            and not group.result.errors and not group.unsupported_paths
        ]
        if not ready_groups or len(ready_groups) != len([group for group in candidates if group and group.paths]):
            return
        if current and current.workflow_id:
            self.output_path.setText(current.export_path)
        elif not self.output_path.text():
            self.choose_output()
        if not self.output_path.text():
            return
        directory = Path(self.output_path.text())
        folder_names = self._export_folder_names(ready_groups)
        tasks = []
        targets = []
        for group, folder_name in zip(ready_groups, folder_names):
            base_name = validate_output_basename(group.base_name)
            target_directory = directory / folder_name
            tasks.append((group.result, str(target_directory), base_name))
            targets.extend(target_directory / f"{base_name}_{index:03d}.png" for index in range(1, len(group.result.sheets) + 1))
        source_keys = {str(Path(path).resolve()).casefold() for group in self.groups for path in group.paths}
        if any(str(path.resolve()).casefold() in source_keys for path in targets):
            QMessageBox.warning(self, "Экспорт", "Папка результата содержит один из исходных файлов под именем автораскладки.")
            return
        existing = [path for path in targets if path.exists()]
        if existing:
            answer = QMessageBox.question(
                self, "Замена файлов",
                f"Будут заменены существующие файлы: {len(existing)}. Продолжить?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.export_button.setEnabled(False)
        self.export_button.setText("Экспорт PNG…")
        self.status.setText("Экспорт PNG…")
        worker = MugExportWorker(tasks)
        worker.signals.finished.connect(self._export_finished)
        worker.signals.failed.connect(self._export_failed)
        self._workers.append(worker)
        self.thread_pool.start(worker)

    def _export_finished(self, outputs) -> None:
        self._workers = [worker for worker in self._workers if not isinstance(worker, MugExportWorker)]
        self.export_button.setText("Экспортировать PNG")
        self._update_summary_and_export()
        self.status.setText(f"Экспорт завершён · файлов: {len(outputs)}")
        self._update_workflow_controls()
        QMessageBox.information(self, "Автораскладка", f"Сохранено файлов: {len(outputs)}")

    def confirm_workflow_export(self) -> None:
        group = self.current_group()
        if not self.workflow or not group or not group.workflow_id:
            return
        try:
            self.workflow.complete_mug_layout(group.workflow_id, group.export_path)
        except ValueError as error:
            QMessageBox.warning(self, "Автораскладка", str(error))
            return
        self.refresh_workflow_jobs()

    def _export_failed(self, error: str) -> None:
        self._workers = [worker for worker in self._workers if not isinstance(worker, MugExportWorker)]
        self.export_button.setText("Экспортировать PNG")
        self._update_summary_and_export()
        self.status.setText("Ошибка экспорта")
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


class RoutePreviewDialog(DeliveryReviewDialog):
    def __init__(self, parent=None):
        super().__init__(DEMO_FINAL_RESULTS, parent)


class HistoryPage(QWidget):
    def __init__(self, workflow: WorkflowCoordinator | None = None, parent=None):
        super().__init__(parent)
        self.workflow = workflow
        root = QVBoxLayout(self)
        root.setContentsMargins(t.PAGE_INSET, t.SECTION_GAP, t.PAGE_INSET, t.PAGE_INSET)
        root.setSpacing(t.ITEM_GAP)
        root.addWidget(label("История", "pageTitle"))
        panel = QFrame()
        panel.setObjectName("panel")
        panel_layout = QVBoxLayout(panel)
        self.table = QTableWidget(0, 5)
        table = self.table
        table.setHorizontalHeaderLabels(("Поставка", "Магазин", "Маркетплейс", "Результат", "Завершено"))
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.setAlternatingRowColors(True)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        panel_layout.addWidget(table)
        self.empty_message = label("Завершённых поставок пока нет", "muted")
        panel_layout.addWidget(self.empty_message)
        root.addWidget(panel, 1)
        self.refresh()

    def refresh(self) -> None:
        if not self.workflow:
            return
        jobs = self.workflow.repository.completed_jobs()
        self.empty_message.setVisible(not jobs)
        self.table.setRowCount(len(jobs))
        for row_index, job in enumerate(jobs):
            result = "Завершено" if job.stage == WorkflowStage.COMPLETED else (job.error or "Ошибка")
            values = (job.file_name, job.store, job.marketplace, result, job.updated_at.replace("T", " ")[:16])
            for column, value in enumerate(values):
                self.table.setItem(row_index, column, QTableWidgetItem(str(value)))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()


class SizeRangesDialog(QDialog):
    def __init__(self, store: str, parent=None):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle(f"Диапазоны размеров · {store}")
        self.resize(700, 480)
        root = QVBoxLayout(self)
        root.addWidget(label("Порядок диапазонов используется для расчёта переходов размеров.", "muted"))
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(("Название диапазона", "Размеры через пробел"))
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().resizeSection(0, 210)
        root.addWidget(self.table, 1)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(450)
        self._save_timer.timeout.connect(self._save_quietly)
        controls = QHBoxLayout()
        add_range = button("＋ Добавить", "secondaryButton")
        add_range.clicked.connect(self.add_range)
        remove_range = button("Удалить", "ghostButton")
        remove_range.clicked.connect(self.remove_ranges)
        move_up = button("↑ Выше", "ghostButton")
        move_up.clicked.connect(lambda: self.move_current(-1))
        move_down = button("↓ Ниже", "ghostButton")
        move_down.clicked.connect(lambda: self.move_current(1))
        controls.addWidget(add_range)
        controls.addWidget(remove_range)
        controls.addWidget(move_up)
        controls.addWidget(move_down)
        controls.addStretch()
        self.save_state = label("Изменения сохраняются автоматически", "muted")
        controls.addWidget(self.save_state)
        done = button("Готово", "primaryButton")
        done.clicked.connect(self._finish)
        controls.addWidget(done)
        root.addLayout(controls)
        self._loading_ranges = True
        for value in resizer_store_ranges(store):
            self._insert(value)
        self._loading_ranges = False
        self.table.itemChanged.connect(self._schedule_save)

    def _insert(self, value: dict) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        name = QTableWidgetItem(value.get("name", ""))
        name.setData(Qt.ItemDataRole.UserRole, value.get("id") or new_size_range()["id"])
        self.table.setItem(row, 0, name)
        self.table.setItem(row, 1, QTableWidgetItem(" ".join(value.get("sizes", []))))

    def add_range(self) -> None:
        self._insert(new_size_range())
        self.table.setCurrentCell(self.table.rowCount() - 1, 0)
        self._schedule_save()

    def remove_ranges(self) -> None:
        for row in sorted({item.row() for item in self.table.selectedItems()}, reverse=True):
            self.table.removeRow(row)
        self._schedule_save()

    def move_current(self, offset: int) -> None:
        row = self.table.currentRow()
        target = row + offset
        if row < 0 or target < 0 or target >= self.table.rowCount():
            return
        values = []
        for column in range(2):
            item = self.table.takeItem(row, column)
            values.append((item.text(), item.data(Qt.ItemDataRole.UserRole)))
        self.table.removeRow(row)
        self.table.insertRow(target)
        for column, (text, user_data) in enumerate(values):
            item = QTableWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, user_data)
            self.table.setItem(target, column, item)
        self.table.setCurrentCell(target, 0)
        self._schedule_save()

    def _schedule_save(self, *_args) -> None:
        if not getattr(self, "_loading_ranges", False):
            self.save_state.setText("Сохранение…")
            self._save_timer.start()

    def _range_values(self) -> list[dict]:
        values = []
        for row in range(self.table.rowCount()):
            name_item = self.table.item(row, 0)
            sizes_item = self.table.item(row, 1)
            values.append({
                "id": name_item.data(Qt.ItemDataRole.UserRole) if name_item else new_size_range()["id"],
                "name": name_item.text().strip() if name_item else "",
                "sizes": sizes_item.text().split() if sizes_item else [],
            })
        return values

    def _save_quietly(self) -> bool:
        try:
            save_store_ranges(self.store, self._range_values())
        except ValueError as error:
            self.save_state.setText(str(error))
            return False
        self.save_state.setText("Сохранено")
        return True

    def _finish(self) -> None:
        self._save_timer.stop()
        if self._save_quietly():
            self.accept()

    def save(self) -> None:
        self._finish()


class RexResizerSettingsWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.config = load_resizer_config()
        self.current_store = ""
        root = QHBoxLayout(self)
        inset(root)
        root.setSpacing(t.PANEL_INSET)
        side = QFrame()
        side.setObjectName("softPanel")
        side.setFixedWidth(225)
        side_layout = QVBoxLayout(side)
        side_layout.addWidget(label("Магазины", "sectionTitle"))
        self.store_list = QListWidget()
        self.store_list.currentTextChanged.connect(self.select_store)
        side_layout.addWidget(self.store_list, 1)
        add_store = button("＋ Добавить магазин", "secondaryButton")
        add_store.clicked.connect(self.add_store)
        side_layout.addWidget(add_store)
        remove_store = button("Удалить магазин", "dangerButton")
        remove_store.clicked.connect(self.remove_store)
        side_layout.addWidget(remove_store)
        root.addWidget(side)

        content = QFrame()
        content.setObjectName("softPanel")
        layout = QVBoxLayout(content)
        title_row = QHBoxLayout()
        self.title = label("Настройки RexResizer", "detailTitle")
        title_row.addWidget(self.title)
        title_row.addStretch()
        self.ranges_button = button("Диапазоны размеров", "secondaryButton")
        self.ranges_button.setEnabled(False)
        self.ranges_button.clicked.connect(self.open_ranges)
        title_row.addWidget(self.ranges_button)
        layout.addLayout(title_row)
        selectors = QHBoxLayout()
        self.type_combo = QComboBox()
        self.place_combo = QComboBox()
        self.type_combo.currentTextChanged.connect(self.load_sizes)
        self.place_combo.currentTextChanged.connect(self.load_sizes)
        selectors.addWidget(label("Тип:", "muted"))
        selectors.addWidget(self.type_combo, 1)
        add_type = equip_icon(button("", "compactButton"), "add", "Добавить тип", icon_only=True)
        add_type.clicked.connect(lambda: self.add_value("types", self.type_combo))
        selectors.addWidget(add_type)
        selectors.addWidget(label("Расположение:", "muted"))
        selectors.addWidget(self.place_combo, 1)
        add_place = equip_icon(button("", "compactButton"), "add", "Добавить расположение", icon_only=True)
        add_place.clicked.connect(lambda: self.add_value("placements", self.place_combo))
        selectors.addWidget(add_place)
        layout.addLayout(selectors)
        self.sizes = QTableWidget(0, 5)
        self.sizes.setObjectName("resizerPresetTable")
        self.sizes.setHorizontalHeaderLabels(("Диапазон / размер", "Ширина (см)", "Высота (см)", "Δ ширины", "Δ высоты"))
        self.sizes.verticalHeader().setVisible(False)
        self.sizes.verticalHeader().setDefaultSectionSize(36)
        self.sizes.verticalHeader().setMinimumSectionSize(36)
        self.sizes.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.sizes.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.sizes.itemChanged.connect(self._preset_value_changed)
        layout.addWidget(self.sizes, 1)
        row_actions = QHBoxLayout()
        self.add_size_button = button("＋ Добавить строку", "secondaryButton")
        self.add_size_button.clicked.connect(self.add_size)
        self.delete_size_button = button("Удалить выбранные", "ghostButton")
        self.delete_size_button.clicked.connect(self.delete_sizes)
        row_actions.addWidget(self.add_size_button)
        row_actions.addWidget(self.delete_size_button)
        row_actions.addStretch()
        self.save_state = label("Изменения сохраняются автоматически", "muted")
        row_actions.addWidget(self.save_state)
        layout.addLayout(row_actions)
        root.addWidget(content, 1)
        self.refresh_stores()

    def refresh_stores(self, selected: str = "") -> None:
        self.config = load_resizer_config()
        self.store_list.blockSignals(True)
        self.store_list.clear()
        self.store_list.addItems(list(self.config.get("stores", {})))
        self.store_list.blockSignals(False)
        if self.store_list.count():
            matches = self.store_list.findItems(selected, Qt.MatchFlag.MatchExactly) if selected else []
            self.store_list.setCurrentItem(matches[0] if matches else self.store_list.item(0))

    def select_store(self, store: str) -> None:
        if not store:
            return
        self.current_store = store
        self.ranges_button.setEnabled(True)
        self.title.setText(f"Пресеты: {store}")
        self.type_combo.blockSignals(True)
        self.place_combo.blockSignals(True)
        self.type_combo.clear()
        self.place_combo.clear()
        self.type_combo.addItems(resizer_store_types(store))
        self.place_combo.addItems(resizer_store_placements(store))
        self.type_combo.blockSignals(False)
        self.place_combo.blockSignals(False)
        self.load_sizes()

    def load_sizes(self) -> None:
        self._loading_presets = True
        self.sizes.setRowCount(0)
        if not self.current_store or not self.type_combo.currentText() or not self.place_combo.currentText():
            self._loading_presets = False
            return
        ranges = resizer_store_ranges(self.current_store)
        store_data = load_resizer_config().get("stores", {}).get(self.current_store, {})
        range_values = store_data.get("range_presets", {}).get(self.type_combo.currentText(), {}).get(self.place_combo.currentText(), {})
        for size_range in ranges:
            dimensions = range_values.get(size_range["id"])
            if isinstance(dimensions, (list, tuple)) and len(dimensions) >= 2:
                self._insert_preset_row(size_range["name"], dimensions[0], dimensions[1], size_range["id"])
        values = store_data.get("presets", {}).get(self.type_combo.currentText(), {}).get(self.place_combo.currentText(), {})
        for size, dimensions in values.items():
            self._insert_preset_row(size, dimensions[0], dimensions[1])
        self._loading_presets = False
        self._refresh_preset_deltas()

    def _insert_preset_row(self, target: str = "", width=None, height=None, range_id: str = "") -> None:
        row = self.sizes.rowCount()
        self.sizes.insertRow(row)
        selector = QComboBox()
        selector.setObjectName("resizerPresetTarget")
        selector.setFixedHeight(t.DENSE_TARGET)
        selector.setEditable(True)
        selector.lineEdit().setPlaceholderText("Размер или диапазон")
        selector.addItem("", "")
        selected_index = -1
        for size_range in resizer_store_ranges(self.current_store):
            selector.addItem(size_range["name"], size_range["id"])
            if range_id and size_range["id"] == range_id:
                selected_index = selector.count() - 1
        if selected_index >= 0:
            selector.setCurrentIndex(selected_index)
        else:
            selector.setEditText(str(target or ""))
        selector.currentTextChanged.connect(self._refresh_preset_deltas)
        selector.activated.connect(self._preset_selector_committed)
        selector.lineEdit().editingFinished.connect(self._preset_selector_committed)
        self.sizes.setCellWidget(row, 0, selector)
        self.sizes.setItem(row, 1, QTableWidgetItem("" if width is None else str(width)))
        self.sizes.setItem(row, 2, QTableWidgetItem("" if height is None else str(height)))
        for column in (3, 4):
            item = QTableWidgetItem("—")
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.sizes.setItem(row, column, item)

    def _range_id_for_row(self, row: int) -> str:
        selector = self._preset_selector(row)
        if not isinstance(selector, QComboBox):
            return ""
        text = normalise_resizer_size(selector.currentText())
        for size_range in resizer_store_ranges(self.current_store):
            if normalise_resizer_size(size_range["name"]) == text:
                return size_range["id"]
        return ""

    @staticmethod
    def _preset_number(item: QTableWidgetItem | None):
        try:
            return float(item.text().strip()) if item and item.text().strip() else None
        except ValueError:
            return None

    def _preset_value_changed(self, item: QTableWidgetItem) -> None:
        if not getattr(self, "_loading_presets", False) and item.column() in (1, 2):
            self._refresh_preset_deltas()
            self.save_sizes(quiet=True)

    def _preset_selector(self, row: int) -> QComboBox | None:
        widget = self.sizes.cellWidget(row, 0)
        if isinstance(widget, QComboBox):
            return widget
        return widget.findChild(QComboBox) if widget else None

    def _preset_selector_committed(self, *_args) -> None:
        if getattr(self, "_loading_presets", False):
            return
        self._refresh_preset_deltas()
        self.save_sizes(quiet=True)

    def _refresh_preset_deltas(self) -> None:
        if getattr(self, "_loading_presets", False):
            return
        configured = resizer_store_ranges(self.current_store)
        order = {value["id"]: index for index, value in enumerate(configured)}
        rows = {}
        for row in range(self.sizes.rowCount()):
            range_id = self._range_id_for_row(row)
            if range_id:
                rows[range_id] = row
        self._loading_presets = True
        try:
            for range_id, row in rows.items():
                index = order.get(range_id, -1)
                previous_id = configured[index - 1]["id"] if index > 0 else ""
                previous_row = rows.get(previous_id)
                for value_column, delta_column in ((1, 3), (2, 4)):
                    current = self._preset_number(self.sizes.item(row, value_column))
                    previous = self._preset_number(self.sizes.item(previous_row, value_column)) if previous_row is not None else None
                    value = current - previous if current is not None and previous is not None else None
                    self.sizes.item(row, delta_column).setText("—" if value is None else f"{value:+g}")
            for row in range(self.sizes.rowCount()):
                if not self._range_id_for_row(row):
                    self.sizes.item(row, 3).setText("—")
                    self.sizes.item(row, 4).setText("—")
        finally:
            self._loading_presets = False

    def add_size(self) -> None:
        self._insert_preset_row()
        selector = self._preset_selector(self.sizes.rowCount() - 1)
        if isinstance(selector, QComboBox):
            selector.setFocus()

    def delete_sizes(self) -> None:
        rows = {index.row() for index in self.sizes.selectionModel().selectedRows()}
        if not rows and self.sizes.currentRow() >= 0:
            rows.add(self.sizes.currentRow())
        for row in sorted(rows, reverse=True):
            self.sizes.removeRow(row)
        self._refresh_preset_deltas()
        self.save_sizes(quiet=True)

    def save_sizes(self, quiet: bool = False) -> bool:
        range_values = {}
        size_values = {}
        try:
            for row in range(self.sizes.rowCount()):
                selector = self._preset_selector(row)
                size = selector.currentText().strip() if isinstance(selector, QComboBox) else ""
                width_text = self.sizes.item(row, 1).text().strip()
                height_text = self.sizes.item(row, 2).text().strip()
                if not size:
                    continue
                width = float(width_text) if width_text else None
                height = float(height_text) if height_text else None
                if width is None and height is None:
                    raise ValueError(f"Для размера {size} не указаны значения")
                range_id = self._range_id_for_row(row)
                target = range_values if range_id else size_values
                key = range_id or size
                normalised_keys = {normalise_resizer_size(value) for value in target}
                if normalise_resizer_size(key) in normalised_keys:
                    raise ValueError(f"Размер или диапазон {size} указан повторно")
                target[key] = [width, height]
        except (ValueError, AttributeError) as error:
            self.save_state.setText(str(error))
            if not quiet:
                QMessageBox.warning(self, "RexResizer", str(error))
            return False
        save_range_presets(self.current_store, self.type_combo.currentText(), self.place_combo.currentText(), range_values)
        save_resizer_preset(self.current_store, self.type_combo.currentText(), self.place_combo.currentText(), size_values)
        ranges = {value["id"]: value for value in resizer_store_ranges(self.current_store)}
        for range_id, dimensions in range_values.items():
            size_range = ranges.get(range_id)
            if size_range:
                sync_database_range_dimensions(
                    self.current_store,
                    self.type_combo.currentText(),
                    self.place_combo.currentText(),
                    size_range["sizes"],
                    dimensions[0],
                    dimensions[1],
                )
        self.save_state.setText("Сохранено")
        return True

    def open_ranges(self) -> None:
        if not self.current_store:
            return
        if SizeRangesDialog(self.current_store, self).exec():
            self.load_sizes()

    def add_store(self) -> None:
        name, accepted = QInputDialog.getText(self, "Новый магазин", "Название:")
        name = name.strip()
        if not accepted or not name:
            return
        config = load_resizer_config()
        config["stores"].setdefault(name, {"types": ["Обычные", "Дети", "Особенные"], "placements": ["Грудь", "Спина"], "presets": {}})
        save_resizer_config(config)
        self.refresh_stores(name)

    def remove_store(self) -> None:
        if not self.current_store:
            return
        config = load_resizer_config()
        config.get("stores", {}).pop(self.current_store, None)
        save_resizer_config(config)
        self.current_store = ""
        self.refresh_stores()

    def add_value(self, key: str, combo: QComboBox) -> None:
        if not self.current_store:
            return
        value, accepted = QInputDialog.getText(self, "Новое значение", "Название:")
        value = value.strip()
        if not accepted or not value:
            return
        config = load_resizer_config()
        collection = config["stores"][self.current_store].setdefault(key, [])
        if value not in collection:
            collection.append(value)
            save_resizer_config(config)
        self.select_store(self.current_store)
        combo.setCurrentText(value)


class SettingsPage(QWidget):
    settings_changed = Signal(object)

    def __init__(self, workspace_settings: WorkspaceSettings | None = None, parent=None):
        super().__init__(parent)
        self.workspace_settings = workspace_settings or load_workspace_settings()
        root = QVBoxLayout(self)
        root.setContentsMargins(t.PAGE_INSET, t.SECTION_GAP, t.PAGE_INSET, t.PAGE_INSET)
        root.setSpacing(t.ITEM_GAP)
        root.addWidget(label("Настройки", "pageTitle"))
        tabs = QTabWidget()
        tabs.addTab(scroll_content(self._general_tab()), "Общее")
        self.articles_settings = ArticlesSettingsWidget()
        tabs.addTab(self.articles_settings, "RexArticles")
        tabs.addTab(scroll_content(RexResizerSettingsWidget()), "RexResizer")
        self.tabs = tabs
        root.addWidget(tabs, 1)

    def _general_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(t.SECTION_GAP, t.SECTION_GAP, t.SECTION_GAP, t.SECTION_GAP)
        layout.setSpacing(t.PANEL_INSET)

        panel = QFrame()
        panel.setObjectName("softPanel")
        panel.setMaximumWidth(820)
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(t.PAGE_INSET, t.SECTION_GAP, t.PAGE_INSET, t.PAGE_INSET)
        panel_layout.setSpacing(t.ITEM_GAP)
        panel_layout.addWidget(label("Рабочий путь", "sectionTitle"))
        panel_layout.addWidget(label("Общая папка для найденных принтов и результатов обработки.", "muted"))

        parent_row = QHBoxLayout()
        self.working_parent_path = QLineEdit(self.workspace_settings.working_parent)
        self.working_parent_path.setObjectName("workingParentPath")
        self.working_parent_path.setReadOnly(True)
        parent_row.addWidget(self.working_parent_path, 1)
        choose = button("Выбрать папку", "secondaryButton")
        choose.clicked.connect(self._choose_working_parent)
        parent_row.addWidget(choose)
        panel_layout.addLayout(parent_row)

        panel_layout.addWidget(label("ИТОГОВАЯ РАБОЧАЯ ПАПКА", "eyebrow"))
        self.working_folder_path = QLineEdit(str(self.workspace_settings.working_root))
        self.working_folder_path.setObjectName("workingFolderPath")
        self.working_folder_path.setReadOnly(True)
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
        layout.addStretch()
        return page

    def _choose_working_parent(self) -> None:
        selected = QFileDialog.getExistingDirectory(self, "Выберите рабочую папку", self.workspace_settings.working_parent)
        if not selected:
            return
        self.workspace_settings = WorkspaceSettings(selected)
        save_workspace_settings(self.workspace_settings)
        self.working_parent_path.setText(selected)
        self.working_folder_path.setText(str(self.workspace_settings.working_root))
        self.settings_changed.emit(self.workspace_settings)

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
        asset_name = {
            "Поставки": "supplies.svg",
            "Маршруты поставок": "supplies.svg",
            "RexArticles": "search.svg",
            "RexResizer": "resizer.svg",
            "Финальная обработка": "final-processing.svg",
            "Автораскладка принтов кружек": "mug-layout.svg",
            "История": "history.svg",
            "Настройки": "settings.svg",
        }.get(title)
        if asset_name:
            self.icon_label = QLabel()
            self.icon_label.setObjectName("navIcon")
            source = QPixmap(str(Path(__file__).parent / "assets" / asset_name))
            source = source.scaled(t.NAV_ICON_SIZE, t.NAV_ICON_SIZE, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            tinted = QPixmap(source.size())
            tinted.fill(Qt.GlobalColor.transparent)
            painter = QPainter(tinted)
            painter.drawPixmap(0, 0, source)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            painter.fillRect(tinted.rect(), QColor(t.TEXT))
            painter.end()
            self.icon_label.setPixmap(tinted)
        else:
            self.icon_label = label(icon, "navIcon")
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
        ("▣", "Маршруты поставок"),
        ("⌕", "RexArticles"),
        ("↔", "RexResizer"),
        ("➜", "Финальная обработка"),
        ("▦", "Автораскладка принтов кружек"),
        ("◷", "История"),
        ("⚙", "Настройки"),
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("sidebar")
        self._expanded = False
        self.setFixedWidth(t.NAV_WIDTH)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(t.ITEM_GAP, t.SECTION_GAP, t.ITEM_GAP, t.SECTION_GAP)
        layout.setSpacing(t.ITEM_GAP)
        brand = QHBoxLayout()
        mark = label("R", "brandMark")
        mark.setFixedSize(t.NAV_TARGET, t.NAV_TARGET)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand.addWidget(mark)
        self.brand_title = label("Rex Workspace", "brand")
        brand.addWidget(self.brand_title)
        brand.addStretch()
        layout.addLayout(brand)
        layout.addSpacing(15)
        self.work_caption = label("РАБОТА", "navCaption")
        self.work_caption.setFixedHeight(14)
        layout.addWidget(self.work_caption)
        group = QButtonGroup(self)
        group.setExclusive(True)
        self.buttons = []
        self.navigation_dividers = []
        for index, (icon, title) in enumerate(self.NAVIGATION):
            if index in (4, 5):
                layout.addSpacing(6)
                divider = QFrame()
                divider.setObjectName("navDivider")
                divider.setFixedHeight(1)
                layout.addWidget(divider)
                self.navigation_dividers.append(divider)
                layout.addSpacing(6)
            if index == 5:
                self.system_caption = label("СИСТЕМА", "navCaption")
                self.system_caption.setFixedHeight(0)
                layout.addWidget(self.system_caption)
            nav = NavigationButton(icon, title)
            nav.clicked.connect(partial(self.page_selected.emit, index))
            group.addButton(nav)
            self.buttons.append(nav)
            layout.addWidget(nav)
        self.buttons[0].setChecked(True)
        layout.addStretch()
        self._animation = None
        self.set_expanded(False, animate=False)

    def set_expanded(self, expanded: bool, *, animate: bool = True) -> None:
        self._expanded = False
        self._set_content_visible(False)
        self.setFixedWidth(t.NAV_WIDTH)

    def _set_content_visible(self, visible: bool) -> None:
        self.brand_title.setVisible(visible)
        # Captions keep their height while collapsed so navigation icons never jump.
        self.work_caption.setText("РАБОТА" if visible else "")
        self.system_caption.setText("СИСТЕМА" if visible else "")
        for nav in self.buttons:
            nav.set_expanded(visible)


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
        self.pages.addWidget(ResizerPage())
        self.pages.addWidget(FinalProcessingPage(self.workflow))
        self.pages.addWidget(MugLayoutPage(mug_preset_store, preferences_store=mug_preferences_store))
        self.pages.addWidget(HistoryPage(self.workflow))
        self.pages.addWidget(SettingsPage(self.workspace_settings))
        self.articles_page = self.pages.widget(1)
        self.resizer_page = self.pages.widget(2)
        self.mug_layout_page = self.pages.widget(4)
        self.settings_page = self.pages.widget(6)
        self.articles_page.settings_requested.connect(self.open_rexarticles_settings)
        self.articles_page.busy_changed.connect(lambda busy: self.settings_page.articles_settings.setEnabled(not busy))
        self.articles_page.pdf_import_requested.connect(self.open_pdf_import)
        self.resizer_page.settings_requested.connect(self.open_rexresizer_settings)
        self.sidebar.page_selected.connect(self.pages.setCurrentIndex)
        self.pages.currentChanged.connect(self._refresh_page)
        self.settings_page.settings_changed.connect(self._workspace_settings_changed)
        layout.addWidget(self.sidebar)
        layout.addWidget(self.pages, 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        available = event.size().width() - t.NAV_WIDTH
        margin = t.SECTION_GAP if available < t.COMPACT_BREAKPOINT else t.PAGE_INSET
        for layout in (
            self.articles_page.centralWidget().layout(), self.resizer_page.workspace_root,
            self.resizer_page.database_root, self.mug_layout_page.layout(),
            self.pages.widget(5).layout(), self.settings_page.layout(),
        ):
            inset(layout, margin)

    def _workspace_settings_changed(self, settings: WorkspaceSettings) -> None:
        self.workspace_settings = settings
        self.workflow.settings = settings
        self.articles_page._sync_output_folder()

    def closeEvent(self, event) -> None:
        # Late parser results must not reopen setup dialogs after the window closes.
        try:
            self.ingestion.result_ready.disconnect()
        except RuntimeError:
            pass
        self.articles_page.stop_workers()
        super().closeEvent(event)

    def _refresh_page(self, index: int) -> None:
        page = self.pages.widget(index)
        refresh = getattr(page, "refresh_workflow_jobs", None)
        if callable(refresh):
            refresh()
        elif isinstance(page, HistoryPage):
            page.refresh()

    def dragEnterEvent(self, event) -> None:
        if self.pages.currentIndex() not in (0, 1, 2, 4):
            event.ignore()
            return
        if event.mimeData().hasUrls():
            paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
            if self.pages.currentIndex() == 2:
                valid = any(Path(path).is_dir() or Path(path).suffix.casefold() in IMAGE_EXTENSIONS for path in paths)
            elif self.pages.currentIndex() == 4:
                valid = any(Path(path).is_dir() or Path(path).suffix.casefold() in MUG_IMAGE_EXTENSIONS for path in paths)
            else:
                valid = any(Path(path).is_dir() or Path(path).suffix.casefold() == ".pdf" for path in paths)
            if valid:
                event.acceptProposedAction()
                return
        event.ignore()

    def dropEvent(self, event) -> None:
        if self.pages.currentIndex() not in (0, 1, 2, 4):
            event.ignore()
            return
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if self.pages.currentIndex() == 2:
            if self.resizer_page.add_paths(paths):
                event.acceptProposedAction()
            else:
                event.ignore()
            return
        if self.pages.currentIndex() == 4:
            if self.mug_layout_page.add_paths(paths):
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
        self.pages.widget(0).add_pdf_paths(paths)

    def open_rexarticles_settings(self) -> None:
        self.pages.setCurrentIndex(6)
        self.sidebar.buttons[6].setChecked(True)
        self.settings_page.tabs.setCurrentIndex(1)

    def open_rexresizer_settings(self) -> None:
        self.pages.setCurrentIndex(6)
        self.sidebar.buttons[6].setChecked(True)
        self.settings_page.tabs.setCurrentIndex(2)


def create_application(argv=None) -> QApplication:
    app = QApplication.instance() or QApplication(argv or sys.argv)
    app.setApplicationName("Rex Workspace")
    app.setOrganizationName("Rex")
    apply_theme(app)
    return app


def run() -> int:
    migrate_legacy_settings()
    migrate_resizer_data()
    consolidate_print_ranges()
    app = create_application()
    window = MainWindow()
    window.show()
    from .articles.core.logger import setup_logging
    setup_logging()
    QTimer.singleShot(0, window.articles_page.start_daily_supply_export)
    QTimer.singleShot(1500, window.articles_page.start_daily_trigu_statistics)
    app.aboutToQuit.connect(window.articles_page.stop_workers)
    return app.exec()
