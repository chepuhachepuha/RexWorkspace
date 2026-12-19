import sqlite3
from math import isfinite

from PySide6.QtWidgets import (QVBoxLayout, QHBoxLayout, QPushButton,
                             QTableWidget, QTableWidgetItem,
                             QHeaderView, QLabel, QSplitter, QWidget, QInputDialog, QSizePolicy)
from PySide6.QtCore import Qt, Signal
from .. import design_tokens as t
from . import config_manager
from ..theme import CellComboBox, ElidedComboBox, SearchField, add_subpage_header, equip_icon, inset, set_ui
from . import database

class DatabaseWindow(QWidget):
    back_requested = Signal()

    def __init__(self, parent=None, *, store=""):
        super().__init__(parent)
        self.current_base = None
        self.init_ui()
        if store and self.cmb_store_filter.findData(store) < 0:
            self.cmb_store_filter.addItem(store, store)
        self.cmb_store_filter.setCurrentIndex(max(0, self.cmb_store_filter.findData(store)))
        self.refresh_print_list()

    def init_ui(self):
        layout = QVBoxLayout(self)
        inset(layout, t.SECTION_GAP)
        layout.setSpacing(t.ITEM_GAP)
        self.back_button = add_subpage_header(layout, "База принтов", self.back_requested.emit)
        main_split = QSplitter(Qt.Orientation.Horizontal)

        # ЛЕВАЯ ПАНЕЛЬ: Список принтов
        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        inset(left_layout, t.NONE)

        store_row = QHBoxLayout()
        store_label = QLabel("Магазин")
        store_row.addWidget(store_label)
        self.cmb_store_filter = ElidedComboBox()
        self.cmb_store_filter.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.cmb_store_filter.addItem("Выберите магазин", "")
        config = config_manager.load_config()
        stores = {store: store for store in database.get_history_stores()}
        stores.update({config_manager.preset_history_scope(config, name): name for name in config["stores"]})
        stores.update({shop: shop for shop in config_manager.get_trigu_preset_links(config)})
        for store, label in sorted(stores.items(), key=lambda entry: entry[1].casefold()):
            self.cmb_store_filter.addItem(label, store)
        store_label.setBuddy(self.cmb_store_filter)
        store_row.addWidget(self.cmb_store_filter, 1)
        left_layout.addLayout(store_row)

        self.search_input = SearchField("Поиск по названию принта", self)
        self.search_input.textChanged.connect(self.filter_list)
        left_layout.addWidget(self.search_input)

        self.list_prints = QTableWidget(0, 1)
        self.list_prints.verticalHeader().hide()
        self.list_prints.setHorizontalHeaderLabels(["Название принта"])
        self.list_prints.horizontalHeader().setStretchLastSection(True)
        self.list_prints.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.list_prints.currentCellChanged.connect(self.on_print_selected)
        left_layout.addWidget(self.list_prints)
        self.add_print = QPushButton("Добавить принт")
        self.add_print.clicked.connect(self._add_print)
        left_layout.addWidget(self.add_print)

        # ПРАВАЯ ПАНЕЛЬ: Редактирование размеров
        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        inset(right_layout, t.NONE)

        self.lbl_title = QLabel("Выберите принт слева для редактирования")
        self.lbl_title.setWordWrap(True)
        self.lbl_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        right_layout.addWidget(self.lbl_title)

        self.editor_container = QWidget()
        editor_layout = QVBoxLayout(self.editor_container)
        inset(editor_layout, t.NONE)

        self.tbl_sizes = QTableWidget(0, 7)
        self.tbl_sizes.setObjectName("printSizesTable")
        self.tbl_sizes.setWordWrap(False)
        self.tbl_sizes.setHorizontalHeaderLabels(["Размер", "Магазин", "Тип", "Расположение", "Ширина", "Высота", ""])
        self.tbl_sizes.verticalHeader().hide()
        self.tbl_sizes.verticalHeader().setDefaultSectionSize(t.FIELD_HEIGHT)
        header = self.tbl_sizes.horizontalHeader()
        header.ensurePolished()
        header.setMinimumSectionSize(t.ICON_TARGET)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column, minimum in ((0, t.ACTION_MIN_WIDTH), (2, t.RESIZER_TOOLBAR_TYPE_WIDTH),
                                (3, t.FILTER_WIDTH), (4, t.ACTION_MIN_WIDTH), (5, t.ACTION_MIN_WIDTH)):
            header.resizeSection(column, max(minimum, header.sectionSizeHint(column) + t.ITEM_GAP))
        header.resizeSection(6, t.ICON_TARGET)
        editor_layout.addWidget(self.tbl_sizes)

        # Кнопки управления
        btn_layout = QHBoxLayout()
        self.btn_add_size = QPushButton("Добавить размер")
        self.btn_add_size.clicked.connect(self.add_size_row)

        self.btn_save = QPushButton("Сохранить изменения")
        set_ui(self.btn_save, role="primary")
        self.btn_save.clicked.connect(self.save_current_print)

        btn_layout.addWidget(self.btn_add_size)
        btn_layout.addStretch()
        btn_layout.addWidget(self.btn_save)
        editor_layout.addLayout(btn_layout)

        self.editor_container.setVisible(False)
        right_layout.addWidget(self.editor_container)

        main_split.addWidget(left_panel)
        main_split.addWidget(right_panel)
        main_split.setStretchFactor(1, 1)
        main_split.setSizes([t.RESIZER_SPLIT, t.WINDOW_DEFAULT[0] - t.RESIZER_SPLIT])

        layout.addWidget(main_split, 1)
        self.save_status = QLabel()
        self.save_status.setWordWrap(True)
        layout.addWidget(self.save_status)
        self.cmb_store_filter.currentIndexChanged.connect(lambda _: self.refresh_print_list())

    def refresh_print_list(self, *, keep_current=False):
        previous = self.current_base if keep_current else None
        self.current_base = None
        store = self.cmb_store_filter.currentData()
        self.add_print.setEnabled(bool(store))
        self.editor_container.hide()
        self.lbl_title.setText("Выберите принт" if store else "Выберите магазин")
        if not keep_current:
            self.save_status.clear()
        self.list_prints.setRowCount(0)
        for row, name in enumerate(database.get_all_base_names(store)):
            self.list_prints.insertRow(row)
            item = QTableWidgetItem(name)
            item.setToolTip(name)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.list_prints.setItem(row, 0, item)
            if name == previous:
                self.list_prints.setCurrentCell(row, 0)
        self.filter_list()

    def filter_list(self):
        query = self.search_input.text().casefold()
        for row in range(self.list_prints.rowCount()):
            self.list_prints.setRowHidden(row, query not in self.list_prints.item(row, 0).text().casefold())

    def on_print_selected(self, current_row, _column, _previous_row, _previous_column):
        item = self.list_prints.item(current_row, 0)
        if item:
            self._open_print(item.text())

    def _add_print(self):
        name, accepted = QInputDialog.getText(self, "Добавить принт", "Артикул")
        if accepted and name.strip():
            self.list_prints.clearSelection()
            self._open_print(name.strip())
            if not self.tbl_sizes.rowCount():
                self.add_size_row()

    def _open_print(self, article):
        self.current_base = article
        self.lbl_title.setText(f"{self.cmb_store_filter.currentData()} · {article}")
        self.editor_container.show()
        self.tbl_sizes.setRowCount(0)
        for size, data in database.get_print_sizes(article, self.cmb_store_filter.currentData()).items():
            self._insert_row(size, data)

    def _insert_row(self, size, data):
        store = self.cmb_store_filter.currentData()
        fields = data.get("fields", ())
        row = self.tbl_sizes.rowCount()
        self.tbl_sizes.insertRow(row)
        size_item = QTableWidgetItem(size)
        size_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        size_item.setData(Qt.ItemDataRole.UserRole, data)
        self.tbl_sizes.setItem(row, 0, size_item)

        preset = config_manager.preset_for_supply(store, store, config_manager.load_config())
        store_item = QTableWidgetItem(self.cmb_store_filter.currentText())
        store_item.setToolTip(store_item.text())
        store_item.setFlags(store_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.tbl_sizes.setItem(row, 1, store_item)
        for column, field, choices in (
            (2, "type", config_manager.get_store_types(preset)),
            (3, "placement", config_manager.get_store_placements(preset)),
        ):
            combo = CellComboBox()
            current = data.get(field, "") if field in fields else ""
            combo.addItems([""] + choices)
            if current and combo.findText(current) < 0:
                combo.addItem(current)
            combo.setCurrentText(current)
            self.tbl_sizes.setCellWidget(row, column, combo)
        for column, field in ((4, "width"), (5, "height")):
            value = data.get(field) if field in fields else None
            item = QTableWidgetItem("" if value is None else str(value))
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.tbl_sizes.setItem(row, column, item)
        remove = set_ui(QPushButton(), role="destructive", density="dense")
        equip_icon(remove, "trash", "Удалить размер", icon_only=True)
        remove.clicked.connect(lambda: self.delete_size_row(remove))
        self.tbl_sizes.setCellWidget(row, 6, remove)

    def add_size_row(self):
        if self.current_base:
            self._insert_row("", {})
            row = self.tbl_sizes.rowCount() - 1
            self.tbl_sizes.setCurrentCell(row, 0)
            self.tbl_sizes.editItem(self.tbl_sizes.item(row, 0))

    def delete_size_row(self, button):
        row = self.tbl_sizes.indexAt(button.pos()).row()
        if row >= 0:
            self.tbl_sizes.removeRow(row)

    def save_current_print(self):
        if not self.current_base:
            return
        sizes = {}
        seen = set()
        for row in range(self.tbl_sizes.rowCount()):
            size_item = self.tbl_sizes.item(row, 0)
            size = size_item.text().strip()
            old = size_item.data(Qt.ItemDataRole.UserRole) or {}
            image_type = self.tbl_sizes.cellWidget(row, 2).currentText()
            placement = self.tbl_sizes.cellWidget(row, 3).currentText()
            width, height = (self.tbl_sizes.item(row, col).text().strip() for col in (4, 5))
            if not any((size, image_type, placement, width, height)):
                continue
            try:
                if not size or size.casefold() in seen:
                    raise ValueError("укажите уникальный размер")
                width, height = (float(value) if value else None for value in (width, height))
                if any(value is not None and (not isfinite(value) or value <= 0) for value in (width, height)):
                    raise ValueError("ширина и высота должны быть положительными")
            except ValueError as error:
                self.save_status.setText(f"Строка {row + 1}. {error}.")
                return
            seen.add(size.casefold())
            fields = set(old.get("fields", ()))
            for field, value in (("type", image_type), ("placement", placement), ("width", width), ("height", height)):
                if value:
                    fields.add(field)
                elif field in ("type", "placement"):
                    fields.discard(field)
            if fields:
                sizes[size] = {
                    "width": width, "height": height, "type": image_type,
                    "placement": placement or (old.get("placement", "") if "placement" not in old.get("fields", ()) else ""),
                    "fields": fields,
                }
        try:
            database.save_print_sizes(self.current_base, sizes, self.cmb_store_filter.currentData())
        except (OSError, sqlite3.Error, ValueError) as error:
            self.save_status.setText(f"Не удалось сохранить изменения. {error}")
            return
        self.save_status.setText(f"Изменения для «{self.current_base}» сохранены")
        self.refresh_print_list(keep_current=True)
