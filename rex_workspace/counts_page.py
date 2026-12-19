"""Daily order workbook and Trigu assignment editor."""

import json
from copy import deepcopy
from functools import partial
from uuid import uuid4

from PySide6.QtCore import QDate, QEvent, QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDateEdit, QDialog, QFileDialog, QFormLayout, QGridLayout, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QScrollArea, QSizePolicy,
    QSplitter, QTabBar, QTabWidget, QVBoxLayout, QWidget,
)

from . import design_tokens as t
from .app_paths import APP_DIR
from .articles.core.logger import log_event
from .articles.core.trigu_catalog import cached_supplies
from .articles.core.trigu_api import load_category_order, load_known_shops, TriguClient
from .articles.core.store_manager import load_stores
from .articles.gui.dialogs.load_supplies_dialog import LoadSuppliesDialog
from .count_grid import SheetGrid
from .google_sheets import SheetsSettings, connection, spreadsheet_id_from, new_id
from .order_counts import (
    CountSheet, TEMPLATES, address, coordinates, normalize, intersects, load_supplies, template_name,
    parse_input, addition, keyword_map, mug_exception, rule_categories, with_categories,
)
from .theme import EmptyState, SearchField, WrappedText, button, equip_icon, inset, label, set_ui
from .workspace_settings import _atomic_json_write


class SheetsSettingsDialog(QDialog):
    def __init__(self, settings: SheetsSettings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Google Sheets")
        self.setMinimumWidth(t.FORM_WIDTH)
        self.settings = settings
        root = QVBoxLayout(self)
        inset(root, t.DIALOG_INSET)
        root.setSpacing(t.ITEM_GAP)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setSpacing(t.ITEM_GAP)
        self.spreadsheet = QLineEdit(settings.spreadsheet_id)
        self.credentials = QLineEdit(settings.credentials_path)
        self.credentials.setReadOnly(True)
        self.credentials.setAccessibleName("Файл сервисного аккаунта")
        for field in (self.spreadsheet, self.credentials):
            field.textChanged.connect(self._clear_validation)
        form.addRow("Ссылка или ID таблицы", self.spreadsheet)
        key_row = QHBoxLayout()
        key_row.setSpacing(t.ITEM_GAP)
        key_row.addWidget(self.credentials, 1)
        choose = button("Выбрать JSON")
        choose.setMinimumWidth(choose.sizeHint().width())
        choose.clicked.connect(self._choose_credentials)
        key_row.addWidget(choose)
        key_label = label("Сервисный аккаунт")
        key_label.setBuddy(choose)
        form.addRow(key_label, key_row)
        root.addLayout(form)
        root.addWidget(label("Предоставьте сервисному аккаунту права редактора таблицы с шаблонами.", "muted"))
        self.error = label("")
        set_ui(self.error, tone="danger")
        self.error.hide()
        root.addWidget(self.error)
        actions = QHBoxLayout()
        actions.setSpacing(t.ACTION_GAP)
        actions.addStretch()
        cancel = button("Отмена", "ghostButton")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        save = button("Сохранить", "primaryButton")
        save.clicked.connect(self.accept)
        actions.addWidget(save)
        root.addLayout(actions)

    def _clear_validation(self):
        self.error.hide()
        for field in (self.spreadsheet, self.credentials):
            set_ui(field, tone="")
            field.setAccessibleDescription("")

    def _choose_credentials(self):
        path, _ = QFileDialog.getOpenFileName(self, "Файл сервисного аккаунта", "", "JSON (*.json)")
        if path:
            self.credentials.setText(path)

    def accept(self):
        self._clear_validation()
        field = self.spreadsheet
        try:
            settings = SheetsSettings(
                spreadsheet_id_from(self.spreadsheet.text()), self.settings.worksheet, self.credentials.text(),
            )
            if not settings.configured:
                field = self.credentials
                raise ValueError("Выберите файл сервисного аккаунта.")
        except ValueError as error:
            set_ui(field, tone="danger")
            field.setAccessibleDescription(str(error))
            field.setFocus()
            self.error.setText(str(error))
            self.error.show()
            return
        self.settings = settings
        super().accept()



class Form(QDialog):
    def __init__(self, title, parent, action="Применить"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.form = QFormLayout(self)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        inset(self.form, t.DIALOG_INSET)
        self.form.setSpacing(t.ITEM_GAP)
        self.setMinimumWidth(t.ROUTE_CENTER_MINIMUM + t.ACTION_MIN_WIDTH)
        self.action = action

    def combo(self, caption, items, value="", editable=False):
        box = QComboBox()
        box.setEditable(editable)
        box.addItems(list(items))
        if value or editable:
            box.setCurrentText(value)
        self.form.addRow(caption, box)
        return box

    def run(self):
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = button("Отмена", "ghostButton")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        apply = button(self.action, "primaryButton")
        apply.clicked.connect(self.accept)
        apply.setDefault(True)
        actions.addWidget(apply)
        self.form.addRow(actions)
        return self.exec() == QDialog.DialogCode.Accepted


# Spreadsheet data colors are independent of the Workspace theme.
SHEETS_PALETTE = (
    "000000 434343 666666 999999 b7b7b7 cccccc d9d9d9 efefef f3f3f3 ffffff",
    "980000 ff0000 ff9900 ffff00 00ff00 00ffff 4a86e8 0000ff 9900ff ff00ff",
    "e6b8af f4cccc fce5cd fff2cc d9ead3 d0e0e3 c9daf8 cfe2f3 d9d2e9 ead1dc",
    "dd7e6b ea9999 f9cb9c ffe599 b6d7a8 a2c4c9 a4c2f4 9fc5e8 b4a7d6 d5a6bd",
    "cc4125 e06666 f6b26b ffd966 93c47d 76a5af 6d9eeb 6fa8dc 8e7cc3 c27ba0",
    "a61c00 cc0000 e69138 f1c232 6aa84f 45818e 3c78d8 3d85c6 674ea7 a64d79",
    "85200c 990000 b45f06 bf9000 38761d 134f5c 1155cc 0b5394 351c75 741b47",
    "5b0f00 660000 783f04 7f6000 274e13 0c343d 1c4587 073763 20124d 4c1130",
)


def color_icon(color):
    if not color:
        return QIcon()
    swatch = QPixmap(t.ICON_SIZE, t.ICON_SIZE)
    swatch.fill(QColor(color))
    return QIcon(swatch)


class FillPalette(QDialog):
    def __init__(self, parent, color):
        super().__init__(parent)
        self.setWindowTitle("Цвет при заполнении")
        self.color = color
        grid = QGridLayout(self)
        inset(grid, t.DIALOG_INSET)
        grid.setSpacing(t.LABEL_GAP)
        for row, codes in enumerate(SHEETS_PALETTE):
            for col, code in enumerate(codes.split()):
                value = "#" + code
                swatch = button("")
                set_ui(swatch, role="icon", density="dense")
                swatch.setFixedSize(t.DENSE_TARGET, t.DENSE_TARGET)
                swatch.setAccessibleName(value)
                swatch.setToolTip(value)
                swatch.setIcon(color_icon(value))
                swatch.setCheckable(True)
                swatch.setChecked(value == color)
                swatch.clicked.connect(partial(self.choose, value))
                grid.addWidget(swatch, row, col)
        clear = button("Без автозаливки")
        clear.clicked.connect(partial(self.choose, ""))
        grid.addWidget(clear, len(SHEETS_PALETTE), 0, 1, 10)

    def choose(self, color):
        self.color = color
        self.accept()


class CategoryList(QWidget):
    def __init__(self, categories, selected):
        super().__init__()
        layout = QVBoxLayout(self)
        inset(layout, t.NONE)
        layout.setSpacing(t.LABEL_GAP)
        row = QHBoxLayout()
        self.search = SearchField("Поиск или новая категория", self)
        self.search.setMinimumWidth(t.ROUTE_COLUMNS_COMPACT[1])
        row.addWidget(self.search)
        add = button("Добавить")
        add.setAutoDefault(False)
        add.clicked.connect(self.add_category)
        row.addWidget(add)
        layout.addLayout(row)
        self.items = QListWidget()
        self.items.setFixedHeight(t.ROW_HEIGHT * 3 + t.ITEM_GAP)
        self.items.itemPressed.connect(self.remember_check)
        self.items.itemClicked.connect(self.toggle_row)
        self.pressed = None
        layout.addWidget(self.items)
        self.options = {}
        for name in [*selected, *categories]:
            self.option(name)
        self.select(selected)
        self.search.textChanged.connect(self.filter_items)

    def remember_check(self, item):
        self.pressed = (item, item.checkState())

    def toggle_row(self, item):
        # The native delegate already toggles clicks directly on the checkbox.
        if self.pressed == (item, item.checkState()):
            checked = item.checkState() == Qt.CheckState.Checked
            item.setCheckState(Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked)
        self.pressed = None

    def option(self, name):
        key = normalize(name)
        if key not in self.options:
            item = QListWidgetItem(name, self.items)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.options[key] = item
        return self.options[key]

    def select(self, names):
        for item in self.options.values():
            item.setCheckState(Qt.CheckState.Unchecked)
        for name in names:
            self.option(name).setCheckState(Qt.CheckState.Checked)

    def selected(self):
        return [item.text() for item in self.options.values() if item.checkState() == Qt.CheckState.Checked]

    def filter_items(self, text):
        for key, item in self.options.items():
            item.setHidden(normalize(text) not in key)

    def add_category(self):
        name = self.search.text().strip()
        if name:
            item = self.option(name)
            item.setCheckState(Qt.CheckState.Checked)
            self.search.clear()
            self.items.scrollToItem(item)


class RuleDialog(Form):
    def __init__(self, page, point, existing=None, standalone=False, category=""):
        super().__init__(f"Настройка ячейки · {address(*point)}", page)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.form.setVerticalSpacing(t.LABEL_GAP)
        self.page = page
        self.point = point
        self.existing = existing
        self.bindings = [r for r in page.model.rules if page.model.target(r) == address(*point)]
        if existing and existing not in self.bindings:
            self.bindings.append(existing)
        names = [describe(r) for r in self.bindings] + ["Новая привязка"]
        self.binding = self.combo("Привязка", names)
        self.binding.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.binding.setMinimumContentsLength(16)
        self.binding.setCurrentIndex(self.bindings.index(existing) if existing else len(self.bindings))
        current = {} if standalone else page.model.supplies.get(page.selected_key, {})
        initial = existing or current
        self.mode = self.combo("Назначение", ["Магазин", "Итог"], "Итог" if initial.get("total") else "Магазин")
        self.market = self.combo("Площадка", ["", "WB", "OZON"], initial.get("market", "WB"), True)
        self.shop = self.combo("Магазин", sorted(page.shops, key=str.casefold), initial.get("shop", ""), True)
        categories = list(current.get("counts", {}))
        categories.extend(sorted(page.categories - set(categories), key=str.casefold))
        selected = rule_categories(existing) if existing else ([category] if category else [])
        self.category = CategoryList(categories, selected)
        self.form.addRow("Категории", self.category)
        shift = page.model.shift_at(*point) or page.shift.currentText()
        self.marked = page.model.marked_shift(*point)
        self.shift = self.combo("Смена", page.model.shifts, self.marked or initial.get("shift", shift))
        if self.marked:
            self.shift.setEnabled(False)
            self.shift.setToolTip("Смена задана в «Смены и области».")
        self.kind = self.combo("Тип", ["Обычные", "Сорт", "Допы", "Все"], initial.get("kind", "Обычные") or "Все")
        self.keyword = QLineEdit(initial.get("keyword", ""))
        self.keyword.setPlaceholderText("хамелеон, термо, меняет цвет")
        self.form.addRow("Ключевые слова", self.keyword)
        self.form.addRow(label("Разделяйте слова и фразы запятыми. Достаточно одного совпадения. "
                               "Оставьте поле пустым для общего правила.", "muted"))
        self.caption = QLineEdit(initial.get("label", ""))
        self.caption.setPlaceholderText("Пусто — только количество")
        self.form.addRow("Подпись", self.caption)
        self.color = page.model.color_at(point)
        self.fill = button(self.color or "Без автозаливки")
        self.fill.setIcon(color_icon(self.color))
        self.fill.clicked.connect(self.choose_color)
        self.form.addRow("Цвет при заполнении", self.fill)
        self.mode.currentIndexChanged.connect(self.mode_changed)
        self.binding.currentIndexChanged.connect(self.load_binding)
        self.shop.currentTextChanged.connect(self.shop_changed)
        self.default_shift = shift
        self.market.setToolTip("Пустое поле подходит для всех площадок.")
        self.mode_changed()

    def shop_changed(self, shop):
        markets = self.page.shop_markets.get(normalize(shop), set())
        if len(markets) == 1:
            self.market.setCurrentText(next(iter(markets)))

    def load_binding(self, index):
        self.existing = self.bindings[index] if index < len(self.bindings) else None
        rule = self.existing or {}
        self.mode.setCurrentIndex(int(bool(rule.get("total"))))
        self.shop.setCurrentText(rule.get("shop", ""))
        self.market.setCurrentText(rule.get("market", "WB"))
        self.category.search.clear()
        self.category.select(rule_categories(rule) if rule else [])
        self.shift.setCurrentText(self.marked or rule.get("shift", self.default_shift))
        self.kind.setCurrentText(rule.get("kind", "Обычные") or "Все")
        self.keyword.setText(rule.get("keyword", ""))
        self.caption.setText(rule.get("label", ""))

    def choose_color(self):
        palette = FillPalette(self, self.color)
        if palette.exec():
            self.color = palette.color
            self.fill.setIcon(color_icon(self.color))
            self.fill.setText(self.color or "Без автозаливки")

    def mode_changed(self):
        total = self.mode.currentIndex() == 1
        self.shop.setEnabled(not total)
        self.market.setEnabled(not total)
        self.kind.model().item(3).setEnabled(total)
        if not total and self.kind.currentIndex() == 3:
            self.kind.setCurrentIndex(0)

    def accept(self):
        total = self.mode.currentIndex() == 1
        shop = "" if total else self.shop.currentText().strip()
        categories = self.category.selected()
        if not categories or (not total and not shop):
            QMessageBox.warning(self, "Привязка", "Выберите категорию и магазин для привязки.")
            return
        markets = self.page.shop_markets.get(normalize(shop), set())
        market = self.market.currentText().strip().upper()
        if not total and market and len(markets) == 1 and market not in markets:
            known = next(iter(markets))
            message = f"Для «{shop}» в Trigu найдена площадка {known}. Оставить {market}?"
            if QMessageBox.question(self, "Проверьте площадку", message,
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                self.market.setCurrentText(known)
                return
        binding = self.page.model.bind(
            *self.point, id=self.existing["id"] if self.existing else uuid4().hex,
            shop=shop, total=total, shift=self.shift.currentText(),
            market="" if total else market,
            kind="" if self.kind.currentIndex() == 3 else self.kind.currentText(),
            keyword=", ".join(keyword_map(self.keyword.text()).values()), label=self.caption.text().strip(),
        )
        self.rule = with_categories(binding, categories)
        super().accept()


class TaskSignals(QObject):
    done = Signal(object, str)


class Task(QRunnable):
    def __init__(self, function):
        super().__init__()
        self.function = function
        self.signals = TaskSignals()

    def run(self):
        try:
            result = self.function()
        except Exception as error:
            message = str(error) if isinstance(error, (RuntimeError, ValueError, OSError)) else type(error).__name__
            self.signals.done.emit(None, message or "Ошибка запроса")
        else:
            self.signals.done.emit(result, "")


def query(settings, method, *args):
    with connection(settings) as book:
        return getattr(book, method)(*args)


def describe(rule):
    fields = [rule["market"], rule["shop"] or "Итог", ", ".join(rule_categories(rule)), rule["shift"],
              rule["kind"], rule["keyword"], rule["label"]]
    return " · ".join(filter(None, fields))


class FormulaField(QLineEdit):
    def event(self, event):
        if (event.type() == QEvent.Type.ShortcutOverride and event.key() == Qt.Key.Key_Z
                and event.modifiers() & (Qt.ControlModifier | Qt.MetaModifier) and not self.isModified()):
            event.ignore()
            return False
        return super().event(event)


class OrderCountsPage(QWidget):
    sheets_settings_changed = Signal(object)

    def __init__(self, workflow, parent=None):
        super().__init__(parent)
        self.workflow = workflow
        self.worker = None
        self.model = None
        self.selected_key = None
        self.dirty = False
        self.shops = set(load_stores()) | load_known_shops()
        self.categories = set(load_category_order())
        self.shop_markets = {}
        self.remember_catalog(cached_supplies())
        self.tabs = []
        self.cards = {}
        self.card_signature = None
        self.history = []
        self.future = []
        self.operation = None
        self.root = QVBoxLayout(self)
        inset(self.root, t.PAGE_INSET)
        self.root.setSpacing(t.ITEM_GAP)
        toolbar = QWidget()
        toolbar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.root.addWidget(toolbar)
        header = QHBoxLayout(toolbar)
        inset(header, t.NONE)
        header.setSpacing(t.ACTION_GAP)
        title = label("Подсчет", "pageTitle")
        title.setWordWrap(False)
        header.addWidget(title)
        self.bind_mode = self.command(header, "Привязка", self.toggle_binding)
        self.bind_mode.setCheckable(True)
        self.rules = self.command(header, "Правила", self.list_rules)
        self.color_button = self.command(header, "Цвет", self.choose_color)
        self.color_button.setToolTip("Цвет выбранной ячейки при заполнении")
        self.merge = self.command(header, "Объединить", partial(self.merge_cells, True))
        self.split = self.command(header, "Разделить", partial(self.merge_cells, False))
        header.addStretch()
        self.zoom = QComboBox()
        self.zoom.addItems([f"{n}%" for n in (40, 50, 60, 75, 85, 100, 110, 125, 150, 175, 200)])
        self.zoom.setCurrentText("100%")
        self.zoom.setAccessibleName("Масштаб")
        header.addWidget(self.zoom)
        self.new = self.command(header, "Новый день", self.new_day)
        self.add = self.command(header, "Добавить из Trigu", self.add_supplies)
        self.shift = QComboBox()
        self.shift.setAccessibleName("Смена для поставок без указания смены в названии")
        self.shift.setToolTip("Эта смена используется, если в названии поставки смена не указана.")
        header.addWidget(self.shift)
        self.reload = self.command(header, "Обновить", self.refresh)
        self.configure = self.command(header, "Google Sheets", self.configure_book)
        self.save = self.command(header, "Сохранить", self.save_book, "primaryButton")
        self.header = header
        self.compact_actions = (
            (self.reload, "Обновить", "retry"), (self.configure, "Google Sheets", "settings"),
            (self.bind_mode, "Привязка", "edit"), (self.rules, "Правила", "supplies"),
            (self.merge, "Объединить", "merge"), (self.split, "Разделить", "split"),
        )
        self.action_widths = {}
        self.add.setAccessibleName("Добавить из Trigu")
        self.add.setToolTip("Добавить из Trigu")
        self.connect_button = button("Подключить Google Sheets", "primaryButton")
        self.connect_button.clicked.connect(self.configure_book)
        self.welcome = EmptyState("counts", "Подсчет поставок",
                                  "Подключите таблицу, чтобы открыть листы и настроить привязки.",
                                  self.connect_button)
        self.root.addWidget(self.welcome, 1)
        self.body = QSplitter()
        self.root.addWidget(self.body, 1)
        side = QWidget()
        left = QVBoxLayout(side)
        inset(left, t.NONE)
        left.setSpacing(t.ITEM_GAP)
        self.summary = label("Поставки", "sectionTitle")
        left.addWidget(self.summary)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        left.addWidget(self.scroll, 1)
        self.details = QLabel()
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setObjectName("muted")
        self.details.setWordWrap(True)
        self.details.setMaximumHeight(t.ROW_HEIGHT * 3)
        self.details.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        left.addWidget(self.details)
        bindings = QHBoxLayout()
        self.attach = self.command(bindings, "Привязать", self.resolve)
        self.detach = self.command(bindings, "Отвязать", self.detach_supply)
        left.addLayout(bindings)
        controls = QHBoxLayout()
        self.change = self.command(controls, "Смена", self.change_shift)
        self.remove = self.command(controls, "Убрать", self.remove_supply)
        left.addLayout(controls)
        self.setup_cell = self.command(left, "Настроить ячейку", self.configure_cell)
        self.setup_shifts = self.command(left, "Смены и области", self.configure_shifts)
        self.body.addWidget(side)
        area = QWidget()
        self.right = QVBoxLayout(area)
        inset(self.right, t.NONE)
        self.right.setSpacing(t.ITEM_GAP)
        self.template_tools = QWidget()
        tools = QHBoxLayout(self.template_tools)
        inset(tools, t.NONE)
        tools.setSpacing(t.ACTION_GAP)
        self.preview_bindings = QCheckBox("Показать привязки без чисел")
        tools.addWidget(self.preview_bindings)
        tools.addStretch()
        self.select_all_bindings = self.command(tools, "Выделить все", self.select_bindings)
        self.delete_bindings = self.command(tools, "Удалить", self.remove_bindings)
        self.delete_bindings.setToolTip("Удалить выбранные привязки · Delete")
        self.move_buttons = {}
        for icon, direction, dr, dc in (("←", "влево", 0, -1), ("↑", "вверх", -1, 0),
                                        ("↓", "вниз", 1, 0), ("→", "вправо", 0, 1)):
            control = self.command(tools, icon, partial(self.move_bindings, dr, dc))
            asset = {"←": "left", "↑": "up", "→": "right", "↓": "down"}[icon]
            equip_icon(control, "arrow-" + asset, f"Сдвинуть привязки {direction}", icon_only=True)
            control.setToolTip(f"Сдвинуть {direction} · Alt+{icon}")
            set_ui(control, role="icon", density="icon")
            control.setFixedSize(t.ICON_TARGET, t.ICON_TARGET)
            self.move_buttons[dr, dc] = control
        self.right.addWidget(self.template_tools)
        entry = self.row(self.right)
        self.cell_name = QLabel("A1")
        self.cell_name.setMinimumWidth(t.ROW_HEIGHT)
        entry.addWidget(self.cell_name)
        self.formula = FormulaField()
        self.formula.setAccessibleName("Значение или формула ячейки")
        self.formula.editingFinished.connect(self.edit_value)
        entry.addWidget(self.formula, 1)
        for icon, title, action, sequence in (
            ("↶", "Отменить", self.undo, "Z"), ("↷", "Повторить", self.redo, "Shift+Z"),
        ):
            control = self.command(entry, icon, action)
            equip_icon(control, "undo" if sequence == "Z" else "redo", title, icon_only=True)
            shortcut_text = QKeySequence("Ctrl+" + sequence).toString(QKeySequence.SequenceFormat.NativeText)
            control.setToolTip(f"{title} · {shortcut_text}")
            set_ui(control, role="icon", density="icon")
            control.setFixedSize(t.ICON_TARGET, t.ICON_TARGET)
            shortcut = QShortcut(self)
            shortcut.setKeys([QKeySequence(prefix + sequence) for prefix in ("Ctrl+", "Meta+")])
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(action)
        self.grid = SheetGrid()
        self.preview_bindings.toggled.connect(self.toggle_preview)
        self.grid.select_bindings.connect(self.select_bindings)
        self.grid.delete_bindings.connect(self.remove_bindings)
        self.grid.move_requested.connect(self.move_bindings)
        self.grid.selected.connect(self.cell_selected)
        self.grid.edit_requested.connect(self.begin_edit)
        self.grid.zoom_requested.connect(self.zoom_step)
        self.zoom.currentTextChanged.connect(self.set_zoom)
        self.right.addWidget(self.grid, 1)
        self.bar = QTabBar()
        self.bar.setExpanding(False)
        self.bar.setUsesScrollButtons(True)
        self.bar.currentChanged.connect(self.switch_tab)
        self.right.addWidget(self.bar)
        self.body.addWidget(area)
        self.body.setCollapsible(1, False)
        self.body.setSizes([t.RESIZER_SPLIT, t.WINDOW_DEFAULT[0]-t.RESIZER_SPLIT])
        self.body.setStretchFactor(1, 1)
        self.status = label("", "muted")
        self.root.addWidget(self.status)
        self.enable_actions()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        available = event.size().width() - 2 * t.PAGE_INSET
        compact = event.size().width() < t.COMPACT_BREAKPOINT
        gap = t.LABEL_GAP if compact else t.ACTION_GAP
        self.header.setSpacing(gap)
        self.add.setText("Trigu" if compact else "Добавить из Trigu")
        for combo, sample in ((self.zoom, "100%"), (self.shift, "Вечер")):
            combo.setFixedWidth(combo.fontMetrics().horizontalAdvance(sample) + t.LARGE_GAP + 2*t.PAGE_INSET)
        if not self.action_widths:
            self.action_widths = {btn: btn.sizeHint().width() for btn, _, _ in self.compact_actions}
        required = self.header.itemAt(0).sizeHint().width() + 13 * gap + sum(self.action_widths.values())
        required += sum(w.sizeHint().width() for w in (self.new, self.add, self.save, self.color_button))
        required += self.zoom.width() + self.shift.width()
        for index, (control, title, asset) in enumerate(self.compact_actions):
            if index % 2 == 0:
                use_icons = required > available
            if use_icons:
                required -= self.action_widths[control] - t.ICON_TARGET
                equip_icon(control, asset, title, icon_only=True)
                set_ui(control, role="icon")
                control.setFixedWidth(t.ICON_TARGET)
            else:
                control.setIcon(QIcon())
                control.setText(title)
                set_ui(control, role="secondary")
                control.setFixedWidth(self.action_widths[control])

    def row(self, parent=None):
        layout = QHBoxLayout()
        layout.setSpacing(t.ACTION_GAP)
        (parent or self.root).addLayout(layout)
        return layout

    def command(self, row, title, slot, style="secondaryButton"):
        widget = button(title, style)
        widget.clicked.connect(lambda checked=False: slot())
        row.addWidget(widget)
        return widget

    @property
    def settings(self):
        return self.workflow.settings.google_sheets

    @property
    def draft(self):
        return APP_DIR / "counts" / (spreadsheet_id_from(self.settings.spreadsheet_id) + ".json")

    def enable_actions(self):
        ready = self.worker is None
        for control in (self.bind_mode, self.rules, self.color_button, self.merge, self.split,
                        self.zoom, self.new, self.add, self.shift, self.save):
            control.setVisible(self.model is not None)
        self.reload.setVisible(self.settings.configured or self.model is not None)
        self.configure.setVisible(self.settings.configured or self.model is not None)
        self.welcome.setVisible(self.model is None)
        self.body.setVisible(self.model is not None)
        self.body.setEnabled(ready and self.model is not None)
        self.configure.setEnabled(ready)
        self.connect_button.setEnabled(ready)
        self.connect_button.setVisible(ready and not self.settings.configured)
        if self.model is None:
            if not ready:
                self.welcome.hint.setText(self.status.text())
            elif self.settings.configured:
                self.welcome.hint.setText("Нажмите «Обновить» или проверьте настройки Google Sheets.")
            else:
                self.welcome.hint.setText("Подключите таблицу, чтобы открыть листы и настроить привязки.")
        self.reload.setEnabled(ready and self.settings.configured)
        self.new.setEnabled(ready and bool(self.tabs))
        self.save.setEnabled(ready and self.dirty)
        active = bool(self.model and self.model.shifts)
        self.add.setEnabled(ready and active and not self.model.template)
        self.shift.setEnabled(self.add.isEnabled())
        self.rules.setEnabled(ready and active)
        self.bind_mode.setEnabled(ready and active)
        for control in (self.color_button, self.merge, self.split, self.zoom):
            control.setEnabled(ready and self.model is not None)
        self.setup_cell.setEnabled(active)
        template = bool(self.model and self.model.template)
        self.template_tools.setVisible(template)
        preview = template and self.preview_bindings.isChecked()
        self.formula.setReadOnly(preview)
        for control in (self.select_all_bindings, self.delete_bindings, *self.move_buttons.values()):
            control.setEnabled(preview and bool(self.model.rules))
        if preview:
            self.merge.setEnabled(False)
            self.split.setEnabled(False)
        issues = self.model.preview.issues if self.model else {}
        self.attach.setEnabled(bool(issues))
        self.detach.setEnabled(bool(self.selected_key and any(
            entry[0] == self.selected_key for entries in self.model.preview.owners.values() for entry in entries
        )))
        self.change.setEnabled(bool(self.selected_key))
        self.remove.setEnabled(bool(self.selected_key))

    def run(self, message, function, success):
        if self.worker:
            return
        self.status.setText(message)
        self.worker = Task(function)
        self.callback = success
        self.worker.signals.done.connect(self.finished)
        self.enable_actions()
        QThreadPool.globalInstance().start(self.worker)

    def finished(self, result, error):
        self.worker = None
        callback, self.callback = self.callback, None
        self.enable_actions()
        if error:
            self.status.setText(error)
        else:
            callback(result)

    def remember_catalog(self, supplies):
        for supply in supplies:
            self.shops.add(supply.shop)
            self.categories.update(supply.categories)
            if supply.marketplace:
                self.shop_markets.setdefault(normalize(supply.shop), set()).add(supply.marketplace.upper())

    def refresh_workflow_jobs(self):
        if not self.worker and self.settings.configured and self.model is None:
            self.connect_book()

    def configure_book(self):
        dialog = SheetsSettingsDialog(self.settings, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.sheets_settings_changed.emit(dialog.settings)
            if not self.model and not self.worker and self.settings.configured:
                self.connect_book()

    def connect_book(self):
        self.model = None
        self.tabs = []
        self.dirty = False
        self.selected_key = None
        self.grid.load(None)
        self.grid.viewport().update()
        self.bar.blockSignals(True)
        while self.bar.count():
            self.bar.removeTab(0)
        self.bar.blockSignals(False)
        self.scroll.setWidget(QWidget())
        self.cards.clear()
        self.card_signature = None
        self.formula.clear()
        self.details.clear()
        self.summary.setText("Поставки")
        if self.draft.exists():
            try:
                data = json.loads(self.draft.read_text(encoding="utf-8"))
                sheet = json.loads(self.draft.with_suffix(".base").read_text(encoding="utf-8"))
                self.install(data["tabs"], sheet, data["state"], data["source"])
                self.model.manual = data["manual"]
                self.model.merges = data["merges"]
                self.model.decisions = data["decisions"]
                self.model.has_background_snapshot = data.get("has_background_snapshot", False)
                self.operation = data["operation"]
                self.dirty = True
                self.checkpoint = self.snapshot()
                corrected = self.model.restore_draft_shifts()
                if corrected:
                    self.changed()
                    self.status.setText(f"Черновик восстановлен. Пересмотрено смен по названиям: {corrected}. "
                                        "Проверьте распределение перед сохранением.")
                    return
                self.render()
                self.status.setText("Восстановлен черновик. «Обновить» загрузит данные из Google Sheets.")
                return
            except (KeyError, ValueError, TypeError, OSError):
                self.status.setText("Не удалось прочитать черновик. Нажмите «Обновить».")
                self.enable_actions()
                return
        self.read_book()

    def read_book(self, title=None, new_title=None):
        self.run("Загрузка Google Sheets…", partial(query, self.settings, "read", title),
                 partial(self.loaded, new_title))

    def loaded(self, new_title, result):
        tabs, _, sheet, state = result
        source = None
        if new_title:
            source = sheet["properties"]["sheetId"]
            props = dict(sheet["properties"], title=new_title, sheetId=new_id())
            sheet["properties"] = props
            tabs = [props, *tabs]
        self.install(tabs, sheet, state, source)
        if new_title:
            self.changed()
        else:
            self.render()
            if not self.model.preview.issues and not self.model.preview.conflicts:
                self.status.setText("Шаблон · выберите ячейку, настройте привязки и нажмите «Сохранить»."
                                    if self.model.template else "Лист загружен.")

    def install(self, tabs, sheet, state, source):
        self.model = CountSheet(sheet, state, source)
        self.history.clear()
        self.future.clear()
        self.checkpoint = self.snapshot()
        self.card_signature = None
        self.tabs = tabs
        self.dirty = False
        self.operation = None
        self.selected_key = None
        self.pending = ("", None)
        self.details.clear()
        self.snapshot_saved = False
        self.bar.blockSignals(True)
        while self.bar.count():
            self.bar.removeTab(0)
        for item in tabs:
            self.bar.addTab(item["title"])
            if item["sheetId"] == self.model.id:
                self.bar.setCurrentIndex(self.bar.count()-1)
        self.bar.blockSignals(False)
        self.shift.clear()
        self.shift.addItems(list(self.model.shifts))
        self.bind_mode.setChecked(False)
        self.grid.load(self.model)
        if not self.model.template:
            self.preview_bindings.setChecked(False)
        for rule in self.model.rules:
            if rule["shop"]:
                self.shops.add(rule["shop"])
            self.categories.update(rule_categories(rule))
        for supply in self.model.supplies.values():
            self.shops.add(supply["shop"])
            self.categories.update(supply["counts"])

    def discard_draft(self):
        for path in (self.draft, self.draft.with_suffix(".base")):
            path.unlink(missing_ok=True)

    def leave(self, after_save=None):
        if not self.dirty:
            return True
        choice = QMessageBox.question(self, "Черновик", "Сохранить изменения текущего листа перед переходом?",
                                      QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Cancel)
        if choice == QMessageBox.Save:
            self.save_book(after_save)
        if choice != QMessageBox.Discard:
            return False
        self.discard_draft()
        self.dirty = False
        return True

    def switch_tab(self, index):
        if index < 0 or self.worker:
            return
        self.bar.blockSignals(True)
        self.bar.setCurrentIndex(next(i for i, p in enumerate(self.tabs) if p["sheetId"] == self.model.id))
        self.bar.blockSignals(False)
        navigate = partial(self.read_book, self.tabs[index]["title"])
        if self.leave(navigate):
            navigate()

    def refresh(self):
        if self.leave():
            self.read_book(self.model.title if self.model and self.model.source is None else None)

    def new_day(self):
        dialog = Form("Новый день", self, "Открыть")
        date = QDateEdit(QDate.currentDate())
        date.setCalendarPopup(True)
        date.setDisplayFormat("dd.MM.yyyy")
        dialog.form.addRow("Дата", date)
        template = dialog.combo("Шаблон", TEMPLATES, self.model.layout)
        setup = button("Настроить шаблон")
        setup.clicked.connect(lambda: dialog.done(2))
        dialog.form.addRow(setup)
        if not dialog.run():
            if dialog.result() == 2:
                source = next((p["title"] for p in self.tabs if template_name(p["title"]) == template.currentText()), None)
                if not source:
                    self.status.setText("Шаблон отсутствует. Проверьте название листа.")
                elif source != self.model.title and self.leave(partial(self.read_book, source)):
                    self.read_book(source)
            return
        title = date.date().toString("dd.MM")
        if title == self.model.title:
            return
        navigate = partial(self.open_day, title, template.currentText())
        if self.leave(navigate):
            navigate()

    def open_day(self, title, template):
        if any(p["title"] == title for p in self.tabs):
            self.read_book(title)
            return
        source = next((p["title"] for p in self.tabs if template_name(p["title"]) == template), None)
        if source:
            self.read_book(source, title)
        else:
            self.status.setText("Шаблон отсутствует. Проверьте название листа.")


    def persist(self):
        model = self.model
        try:
            if not self.snapshot_saved:
                _atomic_json_write(self.draft.with_suffix(".base"), model.sheet)
                self.snapshot_saved = True
            _atomic_json_write(self.draft, dict(
                tabs=self.tabs, source=model.source, state=model.state,
                has_background_snapshot=model.has_background_snapshot,
                merges=model.merges, manual=model.manual, decisions=model.decisions, operation=self.operation,
            ))
        except OSError as error:
            self.status.setText(f"Ошибка записи черновика — {error}")

    def snapshot(self):
        model = self.model
        return deepcopy((model.manual, model.merges, model.day.get("merge_edits", {}), model.rules, model.supplies,
                         model.day.get("choices", {}), model.decisions, model.colors, model.shift_config))

    def undo(self):
        self.restore(self.history, self.future)

    def redo(self):
        self.restore(self.future, self.history)

    def restore(self, source, destination):
        if self.worker or not self.model:
            return
        if self.formula.hasFocus() and self.formula.isModified():
            if source is self.history:
                self.formula.undo()
            else:
                self.formula.redo()
            return
        if not source:
            return
        destination.append(self.checkpoint)
        self.checkpoint = source.pop()
        model = self.model
        (model.manual, model.merges, model.day["merge_edits"], rules, supplies, model.day["choices"],
         model.decisions, colors, config) = deepcopy(self.checkpoint)
        model.shift_config.update(config)
        self.grid.binding_points = None
        model.rules[:] = rules
        model.colors[:] = colors
        model.supplies.clear()
        model.supplies.update(supplies)
        if self.selected_key not in model.supplies:
            self.selected_key = None
        self.pending = ("", None)
        self.bind_mode.setChecked(False)
        self.details.clear()
        self.changed()

    def changed(self):
        snapshot = self.snapshot()
        if snapshot != self.checkpoint:
            self.history.append(self.checkpoint)
            del self.history[:-50]
            self.future.clear()
            self.checkpoint = snapshot
        self.operation = uuid4().hex
        self.dirty = True
        self.render()
        self.persist()

    def render(self):
        model = self.model
        if list(model.shifts) != [self.shift.itemText(i) for i in range(self.shift.count())]:
            current = self.shift.currentText()
            self.shift.clear()
            self.shift.addItems(list(model.shifts))
            self.shift.setCurrentText(current)
        preview = model.calculate()
        self.refresh_binding_labels()
        self.grid.highlights = {name for name, parts in preview.owners.items()
                                if any(key == self.selected_key for key, *_ in parts)}
        self.grid.viewport().update()
        self.supply_list()
        self.show_value(*self.grid.start)
        self.enable_actions()
        if preview.market_conflicts:
            self.status.setText("Площадка в привязке отличается от Trigu. Нажмите «Привязать» для проверки.")
        elif preview.suggestions:
            self.status.setText("Возможна опечатка в названии. Нажмите «Привязать» и подтвердите ячейку.")
        elif preview.issues:
            self.status.setText("Проверьте отмеченные поставки. Выберите поставку и нажмите «Привязать».")
        elif preview.conflicts:
            self.status.setText(f"Занятые ячейки — {len(preview.conflicts)}. Выберите действие при сохранении.")
        else:
            self.status.setText("Черновик · изменения видны только на этом компьютере." if self.dirty else "")

    def save_book(self, after_save=None):
        if self.model.preview.issues:
            self.status.setText("Завершите распределение отмеченных поставок.")
            return
        for name, (base, proposed, caption) in list(self.model.preview.conflicts.items()):
            dialog = Form(f"Занята ячейка {name}", self)
            dialog.form.addRow("Сейчас", label(str(base)))
            dialog.form.addRow("По поставкам", label(proposed))
            options = ["Заменить", "Пропустить"]
            try:
                addition(base, caption)
                options.insert(1, "Сложить")
            except ValueError:
                pass
            action = dialog.combo("Действие", options)
            if not dialog.run():
                return
            self.model.decisions[name] = {"Сложить": "add", "Заменить": "replace",
                                          "Пропустить": "skip"}[action.currentText()]
            log_event("SHEETS", "Выбор для занятой ячейки", sheet=self.model.title,
                      cell=name, action=self.model.decisions[name])
            self.changed()
        snapshot = deepcopy(self.model)
        self.run("Сохранение в Google Sheets…",
                 partial(query, self.settings, "save", snapshot, snapshot.state.get("revision"), self.operation),
                 partial(self.saved, after_save, tuple(snapshot.changes())))

    def saved(self, after_save, changed, result):
        self.discard_draft()
        point = self.grid.start
        self.loaded(None, result)
        self.grid.focus_cell(*point)
        errors = [name for name in changed if self.model.cells.get(coordinates(name), {}).get(
            "effectiveValue", {}).get("errorValue")]
        log_event("SHEETS", "Проверка сохранённого листа", level="ERROR" if errors else "INFO",
                  sheet=self.model.title, cells=len(changed), error_cells=",".join(errors))
        if errors:
            self.grid.focus_cell(*coordinates(errors[0]))
            self.status.setText("Google Sheets вернул ошибку в ячейках " + ", ".join(errors))
            return
        self.status.setText("Изменения сохранены в Google Sheets.")
        if after_save:
            after_save()

    def add_supplies(self):
        dialog = LoadSuppliesDialog(self)
        dialog.findChild(QTabWidget).removeTab(1)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        self.remember_catalog(dialog.available_supplies)
        dialog.deleteLater()
        if accepted:
            self.run("Загрузка состава поставок…",
                     partial(load_supplies, dialog.selected_supplies, self.shift.currentText(),
                             set(self.model.supplies), tuple(self.model.shifts)),
                     self.imported)

    def imported(self, supplies):
        if not supplies:
            self.status.setText("Выбранные поставки уже учтены.")
            return
        self.model.supplies.update(supplies)
        for supply in supplies.values():
            self.categories.update(supply["counts"])
            self.shops.add(supply["shop"])
        self.selected_key = next(iter(supplies))
        self.changed()
        self.highlight()
        for key, supply in supplies.items():
            if supply.get("shift_review"):
                self.choose_supply(key)
                if not self.change_shift():
                    break
        for key, category in list(self.model.preview.market_conflicts):
            if key in supplies and (key, category) in self.model.preview.market_conflicts and not self.confirm_market(key, category):
                break
        else:
            for key, category in list(self.model.preview.suggestions):
                if key in supplies and not self.confirm_suggestion(key, category):
                    break
        destinations = {}
        for name, entries in self.model.preview.owners.items():
            for key in {entry[0] for entry in entries}:
                destinations.setdefault(key, []).append(name)
        for key, supply in supplies.items():
            log_event("SHEETS", "Распределение поставки", sheet=self.model.title, supply=supply.get("number", key),
                      market=supply["market"], shift=supply["shift"], shift_source=supply.get("shift_source"),
                      cells=",".join(destinations.get(key, [])),
                      unresolved=key in self.model.preview.issues)

    def supply_list(self):
        signature = [(key, supply["name"], supply["shift"], sum(supply["counts"].values()),
                      key in self.model.preview.issues) for key, supply in self.model.supplies.items()]
        if self.card_signature == signature:
            return
        self.card_signature = signature
        widget = QWidget()
        rows = QVBoxLayout(widget)
        inset(rows, t.LABEL_GAP)
        rows.setSpacing(t.LABEL_GAP)
        total = 0
        self.cards = {}
        for key, supply in self.model.supplies.items():
            qty = sum(supply["counts"].values())
            total += qty
            card = QPushButton()
            card.setCheckable(True)
            card.setChecked(self.selected_key == key)
            card.setAccessibleName(supply["name"])
            set_ui(card, role="secondary")
            layout = QVBoxLayout(card)
            inset(layout, t.ITEM_GAP)
            layout.setSpacing(t.LABEL_GAP)
            title = WrappedText(supply["name"], supply["name"])
            title.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            layout.addWidget(title)
            meta = label(f"{supply['shift'] or 'Уточните смену'} · {qty} шт.", "muted")
            if supply.get("shift_review"):
                set_ui(meta, tone="warning")
            elif key in self.model.preview.issues:
                meta.setText(meta.text() + " · Привязать")
                set_ui(meta, tone="warning")
            meta.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            layout.addWidget(meta)
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            title.document().documentLayout().documentSizeChanged.connect(
                lambda size, item=card, info=meta: item.setFixedHeight(
                    int(size.height()) + info.sizeHint().height() + 2*t.ITEM_GAP + 2*t.LABEL_GAP + 1
                )
            )
            card.clicked.connect(partial(self.choose_supply, key))
            rows.addWidget(card)
            self.cards[key] = card
        rows.addStretch()
        self.summary.setText(f"Поставки · {len(self.cards)}   /   {total} шт.")
        position = self.scroll.verticalScrollBar().value()
        # Focus loss can commit a formula while Qt is still dispatching a click to a card.
        previous = self.scroll.takeWidget()
        if previous:
            previous.hide()
            previous.deleteLater()
        self.scroll.setWidget(widget)
        self.scroll.verticalScrollBar().setValue(position)

    def choose_supply(self, key):
        self.pending = ("", None)
        self.bind_mode.setChecked(False)
        self.selected_key = key
        for number, card in self.cards.items():
            card.setChecked(key == number)
        self.highlight()
        self.enable_actions()

    def highlight(self):
        selected = self.selected_key
        names = [name for name, entries in self.model.preview.owners.items()
                 if any(entry[0] == self.selected_key for entry in entries)]
        self.grid.highlights = set(names)
        if names:
            self.bind_mode.setChecked(False)
            self.grid.focus_cell(*coordinates(names[0]))
            self.selected_key = selected
            for number, card in self.cards.items():
                card.setChecked(number == selected)
            self.enable_actions()
            self.grid.highlights = set(names)
        if self.selected_key:
            supply = self.model.supplies[self.selected_key]
            self.details.setText(" · ".join(f"{category} {qty}" for category, qty in supply["counts"].items()))
            self.details.setToolTip(self.details.text())
            if supply.get("shift_review"):
                self.status.setText("Уточните смену поставки кнопкой «Смена».")
            else:
                self.status.setText("Ячейки " + ", ".join(names) if names else "Выберите ячейку в режиме «Привязка».")
        self.grid.viewport().update()

    def detach_supply(self):
        self.model.detach(self.selected_key)
        self.bind_mode.setChecked(False)
        self.pending = ("", None)
        self.changed()
        self.status.setText("Поставка отвязана. Нажмите «Привязать» и выберите новую ячейку.")

    def remove_supply(self):
        self.model.supplies.pop(self.selected_key)
        self.model.day.get("choices", {}).pop(self.selected_key, None)
        self.selected_key = None
        self.grid.highlights.clear()
        self.details.clear()
        self.changed()

    def change_shift(self):
        supply = self.model.supplies[self.selected_key]
        options = list(self.model.shifts)
        review = supply.get("shift_review")
        current = review["suggested"] if review else supply["shift"]
        prompt = supply["name"]
        if review:
            prompt += "\n" + review["reason"]
        if current not in options:
            options.insert(0, "Выберите смену")
            current = options[0]
        shift, ok = QInputDialog.getItem(self, "Смена", prompt, options, options.index(current), False)
        if not ok or shift not in self.model.shifts:
            return False
        if shift != supply["shift"]:
            self.model.day.get("choices", {}).pop(self.selected_key, None)
        supply.update(shift=shift, shift_source="manual")
        supply.pop("shift_review", None)
        self.changed()
        self.highlight()
        return True

    def confirm_market(self, key, category):
        self.choose_supply(key)
        supply = self.model.supplies[key]
        conflicts = self.model.preview.market_conflicts[key, category]
        general = next(options for cat, options in self.model.preview.issues[key] if cat == category)
        dialog = Form("Проверьте площадку", self, "Подтвердить")
        dialog.form.addRow("Поставка", label(supply["name"]))
        dialog.form.addRow("Trigu", label(f"{supply['shop']} · {supply['market']} · {category}"))
        options = []
        actions = []
        for rule in conflicts:
            peers = self.model.market_peers(rule)
            addresses = ", ".join(self.model.target(r) or r["shift"] for r in peers)
            dialog.form.addRow(rule["market"], label(f"{addresses} · {rule['keyword']}"))
            options.append(f"Исправить {rule['market']} → {supply['market']} в {addresses}")
            actions.append(peers)
        for rule in general:
            options.append(f"Только эта поставка → {self.model.target(rule)} · общее правило")
            actions.append(rule)
        choice = dialog.combo("Действие", options)
        if not dialog.run():
            self.status.setText("Площадка не подтверждена. Нажмите «Привязать» для проверки.")
            return False
        action = actions[choice.currentIndex()]
        if isinstance(action, list):
            for rule in action:
                rule["market"] = supply["market"]
        else:
            self.model.day.setdefault("choices", {}).setdefault(key, {})[category] = action["id"]
        self.changed()
        self.highlight()
        return True

    def confirm_suggestion(self, key, category):
        self.choose_supply(key)
        title = self.model.supplies[key]["name"]
        rules = next(options for cat, options in self.model.preview.issues[key] if cat == category)
        found, expected = self.model.preview.suggestions[key, category]
        dialog = Form("Возможная опечатка", self, "Подтвердить")
        dialog.form.addRow("Поставка", label(title))
        dialog.form.addRow("Категория", label(category))
        dialog.form.addRow(label(f"В названии «{found}». Вы имели в виду «{expected}»?"))
        options = []
        for rule in rules:
            target = self.model.target(rule) or "Проверить привязку"
            options.append(f"{rule['keyword'] or 'Общее правило'} → {target}")
        choice = dialog.combo("Назначение", options)
        if not dialog.run():
            self.status.setText("Поставка ждёт подтверждения. Нажмите «Привязать».")
            return False
        chosen = rules[choice.currentIndex()]
        self.model.day.setdefault("choices", {}).setdefault(key, {})[category] = chosen["id"]
        self.changed()
        self.highlight()
        return True

    def resolve(self):
        issues = self.model.preview.issues
        key = self.selected_key if self.selected_key in issues else next(iter(issues))
        self.choose_supply(key)
        self.scroll.ensureWidgetVisible(self.cards[key])
        if self.model.supplies[key].get("shift_review"):
            self.change_shift()
            return
        category, rules = issues[key][0]
        if (key, category) in self.model.preview.market_conflicts:
            self.confirm_market(key, category)
        elif (key, category) in self.model.preview.suggestions:
            self.confirm_suggestion(key, category)
        elif len(rules) > 1:
            options = [f"{self.model.target(r)} · {describe(r)}" for r in rules]
            choice, ok = QInputDialog.getItem(self, "Исключения", category, options, 0, False)
            if ok:
                self.model.day.setdefault("choices", {}).setdefault(key, {})[category] = rules[options.index(choice)]["id"]
                self.changed()
        else:
            self.pending = (category, rules[0] if rules else None)
            self.bind_mode.setChecked(True)
            self.status.setText(f"{category} · выберите ячейку для привязки.")

    def set_zoom(self, text):
        self.grid.scale = int(text.rstrip("%")) / 100
        self.grid.geometry_changed()

    def zoom_step(self, delta):
        self.zoom.setCurrentIndex(max(0, min(self.zoom.count()-1, self.zoom.currentIndex()+delta)))

    def begin_edit(self, text):
        if self.formula.isReadOnly():
            return
        self.formula.setFocus()
        self.formula.selectAll()
        if text:
            self.formula.insert("" if text == "\b" else text)
            self.formula.setModified(True)

    def show_value(self, row, col):
        name = address(row, col)
        self.color_button.setIcon(color_icon(self.model.color_at((row, col))))
        self.cell_name.setText(name)
        shift = self.model.marked_shift(row, col)
        self.cell_name.setToolTip(shift)
        self.setup_shifts.setToolTip(f"{name} · {shift}" if shift else "Выделите ячейку или область для смены")
        value = self.model.preview.values.get(name, self.model.raw(name))
        if self.grid.binding_labels is not None:
            info = self.grid.binding_labels.get((row, col))
            value = info[1].replace("\n", " / ") if info else ""
        self.formula.setText("" if value is None else str(value))
        self.formula.setModified(False)

    def refresh_binding_labels(self):
        if not self.model.template or not self.preview_bindings.isChecked():
            self.grid.binding_labels = None
            return
        labels = {}
        for point, rules in self.model.template_bindings().items():
            anchor = tuple(self.model.span(*point)[:2])
            captions = []
            for rule in rules:
                caption = rule["label"] or ", ".join(rule_categories(rule))
                if not rule["label"] and rule["keyword"]:
                    caption += f" ({rule['keyword']})"
                captions.append(caption)
            text = " / ".join(dict.fromkeys(captions))
            detail = "\n".join(describe(rule) for rule in rules)
            invalid = any(not self.model.target(rule) for rule in rules)
            if anchor in labels:
                old, old_detail, _ = labels[anchor]
                text, detail, invalid = f"{old} / {text}", f"{old_detail}\n{detail}", True
            labels[anchor] = (text, detail, invalid)
        self.grid.binding_labels = labels

    def toggle_preview(self, enabled):
        if not self.model:
            return
        self.bind_mode.setChecked(False)
        self.grid.binding_points = None
        if not enabled:
            self.grid.end = self.grid.start
        self.pending = ("", None)
        self.refresh_binding_labels()
        self.enable_actions()
        self.show_value(*self.grid.start)
        self.grid.viewport().update()
        self.status.setText("Выделите ячейки и нажмите стрелку или Alt + стрелка. "
                            "Жёлтые привязки требуют проверки." if enabled else "")
        self.grid.setFocus()

    def remove_bindings(self):
        if self.worker or self.grid.binding_labels is None or not self.model.template:
            return
        top, left, bottom, right = self.grid.selection()
        points = self.grid.binding_points
        dialog = Form("Удалить привязки", self, "Удалить")
        items = QListWidget()
        items.setMinimumWidth(t.ROUTE_CENTER_MINIMUM + t.RESIZER_SPLIT)
        for (row, col), rules in sorted(self.model.template_bindings().items()):
            if points is not None and (row, col) not in points:
                continue
            if top <= row < bottom and left <= col < right:
                for rule in rules:
                    item = QListWidgetItem(f"{address(row, col)} · {describe(rule)}", items)
                    item.setToolTip(item.text())
                    item.setData(Qt.UserRole, rule["id"])
                    item.setCheckState(Qt.Checked)
        if not items.count():
            self.status.setText("Выделите ячейки с привязками.")
            return
        dialog.form.addRow(label("Удалятся только отмеченные правила. После удаления последнего правила "
                                 "ячейки снимется её автозаливка. Значения и формулы сохранятся."))
        dialog.form.addRow(items)
        if dialog.run():
            ids = {items.item(i).data(Qt.UserRole) for i in range(items.count())
                   if items.item(i).checkState() == Qt.Checked}
            if ids:
                self.model.remove_bindings(ids)
                self.grid.binding_points = None
                self.bind_mode.setChecked(False)
                self.details.clear()
                self.changed()
                self.status.setText(f"Удалено привязок: {len(ids)}. Для отмены нажмите Ctrl+Z.")

    def select_bindings(self):
        if self.grid.binding_labels:
            self.select_binding_points(self.model.template_bindings())

    def select_binding_points(self, points):
        rows, cols = zip(*points)
        self.bind_mode.setChecked(False)
        self.grid.focus_cell(min(rows), min(cols))
        self.grid.end = (max(rows), max(cols))
        self.grid.binding_points = set(points)
        self.grid.viewport().update()
        self.grid.setFocus()

    def move_bindings(self, dr, dc):
        if self.grid.binding_labels is None or self.worker:
            return
        try:
            points = self.model.move_bindings(self.grid.selection(), dr, dc, self.grid.binding_points)
        except ValueError as error:
            self.status.setText(str(error))
            return
        self.changed()
        self.select_binding_points(points)
        self.status.setText(f"Перенесено ячеек с привязками: {len(points)}. Проверьте результат перед сохранением.")

    def cell_selected(self, row, col):
        self.show_value(row, col)
        if self.bind_mode.isChecked():
            self.bind_mode.setChecked(False)
            category, existing = getattr(self, "pending", ("", None))
            self.pending = ("", None)
            if callable(existing):
                existing((row, col))
                return
            if category and not existing and self.selected_key:
                choices = self.model.day.get("choices", {}).get(self.selected_key, {})
                if choices.get(category, "") is None:
                    self.reassign((row, col), category)
                    return
            if not category and not existing:
                self.configure_cell()
            else:
                self.edit_rule((row, col), existing, category)
            return
        owners = self.model.preview.owners.get(address(row, col), [])
        self.grid.highlights.clear()
        keys = {entry[0] for entry in owners}
        self.selected_key = next(iter(keys)) if len(keys) == 1 else None
        self.enable_actions()
        lines = [f"{self.model.supplies[key]['name']} · {category} {qty}" for key, category, qty, _ in owners]
        if not lines:
            lines = [describe(r) for r in self.model.rules if self.model.target(r) == address(row, col)]
        shift = self.model.marked_shift(row, col)
        if shift:
            lines.insert(0, f"{address(row, col)} · {shift}")
        self.details.setText("\n".join(lines))
        self.details.setToolTip(self.details.text())
        for key, card in self.cards.items():
            card.setChecked(any(owner[0] == key for owner in owners))

    def edit_value(self):
        if not self.formula.isModified() or not self.model:
            return
        name = self.cell_name.text()
        self.model.manual[name] = parse_input(self.formula.text())
        self.model.decisions.pop(name, None)
        self.changed()

    def choose_color(self):
        point = self.grid.start
        palette = FillPalette(self, self.model.color_at(point))
        if palette.exec():
            self.model.set_color(point, palette.color)
            self.changed()

    def configure_shifts(self):
        model = self.model
        rect = self.grid.selection()

        def region(bounds):
            start = address(*bounds[:2])
            end = address(bounds[2]-1, bounds[3]-1)
            return start if start == end else f"{start}:{end}"

        dialog = Form("Смены и области", self, "Назначить")
        dialog.form.addRow("Шаблон", label(model.layout))
        dialog.form.addRow("Выделено", label(region(rect)))
        selected = model.shift_at(*self.grid.start) or self.shift.currentText()
        shift = dialog.combo("Смена", model.shifts, selected, True)
        shift.lineEdit().setPlaceholderText("Введите название новой смены")
        shift.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        dialog.form.addRow(label("Выберите смену или введите новую. «Назначить» отметит выделение "
                                 "и добавит смену в список.", "muted"))
        add = button("Добавить без области")
        add.clicked.connect(lambda: dialog.done(2))
        dialog.form.addRow(add)
        areas = QListWidget()
        areas.setFixedHeight(4 * t.ROW_HEIGHT)
        for area in model.shift_config["areas"]:
            areas.addItem(f"{region(area)} · {area[4]}")
        if areas.count():
            dialog.form.addRow("Разметка", areas)
            clear = button("Снять отметку с выделения")
            clear.clicked.connect(lambda: dialog.done(3))
            dialog.form.addRow(clear)
        dialog.run()
        action = dialog.result()
        if not action:
            return
        name = ""
        previous = deepcopy(model.shift_config)
        try:
            if action != 3:
                name = model.add_shift(shift.currentText())
            if action == 1:
                changes = [address(*point) for rule, point in model.area_rules(rect) if rule["shift"] != name]
                if changes and QMessageBox.question(
                        self, "Изменение привязок",
                        f"Перенести привязки в смену «{name}»?\n" + ", ".join(changes),
                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                    model.shift_config.update(previous)
                    return
            if action != 2:
                model.mark_shift(rect, name)
        except ValueError as error:
            model.shift_config.update(previous)
            self.status.setText(str(error))
            return
        self.changed()
        self.cell_selected(*self.grid.start)
        if action == 2:
            self.status.setText(f"Смена «{name}» доступна в списке смен.")
        else:
            self.status.setText(f"{region(rect)} · {name or 'Разметка снята, привязки сохранены'}")

    def merge_cells(self, merge):
        rect = self.grid.selection()
        model = self.model
        overlapping = [m for m in model.merges if intersects(m, rect)]
        if merge:
            if rect[2]-rect[0] == rect[3]-rect[1] == 1:
                self.status.setText("Выделите несколько ячеек мышью.")
                return
            if any(m[0] < rect[0] or m[1] < rect[1] or m[2] > rect[2] or m[3] > rect[3] for m in overlapping):
                self.status.setText("Сначала разделите пересекающиеся объединения.")
                return
            if rect in overlapping:
                return
        elif not overlapping:
            return
        model.edit_merge(rect, overlapping, merge)
        self.grid.start = self.grid.end = tuple(rect[:2])
        self.changed()

    def toggle_binding(self):
        self.pending = ("", None)
        self.status.setText("Нажмите на ячейку для настройки привязки." if self.bind_mode.isChecked() else "")
        if self.bind_mode.isChecked() and not self.categories:
            self.run("Загрузка категорий Trigu…", partial(TriguClient().list_active_supplies, include_categories=True),
                     self.catalog_loaded)

    def catalog_loaded(self, supplies):
        self.remember_catalog(supplies)
        self.status.setText("Нажмите на ячейку для настройки привязки.")

    def configure_cell(self):
        self.bind_mode.setChecked(False)
        self.pending = ("", None)
        point = self.grid.start
        existing = next((r for r in self.model.rules if self.model.target(r) == address(*point)), None)
        self.edit_rule(point, existing, standalone=True)

    def reassign(self, point, category):
        key = self.selected_key
        supply = self.model.supplies[key]
        marked = self.model.marked_shift(*point)
        if marked and marked != supply["shift"]:
            self.status.setText(f"Ячейка отмечена для смены «{marked}». Проверьте смену поставки.")
            return
        name = address(*point)
        rules = [r for r in self.model.matching_rules(supply, category)
                 if not r["total"] and r["shift"] == supply["shift"] and self.model.target(r) == name]
        dialog = Form(f"Привязать · {name}", self)
        dialog.form.addRow("Поставка", label(supply["name"]))
        dialog.form.addRow("Категория", label(category))
        options = [describe(r) for r in rules] or ["Только эта поставка"]
        scope = dialog.combo("Назначение", options + ["Настроить правило для всех поставок"])
        if not dialog.run():
            return
        if scope.currentIndex() == len(options):
            self.edit_rule(point, category=category)
            return
        if rules:
            binding = deepcopy(rules[scope.currentIndex()])
        else:
            binding = self.model.bind(*point, id=uuid4().hex, market=supply["market"], shop=supply["shop"],
                                      category=category, shift=supply["shift"], kind="Обычные",
                                      total=False, keyword="", label="")
        if self.model.target(binding) != name:
            self.status.setText("Проверьте строку магазина и выберите другую ячейку.")
            return
        self.model.day["choices"][key][category] = binding
        self.changed()
        self.highlight()

    def edit_rule(self, point, existing=None, category="", standalone=False):
        dialog = RuleDialog(self, point, existing, standalone, category)
        if category and not existing and self.selected_key:
            supply = self.model.supplies[self.selected_key]
            dialog.keyword.setText(mug_exception(category, supply["name"]))
        if not dialog.run():
            return
        rule = dialog.rule
        existing = dialog.existing
        rules = self.model.rules
        if self.model.target(rule) != address(*point):
            self.status.setText("Не удалось однозначно определить строку магазина. Проверьте название.")
            return
        if rule["total"] and str(self.model.raw(address(*point))).startswith("="):
            self.status.setText("Выберите входную ячейку итога. Эта ячейка содержит формулу.")
            return
        def same_scope(left, right):
            keys = ("market", "shop", "shift", "total")
            if keyword_map(left["keyword"]).keys() != keyword_map(right["keyword"]).keys():
                return False
            return all(normalize(left[k]) == normalize(right[k]) for k in keys) and (
                not left["total"] or (left["kind"] == right["kind"] and self.model.target(left) == self.model.target(right))
            )

        selected = set(map(normalize, rule_categories(rule)))
        retained = []
        conflicts = []
        for previous in rules:
            if previous == existing:
                continue
            names = rule_categories(previous)
            overlap = [c for c in names if normalize(c) in selected] if same_scope(previous, rule) else []
            if not overlap:
                retained.append(previous)
                continue
            conflicts.append(f"{self.model.target(previous)} · {', '.join(overlap)}")
            remaining = [c for c in names if c not in overlap]
            if remaining:
                retained.append(with_categories(previous, remaining))
        if conflicts:
            message = "Заменить привязки для этих категорий?\n" + "\n".join(conflicts)
            if QMessageBox.question(self, "Привязка", message) != QMessageBox.Yes:
                return
        rules[:] = [*retained, rule]
        if category and self.selected_key and not existing and not rule["total"]:
            choices = self.model.day.get("choices", {}).get(self.selected_key, {})
            for name in list(choices):
                if normalize(name) in selected and choices[name] is None:
                    choices.pop(name)
        if rule["shop"]:
            self.shops.add(rule["shop"])
        self.categories.update(rule_categories(rule))
        self.model.set_color(point, dialog.color, rule)
        self.changed()
        self.offer_shift_copies(rule, previous=existing)

    def offer_shift_copies(self, source, explicit=False, previous=None):
        updates = list(self.model.shift_updates(source, previous))
        updating = {clone["shift"] for _, clone, _ in updates}
        candidates = [r for r in self.model.missing_shift_rules(source) if r["shift"] not in updating]
        if not candidates and not updates:
            if explicit:
                self.status.setText("Нет недостающих привязок или изменений для переноса.")
            return
        origin = self.model.target(source)
        color = self.model.color_at(coordinates(origin)) if origin else ""
        dialog = Form("Другие смены", self, "Применить")
        dialog.form.addRow(origin or source["shift"], label(describe(source)))
        actions = []
        for peers, clone, destination in updates:
            title = f"Обновить {destination}"
            if len(peers) > 1:
                title += f" · объединить правил: {len(peers)}"
            choice = dialog.combo(clone["shift"], [title, "Пропустить"])
            old = "\n".join(describe(r) for r in peers)
            old_color = self.model.color_at(coordinates(destination))
            if old_color != color:
                old += f"\nАвтозаливка {old_color or 'нет'} → {color or 'нет'}"
            dialog.form.addRow(label(old, "muted"))
            actions.append((choice, peers, clone, destination))
        rows = []
        for candidate in candidates:
            try:
                clone, destination = self.model.shift_copy(candidate)
            except ValueError as error:
                clone = None
                destination = str(error)
            options = (["Назначить " + destination] if clone else []) + ["Выбрать на листе", "Пропустить"]
            choice = dialog.combo(candidate["shift"], options)
            dialog.form.addRow(label(", ".join(rule_categories(candidate)), "muted"))
            if not clone:
                dialog.form.addRow(label(destination, "muted"))
            rows.append((choice, candidate, clone))
        if not dialog.run():
            return
        for choice, peers, clone, destination in actions:
            if choice.currentIndex() == 0:
                self.model.rules[:] = [r for r in self.model.rules if r not in peers]
                self.model.rules.append(clone)
                point = coordinates(destination)
                if self.model.color_at(point) != color:
                    self.model.set_color(point, color, clone)
                self.changed()
        manual = []
        for choice, candidate, clone in rows:
            if choice.currentText() == "Выбрать на листе":
                manual.append(candidate)
            elif choice.currentText() != "Пропустить":
                self.add_shift_copy(clone, color)
        if manual:
            self.pick_shift_cell(manual, color)

    def add_shift_copy(self, clone, color):
        point = coordinates(self.model.target(clone))
        self.model.rules.append(clone)
        if color and not self.model.color_at(point):
            self.model.set_color(point, color, clone)
        self.changed()

    def pick_shift_cell(self, remaining, color, error=""):
        candidate = remaining[0]
        self.pending = ("", partial(self.finish_shift_copy, remaining, color))
        self.bind_mode.setChecked(True)
        self.status.setText(f"{error} {candidate['shift']} · выберите ячейку для {', '.join(rule_categories(candidate))}. "
                            "Для отмены нажмите «Привязка».".strip())

    def finish_shift_copy(self, remaining, color, point):
        try:
            clone, destination = self.model.shift_copy(remaining[0], point)
        except ValueError as error:
            self.pick_shift_cell(remaining, color, str(error))
            return
        self.add_shift_copy(clone, color)
        if len(remaining) > 1:
            self.pick_shift_cell(remaining[1:], color)
        else:
            self.status.setText(f"{clone['shift']} → {destination}. Привязка добавлена в черновик.")

    def list_rules(self):
        dialog = Form(f"Правила · {self.model.layout}", self, "Изменить")
        items = QListWidget()
        for rule in self.model.rules:
            items.addItem(f"{self.model.target(rule) or 'Проверить'} · {describe(rule)}")
        items.setCurrentRow(0)
        dialog.form.addRow(items)
        remove = button("Удалить")
        remove.clicked.connect(lambda: dialog.done(2))
        dialog.form.addRow(remove)
        move = button("Выбрать другую ячейку")
        move.clicked.connect(lambda: dialog.done(3))
        dialog.form.addRow(move)
        copy = button("Другие смены")
        copy.clicked.connect(lambda: dialog.done(4))
        dialog.form.addRow(copy)
        dialog.run()
        if items.currentRow() < 0:
            return
        rule = self.model.rules[items.currentRow()]
        if dialog.result() == 4:
            self.offer_shift_copies(rule, explicit=True)
        elif dialog.result() == 2:
            self.model.rules.remove(rule)
            self.changed()
        elif dialog.result() == 3:
            self.pending = (rule["category"], rule)
            self.bind_mode.setChecked(True)
            self.status.setText("Выберите новую ячейку.")
        elif dialog.result() == QDialog.DialogCode.Accepted:
            target = self.model.target(rule)
            if target:
                self.grid.focus_cell(*coordinates(target))
                self.edit_rule(coordinates(target), rule)
            else:
                self.pending = (rule["category"], rule)
                self.bind_mode.setChecked(True)
                self.status.setText("Структура изменилась. Выберите новое место для привязки.")
