import sys
from dataclasses import replace
from functools import partial
from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal, QTimer
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QCheckBox,
    QDialog,
    QFrame,
    QFileDialog,
    QGraphicsItem,
    QGraphicsPathItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsView,
    QGroupBox,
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
    QProgressBar,
    QScrollArea,
    QSplitter,
    QSizePolicy,
    QStackedWidget,
    QStyle,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QTreeWidgetItemIterator,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from .data import DEMO_DELIVERIES, DEMO_RULES, DEMO_SUPPLIES, DeliveryPdf, Supply, subtype_names
from .parsing import ParsedDelivery, PdfIngestionService
from .rexarticles_engine import DeliverySearchResult, RexArticlesSearchService, apply_manual_override
from .rexarticles_settings import load_config as load_rex_config, load_overrides, load_stores, migrate_legacy_settings, rebuild_local_index, save_overrides, save_stores
from .rexresizer_engine import (
    IMAGE_EXTENSIONS,
    OUTPUT_FOLDER,
    ResizeService,
    apply_preset,
    build_image_data,
    calculate_special_sizes,
    print_names,
    print_preview,
    print_sizes,
    range_deltas,
    reference_candidates,
    save_history,
    update_print_size,
)
from .rexresizer_settings import (
    load_config as load_resizer_config,
    migrate_legacy_data as migrate_resizer_data,
    new_size_range,
    normalise_size as normalise_resizer_size,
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
from .theme import APP_STYLE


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
    def __init__(self, color: str = "#52c78b", parent=None):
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
        if state == "current":
            self.setStyleSheet("QFrame#softPanel { border: 1px solid #6775d9; background: #20263a; }")
        elif state == "done":
            self.setStyleSheet("QFrame#softPanel { background: #17251f; border: 1px solid #284c3a; }")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(11, 10, 11, 10)
        layout.setSpacing(5)
        badge = label(number, "tag")
        badge.setFixedSize(25, 25)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if state == "current":
            badge.setStyleSheet("background:#7c8cff; color:white; border-radius:7px;")
        elif state == "done":
            badge.setStyleSheet("background:#234434; color:#69d29a; border-radius:7px;")
        layout.addWidget(badge, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(label(title, "sectionTitle"))
        layout.addWidget(label(detail, "muted"))


class RouteRow(QFrame):
    def __init__(self, title: str, path: str, destination: str, parent=None):
        super().__init__(parent)
        self.setObjectName("softPanel")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 7, 8, 7)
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
        self.content_layout.setContentsMargins(18, 18, 18, 18)
        self.content_layout.setSpacing(14)
        self.supply_index = -1

    def set_supply(self, supply: Supply, supply_index: int = -1) -> None:
        self.supply_index = supply_index
        clear_layout(self.content_layout)
        top = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(3)
        title_box.addWidget(label(supply.title, "detailTitle"))
        title_box.addWidget(label(f"{supply.file_name}  ·  {supply.marketplace}  ·  {supply.article_count} артикулов", "detailMeta"))
        top.addLayout(title_box, 1)
        top.addWidget(label(supply.stage, "statusChip"), 0, Qt.AlignmentFlag.AlignTop)
        self.content_layout.addLayout(top)

        self.content_layout.addWidget(label("РЕЗУЛЬТАТ PARSER", "eyebrow"))
        parser_panel = QFrame()
        parser_panel.setObjectName("softPanel")
        parser_layout = QVBoxLayout(parser_panel)
        parser_layout.setContentsMargins(12, 8, 12, 8)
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
        steps.setSpacing(8)
        stage_index = {
            "Требует внимания": 0,
            "Распределение": 1,
            "RexArticles": 2,
            "Финальная обработка": 3,
        }.get(supply.stage, 0)
        step_data = (("Получение", "PDF загружен"), ("Яндекс Диск", "Маршрут PDF"), ("RexArticles", "Поиск принтов"), ("Готово", "Материалы"))
        for index, (title, detail) in enumerate(step_data):
            state = "done" if index < stage_index else "current" if index == stage_index else "idle"
            card = StepCard("✓" if state == "done" else str(index + 1), title, detail, state)
            steps.addWidget(card, 1)
        self.content_layout.addLayout(steps)

        if supply.warning:
            warning = QFrame()
            warning.setObjectName("softPanel")
            warning.setStyleSheet("QFrame#softPanel { background:#29241a; border:1px solid #5b4726; }")
            warning_layout = QHBoxLayout(warning)
            warning_layout.addWidget(StatusDot("#d9a955"))
            warning_layout.addWidget(label(supply.warning), 1)
            self.content_layout.addWidget(warning)

        self.content_layout.addWidget(label("КЛАССИФИКАЦИЯ", "eyebrow"))
        classification = QFrame()
        classification.setObjectName("softPanel")
        classification_layout = QVBoxLayout(classification)
        classification_layout.setSpacing(9)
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
            action_text.setSpacing(3)
            action_text.addWidget(label(supply.action_title, "sectionTitle"))
            action_text.addWidget(label(supply.action_detail, "muted"))
            action_layout.addLayout(action_text, 1)
            open_button = button(self._action_label(supply.stage))
            open_button.clicked.connect(lambda: self._show_demo_message(supply))
            action_layout.addWidget(open_button)
            self.content_layout.addWidget(action)

        self.content_layout.addWidget(label("РАБОЧИЕ ГРУППЫ", "eyebrow"))
        groups = QHBoxLayout()
        groups.setSpacing(7)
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
        layout.setContentsMargins(11, 9, 11, 9)
        layout.setSpacing(5)
        title_row = QHBoxLayout()
        title = label(supply.title)
        title.setStyleSheet("font-weight: 600; background: transparent;")
        title_row.addWidget(title, 1)
        title_row.addWidget(label(f"{supply.article_count} шт.", "tag"))
        layout.addLayout(title_row)
        layout.addWidget(label(supply.stage, "cardMeta"))


class DeliveryQueueRow(QPushButton):
    def __init__(self, delivery: DeliveryPdf, parent=None):
        super().__init__(parent)
        self.setObjectName("deliveryQueueRow")
        self.setCheckable(True)
        self.setMinimumHeight(64)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(11, 8, 11, 8)
        layout.setSpacing(4)
        top = QHBoxLayout()
        name = label(delivery.file_name)
        name.setStyleSheet("font-weight:600; background:transparent;")
        top.addWidget(name, 1)
        status_name = "warningChip" if delivery.status == "Требует проверки" else "tag"
        top.addWidget(label(delivery.status, status_name))
        layout.addLayout(top)
        destinations = len(delivery.selected_paths)
        layout.addWidget(label(f"{delivery.marketplace}  ·  {delivery.store}  ·  папок: {destinations}", "cardMeta"))


class DeliveryReviewDialog(QDialog):
    def __init__(self, deliveries: list[DeliveryPdf], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Проверка отправки")
        self.resize(820, 430)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 22, 22, 22)
        layout.addWidget(label("Проверка отправки", "dialogTitle"))
        table = QTableWidget(len(deliveries), 3)
        table.setHorizontalHeaderLabels(("PDF", "Магазин", "Папки назначения"))
        for row, delivery in enumerate(deliveries):
            values = (delivery.file_name, delivery.store, "\n".join(delivery.selected_paths) or "Не выбраны")
            for column, value in enumerate(values):
                table.setItem(row, column, QTableWidgetItem(value))
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(table)
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = button("Назад", "ghostButton")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        send = button("Подтвердить отправку", "primaryButton")
        send.clicked.connect(lambda: QMessageBox.information(self, "Макет", "Загрузка через API будет подключена позже."))
        actions.addWidget(send)
        layout.addLayout(actions)


class SuppliesPage(QWidget):
    ROOT_FOLDERS = {
        "/Поставки": {
            "Ручная": ("Kristabell 28.09", "28.09"),
            "Resize": ("Lika Dress 28.09",),
            "Готовые": (),
        },
        "/Архив": {"WB": ("28.09",), "Ozon": ("28.09",)},
    }

    def __init__(self, ingestion: PdfIngestionService | None = None, parent=None):
        super().__init__(parent)
        self.ingestion = ingestion
        if self.ingestion:
            self.ingestion.result_ready.connect(self._parser_result)
        self.current_index = 0
        self.queue_rows: dict[int, DeliveryQueueRow] = {}
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 18)
        root.setSpacing(10)
        header = QHBoxLayout()
        title_box = QVBoxLayout()
        page_title = label("Распределение поставок", "pageTitle")
        page_title.setWordWrap(False)
        title_box.addWidget(page_title)
        header.addLayout(title_box)
        header.addStretch()
        self.connection = label("●  Яндекс Диск подключён", "connectedChip")
        self.connection.setWordWrap(False)
        self.connection.setFixedHeight(30)
        header.addWidget(self.connection)
        root.addLayout(header)

        content = QHBoxLayout()
        content.setSpacing(14)
        queue_panel = QFrame()
        queue_panel.setObjectName("panel")
        queue_panel.setFixedWidth(330)
        queue_layout = QVBoxLayout(queue_panel)
        queue_layout.setContentsMargins(10, 12, 10, 10)
        queue_header = QHBoxLayout()
        queue_header.addWidget(label("PDF", "sectionTitle"))
        queue_header.addStretch()
        self.queue_count = label("", "muted")
        queue_header.addWidget(self.queue_count)
        queue_layout.addLayout(queue_header)
        self.queue_container = QWidget()
        self.queue_items_layout = QVBoxLayout(self.queue_container)
        self.queue_items_layout.setContentsMargins(0, 0, 0, 0)
        self.queue_items_layout.setSpacing(12)
        queue_scroll = QScrollArea()
        queue_scroll.setWidgetResizable(True)
        queue_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        queue_scroll.setWidget(self.queue_container)
        queue_layout.addWidget(queue_scroll, 1)
        content.addWidget(queue_panel)

        folders_panel = QFrame()
        folders_panel.setObjectName("panel")
        folders_panel.setFixedWidth(370)
        folders_layout = QVBoxLayout(folders_panel)
        folders_layout.setContentsMargins(14, 12, 14, 12)
        folder_header = QHBoxLayout()
        folder_header.addWidget(label("Папки Яндекс Диска", "sectionTitle"))
        folder_header.addStretch()
        folder_header.addWidget(button("Обновить", "ghostButton"))
        folders_layout.addLayout(folder_header)
        self.folder_tree = QTreeWidget()
        self.folder_tree.setObjectName("yandexFolderTree")
        self.folder_tree.setHeaderHidden(True)
        self.folder_tree.setIndentation(24)
        self.folder_tree.setUniformRowHeights(True)
        self.folder_tree.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        self.folder_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.folder_tree.customContextMenuRequested.connect(self.open_folder_menu)
        self.folder_tree.itemSelectionChanged.connect(self.folder_selection_changed)
        folders_layout.addWidget(self.folder_tree, 1)
        hint = label("Можно выбрать несколько папок", "muted")
        folders_layout.addWidget(hint)
        content.addWidget(folders_panel)

        detail_panel = QFrame()
        detail_panel.setObjectName("panel")
        detail_layout = QVBoxLayout(detail_panel)
        detail_layout.setContentsMargins(18, 16, 18, 16)
        detail_layout.setSpacing(14)
        detail_layout.addWidget(label("Информация о поставке", "sectionTitle"))
        self.delivery_name = label("", "detailTitle")
        self.delivery_name.setWordWrap(False)
        detail_layout.addWidget(self.delivery_name)
        self.delivery_details = QVBoxLayout()
        self.delivery_details.setSpacing(10)
        detail_layout.addLayout(self.delivery_details)
        detail_layout.addStretch()
        content.addWidget(detail_panel, 1)
        root.addLayout(content, 1)

        footer = QHBoxLayout()
        self.footer_status = label("", "muted")
        footer.addWidget(self.footer_status)
        footer.addStretch()
        review = button("Проверить и отправить", "primaryButton")
        review.clicked.connect(self.open_review)
        footer.addWidget(review)
        root.addLayout(footer)
        self.rebuild_queue()
        self.rebuild_folder_tree()

    def rebuild_queue(self, select_index: int | None = None) -> None:
        clear_layout(self.queue_items_layout)
        self.queue_rows.clear()
        for index, delivery in enumerate(DEMO_DELIVERIES):
            row = DeliveryQueueRow(delivery)
            row.clicked.connect(partial(self.select_delivery, index))
            self.queue_rows[index] = row
            self.queue_items_layout.addWidget(row)
        self.queue_items_layout.addStretch()
        self.queue_count.setText(str(len(DEMO_DELIVERIES)))
        target = self.current_index if select_index is None else select_index
        if DEMO_DELIVERIES:
            self.select_delivery(min(target, len(DEMO_DELIVERIES) - 1))

    def rebuild_folder_tree(self) -> None:
        self.folder_tree.blockSignals(True)
        self.folder_tree.clear()
        for root_path, folders in self.ROOT_FOLDERS.items():
            root_item = self._folder_item(root_path, root_path)
            self.folder_tree.addTopLevelItem(root_item)
            for folder_name, subfolders in folders.items():
                folder_path = f"{root_path}/{folder_name}"
                folder_item = self._folder_item(folder_name, folder_path)
                root_item.addChild(folder_item)
                for subfolder in subfolders:
                    folder_item.addChild(self._folder_item(subfolder, f"{folder_path}/{subfolder}"))
                folder_item.setExpanded(True)
            root_item.setExpanded(True)
        self.folder_tree.blockSignals(False)
        self.sync_checks()

    @staticmethod
    def _folder_item(title: str, path: str) -> QTreeWidgetItem:
        item = QTreeWidgetItem([title])
        item.setData(0, Qt.ItemDataRole.UserRole, path)
        item.setIcon(0, QApplication.style().standardIcon(QStyle.StandardPixmap.SP_DirIcon))
        return item

    def select_delivery(self, index: int) -> None:
        self.current_index = index
        for row_index, row in self.queue_rows.items():
            row.setChecked(row_index == index)
        self.sync_checks()
        delivery = DEMO_DELIVERIES[index]
        self.footer_status.setText(f"{delivery.file_name}  ·  выбрано папок: {len(delivery.selected_paths)}")
        self.show_delivery_details(delivery)

    def sync_checks(self) -> None:
        if not DEMO_DELIVERIES:
            return
        selected = set(DEMO_DELIVERIES[self.current_index].selected_paths)
        self.folder_tree.blockSignals(True)
        self.folder_tree.clearSelection()
        iterator = QTreeWidgetItemIterator(self.folder_tree)
        while iterator.value():
            item = iterator.value()
            path = item.data(0, Qt.ItemDataRole.UserRole)
            item.setSelected(path in selected)
            iterator += 1
        self.folder_tree.blockSignals(False)

    def folder_selection_changed(self) -> None:
        if not DEMO_DELIVERIES:
            return
        selected = [item.data(0, Qt.ItemDataRole.UserRole) for item in self.folder_tree.selectedItems()]
        DEMO_DELIVERIES[self.current_index].selected_paths[:] = selected
        self.rebuild_queue(select_index=self.current_index)

    def show_delivery_details(self, delivery: DeliveryPdf) -> None:
        clear_layout(self.delivery_details)
        self.delivery_name.setText(delivery.file_name)
        fields = (
            ("МАГАЗИН", delivery.store),
            ("ТИП", delivery.print_type),
            ("АРТИКУЛЫ", f"{delivery.article_count} шт." if delivery.article_count else "Не определены"),
            ("ПУТЬ ПОСТАВКИ", delivery.processing_path),
            ("СОСТОЯНИЕ", delivery.status),
        )
        for title, value in fields:
            self.delivery_details.addWidget(label(title, "eyebrow"))
            value_label = label(value, "detailValue")
            self.delivery_details.addWidget(value_label)
        if delivery.parse_error:
            self.delivery_details.addWidget(label(delivery.parse_error, "warningChip"))

    def open_folder_menu(self, position) -> None:
        item = self.folder_tree.itemAt(position)
        if not item:
            return
        menu = QMenu(self)
        create = menu.addAction("Создать подпапку")
        chosen = menu.exec(self.folder_tree.viewport().mapToGlobal(position))
        if chosen == create:
            self.create_subfolder(item)

    def create_subfolder(self, parent_item: QTreeWidgetItem, name: str | None = None) -> None:
        if name is None:
            name, accepted = QInputDialog.getText(self, "Новая подпапка", "Название:")
            if not accepted:
                return
        name = name.strip()
        if not name:
            return
        for index in range(parent_item.childCount()):
            if parent_item.child(index).text(0).casefold() == name.casefold():
                self.folder_tree.scrollToItem(parent_item.child(index))
                return
        parent_path = parent_item.data(0, Qt.ItemDataRole.UserRole)
        child = self._folder_item(name, f"{parent_path}/{name}")
        parent_item.addChild(child)
        parent_item.setExpanded(True)

    def open_review(self) -> None:
        DeliveryReviewDialog(DEMO_DELIVERIES, self).exec()

    def add_pdf_paths(self, paths) -> int:
        existing = {str(Path(delivery.source_path).resolve()) for delivery in DEMO_DELIVERIES}
        added_paths = []
        for path_text in collect_pdf_paths(paths):
            path = Path(path_text)
            resolved = str(path.resolve())
            if resolved in existing:
                continue
            delivery = DeliveryPdf(path.name, resolved, "—", "Разбор PDF", (), [], "Разбор PDF")
            DEMO_DELIVERIES.append(delivery)
            added_paths.append(resolved)
            existing.add(resolved)
        if added_paths:
            self.rebuild_queue(select_index=len(DEMO_DELIVERIES) - 1)
            if self.ingestion:
                self.ingestion.enqueue(added_paths, "supplies")
        return len(added_paths)

    def _parser_result(self, path: str, target: str, result: ParsedDelivery) -> None:
        if target != "supplies":
            return
        for index, delivery in enumerate(DEMO_DELIVERIES):
            if str(Path(delivery.source_path).resolve()) != path:
                continue
            delivery.marketplace = result.marketplace
            delivery.store = result.store
            delivery.article_count = len(result.articles)
            delivery.articles = tuple((item.article, item.size, item.location) for item in result.articles)
            delivery.status = result.status
            delivery.parse_error = result.error
            suggestions = next(
                (candidate.suggested_paths for candidate in DEMO_DELIVERIES if candidate is not delivery and candidate.store.casefold() == result.store.casefold() and candidate.suggested_paths),
                (),
            )
            delivery.suggested_paths = tuple(suggestions)
            delivery.selected_paths[:] = suggestions
            if any("/Ручная/" in path for path in suggestions):
                delivery.print_type = "Ручная"
            elif any("/Resize/" in path for path in suggestions):
                delivery.print_type = "Resize"
            self.rebuild_queue(select_index=index)
            return


class ToolPage(QWidget):
    def __init__(self, title: str, subtitle: str, action: str, stages: tuple[str, ...], parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 24)
        root.setSpacing(18)
        root.addWidget(label(title, "pageTitle"))
        panel = QFrame()
        panel.setObjectName("panel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(24, 24, 24, 24)
        panel_layout.setSpacing(14)
        panel_layout.addWidget(label("РАБОЧАЯ ОБЛАСТЬ", "eyebrow"))
        panel_layout.addWidget(label("Инструмент пока работает как самостоятельный раздел макета.", "sectionTitle"))
        panel_layout.addWidget(label("На следующем этапе здесь будет подключена логика существующего приложения без изменения её поведения.", "muted"))
        flow = QHBoxLayout()
        flow.setSpacing(8)
        for index, stage in enumerate(stages):
            flow.addWidget(StepCard(str(index + 1), stage, "Будет подключено", "current" if index == 0 else "idle"), 1)
        panel_layout.addLayout(flow)
        launch = button(action, "primaryButton")
        launch.clicked.connect(lambda: QMessageBox.information(self, "Макет", "Функциональность этого раздела будет подключена позже."))
        panel_layout.addWidget(launch, 0, Qt.AlignmentFlag.AlignLeft)
        panel_layout.addStretch()
        root.addWidget(panel, 1)


class ArticlesPage(QWidget):
    settings_requested = Signal()

    def __init__(self, ingestion: PdfIngestionService | None = None, parent=None):
        super().__init__(parent)
        self.ingestion = ingestion
        if self.ingestion:
            self.ingestion.result_ready.connect(self._parser_result)
        self.loaded_paths: set[str] = set()
        self.delivery_items: dict[str, QTreeWidgetItem] = {}
        self.parsed_deliveries: dict[str, ParsedDelivery] = {}
        self.search_results: dict[str, DeliverySearchResult] = {}
        self.search_service = RexArticlesSearchService(self)
        self.search_service.delivery_started.connect(self._search_started)
        self.search_service.delivery_finished.connect(self._search_finished)
        self.search_service.batch_finished.connect(self._search_batch_finished)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 18)
        root.setSpacing(10)

        heading = QVBoxLayout()
        heading.setSpacing(2)
        heading.addWidget(label("RexArticles", "pageTitle"))
        root.addLayout(heading)

        toolbar = QFrame()
        toolbar.setObjectName("articlesToolbar")
        toolbar_layout = QHBoxLayout(toolbar)
        toolbar_layout.setContentsMargins(10, 9, 10, 9)
        toolbar_layout.setSpacing(8)
        load = button("📂  Загрузить", "articlesToolButton")
        load.clicked.connect(self.load_pdfs)
        toolbar_layout.addWidget(load)
        self.run_button = button("▶  Запустить", "articlesToolButton")
        self.run_button.clicked.connect(self.run_search)
        toolbar_layout.addWidget(self.run_button)
        self.clear_button = button("⌫  Очистить", "articlesToolButton")
        self.clear_button.clicked.connect(self.clear_table)
        toolbar_layout.addWidget(self.clear_button)
        toolbar_layout.addWidget(self._separator())
        settings = button("⚙  Настройки", "articlesToolButton")
        settings.clicked.connect(self.settings_requested.emit)
        toolbar_layout.addWidget(settings)
        toolbar_layout.addStretch()
        root.addWidget(toolbar)

        self.tree = QTreeWidget()
        self.tree.setObjectName("rexArticlesTree")
        self.tree.setHeaderLabels(("Поставка / Артикул", "Магазин / Размер", "Папка", "Прогресс", "Действия"))
        self.tree.setRootIsDecorated(True)
        self.tree.setAnimated(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setIndentation(20)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        header = self.tree.header()
        header.setStretchLastSection(False)
        proportions = (310, 185, 265, 120, 112)
        for column, width in enumerate(proportions):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            header.resizeSection(column, width)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.tree, 1)
        self.status = label("Перетащите PDF в окно или нажмите «Загрузить»", "muted")
        root.addWidget(self.status)

    @staticmethod
    def _separator() -> QFrame:
        line = QFrame()
        line.setFrameShape(QFrame.Shape.VLine)
        line.setObjectName("toolbarSeparator")
        return line

    def load_pdfs(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Выберите PDF-файлы поставок", "", "PDF files (*.pdf)")
        self.add_pdf_paths(paths)

    def add_pdf_paths(self, paths) -> int:
        added_paths = []
        for raw_path in collect_pdf_paths(paths):
            resolved = str(Path(raw_path).resolve())
            if resolved in self.loaded_paths:
                continue
            self.loaded_paths.add(resolved)
            item = QTreeWidgetItem((Path(resolved).name, "Разбор PDF", "—", "Разбор PDF", ""))
            item.setData(0, Qt.ItemDataRole.UserRole, "delivery")
            self.tree.addTopLevelItem(item)
            self.delivery_items[resolved] = item
            added_paths.append(resolved)
        if added_paths:
            self.status.setText(f"Добавлено PDF: {len(added_paths)} · выполняется разбор")
            if self.ingestion:
                self.ingestion.enqueue(added_paths, "articles")
        return len(added_paths)

    def run_search(self) -> None:
        deliveries = list(self.parsed_deliveries.values())
        if not deliveries:
            QMessageBox.information(self, "RexArticles", "Нет разобранных поставок для поиска.")
            return
        self.run_button.setEnabled(False)
        self.clear_button.setEnabled(False)
        self.status.setText("Обновление локальных индексов и поиск принтов…")
        self.search_service.search(deliveries)

    def clear_table(self) -> None:
        self.tree.clear()
        self.loaded_paths.clear()
        self.delivery_items.clear()
        self.parsed_deliveries.clear()
        self.search_results.clear()
        self.status.setText("Список поставок очищен")

    def _parser_result(self, path: str, target: str, result: ParsedDelivery) -> None:
        if target != "articles":
            return
        delivery = self.delivery_items.get(path)
        if delivery is None:
            return
        self.parsed_deliveries[path] = result
        delivery.takeChildren()
        supply_type = "OZON" if result.marketplace == "Ozon" else result.marketplace
        delivery.setText(1, f"{result.store} ({supply_type})")
        delivery.setText(2, "Локальная папка")
        delivery.setText(3, f"0/{len(result.articles)}" if result.articles else result.status)
        for parsed in result.articles:
            child = QTreeWidgetItem((parsed.article, parsed.size, "", "Ожидание", ""))
            child.setToolTip(0, parsed.location or "Расположение не указано")
            delivery.addChild(child)
            override = button("Уточнить", "articlesInlineButton")
            override.clicked.connect(lambda _checked=False, source=path, value=parsed.article: self._manual_override(source, value))
            self.tree.setItemWidget(child, 4, override)
        delivery.setExpanded(True)
        if result.status == "Требует проверки":
            delivery.setToolTip(0, result.error)
        self.status.setText(f"{Path(path).name} · {result.store} · {len(result.articles)} артикулов · {result.status}")

    def _search_started(self, path: str) -> None:
        delivery = self.delivery_items.get(path)
        if not delivery:
            return
        delivery.setText(3, "Поиск…")
        for index in range(delivery.childCount()):
            delivery.child(index).setText(3, "Поиск…")

    def _search_finished(self, result: DeliverySearchResult) -> None:
        self.search_results[result.source_path] = result
        delivery = self.delivery_items.get(result.source_path)
        if not delivery:
            return
        found = 0
        for index, article_result in enumerate(result.articles):
            if index >= delivery.childCount():
                break
            child = delivery.child(index)
            child.setText(3, article_result.status)
            if article_result.matched_path:
                found += 1
                child.setText(2, Path(article_result.matched_path).name)
                child.setToolTip(2, article_result.matched_path)
            else:
                child.setText(2, "")
        delivery.setText(3, f"{found}/{len(result.articles)}")
        delivery.setToolTip(0, result.error)
        restart = button("Повторить", "articlesInlineButton")
        restart.clicked.connect(lambda _checked=False, path=result.source_path: self._restart_delivery(path))
        self.tree.setItemWidget(delivery, 4, restart)

    def _search_batch_finished(self) -> None:
        self.run_button.setEnabled(True)
        self.clear_button.setEnabled(True)
        found = sum(sum(item.status == "Найден" for item in result.articles) for result in self.search_results.values())
        total = sum(len(result.articles) for result in self.search_results.values())
        self.status.setText(f"Поиск завершён · найдено {found} из {total}")

    def _restart_delivery(self, path: str) -> None:
        delivery = self.parsed_deliveries.get(path)
        if delivery:
            self.run_button.setEnabled(False)
            self.clear_button.setEnabled(False)
            self.search_service.search((delivery,))

    def _manual_override(self, path: str, article: str) -> None:
        delivery = self.parsed_deliveries.get(path)
        if not delivery:
            return
        QApplication.clipboard().setText(article)
        supply_type = "OZON" if delivery.marketplace == "Ozon" else delivery.marketplace
        settings = load_stores().get(delivery.store, {}).get(supply_type, {})
        initial = settings.get("path", "")
        selected, _filter = QFileDialog.getOpenFileName(
            self,
            f"Укажите файл артикула {article}",
            initial,
            "Файлы принтов (*.png *.jpg *.jpeg *.pdf *.tif *.tiff *.bmp *.webp);;Все файлы (*.*)",
        )
        if not selected:
            return
        pairs = [(item.article, item.size) for item in delivery.articles if item.article.strip() == article.strip()]
        try:
            final_path, status = apply_manual_override(delivery.store, supply_type, pairs, selected)
        except Exception as error:
            QMessageBox.critical(self, "Ручное уточнение", str(error))
            return
        for index, item in enumerate(delivery.articles):
            if item.article.strip() == article.strip() and index < self.delivery_items[path].childCount():
                child = self.delivery_items[path].child(index)
                child.setText(2, Path(final_path).name)
                child.setToolTip(2, final_path)
                child.setText(3, status)
        self._restart_delivery(path)

class AspectImageLabel(QLabel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._source_pixmap = QPixmap()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setObjectName("printDatabasePreview")
        self.setMinimumHeight(190)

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
        target = self.size() - QSize(20, 20)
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
        self.names.currentTextChanged.connect(self.show_sizes)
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
        self.sizes = QTableWidget(0, 7)
        self.sizes.setObjectName("printSizesTable")
        self.sizes.setHorizontalHeaderLabels(("Размер", "Ширина", "Высота", "Магазин", "Тип", "Источник", "Расположение"))
        self.sizes.verticalHeader().setVisible(False)
        self.sizes.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.sizes.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.sizes.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.sizes.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.sizes.currentCellChanged.connect(self._selected_database_row)
        detail_splitter = QSplitter(Qt.Orientation.Vertical)
        detail_splitter.addWidget(self.sizes)
        preview_panel = QFrame()
        preview_panel.setObjectName("databasePreviewPanel")
        preview_layout = QVBoxLayout(preview_panel)
        preview_layout.setContentsMargins(10, 10, 10, 8)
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

    def refresh_names(self) -> None:
        selected = self.names.currentItem().text() if self.names.currentItem() else ""
        names = print_names(self.store_filter.currentData())
        self.names.blockSignals(True)
        self.names.clear()
        self.names.addItems(names)
        self.names.blockSignals(False)
        self.count.setText(f"Артикулов: {len(names)}")
        self.filter_names()
        matches = self.names.findItems(selected, Qt.MatchFlag.MatchExactly) if selected else []
        if matches:
            self.names.setCurrentItem(matches[0])
        elif self.names.count():
            self.names.setCurrentRow(0)
        else:
            self.show_sizes("")

    def filter_names(self) -> None:
        query = self.search.text().strip().casefold()
        visible = 0
        for index in range(self.names.count()):
            item = self.names.item(index)
            hidden = query not in item.text().casefold()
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
        self.hint.setText(f"Сохранённых размеров: {len(rows)}")
        self.sizes.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            self._build_database_row(row_index, row)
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
        return field

    @staticmethod
    def _database_combo(values: list[str], current: str, allow_empty: bool = False) -> QComboBox:
        combo = QComboBox()
        combo.setObjectName("resizerCellCombo")
        choices = ([""] if allow_empty else []) + list(values)
        if current and current not in choices:
            choices.append(current)
        combo.addItems(choices)
        combo.setCurrentText(current)
        return combo

    def _build_database_row(self, row_index: int, row: dict) -> None:
        config = load_resizer_config()
        store = str(row.get("store") or "")
        values = (row["size"], row["width"], row["height"], store, row["type"], row.get("reference_type", ""), row["placement"])
        for column, value in enumerate(values):
            hidden_item = QTableWidgetItem("" if value is None else str(value))
            hidden_item.setFlags(hidden_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.sizes.setItem(row_index, column, hidden_item)
        for column, key in ((0, "size"), (1, "width"), (2, "height")):
            field = self._database_input(row.get(key))
            field.editingFinished.connect(lambda current_row=row_index: self._commit_database_row(current_row))
            self.sizes.setCellWidget(row_index, column, field)
        store_combo = self._database_combo(resizer_stores(config), store, allow_empty=True)
        type_combo = self._database_combo(resizer_store_types(store, config), str(row.get("type") or ""), allow_empty=True)
        source_combo = self._database_combo(resizer_store_types(store, config), str(row.get("reference_type") or ""), allow_empty=True)
        placement_combo = self._database_combo(resizer_store_placements(store, config), str(row.get("placement") or ""), allow_empty=True)
        for column, combo in ((3, store_combo), (4, type_combo), (5, source_combo), (6, placement_combo)):
            self.sizes.setCellWidget(row_index, column, combo)
            combo.currentTextChanged.connect(lambda _value, current_row=row_index: self._commit_database_row(current_row))

    def _database_values(self, row: int) -> dict:
        def text(column: int) -> str:
            widget = self.sizes.cellWidget(row, column)
            if isinstance(widget, QLineEdit):
                return widget.text().strip()
            if isinstance(widget, QComboBox):
                return widget.currentText().strip()
            return ""
        return {
            "size": text(0), "width": text(1), "height": text(2), "store": text(3),
            "type": text(4), "reference_type": text(5), "placement": text(6),
        }

    def _commit_database_row(self, row: int) -> None:
        if self._loading_rows or row >= len(self.rows):
            return
        previous = self.rows[row]
        values = self._database_values(row)
        if values["store"] != previous.get("store", ""):
            config = load_resizer_config()
            available_types = resizer_store_types(values["store"], config)
            available_placements = resizer_store_placements(values["store"], config)
            if values["type"] not in available_types:
                values["type"] = ""
            if values["reference_type"] not in available_types:
                values["reference_type"] = ""
            if values["placement"] not in available_placements:
                values["placement"] = ""
        comparable = {key: "" if value is None else str(value) for key, value in previous.items() if key in values}
        if comparable == values:
            return
        try:
            updated = update_print_size(self.current_article, previous["size"], values)
        except (OSError, ValueError) as error:
            point = self.sizes.mapToGlobal(self.sizes.rect().center())
            self.show_sizes(self.current_article)
            QToolTip.showText(point, str(error), self.sizes)
            return
        old_store = previous.get("store", "")
        self.rows[row] = updated
        self._sync_database_row(row, updated, store_changed=old_store != updated["store"])
        self.sizes.setCurrentCell(row, 0)
        self._show_database_preview(row)
        if self.store_filter.currentData() and old_store != updated["store"]:
            QTimer.singleShot(0, self.refresh_names)

    def _sync_database_row(self, row: int, data: dict, store_changed: bool = False) -> None:
        self._loading_rows = True
        try:
            values = (data["size"], data["width"], data["height"], data["store"], data["type"], data.get("reference_type", ""), data["placement"])
            for column, value in enumerate(values):
                item = self.sizes.item(row, column)
                if item:
                    item.setText("" if value is None else str(value))
            for column, key in ((0, "size"), (1, "width"), (2, "height")):
                field = self.sizes.cellWidget(row, column)
                if isinstance(field, QLineEdit):
                    field.setText("" if data.get(key) is None else str(data.get(key)))
            config = load_resizer_config()
            combos = {
                3: (resizer_stores(config), data["store"]),
                4: (resizer_store_types(data["store"], config), data["type"]),
                5: (resizer_store_types(data["store"], config), data.get("reference_type", "")),
                6: (resizer_store_placements(data["store"], config), data["placement"]),
            }
            for column, (choices, current) in combos.items():
                combo = self.sizes.cellWidget(row, column)
                if not isinstance(combo, QComboBox):
                    continue
                combo.blockSignals(True)
                if store_changed or column == 3:
                    values = [""] + list(choices)
                    if current and current not in values:
                        values.append(current)
                    combo.clear()
                    combo.addItems(values)
                combo.setCurrentText(current)
                combo.blockSignals(False)
        finally:
            self._loading_rows = False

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
        preview = QLabel()
        preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        preview.setMinimumSize(390, 390)
        preview.setObjectName("imagePreview")
        pixmap = QPixmap(data["path"])
        if pixmap.isNull():
            preview.setText("Не удалось открыть изображение")
        else:
            preview.setPixmap(pixmap.scaled(430, 480, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        root.addWidget(preview, 1)
        info = QFrame()
        info.setObjectName("softPanel")
        info.setFixedWidth(430)
        info_layout = QVBoxLayout(info)
        info_layout.addWidget(label(data["name"], "detailTitle"))
        if not pixmap.isNull():
            info_layout.addWidget(label(f"{pixmap.width()} × {pixmap.height()} px", "muted"))
            info_layout.addWidget(label(f"При 300 PPI: {pixmap.width() / 300 * 2.54:.1f} × {pixmap.height() / 300 * 2.54:.1f} см", "muted"))
        info_layout.addWidget(label("Данные из базы принтов", "sectionTitle"))
        database_rows = print_sizes(data["base"])
        database_table = QTableWidget(len(database_rows), 7)
        database_table.setObjectName("previewDatabaseTable")
        database_table.setHorizontalHeaderLabels(("Размер", "Ш", "В", "Магазин", "Тип", "Источник", "Расп."))
        database_table.verticalHeader().setVisible(False)
        database_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        database_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        database_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for row_index, row in enumerate(database_rows):
            for column, value in enumerate((row["size"], row["width"], row["height"], row["store"], row["type"], row.get("reference_type", ""), row["placement"])):
                database_table.setItem(row_index, column, QTableWidgetItem("" if value is None else str(value)))
        if database_rows:
            info_layout.addWidget(database_table, 1)
        else:
            database_table.hide()
            info_layout.addWidget(label("Для этого принта в базе пока нет сохранённых данных.", "muted"))
            info_layout.addStretch()
        root.addWidget(info)


class ResizerPage(QWidget):
    settings_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.files: list[dict] = []
        self.folder_paths: list[str] = []
        self.resize_service = ResizeService(self)
        self.resize_service.item_finished.connect(self._item_finished)
        self.resize_service.batch_finished.connect(self._batch_finished)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 18)
        root.setSpacing(10)

        heading = QVBoxLayout()
        heading.setSpacing(2)
        heading.addWidget(label("RexResizer", "pageTitle"))
        root.addLayout(heading)

        toolbar = QFrame()
        toolbar.setObjectName("articlesToolbar")
        toolbar_layout = QHBoxLayout(toolbar)
        toolbar_layout.setContentsMargins(10, 9, 10, 9)
        toolbar_layout.setSpacing(8)
        database_action = button("▣  База принтов", "articlesToolButton")
        database_action.clicked.connect(self.show_database)
        toolbar_layout.addWidget(database_action)
        load_action = button("📂  Загрузить файлы", "articlesToolButton")
        load_action.clicked.connect(self.load_files)
        toolbar_layout.addWidget(load_action)
        clear_action = button("⌫  Очистить", "articlesToolButton")
        clear_action.clicked.connect(self.clear)
        toolbar_layout.addWidget(clear_action)
        toolbar_layout.addStretch()
        self.process_action = button("▶  Обработать пачку", "primaryButton")
        self.process_action.clicked.connect(self.process)
        toolbar_layout.addWidget(self.process_action)
        root.addWidget(toolbar)

        body = QHBoxLayout()
        body.setSpacing(14)
        folders = QFrame()
        folders.setObjectName("panel")
        folders.setFixedWidth(190)
        folders_layout = QVBoxLayout(folders)
        folders_layout.addWidget(label("Папки", "sectionTitle"))
        self.folder_list = QListWidget()
        self.folder_list.addItem("Отдельные файлы")
        self.folder_list.setCurrentRow(0)
        folders_layout.addWidget(self.folder_list)
        remove_folder = button("Убрать выбранную", "ghostButton")
        remove_folder.clicked.connect(self.remove_selected_folder)
        folders_layout.addWidget(remove_folder)
        body.addWidget(folders)
        files = QFrame()
        files.setObjectName("panel")
        files_layout = QVBoxLayout(files)
        self.table = QTableWidget(0, 8)
        self.table.setObjectName("resizerTable")
        self.table.setHorizontalHeaderLabels(("", "Файл", "Размер", "Магазин", "Тип", "Расположение", "Ширина", "Высота"))
        self.table.verticalHeader().setVisible(False)
        table_header = self.table.horizontalHeader()
        table_header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        table_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        table_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        table_header.resizeSection(0, 42)
        for column, width in ((2, 76), (3, 125), (4, 125), (5, 135), (6, 80), (7, 80)):
            table_header.resizeSection(column, width)
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.itemChanged.connect(self._cell_changed)
        files_layout.addWidget(self.table)
        body.addWidget(files, 1)
        root.addLayout(body, 1)
        self.status = label("Перетащите изображения или папку в окно", "muted")
        root.addWidget(self.status)

    def load_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Выберите изображения", "", "Images (*.png *.jpg *.jpeg *.bmp *.webp)")
        self.add_paths(paths)

    def add_paths(self, paths) -> int:
        candidates = []
        for raw in paths:
            path = Path(raw)
            if path.is_dir():
                self.folder_paths.append(str(path.resolve()))
                candidates.extend(sorted((item for item in path.iterdir() if item.is_file()), key=lambda item: item.name.casefold()))
            else:
                candidates.append(path)
        known = {item["path"] for item in self.files}
        added = 0
        for path in candidates:
            if path.suffix.casefold() not in IMAGE_EXTENSIONS:
                continue
            resolved = str(path.resolve())
            if resolved in known:
                continue
            self.files.append(build_image_data(resolved))
            known.add(resolved)
            added += 1
        self._refresh_folders()
        self._render()
        self.status.setText(f"Загружено изображений: {len(self.files)}")
        return added

    def _refresh_folders(self) -> None:
        self.folder_list.clear()
        self.folder_list.addItem(f"Все файлы · {len(self.files)}")
        for path in dict.fromkeys(self.folder_paths):
            count = sum(Path(item["path"]).parent == Path(path) for item in self.files)
            self.folder_list.addItem(f"{Path(path).name} · {count}")
            self.folder_list.item(self.folder_list.count() - 1).setData(Qt.ItemDataRole.UserRole, path)
        self.folder_list.setCurrentRow(0)

    def _render(self) -> None:
        config = load_resizer_config()
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.files))
        for row, data in enumerate(self.files):
            preview = button("", "thumbnailButton")
            preview.setToolTip("Открыть миниатюру")
            preview.setIcon(QIcon(data["path"]))
            preview.setIconSize(QSize(28, 28))
            preview.clicked.connect(lambda _checked=False, current=data: ResizerPreviewDialog(current, self).exec())
            self.table.setCellWidget(row, 0, preview)
            name_item = QTableWidgetItem(str(data["name"]))
            name_item.setFlags(name_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 1, name_item)
            size_input = self._cell_input(data["size"])
            size_input.editingFinished.connect(lambda current_row=row, field=size_input: self._field_edited(current_row, "size", field.text()))
            self.table.setCellWidget(row, 2, size_input)
            store_combo = QComboBox()
            store_combo.setObjectName("resizerCellCombo")
            store_combo.addItems([""] + resizer_stores(config))
            store_combo.setCurrentText(data["store"])
            store_combo.currentTextChanged.connect(lambda value, current_row=row: self._combo_changed(current_row, "store", value))
            self.table.setCellWidget(row, 3, store_combo)
            type_combo = QComboBox()
            type_combo.setObjectName("resizerCellCombo")
            type_combo.addItems([""] + resizer_store_types(data["store"], config))
            type_combo.setCurrentText(data["type"])
            type_combo.currentTextChanged.connect(lambda value, current_row=row: self._combo_changed(current_row, "type", value))
            self.table.setCellWidget(row, 4, type_combo)
            place_combo = QComboBox()
            place_combo.setObjectName("resizerCellCombo")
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
        self.table.blockSignals(False)

    @staticmethod
    def _cell_input(value) -> QLineEdit:
        field = QLineEdit(str(value))
        field.setObjectName("resizerCellInput")
        field.setAlignment(Qt.AlignmentFlag.AlignCenter)
        return field

    def _field_edited(self, row: int, key: str, value: str) -> None:
        if row >= len(self.files):
            return
        value = value.strip()
        if str(self.files[row].get(key, "")) == value:
            return
        self.files[row][key] = value
        config = load_resizer_config()
        if key == "size":
            apply_preset(self.files[row], clear_if_missing=True, config=config)
            self._sync_resizer_row(row, config)
        elif key in ("width", "height"):
            self.files[row]["manual"] = True
            self.files[row].setdefault("manual_axes", set()).add(key)
            self.files[row]["type"] = "Особенные"
            self._calculate_special_for_row(row)
            self._sync_resizer_base(self.files[row]["base"], config)

    def _calculate_special_for_row(self, row: int) -> None:
        source = self.files[row]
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
        for data in self.files:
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
        if row >= len(self.files) or self.files[row].get(key) == value:
            return
        source = self.files[row]
        config = load_resizer_config()
        for data in self.files:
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
        combo.blockSignals(False)

    def _sync_resizer_row(self, row: int, config: dict) -> None:
        if row >= len(self.files):
            return
        data = self.files[row]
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
        for row, data in enumerate(self.files):
            if data["base"] == base:
                self._sync_resizer_row(row, config)

    def _cell_changed(self, item: QTableWidgetItem) -> None:
        if item.row() >= len(self.files):
            return
        keys = {1: "name"}
        key = keys.get(item.column())
        if not key:
            return
        self.files[item.row()][key] = item.text().strip()

    def process(self) -> None:
        tasks = []
        pending_history = []
        for row, data in enumerate(self.files):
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
                "output": str(destination), "source_row": row,
                "store": data.get("store", ""), "base": data.get("base", ""),
            })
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
            QMessageBox.warning(self, "RexResizer", "Нет файлов с указанной шириной или высотой.")
            return
        self._task_rows = [task.pop("source_row") for task in tasks]
        self._pending_history = pending_history
        self.process_action.setEnabled(False)
        self._render()
        self.resize_service.process(tasks)

    def _item_finished(self, task_index: int, success: bool, error: str) -> None:
        row = self._task_rows[task_index]
        self.files[row]["status"] = (f"Готово · {error}" if error else "Готово") if success else f"Ошибка: {error}"
        if success and task_index < len(self._pending_history):
            save_history(self._pending_history[task_index])
        self._render()

    def _batch_finished(self) -> None:
        self.process_action.setEnabled(True)
        completed = sum(item["status"] == "Готово" for item in self.files)
        self.status.setText(f"Обработка завершена · готово {completed} из {len(self.files)}")

    def clear(self) -> None:
        self.files.clear()
        self.folder_paths.clear()
        self._refresh_folders()
        self._render()
        self.status.setText("Список очищен")

    def remove_selected_folder(self) -> None:
        item = self.folder_list.currentItem()
        path = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not path:
            return
        self.files = [value for value in self.files if Path(value["path"]).parent != Path(path)]
        self.folder_paths = [value for value in self.folder_paths if value != path]
        self._refresh_folders()
        self._render()

    def show_database(self) -> None:
        PrintDatabaseDialog(self).exec()


class FinalProcessingPage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 18)
        root.setSpacing(10)
        header = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.addWidget(label("Финальная обработка", "pageTitle"))
        header.addLayout(title_box)
        header.addStretch()
        send = button("Проверить отправку", "primaryButton")
        send.clicked.connect(self.show_preview)
        header.addWidget(send)
        root.addLayout(header)
        body = QHBoxLayout()
        body.setSpacing(14)
        folders = QFrame()
        folders.setObjectName("panel")
        folders.setMinimumWidth(260)
        folders.setMaximumWidth(330)
        folders_layout = QVBoxLayout(folders)
        folders_layout.addWidget(label("Папки поставок", "sectionTitle"))
        folder_list = QListWidget()
        folder_list.addItems(("Кристабелл Ручная 26.09", "Лика Дресс Resize 25.09", "ДС тренд Авто 24.09"))
        folder_list.setCurrentRow(0)
        folders_layout.addWidget(folder_list)
        folders_layout.addWidget(button("Удалить выбранные", "ghostButton"))
        body.addWidget(folders)
        editor = QFrame()
        editor.setObjectName("panel")
        editor_layout = QVBoxLayout(editor)
        editor_layout.addWidget(label("Слова выбранной папки", "sectionTitle"))
        words = QTableWidget(3, 4)
        words.setHorizontalHeaderLabels(("Слово", "Транскрипция", "Удалить", "Ключ"))
        for row, values in enumerate((("Кристабелл", "Kristabell", "Нет", "Да"), ("Ручная", "Ruchnaya", "Нет", "Нет"), ("Сентябрь", "Sentyabr", "Да", "Нет"))):
            for column, value in enumerate(values):
                words.setItem(row, column, QTableWidgetItem(value))
        words.verticalHeader().setVisible(False)
        words.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        editor_layout.addWidget(words)
        preview = QFrame()
        preview.setObjectName("softPanel")
        preview_layout = QVBoxLayout(preview)
        preview_layout.addWidget(label("Предпросмотр", "eyebrow"))
        preview_layout.addWidget(label("Kristabell_Ruchnaya_26-09", "sectionTitle"))
        preview_layout.addWidget(label("Предложенный путь: /Kristabell/Готовые", "muted"))
        editor_layout.addWidget(preview)
        buttons = QHBoxLayout()
        buttons.addWidget(button("Переименовать эту"))
        buttons.addWidget(button("Переименовать все", "primaryButton"))
        editor_layout.addLayout(buttons)
        body.addWidget(editor, 1)
        root.addLayout(body, 1)

    def show_preview(self) -> None:
        dialog = RoutePreviewDialog(self)
        dialog.exec()


class RoutePreviewDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Предпросмотр отправки")
        self.resize(920, 480)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 22, 22, 22)
        layout.addWidget(label("Предпросмотр отправки на Яндекс Диск", "dialogTitle"))
        layout.addWidget(label("Проверьте каждую предложенную папку. Без подтверждения отправка не начнётся.", "muted"))
        rows = (
            ("Ручная · 26 сентября", "Kristabell", "#ручная, #новинки", "/Kristabell/Ручная", "Тег + магазин"),
            ("Resize · 25 сентября", "Lika Dress", "#resize", "/Поставки/Resize", "Тег"),
            ("Авто · 24 сентября", "DStrend", "#авто, #готовые", "Маршрут не выбран", "Требует проверки"),
        )
        table = QTableWidget(len(rows), 6)
        table.setHorizontalHeaderLabels(("Поставка", "Магазин", "Теги", "Предложенная папка", "Правило", ""))
        for row_index, row in enumerate(rows):
            for column, value in enumerate(row):
                table.setItem(row_index, column, QTableWidgetItem(value))
            choose = button("Изменить", "ghostButton")
            choose.clicked.connect(lambda: QMessageBox.information(self, "Макет", "Выбор папки Яндекс Диска будет подключён позже."))
            table.setCellWidget(row_index, 5, choose)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.setAlternatingRowColors(True)
        layout.addWidget(table)
        actions = QHBoxLayout()
        actions.addWidget(label("1 строка требует проверки", "statusChip"))
        actions.addStretch()
        cancel = button("Отмена", "ghostButton")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        confirm = button("Подтвердить и отправить", "primaryButton")
        confirm.clicked.connect(lambda: QMessageBox.information(self, "Макет", "API Яндекс Диска пока не подключён."))
        actions.addWidget(confirm)
        layout.addLayout(actions)


class HistoryPage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 18)
        root.setSpacing(10)
        root.addWidget(label("История", "pageTitle"))
        panel = QFrame()
        panel.setObjectName("panel")
        panel_layout = QVBoxLayout(panel)
        table = QTableWidget(4, 5)
        table.setHorizontalHeaderLabels(("Поставка", "Магазин", "Маркетплейс", "Результат", "Завершено"))
        rows = (
            ("Поставка 22 сентября", "Kristabell", "WB", "42 материала", "22 сен, 19:40"),
            ("Поставка 21 сентября", "Lika Dress", "Ozon", "67 материалов", "21 сен, 18:12"),
            ("Поставка 20 сентября", "DStrend", "WB", "31 материал", "20 сен, 20:05"),
            ("Поставка 19 сентября", "Kristabell", "WB", "55 материалов", "19 сен, 17:28"),
        )
        for row_index, row in enumerate(rows):
            for column, value in enumerate(row):
                table.setItem(row_index, column, QTableWidgetItem(value))
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.setAlternatingRowColors(True)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        panel_layout.addWidget(table)
        root.addWidget(panel, 1)


class PipelineNode(QGraphicsRectItem):
    def __init__(self, title: str, detail: str, accent: str):
        super().__init__(0, 0, 170, 88)
        self.title = title
        self.detail = detail
        self.accent = QColor(accent)
        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsMovable | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor("#1a2029"))
        painter.setPen(QPen(QColor("#6f7ee8") if self.isSelected() else QColor("#303a48"), 2 if self.isSelected() else 1))
        painter.drawRoundedRect(self.rect(), 8, 8)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self.accent)
        painter.drawRoundedRect(0, 0, 5, 88, 2, 2)
        painter.setPen(QColor("#eef1f5"))
        painter.setFont(QFont("", 12, QFont.Weight.DemiBold))
        painter.drawText(15, 31, self.title)
        painter.setPen(QColor("#8e99a8"))
        painter.setFont(QFont("", 10))
        painter.drawText(15, 59, self.detail)


class PipelineCanvas(QGraphicsView):
    """Movable demonstration canvas for the future routing editor."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setObjectName("pipelineCanvas")
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
        self.setSceneRect(0, 0, 980, 560)
        self.scale(0.78, 0.78)
        nodes = (
            (50, 210, "PDF поставки", "Вход · WB / Ozon", "#6f7ee8"),
            (270, 100, "RexArticles", "Поиск принтов", "#5b8def"),
            (270, 320, "Папки поставок", "Яндекс Диск", "#4fa979"),
            (510, 65, "Проверка типа", "PNG / PDF / TIFF", "#b7834d"),
            (510, 255, "RexResizer", "Профиль магазина", "#8b6dd1"),
            (750, 170, "Результат", "Печать / папка / API", "#4fa979"),
        )
        for start, end in ((0, 1), (0, 2), (1, 3), (3, 4), (2, 5), (4, 5)):
            self._add_connection(nodes[start], nodes[end])
        for node in nodes:
            self._add_node(*node)

    def _add_connection(self, start, end) -> None:
        start_x, start_y = start[0] + 170, start[1] + 44
        end_x, end_y = end[0], end[1] + 44
        path = QPainterPath()
        path.moveTo(start_x, start_y)
        middle = (start_x + end_x) / 2
        path.cubicTo(middle, start_y, middle, end_y, end_x, end_y)
        edge = QGraphicsPathItem(path)
        edge.setPen(QPen(QColor("#596474"), 2))
        edge.setZValue(-1)
        self.scene().addItem(edge)

    def _add_node(self, x: int, y: int, title: str, detail: str, accent: str) -> None:
        node = PipelineNode(title, detail, accent)
        node.setPos(x, y)
        self.scene().addItem(node)


class PipelineLayoutPage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 18)
        root.setSpacing(10)
        header = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.addWidget(label("Макет конвейера", "pageTitle"))
        header.addLayout(title_box)
        header.addStretch()
        header.addWidget(button("Сохранить макет", "primaryButton"))
        root.addLayout(header)
        body = QHBoxLayout()
        body.setSpacing(12)
        palette = QFrame()
        palette.setObjectName("panel")
        palette.setFixedWidth(190)
        palette_layout = QVBoxLayout(palette)
        palette_layout.addWidget(label("Узлы", "sectionTitle"))
        palette_layout.addWidget(label("Перетащите нужный блок на холст", "muted"))
        for title in ("PDF поставки", "RexArticles", "RexResizer", "Папка", "Яндекс Диск", "Условие"):
            palette_layout.addWidget(button(f"＋  {title}", "nodePaletteButton"))
        palette_layout.addStretch()
        body.addWidget(palette)
        body.addWidget(PipelineCanvas(), 1)
        properties = QFrame()
        properties.setObjectName("panel")
        properties.setFixedWidth(240)
        properties_layout = QVBoxLayout(properties)
        properties_layout.addWidget(label("Параметры узла", "sectionTitle"))
        properties_layout.addWidget(label("Выберите узел на холсте", "muted"))
        properties_layout.addSpacing(12)
        properties_layout.addWidget(label("МАРШРУТ", "eyebrow"))
        properties_layout.addWidget(QLineEdit("/Поставки/{store}/{date}"))
        properties_layout.addWidget(label("УСЛОВИЕ", "eyebrow"))
        condition = QComboBox()
        condition.addItems(("Магазин", "Тип файла", "Маркетплейс", "Результат"))
        properties_layout.addWidget(condition)
        properties_layout.addStretch()
        body.addWidget(properties)
        root.addLayout(body, 1)


class RexArticlesSettingsWidget(QWidget):
    STORE_TYPES = {
        "ANIREX": ("OZON",),
        "RexPrint": ("OZON",),
        "TEEREXMU": ("OZON",),
        "Hisstep 2": ("OZON",),
        "Селлер (футболки)": ("WB",),
        "Свой принт": ("WB",),
        "РЕКС": ("OZON",),
    }
    MATCHERS = (
        "Simple — точное совпадение",
        "Rozenberg — артикул до дефиса",
        "Alekseev — суффиксы Black/White",
        "PdfOnly — только PDF",
        "Kristabell — диапазоны размеров",
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self.stores = load_stores()
        self.rex_config = load_rex_config()
        self.store_display_names = dict(self.rex_config.get("store_display_names", {}) or {})
        if not self.stores:
            self.stores = {
                name: {kind: self._default_type() for kind in kinds}
                for name, kinds in self.STORE_TYPES.items()
            }
        self.selected_store = ""
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self._stores_tab())

    @staticmethod
    def _default_type() -> dict:
        return {"path": "", "matcher": "Simple", "copy_on_override": False, "override_path": "", "source": "local", "png_only": False}

    def _stores_tab(self) -> QWidget:
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(12)
        sidebar = QFrame()
        sidebar.setObjectName("softPanel")
        sidebar.setFixedWidth(225)
        side = QVBoxLayout(sidebar)
        side.addWidget(label("Магазины", "sectionTitle"))
        side.addWidget(label("Папки и правила поиска", "muted"))
        self.rex_store_list = QListWidget()
        self._populate_store_list()
        self.rex_store_list.currentItemChanged.connect(
            lambda current, _previous: self._select_store(current.data(Qt.ItemDataRole.UserRole)) if current else None
        )
        side.addWidget(self.rex_store_list, 1)
        add_store = button("＋ Добавить магазин", "secondaryButton")
        add_store.clicked.connect(self._add_store)
        side.addWidget(add_store)
        update_all = button("Обновить все индексы", "primaryButton")
        update_all.clicked.connect(self._update_all_indexes)
        side.addWidget(update_all)
        delete_store = button("Удалить магазин", "dangerButton")
        delete_store.clicked.connect(self._delete_store)
        side.addWidget(delete_store)
        layout.addWidget(sidebar)

        content = QFrame()
        content.setObjectName("softPanel")
        content_layout = QVBoxLayout(content)
        title_row = QHBoxLayout()
        self.rex_store_title = label("Настройки магазина", "detailTitle")
        title_row.addWidget(self.rex_store_title)
        title_row.addStretch()
        update_store = button("Обновить индексы", "primaryButton")
        update_store.clicked.connect(self._update_selected_indexes)
        title_row.addWidget(update_store)
        content_layout.addLayout(title_row)
        content_layout.addWidget(label("Настройте папки принтов и правила обработки поставок", "muted"))
        warnings = self.rex_config.get("cloud_migration_warnings", [])
        if warnings:
            content_layout.addWidget(label(f"Требуется выбрать локальные папки: {len(warnings)}", "warningChip"))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.rex_type_container = QWidget()
        self.rex_type_layout = QVBoxLayout(self.rex_type_container)
        self.rex_type_layout.setContentsMargins(0, 10, 8, 10)
        scroll.setWidget(self.rex_type_container)
        content_layout.addWidget(scroll, 1)
        layout.addWidget(content, 1)
        self.rex_store_list.setCurrentRow(0)
        return page

    def _select_store(self, store: str) -> None:
        if not hasattr(self, "rex_type_layout") or not store:
            return
        clear_layout(self.rex_type_layout)
        self.rex_store_title.setText(f"Настройки: {store}")
        self.selected_store = store
        for supply_type, values in self.stores.get(store, {}).items():
            self.rex_type_layout.addWidget(self._type_card(supply_type, values))
        overrides = QGroupBox("Ручные уточнения (overrides)")
        overrides.setObjectName("settingsCard")
        overrides_layout = QVBoxLayout(overrides)
        override_count = sum(key.startswith(f"{store}_") for key in load_overrides())
        overrides_layout.addWidget(label(f"Сохранено уточнений: {override_count}", "muted"))
        actions = QHBoxLayout()
        view_overrides = button("Просмотреть", "secondaryButton")
        view_overrides.clicked.connect(self._view_overrides)
        actions.addWidget(view_overrides)
        clear_overrides = button("Очистить", "secondaryButton")
        clear_overrides.clicked.connect(self._clear_overrides)
        actions.addWidget(clear_overrides)
        actions.addStretch()
        overrides_layout.addLayout(actions)
        self.rex_type_layout.addWidget(overrides)
        add_row = QHBoxLayout()
        existing = set(self.stores.get(store, {}))
        for supply_type in ("WB", "OZON"):
            if supply_type not in existing:
                add_type = button(f"＋ Добавить {supply_type}", "ghostButton")
                add_type.clicked.connect(lambda _checked=False, kind=supply_type: self._add_type(kind))
                add_row.addWidget(add_type)
        add_row.addStretch()
        self.rex_type_layout.addLayout(add_row)
        self.rex_type_layout.addStretch()

    def _type_card(self, supply_type: str, values: dict) -> QGroupBox:
        group = QGroupBox(f"{supply_type}")
        group.setObjectName("settingsCard")
        layout = QVBoxLayout(group)
        layout.setSpacing(9)
        header = QHBoxLayout()
        header.addWidget(label(f"Настройки {supply_type}", "sectionTitle"))
        header.addStretch()
        remove = button("×", "dangerCompactButton")
        remove.clicked.connect(lambda: self._remove_type(supply_type))
        header.addWidget(remove)
        layout.addLayout(header)
        source = QComboBox()
        source.addItems(("Локальная папка",))
        layout.addLayout(self._field_row("Где искать файлы:", source))
        matcher = QComboBox()
        matcher.addItems(self.MATCHERS)
        matcher_names = ("Simple", "Rozenberg", "Alekseev", "PdfOnly", "Kristabell")
        matcher.setCurrentIndex(max(0, matcher_names.index(values.get("matcher", "Simple")) if values.get("matcher", "Simple") in matcher_names else 0))
        matcher.currentIndexChanged.connect(lambda index: self._set_type_value(supply_type, "matcher", matcher_names[index]))
        layout.addLayout(self._field_row("Алгоритм поиска:", matcher))
        path = QLineEdit(values.get("path", ""))
        path.setReadOnly(True)
        path.setPlaceholderText("Папка с принтами не выбрана")
        path_row = self._field_row("Папка с принтами:", path)
        browse = button("…", "compactButton")
        browse.clicked.connect(lambda: self._browse_type_path(supply_type, path))
        path_row.addWidget(browse)
        layout.addLayout(path_row)
        png_only = QCheckBox("Искать только PNG")
        png_only.setChecked(bool(values.get("png_only", False)))
        png_only.toggled.connect(lambda checked: self._set_type_value(supply_type, "png_only", checked))
        layout.addWidget(png_only)
        layout.addWidget(label("Настройки уточнения:", "sectionTitle"))
        copy_override = QCheckBox("Копировать и переименовывать при уточнении")
        copy_override.setChecked(bool(values.get("copy_on_override", False)))
        copy_override.toggled.connect(lambda checked: self._set_type_value(supply_type, "copy_on_override", checked))
        layout.addWidget(copy_override)
        override = QLineEdit(values.get("override_path", ""))
        override.setPlaceholderText("Путь для копирования")
        override.setEnabled(copy_override.isChecked())
        override.editingFinished.connect(lambda: self._set_type_value(supply_type, "override_path", override.text().strip()))
        copy_override.toggled.connect(override.setEnabled)
        override_row = self._field_row("Путь для копирования:", override)
        browse_override = button("…", "compactButton")
        browse_override.clicked.connect(lambda: self._browse_override_path(supply_type, override))
        override_row.addWidget(browse_override)
        layout.addLayout(override_row)
        return group

    @staticmethod
    def _field_row(title: str, field: QWidget) -> QHBoxLayout:
        row = QHBoxLayout()
        title_label = label(title, "muted")
        title_label.setFixedWidth(145)
        row.addWidget(title_label)
        row.addWidget(field, 1)
        return row

    def _save(self) -> None:
        save_stores(self.stores)

    def _set_type_value(self, supply_type: str, key: str, value) -> None:
        if self.selected_store in self.stores and supply_type in self.stores[self.selected_store]:
            self.stores[self.selected_store][supply_type][key] = value
            self._save()

    def _browse_type_path(self, supply_type: str, field: QLineEdit) -> None:
        selected = QFileDialog.getExistingDirectory(self, "Выберите папку с принтами", field.text())
        if selected:
            field.setText(selected)
            self._set_type_value(supply_type, "path", selected)

    def _browse_override_path(self, supply_type: str, field: QLineEdit) -> None:
        selected = QFileDialog.getExistingDirectory(self, "Выберите папку для уточнений", field.text())
        if selected:
            field.setText(selected)
            self._set_type_value(supply_type, "override_path", selected)

    def _add_type(self, supply_type: str) -> None:
        if not self.selected_store:
            return
        self.stores[self.selected_store][supply_type] = self._default_type()
        self._save()
        self._select_store(self.selected_store)

    def _remove_type(self, supply_type: str) -> None:
        if not self.selected_store:
            return
        self.stores[self.selected_store].pop(supply_type, None)
        self._save()
        self._select_store(self.selected_store)

    def _refresh_store_list(self, selected: str = "") -> None:
        self.rex_store_list.blockSignals(True)
        self.rex_store_list.clear()
        self._populate_store_list()
        self.rex_store_list.blockSignals(False)
        if selected:
            for index in range(self.rex_store_list.count()):
                item = self.rex_store_list.item(index)
                if item.data(Qt.ItemDataRole.UserRole) == selected:
                    self.rex_store_list.setCurrentItem(item)
                    self._select_store(selected)
                    break

    def _populate_store_list(self) -> None:
        for store_name in self.stores:
            item = QListWidgetItem(self.store_display_names.get(store_name, store_name))
            item.setData(Qt.ItemDataRole.UserRole, store_name)
            self.rex_store_list.addItem(item)

    def _add_store(self) -> None:
        name, accepted = QInputDialog.getText(self, "Новый магазин", "Название:")
        name = name.strip()
        if not accepted or not name:
            return
        if name in self.stores:
            QMessageBox.warning(self, "RexArticles", "Магазин с таким названием уже существует.")
            return
        self.stores[name] = {"WB": self._default_type()}
        self._save()
        self._refresh_store_list(name)

    def _delete_store(self) -> None:
        if not self.selected_store:
            return
        answer = QMessageBox.question(self, "Удаление магазина", f"Удалить магазин «{self.selected_store}»?")
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.stores.pop(self.selected_store, None)
        overrides = {key: value for key, value in load_overrides().items() if not key.startswith(f"{self.selected_store}_")}
        save_overrides(overrides)
        self._save()
        next_store = next(iter(self.stores), "")
        self.selected_store = ""
        self._refresh_store_list(next_store)

    def _update_all_indexes(self) -> None:
        indexes, files = rebuild_local_index(self.stores)
        QMessageBox.information(self, "Локальные индексы", f"Проверено настроек: {indexes}\nНайдено файлов: {files}")

    def _update_selected_indexes(self) -> None:
        if not self.selected_store:
            return
        indexes, files = rebuild_local_index({self.selected_store: self.stores[self.selected_store]})
        QMessageBox.information(self, "Локальные индексы", f"{self.selected_store}\nПроверено настроек: {indexes}\nНайдено файлов: {files}")

    def _view_overrides(self) -> None:
        values = {key: value for key, value in load_overrides().items() if key.startswith(f"{self.selected_store}_")}
        text = "\n".join(f"{key}: {value}" for key, value in values.items()) or "Уточнений нет"
        QMessageBox.information(self, "Ручные уточнения", text)

    def _clear_overrides(self) -> None:
        values = load_overrides()
        filtered = {key: value for key, value in values.items() if not key.startswith(f"{self.selected_store}_")}
        save_overrides(filtered)
        self._select_store(self.selected_store)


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
        save = button("Сохранить диапазоны", "primaryButton")
        save.clicked.connect(self.save)
        controls.addWidget(save)
        root.addLayout(controls)
        for value in resizer_store_ranges(store):
            self._insert(value)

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

    def remove_ranges(self) -> None:
        for row in sorted({item.row() for item in self.table.selectedItems()}, reverse=True):
            self.table.removeRow(row)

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

    def save(self) -> None:
        values = []
        for row in range(self.table.rowCount()):
            name_item = self.table.item(row, 0)
            sizes_item = self.table.item(row, 1)
            values.append({
                "id": name_item.data(Qt.ItemDataRole.UserRole) if name_item else new_size_range()["id"],
                "name": name_item.text().strip() if name_item else "",
                "sizes": sizes_item.text().split() if sizes_item else [],
            })
        try:
            save_store_ranges(self.store, values)
        except ValueError as error:
            QMessageBox.warning(self, "Диапазоны размеров", str(error))
            return
        self.accept()


class RexResizerSettingsWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.config = load_resizer_config()
        self.current_store = ""
        root = QHBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(12)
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
        add_type = button("＋", "compactButton")
        add_type.clicked.connect(lambda: self.add_value("types", self.type_combo))
        selectors.addWidget(add_type)
        selectors.addWidget(label("Расположение:", "muted"))
        selectors.addWidget(self.place_combo, 1)
        add_place = button("＋", "compactButton")
        add_place.clicked.connect(lambda: self.add_value("placements", self.place_combo))
        selectors.addWidget(add_place)
        layout.addLayout(selectors)
        self.sizes = QTableWidget(0, 5)
        self.sizes.setObjectName("resizerPresetTable")
        self.sizes.setHorizontalHeaderLabels(("Диапазон / размер", "Ширина (см)", "Высота (см)", "Δ ширины", "Δ высоты"))
        self.sizes.verticalHeader().setVisible(False)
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
        save = button("Сохранить пресет", "primaryButton")
        save.clicked.connect(self.save_sizes)
        row_actions.addWidget(save)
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
        self.sizes.setCellWidget(row, 0, selector)
        self.sizes.setItem(row, 1, QTableWidgetItem("" if width is None else str(width)))
        self.sizes.setItem(row, 2, QTableWidgetItem("" if height is None else str(height)))
        for column in (3, 4):
            item = QTableWidgetItem("—")
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.sizes.setItem(row, column, item)

    def _range_id_for_row(self, row: int) -> str:
        selector = self.sizes.cellWidget(row, 0)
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
        selector = self.sizes.cellWidget(self.sizes.rowCount() - 1, 0)
        if isinstance(selector, QComboBox):
            selector.setFocus()

    def delete_sizes(self) -> None:
        rows = {index.row() for index in self.sizes.selectionModel().selectedRows()}
        if not rows and self.sizes.currentRow() >= 0:
            rows.add(self.sizes.currentRow())
        for row in sorted(rows, reverse=True):
            self.sizes.removeRow(row)
        self._refresh_preset_deltas()

    def save_sizes(self) -> None:
        range_values = {}
        size_values = {}
        try:
            for row in range(self.sizes.rowCount()):
                selector = self.sizes.cellWidget(row, 0)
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
            QMessageBox.warning(self, "RexResizer", str(error))
            return
        save_range_presets(self.current_store, self.type_combo.currentText(), self.place_combo.currentText(), range_values)
        save_resizer_preset(self.current_store, self.type_combo.currentText(), self.place_combo.currentText(), size_values)
        QMessageBox.information(self, "RexResizer", "Пресет сохранён")
        self.load_sizes()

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
    def __init__(self, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 18)
        root.setSpacing(10)
        root.addWidget(label("Настройки", "pageTitle"))
        tabs = QTabWidget()
        tabs.addTab(self._classification_tab(), "Подтипы и ключевые слова")
        tabs.addTab(self._routes_tab(), "Папки Яндекс Диска")
        tabs.addTab(self._general_tab(), "Общее")
        tabs.addTab(RexArticlesSettingsWidget(), "RexArticles")
        tabs.addTab(RexResizerSettingsWidget(), "RexResizer")
        self.tabs = tabs
        root.addWidget(tabs, 1)

    def _classification_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 16, 16, 16)
        top = QHBoxLayout()
        top.addWidget(label("Пользовательские подтипы", "sectionTitle"))
        top.addStretch()
        add = button("＋ Добавить подтип", "primaryButton")
        add.clicked.connect(lambda: self._demo("Создание подтипов будет сохранено после подключения настроек."))
        top.addWidget(add)
        layout.addLayout(top)
        layout.addWidget(label("Название проверяется раньше содержимого PDF. При конфликте поставка требует ручного подтверждения.", "muted"))
        table = QTableWidget(len(DEMO_RULES), 6)
        table.setHorizontalHeaderLabels(("Подтип", "Маркетплейсы", "Слова в названии", "Слова в PDF", "Поставок", ""))
        for row, rule in enumerate(DEMO_RULES):
            values = (
                rule.name,
                ", ".join(rule.marketplaces),
                ", ".join(rule.title_keywords),
                ", ".join(rule.content_keywords),
                str(sum(s.subtype == rule.name for s in DEMO_SUPPLIES)),
            )
            for column, value in enumerate(values):
                table.setItem(row, column, QTableWidgetItem(value))
            action = button("Изменить", "ghostButton")
            action.clicked.connect(lambda _checked=False, name=rule.name: self._demo(f"Редактирование правила «{name}» — элемент макета."))
            table.setCellWidget(row, 5, action)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.setAlternatingRowColors(True)
        layout.addWidget(table)
        return page

    def _routes_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 16, 16, 16)
        token_panel = QFrame()
        token_panel.setObjectName("softPanel")
        token_layout = QHBoxLayout(token_panel)
        token_layout.addWidget(label("OAuth-токен", "sectionTitle"))
        token = QLineEdit("••••••••••••••••")
        token.setEchoMode(QLineEdit.EchoMode.Password)
        token_layout.addWidget(token, 1)
        token_layout.addWidget(button("Проверить", "secondaryButton"))
        token_layout.addWidget(label("Подключено", "connectedChip"))
        layout.addWidget(token_panel)
        top = QHBoxLayout()
        top.addWidget(label("Основные папки и маршруты магазинов", "sectionTitle"))
        top.addStretch()
        add = button("＋ Добавить маршрут", "primaryButton")
        add.clicked.connect(lambda: self._demo("Выбор папки Яндекс Диска будет подключён позже."))
        top.addWidget(add)
        layout.addLayout(top)
        rows = (
            ("Kristabell", "/Поставки/Ручная", "Kristabell {date}", "Название + дата"),
            ("Kristabell", "/Архив/WB", "{date}", "Только дата"),
            ("Lika Dress", "/Поставки/Resize", "Lika Dress {date}", "Название + дата"),
            ("DStrend", "/Поставки/Готовые", "{date}", "Только дата"),
        )
        table = QTableWidget(len(rows), 5)
        table.setHorizontalHeaderLabels(("Магазин", "Основная папка", "Подпапка", "Шаблон", ""))
        for row_index, row in enumerate(rows):
            for column, value in enumerate(row):
                table.setItem(row_index, column, QTableWidgetItem(value))
            action = button("Изменить", "ghostButton")
            action.clicked.connect(lambda: self._demo("Редактирование маршрута — элемент макета."))
            table.setCellWidget(row_index, 4, action)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.setAlternatingRowColors(True)
        layout.addWidget(table)
        return page

    def _general_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        panel = QFrame()
        panel.setObjectName("softPanel")
        panel.setMinimumWidth(720)
        panel.setMaximumWidth(820)
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(18, 16, 18, 18)
        panel_layout.setSpacing(10)
        panel_layout.addWidget(label("Рабочий путь", "sectionTitle"))
        panel_layout.addWidget(label("Общая папка для найденных принтов и результатов обработки.", "muted"))

        parent_row = QHBoxLayout()
        self.working_parent_path = QLineEdit("/Users/timabudcenko/Documents")
        self.working_parent_path.setObjectName("workingParentPath")
        self.working_parent_path.setReadOnly(True)
        parent_row.addWidget(self.working_parent_path, 1)
        choose = button("Выбрать папку", "secondaryButton")
        choose.clicked.connect(lambda: self._demo("Выбор и сохранение рабочего пути будут подключены позже."))
        parent_row.addWidget(choose)
        panel_layout.addLayout(parent_row)

        panel_layout.addWidget(label("ИТОГОВАЯ РАБОЧАЯ ПАПКА", "eyebrow"))
        self.working_folder_path = QLineEdit("/Users/timabudcenko/Documents/Найденные_принты_все")
        self.working_folder_path.setObjectName("workingFolderPath")
        self.working_folder_path.setReadOnly(True)
        panel_layout.addWidget(self.working_folder_path)

        usage = QFrame()
        usage.setObjectName("workingPathUsage")
        usage.setMinimumHeight(76)
        usage_layout = QHBoxLayout(usage)
        usage_layout.setContentsMargins(12, 10, 12, 10)
        usage_layout.setSpacing(18)
        for title, detail in (
            ("RexArticles", "Сохраняет найденные принты"),
            ("RexResizer", "Читает содержимое папки"),
            ("Результаты", "Используются на следующих этапах"),
        ):
            item = QVBoxLayout()
            item.setSpacing(3)
            item.addWidget(label(title, "sectionTitle"))
            item.addWidget(label(detail, "muted"))
            usage_layout.addLayout(item, 1)
        panel_layout.addWidget(usage)

        layout.addWidget(panel, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        layout.addStretch()
        return page

    def _demo(self, message: str) -> None:
        QMessageBox.information(self, "Макет", message)


class NavigationButton(QPushButton):
    def __init__(self, icon: str, title: str, parent=None):
        super().__init__(parent)
        self.setObjectName("navButton")
        self.setCheckable(True)
        self.setFixedHeight(40)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        asset_name = {
            "Поставки": "supplies.svg",
            "RexArticles": "search.svg",
            "RexResizer": "resizer.svg",
            "Финальная обработка": "final-processing.svg",
        }.get(title)
        if asset_name:
            self.icon_label = QLabel()
            self.icon_label.setObjectName("navIcon")
            source = QPixmap(str(Path(__file__).parent / "assets" / asset_name))
            source = source.scaled(21, 21, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            tinted = QPixmap(source.size())
            tinted.fill(Qt.GlobalColor.transparent)
            painter = QPainter(tinted)
            painter.drawPixmap(0, 0, source)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            painter.fillRect(tinted.rect(), QColor("#eef1f5"))
            painter.end()
            self.icon_label.setPixmap(tinted)
        else:
            self.icon_label = label(icon, "navIcon")
        self.icon_label.setFixedSize(40, 40)
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label = label(title, "navText")
        layout.addWidget(self.icon_label)
        layout.addWidget(self.title_label, 1)

    def set_expanded(self, expanded: bool) -> None:
        self.title_label.setVisible(expanded)


class Sidebar(QFrame):
    page_selected = Signal(int)

    NAVIGATION = (
        ("▣", "Поставки"),
        ("⌕", "RexArticles"),
        ("↔", "RexResizer"),
        ("➜", "Финальная обработка"),
        ("◷", "История"),
        ("⌘", "Макет"),
        ("⚙", "Настройки"),
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("sidebar")
        self._expanded = False
        self.setMinimumWidth(56)
        self.setMaximumWidth(56)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(7, 17, 7, 14)
        layout.setSpacing(11)
        brand = QHBoxLayout()
        mark = label("R", "brandMark")
        mark.setFixedSize(40, 40)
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
        for index, (icon, title) in enumerate(self.NAVIGATION):
            if index == 4:
                layout.addSpacing(6)
                divider = QFrame()
                divider.setObjectName("navDivider")
                divider.setFixedHeight(1)
                layout.addWidget(divider)
                layout.addSpacing(6)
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
        cloud = QFrame()
        cloud.setObjectName("cloudStatus")
        cloud_layout = QVBoxLayout(cloud)
        cloud_layout.setContentsMargins(11, 10, 11, 10)
        cloud_top = QHBoxLayout()
        cloud_top.addWidget(StatusDot())
        cloud_top.addWidget(label("Яндекс Диск подключён", "cloudTitle"), 1)
        cloud_layout.addLayout(cloud_top)
        cloud_layout.addWidget(label("Синхронизация активна", "muted"))
        layout.addWidget(cloud)
        self.cloud_status = cloud
        self._animation = None
        self.set_expanded(False, animate=False)

    def set_expanded(self, expanded: bool, *, animate: bool = True) -> None:
        self._expanded = False
        self._set_content_visible(False)
        self.setMinimumWidth(56)
        self.setMaximumWidth(56)

    def _set_content_visible(self, visible: bool) -> None:
        self.brand_title.setVisible(visible)
        # Captions keep their height while collapsed so navigation icons never jump.
        self.work_caption.setText("РАБОТА" if visible else "")
        self.system_caption.setText("СИСТЕМА" if visible else "")
        self.cloud_status.setVisible(visible)
        for nav in self.buttons:
            nav.set_expanded(visible)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Rex Workspace")
        self.resize(1240, 790)
        self.setMinimumSize(1040, 680)
        self.setAcceptDrops(True)
        root = QWidget()
        root.setObjectName("appRoot")
        self.setCentralWidget(root)
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.sidebar = Sidebar()
        self.ingestion = PdfIngestionService(parent=self)
        self.pages = QStackedWidget()
        self.pages.addWidget(SuppliesPage(self.ingestion))
        self.pages.addWidget(ArticlesPage(self.ingestion))
        self.pages.addWidget(ResizerPage())
        self.pages.addWidget(FinalProcessingPage())
        self.pages.addWidget(HistoryPage())
        self.pages.addWidget(PipelineLayoutPage())
        self.pages.addWidget(SettingsPage())
        self.articles_page = self.pages.widget(1)
        self.resizer_page = self.pages.widget(2)
        self.settings_page = self.pages.widget(6)
        self.articles_page.settings_requested.connect(self.open_rexarticles_settings)
        self.resizer_page.settings_requested.connect(self.open_rexresizer_settings)
        self.sidebar.page_selected.connect(self.pages.setCurrentIndex)
        layout.addWidget(self.sidebar)
        layout.addWidget(self.pages, 1)

    def dragEnterEvent(self, event) -> None:
        if self.pages.currentIndex() not in (0, 1, 2):
            event.ignore()
            return
        if event.mimeData().hasUrls():
            paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
            if self.pages.currentIndex() == 2:
                valid = any(Path(path).is_dir() or Path(path).suffix.casefold() in IMAGE_EXTENSIONS for path in paths)
            else:
                valid = any(Path(path).is_dir() or Path(path).suffix.casefold() == ".pdf" for path in paths)
            if valid:
                event.acceptProposedAction()
                return
        event.ignore()

    def dropEvent(self, event) -> None:
        if self.pages.currentIndex() not in (0, 1, 2):
            event.ignore()
            return
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if self.pages.currentIndex() == 2:
            if self.resizer_page.add_paths(paths):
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
        self.settings_page.tabs.setCurrentIndex(3)

    def open_rexresizer_settings(self) -> None:
        self.pages.setCurrentIndex(6)
        self.sidebar.buttons[6].setChecked(True)
        self.settings_page.tabs.setCurrentIndex(4)


def create_application(argv=None) -> QApplication:
    app = QApplication.instance() or QApplication(argv or sys.argv)
    app.setApplicationName("Rex Workspace")
    app.setOrganizationName("Rex")
    app.setStyleSheet(APP_STYLE)
    return app


def run() -> int:
    migrate_legacy_settings()
    migrate_resizer_data()
    app = create_application()
    window = MainWindow()
    window.show()
    return app.exec()
