import math

from PySide6.QtWidgets import (QVBoxLayout, QHBoxLayout, QPushButton,
                             QComboBox, QHeaderView, QTableWidget, QTableWidgetItem,
                             QLineEdit, QLabel, QSplitter, QWidget, QScrollArea,
                             QMessageBox, QInputDialog, QTabWidget, QCheckBox,
                             QGridLayout, QGroupBox, QFileDialog, QSizePolicy)
from PySide6.QtCore import Qt
from . import config_manager
from .special_sizes import size_deltas, size_key
from .. import design_tokens as t
from ..theme import ElidedButton, equip_icon, inset, set_ui

class ResizerSettingsWidget(QWidget):
    def __init__(self, parent=None, *, trigu_shops=None):
        super().__init__(parent)
        self.current_store = None
        self.trigu_shops = trigu_shops
        self._loading_personalization = False
        self.init_ui()
        self.refresh_store_buttons()

    def init_ui(self):
        main_split = QSplitter(Qt.Orientation.Horizontal)

        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        self.lbl_stores = QLabel("Пресеты магазинов")
        self.lbl_stores.setObjectName("sectionTitle")
        self.scroll_stores = QScrollArea()
        self.scroll_stores.setWidgetResizable(True)
        self.scroll_content = QWidget()
        self.stores_layout = QVBoxLayout(self.scroll_content)
        self.stores_layout.addStretch()
        self.scroll_stores.setWidget(self.scroll_content)

        btn_add_store = QPushButton("Добавить пресет")
        btn_add_store.clicked.connect(self.add_store_dialog)
        left_layout.addWidget(self.lbl_stores)
        left_layout.addWidget(self.scroll_stores)
        left_layout.addWidget(btn_add_store)

        self.right_panel = QWidget()
        right_layout = QVBoxLayout(self.right_panel)
        self.lbl_info = QLabel("Выберите пресет магазина")
        self.lbl_info.setWordWrap(True)
        self.lbl_info.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        right_layout.addWidget(self.lbl_info)

        self.cfg_container = QWidget()
        cfg_layout = QVBoxLayout(self.cfg_container)
        inset(cfg_layout, t.NONE)

        self.btn_del_store = QPushButton("Удалить пресет")
        set_ui(self.btn_del_store, role="destructive")
        self.btn_del_store.clicked.connect(self.remove_store_dialog)
        preset_actions = QHBoxLayout()
        preset_actions.setSpacing(t.ACTION_GAP)
        self.btn_rename_preset = set_ui(QPushButton("Переименовать…"), role="secondary")
        self.btn_copy_preset = set_ui(QPushButton("Копировать…"), role="secondary")
        self.btn_rename_preset.clicked.connect(self.rename_preset)
        self.btn_copy_preset.clicked.connect(self.copy_preset)
        for action in (self.btn_rename_preset, self.btn_copy_preset, self.btn_del_store):
            preset_actions.addWidget(action)
        preset_actions.addStretch()
        cfg_layout.addLayout(preset_actions)

        # === ТИП ===
        fields = QGridLayout()
        fields.setColumnStretch(1, 1)
        cfg_layout.addLayout(fields)
        type_label = QLabel("Тип:")
        self.cmb_type = QComboBox()
        type_label.setBuddy(self.cmb_type)
        fields.addWidget(type_label, 0, 0)
        fields.addWidget(self.cmb_type, 0, 1)
        self.btn_del_type = QPushButton("🗑")
        equip_icon(self.btn_del_type, "trash", "Удалить выбранный тип", icon_only=True)
        set_ui(self.btn_del_type, role="icon")
        self.btn_del_type.setToolTip("Удалить выбранный тип")
        self.btn_del_type.clicked.connect(self.remove_type)
        fields.addWidget(self.btn_del_type, 0, 2)
        self.btn_add_type = QPushButton("➕")
        equip_icon(self.btn_add_type, "add", "Добавить тип", icon_only=True)
        set_ui(self.btn_add_type, role="icon")
        self.btn_add_type.setToolTip("Добавить тип")
        self.btn_add_type.clicked.connect(lambda: self.quick_add("type", self.cmb_type))
        fields.addWidget(self.btn_add_type, 0, 3)

        # === РАСПОЛОЖЕНИЕ (теперь привязано к магазину) ===
        place_label = QLabel("Расположение:")
        self.cmb_place = QComboBox()
        place_label.setBuddy(self.cmb_place)
        fields.addWidget(place_label, 1, 0)
        fields.addWidget(self.cmb_place, 1, 1)
        self.btn_del_place = QPushButton("🗑")
        equip_icon(self.btn_del_place, "trash", "Удалить выбранное расположение", icon_only=True)
        set_ui(self.btn_del_place, role="icon")
        self.btn_del_place.setToolTip("Удалить выбранное расположение")
        self.btn_del_place.clicked.connect(self.remove_placement)
        fields.addWidget(self.btn_del_place, 1, 2)
        self.btn_add_place = QPushButton("➕")
        equip_icon(self.btn_add_place, "add", "Добавить расположение", icon_only=True)
        set_ui(self.btn_add_place, role="icon")
        self.btn_add_place.setToolTip("Добавить расположение")
        self.btn_add_place.clicked.connect(lambda: self.quick_add("placement", self.cmb_place))
        fields.addWidget(self.btn_add_place, 1, 3)

        self.tbl_sizes = QTableWidget(0, 5)
        self.tbl_sizes.setHorizontalHeaderLabels(
            ("Размер футболки", "Ширина (см)", "Высота (см)", "Δ ширины (см)", "Δ высоты (см)")
        )
        self.tbl_sizes.itemChanged.connect(self._update_size_deltas)
        header = self.tbl_sizes.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_sizes.verticalHeader().hide()
        cfg_layout.addWidget(self.tbl_sizes, 1)

        table_actions = QHBoxLayout()
        table_actions.setSpacing(t.ACTION_GAP)
        add_size = set_ui(QPushButton("Добавить размер"), role="secondary")
        add_size.clicked.connect(self.add_size_row)
        delete_size = set_ui(QPushButton("Убрать выбранные"), role="secondary")
        delete_size.clicked.connect(self.delete_selected_row)
        self.btn_save = set_ui(QPushButton("Сохранить размеры"), role="primary")
        self.btn_save.clicked.connect(self.save_current_preset)
        table_actions.addWidget(add_size)
        table_actions.addWidget(delete_size)
        self.btn_move_size_up = set_ui(QPushButton(), role="icon")
        self.btn_move_size_down = set_ui(QPushButton(), role="icon")
        for button, step, title in (
            (self.btn_move_size_up, -1, "Переместить размер выше"),
            (self.btn_move_size_down, 1, "Переместить размер ниже"),
        ):
            equip_icon(button, "arrow-up" if step < 0 else "arrow-down", title, icon_only=True)
            button.clicked.connect(lambda _, offset=step: self.move_size_row(offset))
            table_actions.addWidget(button)
        self.tbl_sizes.currentCellChanged.connect(self._update_move_actions)
        self._update_move_actions()
        table_actions.addStretch()
        table_actions.addWidget(self.btn_save)
        cfg_layout.addLayout(table_actions)
        self.cmb_type.currentTextChanged.connect(self.load_sizes_table)
        self.cmb_place.currentTextChanged.connect(self.load_sizes_table)

        self.cfg_container.setVisible(False)
        right_layout.addWidget(self.cfg_container)

        main_split.addWidget(left_panel)
        main_split.addWidget(self.right_panel)
        main_split.setStretchFactor(1, 1)
        main_split.setSizes([t.RESIZER_SPLIT, t.WINDOW_DEFAULT[0] - t.RESIZER_SPLIT])

        stores_tab = QWidget()
        stores_layout = QVBoxLayout(stores_tab)
        stores_layout.setContentsMargins(0, 0, 0, 0)
        stores_layout.addWidget(main_split)

        personalization_tab = QWidget()
        personalization_layout = QVBoxLayout(personalization_tab)
        inset(personalization_layout, t.SECTION_GAP)
        group = QGroupBox("Организация результатов обработки")
        group_layout = QVBoxLayout(group)
        output_caption = QLabel("Папка вывода")
        self.txt_output_folder = QLineEdit()
        self.txt_output_folder.setReadOnly(True)
        self.txt_output_folder.setPlaceholderText("По правилам обработки")
        output_caption.setBuddy(self.txt_output_folder)
        group_layout.addWidget(output_caption)
        output_row = QHBoxLayout()
        output_row.addWidget(self.txt_output_folder, 1)
        self.btn_output_folder = QPushButton("Выбрать папку…")
        self.btn_output_folder.clicked.connect(self._select_output_folder)
        output_row.addWidget(self.btn_output_folder)
        self.btn_reset_output = QPushButton("Сбросить")
        set_ui(self.btn_reset_output, role="ghost")
        self.btn_reset_output.clicked.connect(self._reset_output_folder)
        output_row.addWidget(self.btn_reset_output)
        group_layout.addLayout(output_row)
        output_hint = QLabel("Выбранная папка применяется ко всем результатам обработки.")
        output_hint.setWordWrap(True)
        output_hint.setObjectName("muted")
        group_layout.addWidget(output_hint)
        group_layout.addSpacing(t.PANEL_INSET)
        self.chk_root_output = QCheckBox('Создавать в корне папку "!Измененные размеры"')
        self.chk_root_output.setToolTip('Результаты: !Измененные размеры/<имя исходной папки>')
        group_layout.addWidget(self.chk_root_output)
        root_hint = QLabel('Результаты: «!Измененные размеры/<имя исходной папки>».')
        root_hint.setWordWrap(True)
        root_hint.setObjectName("muted")
        group_layout.addWidget(root_hint)
        group_layout.addSpacing(12)
        self.chk_read_store = QCheckBox('Считывать [МАГАЗИН] в названии папки')
        group_layout.addWidget(self.chk_read_store)
        store_hint = QLabel("Метка магазина указывается в последней паре квадратных скобок в имени папки.")
        store_hint.setWordWrap(True)
        store_hint.setObjectName("muted")
        group_layout.addWidget(store_hint)
        personalization_buttons = QHBoxLayout()
        self.btn_store_aliases = QPushButton('Настроить связки…')
        self.btn_store_routes = QPushButton('Настроить пути…')
        self.btn_store_aliases.clicked.connect(self._open_store_aliases)
        self.btn_store_routes.clicked.connect(self._open_store_routes)
        personalization_buttons.addWidget(self.btn_store_aliases)
        personalization_buttons.addWidget(self.btn_store_routes)
        personalization_buttons.addStretch()
        group_layout.addLayout(personalization_buttons)
        group_layout.addSpacing(14)
        self.chk_auto_found_prints = QCheckBox('Читать папку "Найденные_принты_все" и открывать при запуске')
        group_layout.addWidget(self.chk_auto_found_prints)
        auto_hint = QLabel('Программа будет следить за новыми и изменёнными непосредственными подпапками.')
        auto_hint.setWordWrap(True)
        auto_hint.setObjectName("muted")
        group_layout.addWidget(auto_hint)
        auto_path_row = QHBoxLayout()
        inset(auto_path_row, t.NONE)
        self.txt_found_prints_path = QLineEdit()
        self.txt_found_prints_path.setReadOnly(True)
        self.txt_found_prints_path.setPlaceholderText('Папка не выбрана')
        self.btn_found_prints_path = QPushButton('Выбрать папку…')
        self.btn_excluded_stores = QPushButton('Исключённые [обозначения]…')
        self.btn_found_prints_path.clicked.connect(self._select_found_prints_folder)
        self.btn_excluded_stores.clicked.connect(self._open_excluded_stores)
        auto_path_row.addWidget(self.txt_found_prints_path, 1)
        auto_path_row.addWidget(self.btn_found_prints_path)
        auto_path_row.addWidget(self.btn_excluded_stores)
        group_layout.addLayout(auto_path_row)
        personalization_layout.addWidget(group)

        trigu_group = QGroupBox("Пресеты для магазинов Trigu")
        trigu_layout = QVBoxLayout(trigu_group)
        self.btn_trigu_presets = set_ui(QPushButton("Привязать магазины…"), role="secondary")
        self.btn_trigu_presets.clicked.connect(self._open_trigu_presets)
        trigu_layout.addWidget(self.btn_trigu_presets, alignment=Qt.AlignmentFlag.AlignLeft)
        personalization_layout.addWidget(trigu_group)

        colors_group = QGroupBox("Цветовая маркировка")
        colors_layout = QVBoxLayout(colors_group)
        colors_hint = QLabel(
            "Назначьте спокойные цвета типам и расположениям, чтобы быстрее различать их в основной таблице."
        )
        colors_hint.setWordWrap(True)
        self.btn_value_colors = QPushButton('Настроить цвета…')
        self.btn_value_colors.clicked.connect(self._open_value_colors)
        colors_layout.addWidget(colors_hint)
        colors_layout.addWidget(self.btn_value_colors, 0, Qt.AlignmentFlag.AlignLeft)
        personalization_layout.addWidget(colors_group)
        personalization_layout.addStretch()

        tabs = QTabWidget()
        tabs.addTab(stores_tab, "Пресеты")
        personalization_scroll = QScrollArea()
        personalization_scroll.setWidgetResizable(True)
        personalization_scroll.setWidget(personalization_tab)
        tabs.addTab(personalization_scroll, "Персонализация")
        layout = QVBoxLayout(self)
        layout.addWidget(tabs)

        self.chk_root_output.toggled.connect(self._personalization_changed)
        self.chk_read_store.toggled.connect(self._personalization_changed)
        self.chk_auto_found_prints.toggled.connect(self._personalization_changed)
        self._load_personalization()

    def _load_personalization(self):
        values = config_manager.get_personalization()
        self._loading_personalization = True
        self.chk_root_output.setChecked(values["create_root_output_folder"])
        self.chk_read_store.setChecked(values["read_store_from_folder"])
        self.chk_auto_found_prints.setChecked(values["auto_read_found_prints"])
        self.txt_found_prints_path.setText(config_manager.get_found_prints_folder())
        self._show_output_folder(config_manager.get_output_folder())
        self._loading_personalization = False
        self._sync_personalization_controls()

    def _personalization_changed(self):
        if self._loading_personalization:
            return
        config_manager.set_personalization(
            self.chk_root_output.isChecked(),
            self.chk_read_store.isChecked(),
            self.chk_auto_found_prints.isChecked(),
        )
        self._sync_personalization_controls()

    def _sync_personalization_controls(self):
        enabled = self.chk_read_store.isChecked()
        self.btn_store_aliases.setEnabled(enabled)
        self.btn_store_routes.setEnabled(enabled)
        self.chk_auto_found_prints.setEnabled(enabled)
        auto_enabled = enabled and self.chk_auto_found_prints.isChecked()
        self.txt_found_prints_path.setEnabled(auto_enabled)
        self.btn_found_prints_path.setEnabled(auto_enabled)
        self.btn_excluded_stores.setEnabled(auto_enabled)

    def _show_output_folder(self, path):
        self.txt_output_folder.setText(path)
        self.txt_output_folder.setToolTip(path)
        self.btn_reset_output.setEnabled(bool(path))

    def _select_output_folder(self):
        path = QFileDialog.getExistingDirectory(
            self, "Выберите папку вывода", self.txt_output_folder.text(),
        )
        if path:
            config_manager.set_output_folder(path)
            self._show_output_folder(path)

    def _reset_output_folder(self):
        config_manager.set_output_folder("")
        self._show_output_folder("")

    def _select_found_prints_folder(self):
        path = QFileDialog.getExistingDirectory(
            self, 'Выберите папку «Найденные_принты_все»',
            self.txt_found_prints_path.text(),
        )
        if path:
            config_manager.set_found_prints_folder(path)
            self.txt_found_prints_path.setText(path)

    def _open_excluded_stores(self):
        from .personalization_dialogs import ExcludedFolderTagsDialog
        ExcludedFolderTagsDialog(self).exec()

    def _open_value_colors(self):
        from .personalization_dialogs import ValueColorsDialog
        ValueColorsDialog(self).exec()

    def _open_store_aliases(self):
        from .personalization_dialogs import StoreAliasesDialog
        StoreAliasesDialog(self).exec()

    def _open_store_routes(self):
        from .personalization_dialogs import StoreRoutesDialog
        StoreRoutesDialog(self).exec()

    def _open_trigu_presets(self):
        from ..articles.core.trigu_api import load_known_shops
        from .personalization_dialogs import TriguPresetsDialog
        shops = load_known_shops() | set(self.trigu_shops() if self.trigu_shops else ())
        TriguPresetsDialog(shops, self).exec()

    def refresh_store_buttons(self):
        while self.stores_layout.count() > 1:
            item = self.stores_layout.takeAt(0)
            if item.widget(): item.widget().deleteLater()
        for store in config_manager.get_stores():
            btn = ElidedButton(store)
            btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            set_ui(btn, role="secondary")
            btn.clicked.connect(lambda _, s=store: self.select_store(s))
            self.stores_layout.insertWidget(0, btn)

    def select_store(self, store_name):
        self.current_store = store_name
        self.lbl_info.setText(store_name)
        self.cfg_container.setVisible(True)
        self.btn_del_store.setEnabled(True)

        self.cmb_type.blockSignals(True)
        self.cmb_place.blockSignals(True)
        self.cmb_type.clear()
        self.cmb_type.addItems(config_manager.get_store_types(store_name))
        self.cmb_place.clear()
        self.cmb_place.addItems(config_manager.get_store_placements(store_name))
        self.cmb_type.blockSignals(False)
        self.cmb_place.blockSignals(False)
        self.load_sizes_table()

    def quick_add(self, target_type, cmb_widget):
        text, ok = QInputDialog.getText(self, f"Добавить {target_type}", "Введите название:")
        if ok and text.strip():
            name = text.strip()
            if target_type == "type":
                if config_manager.add_store_type(self.current_store, name):
                    cmb_widget.addItem(name); cmb_widget.setCurrentText(name)
            else:
                if config_manager.add_store_placement(self.current_store, name):
                    cmb_widget.addItem(name); cmb_widget.setCurrentText(name)

    def remove_type(self):
        current = self.cmb_type.currentText()
        if not current: return
        if self.cmb_type.count() <= 1:
            QMessageBox.warning(self, "Внимание", "Нельзя удалить единственный тип.")
            return
        if QMessageBox.question(self, "Удалить тип?", f"Удалить '{current}'?", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            config_manager.remove_store_type(self.current_store, current)
            self.cmb_type.removeItem(self.cmb_type.currentIndex())
            self.load_sizes_table()

    def remove_placement(self):
        current = self.cmb_place.currentText()
        if not current: return
        if self.cmb_place.count() <= 1:
            QMessageBox.warning(self, "Внимание", "Нельзя удалить единственное расположение.")
            return
        if QMessageBox.question(self, "Удалить расположение?", f"Удалить '{current}'?", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            config_manager.remove_store_placement(self.current_store, current)
            self.cmb_place.removeItem(self.cmb_place.currentIndex())
            self.load_sizes_table()

    def remove_store_dialog(self):
        if not self.current_store: return
        if len(config_manager.get_stores()) <= 1:
            QMessageBox.warning(self, "Внимание", "Нельзя удалить единственный магазин.")
            return
        if QMessageBox.question(self, "Удалить магазин?", f"Удалить '{self.current_store}'?", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            config_manager.remove_store(self.current_store)
            self.current_store = None
            self.cfg_container.setVisible(False)
            self.refresh_store_buttons()

    def add_store_dialog(self):
        name, ok = QInputDialog.getText(self, "Новый магазин", "Название магазина:")
        if ok and config_manager.add_store(name.strip()):
            self.refresh_store_buttons()

    def rename_preset(self):
        self._change_preset_name(copy=False)

    def copy_preset(self):
        self._change_preset_name(copy=True)

    def _change_preset_name(self, *, copy):
        source = self.current_store
        title = "Копировать пресет" if copy else "Переименовать пресет"
        default = f"{source} — копия" if copy else source
        name, accepted = QInputDialog.getText(self, title, "Название пресета", text=default)
        if not accepted:
            return
        if not config_manager.change_preset_name(source, name, copy=copy):
            QMessageBox.warning(self, title, "Введите уникальное название пресета.")
            return
        self.refresh_store_buttons()
        if not copy:
            self.current_store = name.strip()
            self.lbl_info.setText(self.current_store)

    def load_sizes_table(self):
        if not self.current_store: return
        self.tbl_sizes.blockSignals(True)
        self.tbl_sizes.setRowCount(0)
        sizes = config_manager.get_sizes_for(self.current_store, self.cmb_type.currentText(), self.cmb_place.currentText())
        for size, dims in sizes.items():
            r = self.tbl_sizes.rowCount()
            self.tbl_sizes.insertRow(r)
            self.tbl_sizes.setItem(r, 0, QTableWidgetItem(str(size)))
            self.tbl_sizes.setItem(r, 1, QTableWidgetItem("" if dims[0] is None else str(dims[0])))
            self.tbl_sizes.setItem(r, 2, QTableWidgetItem("" if dims[1] is None else str(dims[1])))
            for c in range(3):
                self.tbl_sizes.item(r, c).setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.tbl_sizes.blockSignals(False)
        self._update_size_deltas()
        self._update_move_actions()

    def _update_size_deltas(self, item=None):
        if item is not None and item.column() >= 3:
            return
        rows = [tuple(
            cell.text() if (cell := self.tbl_sizes.item(row, column)) is not None else ""
            for column in (1, 2)
        ) for row in range(self.tbl_sizes.rowCount())]
        for row, deltas in enumerate(size_deltas(rows)):
            for column, delta in enumerate(deltas, start=3):
                value = QTableWidgetItem("—" if delta is None else f"{delta:+g}" if delta else "0")
                value.setFlags(value.flags() & ~Qt.ItemFlag.ItemIsEditable)
                value.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.tbl_sizes.setItem(row, column, value)

    def add_size_row(self):
        r = self.tbl_sizes.rowCount()
        self.tbl_sizes.insertRow(r)
        for c in range(3):
            item = QTableWidgetItem()
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.tbl_sizes.setItem(r, c, item)
        self.tbl_sizes.setCurrentCell(r, 0)

    def delete_selected_row(self):
        rows = {i.row() for i in self.tbl_sizes.selectedItems()}
        for r in sorted(rows, reverse=True): self.tbl_sizes.removeRow(r)
        self._update_size_deltas()
        self._update_move_actions()

    def _update_move_actions(self):
        row = self.tbl_sizes.currentRow()
        self.btn_move_size_up.setEnabled(row > 0)
        self.btn_move_size_down.setEnabled(0 <= row < self.tbl_sizes.rowCount() - 1)

    def move_size_row(self, offset):
        row = self.tbl_sizes.currentRow()
        target = row + offset
        if row < 0 or not 0 <= target < self.tbl_sizes.rowCount():
            return
        self.tbl_sizes.blockSignals(True)
        for column in range(3):
            current = self.tbl_sizes.takeItem(row, column)
            other = self.tbl_sizes.takeItem(target, column)
            self.tbl_sizes.setItem(row, column, other)
            self.tbl_sizes.setItem(target, column, current)
        self.tbl_sizes.blockSignals(False)
        self.tbl_sizes.setCurrentCell(target, min(self.tbl_sizes.currentColumn(), 2))
        self._update_size_deltas()

    def save_current_preset(self):
        if not self.current_store: return
        sizes = {}
        size_keys = set()
        errors = []
        for r in range(self.tbl_sizes.rowCount()):
            item_size = self.tbl_sizes.item(r, 0)
            item_w = self.tbl_sizes.item(r, 1)
            item_h = self.tbl_sizes.item(r, 2)
            if not item_size: continue
            size = item_size.text().strip()
            w_str = item_w.text().strip() if item_w else ""
            h_str = item_h.text().strip() if item_h else ""
            if not size and not w_str and not h_str:
                continue
            if not size:
                errors.append(f"Строка {r + 1}: не указан размер футболки")
                continue
            if size_key(size) in size_keys:
                errors.append(f"Строка {r + 1}: размер «{size}» указан повторно")
                continue
            try:
                w = float(w_str) if w_str else None
                h = float(h_str) if h_str else None
            except ValueError:
                errors.append(f"Размер «{size}»: ширина и высота должны быть числами")
                continue
            if w is None and h is None:
                errors.append(f"Размер «{size}»: укажите ширину или высоту")
                continue
            if any(value is not None and (not math.isfinite(value) or value <= 0) for value in (w, h)):
                errors.append(f"Размер «{size}»: значения должны быть положительными числами")
                continue
            sizes[size] = [w, h]
            size_keys.add(size_key(size))
        if errors:
            QMessageBox.warning(self, "Проверьте размеры", "\n".join(errors))
            return
        config_manager.save_sizes_for(self.current_store, self.cmb_type.currentText(), self.cmb_place.currentText(), sizes)
        QMessageBox.information(self, "Пресет сохранён", f"Размеры для магазина «{self.current_store}» сохранены.")
