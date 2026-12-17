"""Daily order workbook and Trigu assignment editor."""

import json
from copy import deepcopy
from functools import partial
from uuid import uuid4

from PySide6.QtCore import QDate, QEvent, QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QComboBox, QDateEdit, QDialog, QFileDialog, QFormLayout, QGridLayout, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QListWidget, QMessageBox, QPushButton, QScrollArea, QSizePolicy,
    QSplitter, QTabBar, QTabWidget, QVBoxLayout, QWidget,
)

from . import design_tokens as t
from .app_paths import APP_DIR
from .articles.core.logger import log_event
from .articles.core.trigu_api import load_category_order, load_known_shops, TriguClient
from .articles.core.store_manager import load_stores
from .articles.gui.dialogs.load_supplies_dialog import LoadSuppliesDialog
from .count_grid import SheetGrid
from .google_sheets import SheetsSettings, connection, spreadsheet_id_from, new_id
from .order_counts import (
    CountSheet, TEMPLATES, address, coordinates, normalize, intersects, load_supplies,
    parse_input, addition, possible_phrase,
)
from .theme import WrappedText, inset, set_ui
from .workspace_settings import _atomic_json_write


def button(title, name="secondaryButton"):
    widget = QPushButton(title)
    widget.setObjectName(name)
    role = {"primaryButton": "primary", "ghostButton": "ghost"}.get(name, "secondary")
    return set_ui(widget, role=role)


def label(title, name=""):
    widget = QLabel(title)
    widget.setObjectName(name)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    return widget


class SheetsSettingsDialog(QDialog):
    def __init__(self, settings: SheetsSettings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Google Sheets")
        self.settings = settings
        root = QVBoxLayout(self)
        inset(root, t.DIALOG_INSET)
        root.setSpacing(t.ITEM_GAP)
        form = QFormLayout()
        form.setSpacing(t.ITEM_GAP)
        self.spreadsheet = QLineEdit(settings.spreadsheet_id)
        self.credentials = QLineEdit(settings.credentials_path)
        self.credentials.setReadOnly(True)
        form.addRow("Ссылка или ID таблицы", self.spreadsheet)
        key_row = QHBoxLayout()
        key_row.setSpacing(t.ITEM_GAP)
        key_row.addWidget(self.credentials, 1)
        choose = button("Выбрать JSON")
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

    def _choose_credentials(self):
        path, _ = QFileDialog.getOpenFileName(self, "Файл сервисного аккаунта", "", "JSON (*.json)")
        if path:
            self.credentials.setText(path)

    def accept(self):
        try:
            settings = SheetsSettings(
                spreadsheet_id_from(self.spreadsheet.text()), self.settings.worksheet, self.credentials.text(),
            )
            if not settings.configured:
                raise ValueError("Выберите файл сервисного аккаунта.")
        except ValueError as error:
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


class RuleDialog(Form):
    def __init__(self, page, point, existing=None):
        super().__init__(f"Привязка · {address(*point)}", page)
        self.page = page
        self.point = point
        self.existing = existing
        current = page.model.supplies.get(page.selected_key, {})
        initial = existing or current
        self.mode = self.combo("Назначение", ["Магазин", "Итог"], "Итог" if initial.get("total") else "Магазин")
        self.market = self.combo("Площадка", ["", "WB", "OZON"], initial.get("market", "WB"), True)
        self.shop = self.combo("Магазин", sorted(page.shops, key=str.casefold), initial.get("shop", ""), True)
        categories = list(current.get("counts", {}))
        categories.extend(sorted(page.categories - set(categories), key=str.casefold))
        self.category = self.combo("Категория", categories, initial.get("category", next(iter(categories), "")), True)
        self.shift = self.combo("Смена", page.model.shifts, initial.get("shift", page.shift.currentText()))
        self.kind = self.combo("Тип", ["Обычные", "Сорт", "Допы", "Все"], initial.get("kind", "Обычные") or "Все")
        self.keyword = QLineEdit(initial.get("keyword", ""))
        self.keyword.setPlaceholderText("Например, Дети")
        self.form.addRow("Фраза в названии", self.keyword)
        self.caption = QLineEdit(initial.get("label", ""))
        self.caption.setPlaceholderText("Пусто — только количество")
        self.form.addRow("Подпись", self.caption)
        self.color = page.model.color_at(point)
        self.fill = button(self.color or "Без автозаливки")
        self.fill.setIcon(color_icon(self.color))
        self.fill.clicked.connect(self.choose_color)
        self.form.addRow("Цвет при заполнении", self.fill)
        self.mode.currentIndexChanged.connect(self.mode_changed)
        self.mode_changed()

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
        category = self.category.currentText().strip()
        if not category or (not total and not shop):
            QMessageBox.warning(self, "Привязка", "Выберите категорию и магазин для привязки.")
            return
        self.rule = self.page.model.bind(
            *self.point, id=self.existing["id"] if self.existing else uuid4().hex,
            shop=shop, category=category, total=total, shift=self.shift.currentText(),
            market="" if total else self.market.currentText().strip(),
            kind="" if self.kind.currentIndex() == 3 else self.kind.currentText(),
            keyword=self.keyword.text().strip(), label=self.caption.text().strip(),
        )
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
    fields = [rule["market"], rule["shop"] or "Итог", rule["category"], rule["shift"],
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
        self.tabs = []
        self.cards = {}
        self.card_signature = None
        self.history = []
        self.future = []
        self.operation = None
        self.root = QVBoxLayout(self)
        inset(self.root, t.PAGE_INSET)
        self.root.setSpacing(t.ITEM_GAP)
        header = self.row()
        header.addWidget(label("Подсчет", "pageTitle"))
        header.addStretch()
        self.new = self.command(header, "Новый день", self.new_day)
        self.add = self.command(header, "Добавить из Trigu", self.add_supplies)
        self.shift = QComboBox()
        self.shift.setAccessibleName("Смена новых поставок")
        header.addWidget(self.shift)
        self.reload = self.command(header, "Обновить", self.refresh)
        self.configure = self.command(header, "Google Sheets", self.configure_book)
        self.save = self.command(header, "Сохранить", self.save_book, "primaryButton")
        self.welcome = label("Подключите Google Sheets, чтобы открыть листы и настроить привязки.", "sectionTitle")
        self.welcome.setAlignment(Qt.AlignmentFlag.AlignCenter)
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
        controls = QHBoxLayout()
        self.change = self.command(controls, "Смена", self.change_shift)
        self.remove = self.command(controls, "Убрать", self.remove_supply)
        left.addLayout(controls)
        self.body.addWidget(side)
        area = QWidget()
        self.right = QVBoxLayout(area)
        inset(self.right, t.NONE)
        self.right.setSpacing(t.ITEM_GAP)
        tools = self.row(self.right)
        self.bind_mode = self.command(tools, "Привязка", self.toggle_binding)
        self.bind_mode.setCheckable(True)
        self.rules = self.command(tools, "Правила", self.list_rules)
        self.color_button = self.command(tools, "Цвет", self.choose_color)
        self.color_button.setToolTip("Цвет выбранной ячейки при заполнении")
        self.merge = self.command(tools, "Объединить", partial(self.merge_cells, True))
        self.split = self.command(tools, "Разделить", partial(self.merge_cells, False))
        tools.addStretch()
        self.zoom = QComboBox()
        self.zoom.addItems([f"{n}%" for n in (40, 50, 60, 75, 85, 100, 110, 125, 150, 175, 200)])
        self.zoom.setCurrentText("100%")
        self.zoom.setAccessibleName("Масштаб")
        tools.addWidget(self.zoom)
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
            control.setAccessibleName(title)
            control.setToolTip(f"{title} · Ctrl+{sequence}")
            set_ui(control, role="icon", density="icon")
            control.setFixedSize(t.ICON_TARGET, t.ICON_TARGET)
            shortcut = QShortcut(self)
            shortcut.setKeys([QKeySequence(prefix + sequence) for prefix in ("Ctrl+", "Meta+")])
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(action)
        self.grid = SheetGrid()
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
        self.welcome.setVisible(self.model is None)
        self.body.setVisible(self.model is not None)
        self.body.setEnabled(ready and self.model is not None)
        self.configure.setEnabled(ready)
        self.reload.setEnabled(ready and self.settings.configured)
        self.new.setEnabled(ready and bool(self.tabs))
        self.save.setEnabled(ready and self.dirty)
        active = bool(self.model and self.model.shifts)
        self.add.setEnabled(ready and active and not self.model.template)
        self.shift.setEnabled(self.add.isEnabled())
        self.rules.setEnabled(active)
        self.bind_mode.setEnabled(active)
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
                self.status.setText("Лист загружен.")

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
        template = dialog.combo("Шаблон", TEMPLATES)
        if not dialog.run():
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
        source = next((p["title"] for p in self.tabs if normalize(p["title"]) == template), None)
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
        return deepcopy((model.manual, model.merges, model.rules, model.supplies,
                         model.day.get("choices", {}), model.decisions, model.colors))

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
        (model.manual, model.merges, rules, supplies, model.day["choices"],
         model.decisions, colors) = deepcopy(self.checkpoint)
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
        preview = model.calculate()
        self.grid.highlights = {name for name, parts in preview.owners.items()
                                if any(key == self.selected_key for key, *_ in parts)}
        self.grid.viewport().update()
        self.supply_list()
        self.show_value(*self.grid.start)
        self.enable_actions()
        if preview.suggestions:
            self.status.setText("Возможна опечатка в названии. Нажмите «Разобрать» и подтвердите ячейку.")
        elif preview.issues:
            self.status.setText("Проверьте отмеченные поставки. Выберите поставку и нажмите «Разобрать».")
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
                     partial(load_supplies, dialog.selected_supplies, self.shift.currentText(), set(self.model.supplies)),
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
        for key, category in list(self.model.preview.suggestions):
            if key in supplies and not self.confirm_suggestion(key, category):
                break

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
            meta = label(f"{supply['shift']} · {qty} шт.", "muted")
            if key in self.model.preview.issues:
                meta.setText(meta.text() + " · Разобрать")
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
        if self.model.preview.issues:
            self.command(rows, "Разобрать", self.resolve)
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
            self.status.setText("Ячейки " + ", ".join(names) if names else "Выберите ячейку в режиме «Привязка».")
        self.grid.viewport().update()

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
        shift, ok = QInputDialog.getItem(self, "Смена", supply["name"], options,
                                         options.index(supply["shift"]), False)
        if ok:
            supply["shift"] = shift
            self.model.day.get("choices", {}).pop(self.selected_key, None)
            self.changed()
            self.highlight()

    def confirm_suggestion(self, key, category):
        self.choose_supply(key)
        title = self.model.supplies[key]["name"]
        rules = next(options for cat, options in self.model.preview.issues[key] if cat == category)
        near = self.model.preview.suggestions[key, category]
        found = possible_phrase(title, near[0]["keyword"])
        dialog = Form("Возможная опечатка", self, "Подтвердить")
        dialog.form.addRow("Поставка", label(title))
        dialog.form.addRow("Категория", label(category))
        dialog.form.addRow(label(f"В названии «{found}». Вы имели в виду «{near[0]['keyword']}»?"))
        options = []
        for rule in rules:
            target = self.model.target(rule) or "Проверить привязку"
            options.append(f"{rule['keyword'] or 'Общее правило'} → {target}")
        choice = dialog.combo("Назначение", options)
        if not dialog.run():
            self.status.setText("Поставка ждёт подтверждения. Нажмите «Разобрать».")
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
        category, rules = issues[key][0]
        if (key, category) in self.model.preview.suggestions:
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
        self.formula.setFocus()
        self.formula.selectAll()
        if text:
            self.formula.insert("" if text == "\b" else text)
            self.formula.setModified(True)

    def show_value(self, row, col):
        name = address(row, col)
        self.color_button.setIcon(color_icon(self.model.color_at((row, col))))
        self.cell_name.setText(name)
        value = self.model.preview.values.get(name, self.model.raw(name))
        self.formula.setText("" if value is None else str(value))
        self.formula.setModified(False)

    def cell_selected(self, row, col):
        self.show_value(row, col)
        if self.bind_mode.isChecked():
            self.bind_mode.setChecked(False)
            category, existing = getattr(self, "pending", ("", None))
            self.pending = ("", None)
            self.edit_rule((row, col), existing, category)
            return
        owners = self.model.preview.owners.get(address(row, col), [])
        self.grid.highlights.clear()
        self.selected_key = owners[0][0] if len(owners) == 1 else None
        self.enable_actions()
        lines = [f"{self.model.supplies[key]['name']} · {category} {qty}" for key, category, qty, _ in owners]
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
            for r in range(rect[0], rect[2]):
                for c in range(rect[1], rect[3]):
                    name = address(r, c)
                    if [r, c] != rect[:2] and model.preview.values.get(name, model.raw(name)) not in (None, ""):
                        self.status.setText(f"В {name} есть данные. Перенесите их перед объединением.")
                        return
        elif not overlapping:
            return
        model.merges = [m for m in model.merges if m not in overlapping]
        if merge:
            model.merges.append(rect)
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

    def edit_rule(self, point, existing=None, category=""):
        dialog = RuleDialog(self, point, existing)
        if category:
            dialog.category.setCurrentText(category)
        if not dialog.run():
            return
        rule = dialog.rule
        rules = self.model.rules
        if self.model.target(rule) != address(*point):
            self.status.setText("Не удалось однозначно определить строку магазина. Проверьте название.")
            return
        if rule["total"] and str(self.model.raw(address(*point))).startswith("="):
            self.status.setText("Выберите входную ячейку итога. Эта ячейка содержит формулу.")
            return
        def same_rule(left, right):
            keys = ("market", "shop", "category", "keyword", "shift", "total")
            return all(normalize(left[k]) == normalize(right[k]) for k in keys) and (
                not left["total"] or (left["kind"] == right["kind"] and self.model.target(left) == self.model.target(right))
            )

        previous = next((r for r in rules if r != existing and same_rule(r, rule)), None)
        if previous:
            if QMessageBox.question(self, "Привязка", f"Заменить привязку {self.model.target(previous)}?") != QMessageBox.Yes:
                return
            rules.remove(previous)
        if existing:
            rules.remove(existing)
        rules.append(rule)
        self.model.set_color(point, dialog.color, rule)
        if rule["offset"] is not None:
            copies = []
            for shift in self.model.shifts:
                if shift == rule["shift"]:
                    continue
                target = self.model.target(rule, shift)
                clone = dict(rule, shift=shift, id=uuid4().hex)
                if target and not any(same_rule(clone, r) for r in rules):
                    copies.append(dict(clone, col=coordinates(target)[1]))
            if copies:
                preview = "\n".join(f"{r['shift']} → {self.model.target(r)}" for r in copies)
                if QMessageBox.question(self, "Перенести на другие смены?", preview) == QMessageBox.Yes:
                    rules.extend(copies)
                    for clone in copies:
                        destination = coordinates(self.model.target(clone))
                        if dialog.color and not self.model.color_at(destination):
                            self.model.set_color(destination, dialog.color, clone)
        self.changed()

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
        dialog.run()
        if items.currentRow() < 0:
            return
        rule = self.model.rules[items.currentRow()]
        if dialog.result() == 2:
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
