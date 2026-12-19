"""Choose deliveries from Trigu or load PDF files locally."""
from __future__ import annotations

from dataclasses import replace
from time import perf_counter

from rex_workspace import design_tokens as t
from rex_workspace.theme import ElidedComboBox, SearchField, StatusCell, add_subpage_header, dialog_actions, inset, set_ui

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout,
    QWidget, QApplication, QComboBox, QHeaderView, QListWidget, QListWidgetItem, QSplitter,
    QStyle, QStyleOptionButton, QFrame, QListView,
)

from rex_workspace.articles.core.trigu_catalog import TriguCatalog
from rex_workspace.articles.core.logger import elapsed_ms, log_event, operation
from rex_workspace.articles.core.trigu_api import (
    load_marketplace_order,
    load_processed_supply_numbers, load_excluded_shops,
)


FILTER_COMBO_WIDTH = t.FILTER_WIDTH
SUPPLY_SEARCH_WIDTH = t.SEARCH_WIDTH


class _SelectionHeader(QHeaderView):
    """A clickable checkbox in the first header section."""

    selection_toggled = Signal()

    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._check_state = Qt.CheckState.Unchecked

    def set_check_state(self, state):
        state = Qt.CheckState(state)
        if state != self._check_state:
            self._check_state = state
            self.viewport().update()

    def paintSection(self, painter, rect, logical_index):
        super().paintSection(painter, rect, logical_index)
        if logical_index != 0:
            return
        option = QStyleOptionButton()
        option.rect = rect
        option.state = QStyle.StateFlag.State_Enabled
        if self._check_state == Qt.CheckState.Checked:
            option.state |= QStyle.StateFlag.State_On
        elif self._check_state == Qt.CheckState.PartiallyChecked:
            option.state |= QStyle.StateFlag.State_NoChange
        else:
            option.state |= QStyle.StateFlag.State_Off
        indicator = self.style().subElementRect(
            QStyle.SubElement.SE_CheckBoxIndicator, option, self
        )
        option.rect = indicator
        option.rect.moveCenter(rect.center())
        self.style().drawControl(
            QStyle.ControlElement.CE_CheckBox, option, painter, self
        )

    def mouseReleaseEvent(self, event):
        if self.logicalIndexAt(event.position().toPoint()) == 0:
            self.selection_toggled.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class _CategoryFilterCombo(QComboBox):
    """Drop-down multi-select that keeps its popup open while ticking items."""

    selection_changed = Signal()

    def __init__(self, parent=None, *, empty_text="Все категории"):
        super().__init__(parent)
        self.empty_text = empty_text
        self.setModel(QStandardItemModel(self))
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.lineEdit().setReadOnly(True)
        self.lineEdit().setPlaceholderText(empty_text)
        self.lineEdit().installEventFilter(self)
        self._category_popup = QFrame(self, Qt.WindowType.Popup)
        popup_layout = QVBoxLayout(self._category_popup)
        inset(popup_layout, t.BORDER)
        self._category_view = QListView(self._category_popup)
        self._category_view.setModel(self.model())
        popup_layout.addWidget(self._category_view)
        self.view().viewport().installEventFilter(self)
        self.view().installEventFilter(self)

    def view(self):
        return self._category_view

    def showPopup(self):
        if not self.count():
            return
        popup = self._category_popup
        height = min(320, self.count() * t.ROW_HEIGHT + t.ITEM_GAP)
        width = max(self.width(), t.ROUTE_COLUMNS_COMPACT[0])
        origin = self.mapToGlobal(self.rect().bottomLeft())
        screen = QApplication.screenAt(origin) or self.screen()
        bounds = screen.availableGeometry()
        if origin.y() + height > bounds.bottom() and origin.y() - self.height() - height >= bounds.top():
            origin.setY(origin.y() - self.height() - height)
        origin.setX(max(bounds.left(), min(origin.x(), bounds.right() - width + 1)))
        origin.setY(max(bounds.top(), min(origin.y(), bounds.bottom() - height + 1)))
        popup.resize(width, height)
        popup.move(origin)
        if not self.view().currentIndex().isValid():
            self.view().setCurrentIndex(self.model().index(0, 0))
        self._category_popup.show()
        self._category_view.setFocus()

    def hidePopup(self):
        self._category_popup.hide()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.showPopup()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def set_categories(self, categories):
        if categories == [self.itemText(i) for i in range(self.count())] and categories:
            return
        selected = self.selected_categories()
        self.model().clear()
        for category in categories:
            item = QStandardItem(category)
            item.setData(category.casefold(), Qt.ItemDataRole.UserRole)
            item.setFlags(
                Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsUserCheckable
            )
            item.setCheckState(Qt.CheckState.Checked if category.casefold() in selected else Qt.CheckState.Unchecked)
            self.model().appendRow(item)
        self._update_summary()

    def selected_categories(self):
        return {
            str(self.model().item(row).data(Qt.ItemDataRole.UserRole))
            for row in range(self.model().rowCount())
            if self.model().item(row).checkState() == Qt.CheckState.Checked
        }

    def set_category_checked(self, category, checked=True):
        category = str(category or "").casefold()
        for row in range(self.model().rowCount()):
            item = self.model().item(row)
            if item.data(Qt.ItemDataRole.UserRole) == category:
                item.setCheckState(
                    Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
                )
                self._update_summary()
                self.selection_changed.emit()
                return

    def _toggle_category(self, index):
        item = self.model().itemFromIndex(index)
        if item is None:
            return
        item.setCheckState(
            Qt.CheckState.Unchecked
            if item.checkState() == Qt.CheckState.Checked
            else Qt.CheckState.Checked
        )
        self._update_summary()
        self.selection_changed.emit()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if watched is self.lineEdit() and key in (Qt.Key.Key_Down, Qt.Key.Key_Space):
                self.showPopup()
                return True
            if watched is self.view() and key in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._toggle_category(self.view().currentIndex())
                return True
            if watched is self.view() and key == Qt.Key.Key_Escape:
                self.hidePopup()
                self.setFocus()
                return True
        if (
            watched is self.lineEdit()
            and event.type() == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton
        ):
            return True
        if (
            watched is self.lineEdit()
            and event.type() == QEvent.Type.MouseButtonRelease
            and event.button() == Qt.MouseButton.LeftButton
        ):
            self.showPopup()
            return True
        if (
            watched is self.view().viewport()
            and event.type() == QEvent.Type.MouseButtonRelease
            and event.button() == Qt.MouseButton.LeftButton
        ):
            index = self.view().indexAt(event.position().toPoint())
            if index.isValid():
                self._toggle_category(index)
                return True
        return super().eventFilter(watched, event)

    def checked_values(self):
        return [
            self.model().item(row).text()
            for row in range(self.model().rowCount())
            if self.model().item(row).checkState() == Qt.CheckState.Checked
        ]

    def _update_summary(self):
        selected = self.checked_values()
        if not selected:
            text = self.empty_text
        elif len(selected) == 1:
            text = selected[0]
        else:
            text = f"Выбрано: {len(selected)}"
        self.lineEdit().setText(text)
        self.lineEdit().setCursorPosition(0)
        self.setToolTip(", ".join(selected) if selected else self.empty_text)


class LoadSuppliesDialog(QDialog):
    supplies_loaded = Signal()

    def __init__(self, parent=None, *, auto_load=True, embedded=False):
        super().__init__(parent)
        if embedded:
            self.setWindowFlags(Qt.WindowType.Widget)
        self.setWindowTitle("Загрузить поставки")
        if not embedded:
            self.resize(*t.IMPORT_SIZE)
            self.setMinimumSize(*t.IMPORT_MINIMUM)
        self.selected_supplies = []
        self.local_files = []
        self._supplies = []
        self._visible = set()
        self._selected_numbers = set()
        self._processed_numbers = load_processed_supply_numbers()
        self._updating_table = False
        self.marketplace_order = load_marketplace_order()
        self._sort_column = 1
        self._sort_order = Qt.SortOrder.AscendingOrder
        self._catalog = None
        self._message = ""
        self._catalog_key = None

        layout = QVBoxLayout(self)
        inset(layout, t.SECTION_GAP if embedded else t.DIALOG_INSET)
        layout.setSpacing(t.ITEM_GAP)
        if embedded:
            self.back_button = add_subpage_header(layout, "Загрузить поставки", self.reject)
        tabs = QTabWidget()
        layout.addWidget(tabs)

        trigu_tab = QWidget()
        trigu_layout = QVBoxLayout(trigu_tab)
        filters = QHBoxLayout()
        filters.setSpacing(t.ITEM_GAP)
        filters.setAlignment(Qt.AlignmentFlag.AlignTop)

        def add_filter(label, widget):
            block = QWidget()
            block_layout = QVBoxLayout(block)
            block_layout.setContentsMargins(0, 0, 0, 0)
            block_layout.setSpacing(t.LABEL_GAP)
            caption = QLabel(label)
            caption.setBuddy(widget)
            block_layout.addWidget(caption)
            block_layout.addWidget(widget)
            filters.addWidget(block)

        self.shop_filter = ElidedComboBox()
        self.shop_filter.setFixedWidth(FILTER_COMBO_WIDTH)
        self.shop_filter.currentTextChanged.connect(self._apply_filters)
        add_filter("Магазин", self.shop_filter)
        self.status_filter = ElidedComboBox()
        self.status_filter.setFixedWidth(FILTER_COMBO_WIDTH)
        self.status_filter.currentTextChanged.connect(self._apply_filters)
        add_filter("Статус", self.status_filter)
        self.category_filter = _CategoryFilterCombo(empty_text="Все")
        self.category_filter.setFixedWidth(FILTER_COMBO_WIDTH)
        self.category_filter.selection_changed.connect(self._apply_filters)
        add_filter("Категория", self.category_filter)
        self.marketplace_filter = QComboBox()
        self.marketplace_filter.setFixedWidth(FILTER_COMBO_WIDTH)
        self.marketplace_filter.addItem("Все", "")
        self.marketplace_filter.addItem("WB", "WB")
        self.marketplace_filter.addItem("Ozon", "OZON")
        self.marketplace_filter.currentIndexChanged.connect(self._apply_filters)
        add_filter("Площадка", self.marketplace_filter)
        self.name_search = SearchField("Название поставки", trigu_tab)
        self.name_search.setFixedWidth(SUPPLY_SEARCH_WIDTH)
        self.name_search.textChanged.connect(self._apply_filters)
        add_filter("Поиск", self.name_search)
        filters.addStretch()
        refresh = QPushButton("Обновить")
        self.refresh_button = refresh
        refresh.clicked.connect(self._refresh_catalog)
        refresh_block = QWidget()
        refresh_layout = QVBoxLayout(refresh_block)
        refresh_layout.setContentsMargins(0, 0, 0, 0)
        refresh_block.setMinimumHeight(t.FIELD_HEIGHT + t.TYPE_BODY[1] + t.LABEL_GAP)
        refresh_layout.addStretch()
        refresh_layout.addWidget(refresh)
        filters.addWidget(refresh_block)
        trigu_layout.addLayout(filters, 0)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.table = QTableWidget(0, 7)
        self.table.setAccessibleName("Поставки Trigu")
        self.table.setObjectName("supplyPicker")
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setHorizontalHeaderLabels([
            "", "Номер", "Название", "Магазин", "Площадка", "Статус",
            "Позиций",
        ])
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(t.ROW_HEIGHT)
        self.table.setSortingEnabled(False)
        table_header = _SelectionHeader(self.table)
        self.table.setHorizontalHeader(table_header)
        table_header.setStretchLastSection(False)
        table_header.setSortIndicatorShown(True)
        table_header.setSortIndicator(1, self._sort_order)
        table_header.sortIndicatorChanged.connect(self._on_sort_changed)
        table_header.selection_toggled.connect(self._toggle_visible_selection)
        select_visible = QShortcut(QKeySequence.StandardKey.SelectAll, self.table)
        select_visible.setContext(Qt.ShortcutContext.WidgetShortcut)
        select_visible.activated.connect(self._toggle_visible_selection)
        table_header.setAccessibleName("Выбор видимых поставок")
        table_header.setToolTip(f"Отметить видимые поставки ({select_visible.key().toString(QKeySequence.SequenceFormat.NativeText)})")
        self.table.itemChanged.connect(self._on_checkbox_changed)
        self._resize_columns_to_all_contents()
        splitter.addWidget(self.table)

        selected_panel = QWidget()
        selected_panel.setMinimumWidth(280)
        selected_layout = QVBoxLayout(selected_panel)
        selected_layout.setContentsMargins(t.PANEL_INSET, 0, 0, 0)
        selected_title = set_ui(QLabel("Выбрано"), role="sectionTitle")
        selected_layout.addWidget(selected_title)
        self.selected_list = QListWidget()
        self.selected_list.setWordWrap(True)
        self.selected_list.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.selected_list.setToolTip(
            "Двойной клик или Delete снимает выбор поставки"
        )
        self.selected_list.itemDoubleClicked.connect(self._remove_from_selected)
        remove_selected = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.selected_list)
        remove_selected.setContext(Qt.ShortcutContext.WidgetShortcut)
        remove_selected.activated.connect(lambda: self._remove_from_selected(self.selected_list.currentItem()))
        selected_layout.addWidget(self.selected_list)
        self.selected_count = QLabel("Выбрано поставок: 0")
        selected_layout.addWidget(self.selected_count)
        splitter.addWidget(selected_panel)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([860, 300])
        trigu_layout.addWidget(splitter, 1)
        self.trigu_status = QLabel("Нажмите «Обновить», чтобы получить активные поставки.")
        self.trigu_status.setWordWrap(True)
        trigu_layout.addWidget(self.trigu_status, 0)
        tabs.addTab(trigu_tab, "Trigu")

        local_tab = QWidget()
        local_layout = QVBoxLayout(local_tab)
        local_layout.addWidget(QLabel("Выберите PDF-файлы поставок."))
        local_button = QPushButton("Выбрать PDF-файлы")
        local_button.clicked.connect(self._choose_local_files)
        local_layout.addWidget(local_button)
        self.local_status = QLabel("Файлы не выбраны")
        self.local_status.setWordWrap(True)
        local_layout.addWidget(self.local_status)
        local_layout.addStretch()
        tabs.addTab(local_tab, "Локально")

        actions = QDialogButtonBox.StandardButton.Ok
        if not embedded:
            actions |= QDialogButtonBox.StandardButton.Cancel
        buttons = QDialogButtonBox(actions)
        dialog_actions(buttons)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Загрузить")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        if auto_load:
            owner = parent.window() if parent is not None else self
            self._catalog = TriguCatalog.for_window(owner)
            self._catalog.changed.connect(self._sync_catalog)
            self._load_trigu()

    def _load_trigu(self):
        if self._catalog is None:
            return
        self._catalog.ensure_loaded()
        if self._catalog.key != self._catalog_key:
            self._sync_catalog()

    def _refresh_catalog(self):
        if self._catalog is not None:
            self._catalog.refresh()

    def _sync_catalog(self):
        catalog = self._catalog
        if self._catalog_key != catalog.key:
            self._selected_numbers.clear()
            self._catalog_key = catalog.key
        self._message = catalog.message
        loading = catalog.worker is not None
        self.refresh_button.setEnabled(not loading)
        self.refresh_button.setText("Загрузка…" if loading else "Обновить")
        if self._supplies is catalog.rows:
            self._update_status()
            return
        categories_only = (
            self._supplies and catalog.rows is not None
            and len(self._supplies) == len(catalog.rows)
            and all(a is b or replace(a, categories=b.categories) == b
                    for a, b in zip(self._supplies, catalog.rows))
        )
        self._supplies = catalog.rows if catalog.rows is not None else []
        if categories_only:
            filtering = bool(self.category_filter.selected_categories())
            self._populate_categories()
            if filtering:
                self._apply_filters()
            else:
                self._update_status()
            self.supplies_loaded.emit()
            return
        with operation("UI", "Обновление таблицы поставок Trigu", supplies=len(self._supplies)):
            self._populate_filters()
            self._resize_columns_to_all_contents()
            self._apply_filters()
        if catalog.rows is not None:
            self.supplies_loaded.emit()

    def _update_status(self):
        count = f"Показано активных поставок: {self.table.rowCount()}"
        if self._supplies and not self.table.rowCount():
            count = "Нет совпадений. Измените фильтры или запрос."
        self.trigu_status.setText(f"{count} · {self._message}" if self._message else count)

    def reject(self):
        self.local_files = []
        self.local_status.setText("Файлы не выбраны")
        super().reject()

    def clear_imported_selection(self):
        self.selected_supplies = []
        self._selected_numbers.clear()
        self.local_files = []
        self.local_status.setText("Файлы не выбраны")
        self._apply_filters()

    @property
    def available_supplies(self):
        return tuple(self._supplies)

    def _populate_filters(self):
        shop = self.shop_filter.currentText()
        status_key = self.status_filter.currentData()
        self.shop_filter.blockSignals(True)
        self.status_filter.blockSignals(True)
        self.marketplace_filter.blockSignals(True)
        self.shop_filter.clear(); self.shop_filter.addItem("Все")
        self.status_filter.clear()
        self.status_filter.addItem("Все", "")
        statuses = {}
        for supply in self._supplies:
            status = str(supply.status or "").strip().casefold()
            if status:
                statuses.setdefault(status, self._status_text(supply))
        status_order = {"forming": 0, "production": 1}
        for status, label in sorted(
            statuses.items(),
            key=lambda item: (status_order.get(item[0], 2), item[1].casefold()),
        ):
            self.status_filter.addItem(label, status)
        self._populate_categories()
        self.shop_filter.addItems(sorted({item.shop for item in self._supplies}, key=str.casefold))
        self.shop_filter.setCurrentIndex(max(0, self.shop_filter.findText(shop)))
        self.status_filter.setCurrentIndex(max(0, self.status_filter.findData(status_key)))
        self.shop_filter.blockSignals(False)
        self.status_filter.blockSignals(False)
        self.marketplace_filter.blockSignals(False)

    def _populate_categories(self):
        categories = {name for supply in self._supplies for name in supply.categories}
        combo = self.category_filter
        if self._catalog and self._catalog.worker:
            selected = combo.selected_categories()
            categories.update(combo.itemText(i) for i in range(combo.count())
                              if combo.itemText(i).casefold() in selected)
        combo.set_categories(sorted(categories, key=str.casefold))

    @staticmethod
    def _status_text(status):
        return {
            "forming": "Формируется",
            "production": "В работе",
            "deliversc": "Доставка в СЦ",
            "sorting": "Сортируется",
            "ready": "Готова к отгрузке",
            "delivery": "В доставке",
            "dogruzka": "Догрузка",
            "done": "Завершена",
        }.get(status.status, status.status_label or status.status)

    @classmethod
    def _supply_values(cls, item):
        return [
            item.number, item.name, item.shop, item.marketplace,
            cls._status_text(item), str(item.items_count),
        ]

    def _resize_columns_to_all_contents(self):
        metrics = self.table.fontMetrics()
        headers = [
            "Номер", "Название", "Магазин", "Площадка", "Статус", "Позиций",
        ]
        values_by_column = [[header] for header in headers]
        for item in self._supplies:
            for column, value in enumerate(self._supply_values(item)):
                values_by_column[column].append(str(value))
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.resizeSection(0, t.ICON_TARGET)
        bounds = t.IMPORT_COLUMN_BOUNDS
        for column, (values, (minimum, maximum)) in enumerate(zip(values_by_column, bounds), start=1):
            width = max(metrics.horizontalAdvance(value) for value in values) + t.LARGE_GAP
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            header.resizeSection(column, max(minimum, min(width, maximum)))
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)

    def showEvent(self, event):
        super().showEvent(event)
        if self._catalog is not None and self._catalog.key is not None:
            self._catalog.ensure_loaded()
        self._processed_numbers = load_processed_supply_numbers()
        self.marketplace_order = load_marketplace_order()
        self._apply_filters()

    def _apply_filters(self):
        started = perf_counter()
        excluded = {name.casefold() for name in load_excluded_shops()}
        allowed_numbers = {s.number for s in self._supplies if s.shop.casefold() not in excluded}
        self._selected_numbers.intersection_update(allowed_numbers)
        shop = self.shop_filter.currentText()
        status = self.status_filter.currentData() or ""
        categories = self.category_filter.selected_categories()
        marketplace = self.marketplace_filter.currentData() or ""
        name_query = self.name_search.text()
        words = name_query.casefold().replace("+", " ").split()
        items = self._sort_supplies([
            item for item in self._supplies
            if item.shop.casefold() not in excluded
            and (shop == "Все" or item.shop == shop)
            and (not status or str(item.status or "").casefold() == status)
            and (not categories or any(
                str(value).casefold() in categories for value in item.categories
            ))
            and (not marketplace or item.marketplace.upper() == marketplace)
            and (not words or self._matches_words(item.name, words))
        ])
        self._visible = {item.number for item in items}
        previous = self.table.blockSignals(True)
        try:
            self._populate_rows(items)
        finally:
            self.table.blockSignals(previous)
        self._sync_header_checkbox()
        self._refresh_selected_list()
        self._update_status()
        duration = elapsed_ms(started)
        if duration >= 100:
            log_event("UI", "Медленное обновление фильтров Trigu", level="WARNING", duration_ms=duration,
                      visible=len(items), total=len(self._supplies), name_filter=bool(name_query))

    @staticmethod
    def _matches_words(name, words):
        folded = str(name or "").casefold()
        return all(word in folded for word in words)

    def _populate_rows(self, items):
        self.table.setRowCount(len(items))
        for row, item in enumerate(items):
            processed = item.number.upper() in self._processed_numbers
            checkbox = StatusCell() if processed else QTableWidgetItem()
            checkbox.setData(Qt.ItemDataRole.UserRole, item.number)
            checkbox.setFlags(
                Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable
            )
            checkbox.setCheckState(
                Qt.CheckState.Checked
                if item.number in self._selected_numbers
                else Qt.CheckState.Unchecked
            )
            checkbox.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if processed:
                checkbox.tone = "SUCCESS"
                checkbox.setToolTip("Поставка уже была обработана")
            self.table.setItem(row, 0, checkbox)
            values = self._supply_values(item)
            for column, value in enumerate(values, start=1):
                cell = StatusCell(value) if processed else QTableWidgetItem(value)
                cell.setData(Qt.ItemDataRole.UserRole, item.number)
                cell.setToolTip(value)
                if processed:
                    cell.tone = "SUCCESS"
                    cell.setToolTip("Поставка уже была обработана")
                self.table.setItem(row, column, cell)

    def _on_sort_changed(self, column, order):
        self._sort_column = column
        self._sort_order = order
        log_event("UI", "Сортировка поставок Trigu", column=column, order=order.name)
        self._apply_filters()

    def _sort_supplies(self, supplies):
        rank = {
            marketplace: index
            for index, marketplace in enumerate(self.marketplace_order)
        }
        groups = {}
        for supply in supplies:
            marketplace = str(supply.marketplace or "").upper()
            groups.setdefault(marketplace, []).append(supply)

        def value(item):
            if self._sort_column <= 1:
                return str(item.number).casefold()
            value_column = self._sort_column - 1
            if value_column == 5:
                return item.items_count
            return str(self._supply_values(item)[value_column]).casefold()

        result = []
        marketplaces = sorted(
            groups,
            key=lambda item: (rank.get(item, len(rank)), item.casefold()),
        )
        reverse = self._sort_order == Qt.SortOrder.DescendingOrder
        for marketplace in marketplaces:
            result.extend(sorted(groups[marketplace], key=value, reverse=reverse))
        return result

    def _visible_number(self, row):
        item = self.table.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else ""

    def _on_checkbox_changed(self, item):
        if self._updating_table or item.column() != 0:
            return
        number = item.data(Qt.ItemDataRole.UserRole)
        if item.checkState() == Qt.CheckState.Checked:
            self._selected_numbers.add(number)
        else:
            self._selected_numbers.discard(number)
        log_event("UI", "Изменён выбор поставки Trigu", selected=number in self._selected_numbers,
                  selected_count=len(self._selected_numbers), supply=number)
        self._sync_header_checkbox()
        self._refresh_selected_list()

    def _visible_numbers(self):
        return self._visible

    def _sync_header_checkbox(self):
        visible = self._visible_numbers()
        selected = visible & self._selected_numbers
        if not selected:
            state = Qt.CheckState.Unchecked
        elif selected == visible:
            state = Qt.CheckState.Checked
        else:
            state = Qt.CheckState.PartiallyChecked
        self.table.horizontalHeader().set_check_state(state)

    def _toggle_visible_selection(self):
        visible = self._visible_numbers()
        if not visible:
            return
        if visible.issubset(self._selected_numbers):
            self._selected_numbers.difference_update(visible)
        else:
            self._selected_numbers.update(visible)
        log_event("UI", "Групповой выбор поставок Trigu", visible=len(visible),
                  selected=visible.issubset(self._selected_numbers), selected_count=len(self._selected_numbers))
        self._updating_table = True
        self._restore_checkbox_states()
        self._updating_table = False
        self._sync_header_checkbox()
        self._refresh_selected_list()

    def _restore_checkbox_states(self):
        for row in range(self.table.rowCount()):
            checkbox = self.table.item(row, 0)
            if checkbox is not None:
                checkbox.setCheckState(
                    Qt.CheckState.Checked
                    if self._visible_number(row) in self._selected_numbers
                    else Qt.CheckState.Unchecked
                )

    def _refresh_selected_list(self):
        self.selected_list.clear()
        selected = self._sort_supplies([
            supply for supply in self._supplies
            if supply.number in self._selected_numbers
        ])
        for supply in selected:
            item = QListWidgetItem(supply.name)
            item.setData(Qt.ItemDataRole.UserRole, supply.number)
            self.selected_list.addItem(item)
        self.selected_count.setText(
            f"Выбрано поставок: {len(self._selected_numbers)}"
        )

    def _remove_from_selected(self, item):
        if item is None:
            return
        self._selected_numbers.discard(
            item.data(Qt.ItemDataRole.UserRole)
        )
        self._updating_table = True
        self._restore_checkbox_states()
        self._updating_table = False
        self._sync_header_checkbox()
        self._refresh_selected_list()

    def _choose_local_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Выберите PDF-файлы поставок", "", "PDF files (*.pdf)")
        log_event("UI", "Выбор PDF в импорте", files=len(files), outcome="accepted" if files else "cancelled")
        if files:
            self.local_files = files
            self.local_status.setText("Выбрано файлов: " + str(len(files)))

    def _accept(self):
        self._apply_filters()
        self.selected_supplies = self._sort_supplies([
            item for item in self._supplies
            if item.number in self._selected_numbers
        ])
        log_event("UI", "Подтверждение импорта", trigu=len(self.selected_supplies), pdf=len(self.local_files),
                  outcome="accepted" if self.selected_supplies or self.local_files else "empty_selection")
        if not self.selected_supplies and not self.local_files:
            QMessageBox.information(self, "Нет выбора", "Выберите поставки Trigu или PDF-файлы.")
            return
        self.accept()
