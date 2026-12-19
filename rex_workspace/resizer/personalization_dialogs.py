from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout,
    QFormLayout, QGroupBox, QHeaderView, QLabel, QLineEdit, QListWidget,
    QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QTabWidget, QWidget,
)

from . import config_manager
from .. import design_tokens as t
from ..theme import CellComboBox, dialog_actions, inset


PASTEL_COLORS = [
    ("Без цвета", ""),
    ("Красный", "#F4B8B8"),
    ("Оранжевый", "#F5D0A9"),
    ("Жёлтый", "#F4E6A2"),
    ("Зелёный", "#BFE3C0"),
    ("Мятный", "#AEE3D2"),
    ("Голубой", "#AFE0E8"),
    ("Синий", "#B9CEF2"),
    ("Сиреневый", "#CFBDEA"),
    ("Розовый", "#E8B9D5"),
    ("Серый", "#D2D5DA"),
]


class TriguPresetsDialog(QDialog):
    def __init__(self, shops, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Пресеты для магазинов Trigu")
        self.resize(*t.PRESET_LINK_SIZE)
        layout = QVBoxLayout(self)
        inset(layout, t.DIALOG_INSET)
        config = config_manager.load_config()
        saved = config_manager.get_trigu_preset_links(config)
        by_name = {config_manager.normalize_value_name(shop): shop for shop in [*sorted(shops), *saved]}
        table = QTableWidget(0, 2)
        table.verticalHeader().setDefaultSectionSize(t.FIELD_HEIGHT)
        table.setHorizontalHeaderLabels(["Магазин Trigu", "Пресет Resizer"])
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(table)
        self.assignments = {}
        for shop in sorted(by_name.values(), key=str.casefold):
            row = table.rowCount()
            table.insertRow(row)
            item = QTableWidgetItem(shop)
            item.setToolTip(shop)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            table.setItem(row, 0, item)
            combo = CellComboBox()
            combo.setAccessibleName(f"Пресет для {shop}")
            combo.addItem("Автоматически по названию", "")
            for preset in config["stores"]:
                combo.addItem(preset, preset)
            combo.setCurrentIndex(max(0, combo.findData(saved.get(shop, ""))))
            table.setCellWidget(row, 1, combo)
            self.assignments[shop] = combo
        if not self.assignments:
            layout.addWidget(QLabel("Загрузите поставки из Trigu, чтобы появились магазины."))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        dialog_actions(buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def accept(self):
        config_manager.save_trigu_preset_links({shop: combo.currentData() for shop, combo in self.assignments.items()})
        super().accept()


class ValueColorsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Цветовая маркировка")
        self.resize(*t.COLORS_SIZE)
        layout = QVBoxLayout(self)
        title = QLabel("Цвета типов и расположений")
        title.setObjectName("sectionTitle")
        layout.addWidget(title)
        hint = QLabel("Выберите спокойные оттенки для быстрого визуального различения значений в основной таблице.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        tabs = QTabWidget()
        self.type_colors = config_manager.get_value_colors("types")
        type_page = QWidget()
        type_layout = QVBoxLayout(type_page)
        inset(type_layout, t.ITEM_GAP)
        store_row = QHBoxLayout()
        store_row.addWidget(QLabel("Магазин:"))
        self.type_store = QComboBox()
        self.type_store.addItems(config_manager.get_stores())
        store_row.addWidget(self.type_store, 1)
        type_layout.addLayout(store_row)
        type_hint = QLabel("Одинаковые названия типов во всех магазинах всегда используют один цвет.")
        type_hint.setWordWrap(True)
        type_hint.setObjectName("muted")
        type_layout.addWidget(type_hint)
        self.type_table = self._make_table("types", [], self.type_colors)
        type_layout.addWidget(self.type_table, 1)
        self.placement_table = self._make_table("placements")
        tabs.addTab(type_page, "Типы")
        tabs.addTab(self.placement_table, "Расположения")
        layout.addWidget(tabs, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        dialog_actions(buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.type_store.currentTextChanged.connect(self._type_store_changed)
        self._render_store_types()

    @staticmethod
    def _color_icon(color):
        pixmap = QPixmap(t.ICON_SIZE, t.ICON_SIZE)
        pixmap.fill(QColor(color) if color else QColor(0, 0, 0, 0))
        return QIcon(pixmap)

    def _make_table(self, category, values=None, saved=None):
        table = QTableWidget(0, 2)
        table.verticalHeader().setDefaultSectionSize(t.FIELD_HEIGHT)
        table.setHorizontalHeaderLabels(["Значение", "Цвет"])
        table.verticalHeader().hide()
        table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        saved = config_manager.get_value_colors(category) if saved is None else saved
        values = config_manager.get_all_store_values(category) if values is None else values
        self._fill_table(table, values, saved)
        return table

    def _fill_table(self, table, values, saved):
        table.setRowCount(0)
        unique = {}
        for value in values:
            label = str(value).strip()
            if label:
                unique.setdefault(config_manager.normalize_value_name(label), label)
        for value in sorted(unique.values(), key=str.casefold):
            row = table.rowCount()
            table.insertRow(row)
            item = QTableWidgetItem(value)
            item.setData(Qt.ItemDataRole.UserRole, config_manager.normalize_value_name(value))
            table.setItem(row, 0, item)
            combo = CellComboBox()
            combo.setIconSize(QSize(18, 18))
            for name, color in PASTEL_COLORS:
                combo.addItem(self._color_icon(color), name, color)
            combo.setCurrentIndex(max(0, combo.findData(saved.get(config_manager.normalize_value_name(value), ""))))
            table.setCellWidget(row, 1, combo)

    def _type_store_changed(self):
        self.type_colors = self._collect(self.type_table, self.type_colors)
        self._render_store_types()

    def _render_store_types(self):
        store = self.type_store.currentText()
        values = config_manager.get_store_types(store) if store else []
        self._fill_table(self.type_table, values, self.type_colors)

    @staticmethod
    def _collect(table, existing):
        result = dict(existing)
        for row in range(table.rowCount()):
            key = table.item(row, 0).data(Qt.ItemDataRole.UserRole)
            color = table.cellWidget(row, 1).currentData()
            if color:
                result[key] = color
            else:
                result.pop(key, None)
        return result

    def accept(self):
        types = self._collect(self.type_table, self.type_colors)
        placements = self._collect(self.placement_table, config_manager.get_value_colors("placements"))
        config_manager.save_value_colors(types, placements)
        super().accept()


class StoreAliasesDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Связки обозначений магазинов")
        self.resize(*t.ALIASES_SIZE)
        layout = QVBoxLayout(self)
        title = QLabel("Как обозначения из названий папок связаны с магазинами")
        title.setObjectName("sectionTitle")
        layout.addWidget(title)
        hint = QLabel(
            "Например, папка «Новые принты [OZON]» получит магазин, который указан "
            "для обозначения OZON. Скобки вводить не обязательно."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.table = QTableWidget(0, 2)
        self.table.verticalHeader().setDefaultSectionSize(t.FIELD_HEIGHT)
        self.table.setHorizontalHeaderLabels(["Обозначение в папке", "Назначить магазин"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        layout.addWidget(self.table)
        controls = QHBoxLayout()
        self.add_button = QPushButton("＋ Добавить связку")
        self.delete_button = QPushButton("Удалить выбранную")
        self.add_button.clicked.connect(self._add_row)
        self.delete_button.clicked.connect(self._delete_rows)
        self.delete_button.setEnabled(False)
        self.table.itemSelectionChanged.connect(
            lambda: self.delete_button.setEnabled(bool(self.table.selectedIndexes()))
        )
        controls.addWidget(self.add_button)
        controls.addWidget(self.delete_button)
        controls.addStretch()
        layout.addLayout(controls)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        dialog_actions(buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        for entry in config_manager.get_folder_store_aliases():
            self._add_row(entry["label"], entry["store"])
        if self.table.rowCount():
            self.table.clearSelection()

    def _add_row(self, label="", store=""):
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setItem(row, 0, QTableWidgetItem(label))
        combo = CellComboBox()
        combo.addItems(config_manager.get_stores())
        if store and combo.findText(store) < 0:
            combo.addItem(store)
        combo.setCurrentText(store)
        self.table.setCellWidget(row, 1, combo)
        self.table.setCurrentCell(row, 0)
        if not label:
            self.table.editItem(self.table.item(row, 0))

    def _delete_rows(self):
        rows = sorted({index.row() for index in self.table.selectedIndexes()}, reverse=True)
        if not rows:
            return
        answer = QMessageBox.question(
            self, "Удалить связки?", "Удалить выбранные связки? История принтов останется без изменений.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            for row in rows:
                self.table.removeRow(row)

    def accept(self):
        entries, keys = [], set()
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            label = item.text().strip() if item else ""
            store = self.table.cellWidget(row, 1).currentText().strip()
            key = config_manager._normalize_folder_store_tag(label)
            if not label or not store:
                QMessageBox.warning(self, "Проверьте связки", "Заполните обозначение и магазин во всех строках.")
                return
            if key in keys:
                QMessageBox.warning(self, "Проверьте связки", f"Обозначение «{label}» указано несколько раз.")
                return
            keys.add(key)
            entries.append({"label": label, "store": store})
        config_manager.save_folder_store_aliases(entries)
        super().accept()


class ExcludedFolderTagsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Исключённые обозначения папок")
        self.resize(*t.EXCLUSIONS_SIZE)
        layout = QVBoxLayout(self)
        title = QLabel("Какие обозначения в [скобках] не загружать")
        title.setObjectName("sectionTitle")
        layout.addWidget(title)
        hint = QLabel(
            "Например, выбор [TEEREXMU] исключит все папки с этим обозначением. "
            "Их по-прежнему можно добавить вручную."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.tags = QListWidget()
        excluded = {
            config_manager._normalize_folder_store_tag(value)
            for value in config_manager.get_excluded_folder_tags()
        }
        for tag in config_manager.get_known_folder_store_tags():
            self.tags.addItem(f"[{tag}]")
            item = self.tags.item(self.tags.count() - 1)
            item.setData(Qt.ItemDataRole.UserRole, tag)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked
                if config_manager._normalize_folder_store_tag(tag) in excluded
                else Qt.CheckState.Unchecked
            )
        layout.addWidget(self.tags, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        dialog_actions(buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def accept(self):
        selected = [
            self.tags.item(row).data(Qt.ItemDataRole.UserRole) for row in range(self.tags.count())
            if self.tags.item(row).checkState() == Qt.CheckState.Checked
        ]
        config_manager.set_excluded_folder_tags(selected)
        super().accept()


class RouteRuleDialog(QDialog):
    def __init__(self, store, current=None, used_types=None, allow_all=True, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Правило маршрутизации")
        self.resize(*t.RULE_SIZE)
        self.store = store
        self.current = current or {"mode": "specific", "types": [], "folder": ""}
        self.used_types = set(used_types or [])
        layout = QVBoxLayout(self)
        title = QLabel("Куда отправлять обработанные папки")
        title.setObjectName("sectionTitle")
        layout.addWidget(title)
        store_label = QLabel(f"Магазин: <b>{store}</b>")
        layout.addWidget(store_label)
        form = QFormLayout()
        self.mode = QComboBox()
        if allow_all or self.current["mode"] == "all":
            self.mode.addItem("Все типы", "all")
        self.mode.addItem("Только выбранные типы", "specific")
        self.mode.setCurrentIndex(max(0, self.mode.findData(self.current["mode"])))
        form.addRow("Применить правило к:", self.mode)
        layout.addLayout(form)
        self.types_label = QLabel("Выберите один или несколько типов:")
        layout.addWidget(self.types_label)
        self.types = QListWidget()
        self.types.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        for image_type in config_manager.get_store_types(store):
            self.types.addItem(image_type)
            list_item = self.types.item(self.types.count() - 1)
            if image_type in self.used_types:
                list_item.setFlags(list_item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                list_item.setToolTip("Этот тип уже используется в другом правиле")
            if image_type in self.current["types"]:
                list_item.setSelected(True)
        layout.addWidget(self.types, 1)
        layout.addWidget(QLabel("Название маршрутной папки:"))
        self.folder = QLineEdit(self.current["folder"])
        self.folder.setPlaceholderText("Например: Основные")
        layout.addWidget(self.folder)
        self.preview = QLabel()
        self.preview.setWordWrap(True)
        self.preview.setObjectName("muted")
        layout.addWidget(self.preview)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        dialog_actions(buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.mode.currentIndexChanged.connect(self._sync_mode)
        self.folder.textChanged.connect(self._sync_preview)
        self._sync_mode()

    def _sync_mode(self):
        specific = self.mode.currentData() == "specific"
        self.types.setEnabled(specific)
        self.types_label.setEnabled(specific)
        self._sync_preview()

    def _sync_preview(self):
        folder = self.folder.text().strip() or "Название маршрута"
        self.preview.setText(
            f"Результат: !Измененные размеры / {folder} / Имя исходной папки"
        )

    def result_rule(self):
        return {
            "mode": self.mode.currentData(),
            "types": [item.text() for item in self.types.selectedItems()],
            "folder": self.folder.text().strip(),
        }

    def accept(self):
        rule = self.result_rule()
        folder = rule["folder"]
        if not folder or folder in {".", ".."} or "/" in folder or "\\" in folder:
            QMessageBox.warning(self, "Проверьте папку", "Укажите одно безопасное имя папки без / и \\.")
            return
        if rule["mode"] == "specific" and not rule["types"]:
            QMessageBox.warning(self, "Выберите типы", "Выберите хотя бы один тип магазина.")
            return
        super().accept()


class StoreRoutesDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Пути обработанных папок")
        self.resize(*t.STORE_ROUTES_SIZE)
        stores = config_manager.get_stores()
        self.routes = {store: config_manager.get_store_output_routes(store) for store in stores}
        layout = QVBoxLayout(self)
        title = QLabel("Маршруты обработанных папок по магазинам")
        title.setObjectName("sectionTitle")
        layout.addWidget(title)
        hint = QLabel(
            "Сначала выберите магазин, затем задайте папку для всех типов или отдельных типов. "
            "Правило для конкретного типа имеет приоритет над правилом «Все типы»."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        top = QHBoxLayout()
        top.addWidget(QLabel("Настраиваемый магазин:"))
        self.store = QComboBox()
        self.store.addItems(stores)
        self.store.currentTextChanged.connect(self._render)
        top.addWidget(self.store, 1)
        layout.addLayout(top)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Какие типы", "Маршрутная папка"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.doubleClicked.connect(lambda _index: self._edit())
        layout.addWidget(self.table)
        self.empty_hint = QLabel("Для этого магазина маршруты ещё не настроены.")
        self.empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_hint.setObjectName("muted")
        layout.addWidget(self.empty_hint)
        controls = QHBoxLayout()
        self.add_button = QPushButton("＋ Добавить правило")
        self.edit_button = QPushButton("Изменить выбранное")
        self.delete_button = QPushButton("Удалить выбранное")
        self.add_button.clicked.connect(self._add)
        self.edit_button.clicked.connect(self._edit)
        self.delete_button.clicked.connect(self._delete)
        controls.addWidget(self.add_button)
        controls.addWidget(self.edit_button)
        controls.addWidget(self.delete_button)
        controls.addStretch()
        layout.addLayout(controls)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        dialog_actions(buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.table.itemSelectionChanged.connect(self._sync_actions)
        self._render()

    def _rules_for_store(self):
        return self.routes.setdefault(self.store.currentText(), {"all_types": "", "specific_types": {}})

    def _descriptors(self):
        routes = self._rules_for_store()
        result = []
        if routes["all_types"]:
            result.append({"mode": "all", "types": [], "folder": routes["all_types"]})
        grouped = {}
        for image_type, folder in routes["specific_types"].items():
            grouped.setdefault(folder, []).append(image_type)
        for folder, types in grouped.items():
            result.append({"mode": "specific", "types": sorted(types), "folder": folder})
        return result

    def _render(self):
        self.table.setRowCount(0)
        for descriptor in self._descriptors():
            row = self.table.rowCount()
            self.table.insertRow(row)
            label = "Все типы" if descriptor["mode"] == "all" else ", ".join(descriptor["types"])
            item = QTableWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, descriptor)
            self.table.setItem(row, 0, item)
            self.table.setItem(row, 1, QTableWidgetItem(descriptor["folder"]))
        self.empty_hint.setVisible(self.table.rowCount() == 0)
        self.table.clearSelection()
        self._sync_actions()

    def _sync_actions(self):
        selected = self._selected_descriptor() is not None
        self.edit_button.setEnabled(selected)
        self.delete_button.setEnabled(selected)

    def _open_rule(self, current=None):
        routes = self._rules_for_store()
        current_types = set(current["types"]) if current else set()
        used = set(routes["specific_types"]) - current_types
        allow_all = not routes["all_types"] or bool(current and current["mode"] == "all")
        dialog = RouteRuleDialog(self.store.currentText(), current, used, allow_all, self)
        if not dialog.exec():
            return
        if current:
            if current["mode"] == "all":
                routes["all_types"] = ""
            else:
                for image_type in current["types"]:
                    routes["specific_types"].pop(image_type, None)
        rule = dialog.result_rule()
        if rule["mode"] == "all":
            routes["all_types"] = rule["folder"]
        else:
            for image_type in rule["types"]:
                routes["specific_types"][image_type] = rule["folder"]
        self._render()

    def _add(self):
        if self.store.currentText():
            self._open_rule()

    def _selected_descriptor(self):
        row = self.table.currentRow()
        return self.table.item(row, 0).data(Qt.ItemDataRole.UserRole) if row >= 0 else None

    def _edit(self):
        descriptor = self._selected_descriptor()
        if descriptor:
            self._open_rule(descriptor)

    def _delete(self):
        descriptor = self._selected_descriptor()
        if not descriptor:
            return
        label = "Все типы" if descriptor["mode"] == "all" else ", ".join(descriptor["types"])
        answer = QMessageBox.question(
            self, "Удалить правило?",
            f"Удалить маршрут для «{label}»? Обработанные файлы на диске не изменятся.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        routes = self._rules_for_store()
        if descriptor["mode"] == "all":
            routes["all_types"] = ""
        else:
            for image_type in descriptor["types"]:
                routes["specific_types"].pop(image_type, None)
        self._render()

    def accept(self):
        config_manager.save_all_store_output_routes(self.routes)
        super().accept()
