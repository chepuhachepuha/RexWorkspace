"""Shop and category rows for the Directions tab."""

from dataclasses import replace
from uuid import uuid4

from PySide6.QtCore import QEvent, QSize, Qt, Signal, QSignalBlocker
from PySide6.QtGui import QColor, QFont, QFontMetrics
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QFormLayout, QHBoxLayout, QHeaderView,
    QInputDialog, QLineEdit, QMenu, QMessageBox, QSizePolicy, QTreeWidget,
    QStyle, QStyledItemDelegate, QStyleOptionComboBox, QStyleOptionViewItem, QStylePainter,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from . import design_tokens as t
from .articles.gui.dialogs.load_supplies_dialog import _CategoryFilterCombo
from .directions import (
    Direction, PRINT_LAYOUT_FOLDER, PROCESSING_STAGES, condition_values,
    ready_relative_path, sheet_relative_path, shop_identity,
)
from .theme import ElidedComboBox, SearchField, button, equip_icon, inset, label


def _shop_title(pair):
    market, name = pair
    return f"{'Ozon' if market == 'OZON' else market} · {name}"


def _single(rule, pair):
    return replace(rule, key=uuid4().hex, name=_shop_title(pair), shop_pairs=(pair,))


class _ShopLabel(QStyledItemDelegate):
    """Keep native checkboxes and tree branches, with the market above the shop."""

    def paint(self, painter, option, index):
        pair = index.data(Qt.ItemDataRole.UserRole)
        if not pair:
            return super().paint(painter, option, index)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        style = opt.widget.style()
        rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, opt.widget)
        opt.text = ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        painter.save()
        painter.setClipRect(rect)
        top = rect.center().y() - (t.TYPE_CAPTION[1] + t.TYPE_BODY[1]) // 2
        for text, size, color in (
            (index.data(Qt.ItemDataRole.UserRole + 1), t.TYPE_CAPTION, t.ACCENT),
            (pair[1], t.TYPE_BODY, t.TEXT),
        ):
            font = QFont(opt.font)
            font.setPixelSize(size[0])
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            painter.setPen(QColor(color))
            value = QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, rect.width())
            painter.drawText(rect.left(), top, rect.width(), size[1],
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, value)
            top += size[1]
        painter.restore()

    def editorEvent(self, event, model, option, index):
        if (event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton
                and model.hasChildren(index)):
            opt = QStyleOptionViewItem(option)
            self.initStyleOption(opt, index)
            text = opt.widget.style().subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, opt.widget)
            if text.contains(event.position().toPoint()):
                opt.widget.setExpanded(index, not opt.widget.isExpanded(index))
                return True
        return super().editorEvent(event, model, option, index)


class _Choice(ElidedComboBox):
    def __init__(self):
        super().__init__()
        self.setSizeAdjustPolicy(self.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def showPopup(self):
        width = max((self.fontMetrics().horizontalAdvance(self.itemText(i)) for i in range(self.count())), default=0)
        self.view().setMinimumWidth(width + 2 * t.SECTION_GAP)
        super().showPopup()

    def wheelEvent(self, event):
        event.ignore()  # Scrolling the list must not change a route.


class _StageChoice(_Choice):
    def paintEvent(self, event):
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        control = QStyle.ComplexControl.CC_ComboBox
        field = self.style().subControlRect(control, opt, QStyle.SubControl.SC_ComboBoxEditField, self)
        title = opt.currentText
        if self.fontMetrics().horizontalAdvance(title) <= field.width() - t.LABEL_GAP:
            return super().paintEvent(event)
        # Wrap the chain at the handoff so the type of layout stays visible.
        if " → " in title:
            title = title.replace(" → ", " →\n")
        elif title == PROCESSING_STAGES["mug"]:
            title = title.replace(" ", "\n")
        opt.currentText = ""
        painter = QStylePainter(self)
        painter.drawComplexControl(control, opt)
        font = self.font()
        font.setPixelSize(t.TYPE_CAPTION[0])
        painter.setFont(font)
        painter.setPen(QColor(t.TEXT))
        field.setTop(0)
        field.setHeight(self.height())
        field.adjust(t.BORDER, 0, 0, 0)
        painter.drawText(field, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, title)


def update_sheet_mode(combo, printing):
    """Expose direct sheet export only for routes ending in print layout."""
    with QSignalBlocker(combo):
        if printing and combo.count() == 2:
            combo.addItem(f"Подпапка {PRINT_LAYOUT_FOLDER}")
        elif not printing and combo.count() == 3:
            if combo.currentIndex() == 2:
                combo.setCurrentIndex(0)
            combo.removeItem(2)


class _Fields:
    """The same three controls are used by a row and by the batch dialog."""

    def __init__(self, rule, *, optional=False):
        self.stages = _StageChoice()
        self.stages.setAccessibleName(f"После Articles · {rule.name}")
        if optional:
            self.stages.addItem("По умолчанию", None)
        for stages in ((), ("resize",), ("print",), ("resize", "print"), ("mug",), ("resize", "mug")):
            title = " → ".join(PROCESSING_STAGES[key] for key in stages) or "Сразу в !READY"
            self.stages.addItem(title, stages)
            if stages == rule.processing_stages and rule.enabled:
                self.stages.setCurrentIndex(self.stages.count() - 1)
        self.folder = QLineEdit(ready_relative_path(rule.final_folder))
        self.folder.setAccessibleName(f"Папка в !READY · {rule.name}")
        self.mode = _Choice()
        self.mode.setAccessibleName(f"Сохранить как · {rule.name}")
        self.mode.addItems(["Папка поставки", "Отдельные файлы"])
        self.mode.setCurrentIndex(int(rule.loose_files))
        self.stages.currentIndexChanged.connect(self._update_options)
        self.mode.currentIndexChanged.connect(self._update_folder)
        self.folder.textChanged.connect(self._update_folder)
        self._update_options()
        if rule.direct_sheets:
            self.mode.setCurrentIndex(2)

    def _update_options(self):
        printing = "print" in (self.stages.currentData() or ())
        update_sheet_mode(self.mode, printing)
        self._update_folder()

    def _update_folder(self):
        sheets = self.mode.currentIndex() == 2
        hint = "Готовые" if self.stages.currentData() is None else "Путь в !READY"
        self.folder.setPlaceholderText("Например, Озон" if sheets else hint)
        value = self.folder.text().strip()
        if sheets and not value:
            self.folder.setToolTip(f"Введите папку. Например, для «Озон» листы попадут в !READY/Озон/{PRINT_LAYOUT_FOLDER}.")
            return
        path = sheet_relative_path(value) if sheets else ready_relative_path(value) or hint
        self.folder.setToolTip(f"!READY/{path}")

    def read(self, rule):
        stages = self.stages.currentData() or ()
        layout = next((key for key in stages if key != "resize"), "none")
        return replace(
            rule, resize="resize" in stages, layout=layout,
            final_folder=ready_relative_path(self.folder.text()),
            loose_files=self.mode.currentIndex() == 1,
            print_to_ready=self.mode.currentIndex() != 2 if layout == "print" else rule.print_to_ready,
        )


class _BatchDialog(QDialog):
    def __init__(self, table, pairs, grouping):
        super().__init__(table)
        self.setWindowTitle("Сгруппировать магазины" if grouping else "Общий маршрут")
        self.setMinimumWidth(t.FORM_WIDTH)
        self.table = table
        self.pairs = pairs
        layout = QVBoxLayout(self)
        inset(layout, t.DIALOG_INSET)
        layout.setSpacing(t.PANEL_INSET)
        layout.addWidget(label(f"Выбрано магазинов · {len(pairs)}", "sectionTitle"))
        layout.addWidget(label("Новые настройки заменят маршруты выбранных магазинов. "
                               "Правила для категорий сохранятся.", "muted"))
        form = QFormLayout()
        self.name = QLineEdit()
        if grouping:
            self.name.setPlaceholderText("Например, Мелочь")
            form.addRow("Название группы", self.name)
        existing = [table.rule_for(pair) for pair in pairs]
        self.rule = Direction(uuid4().hex, "Магазины", shop_pairs=pairs, final_folder="", print_to_ready=True)
        if all(r and r.enabled for r in existing) and len({
            (r.processing_stages, r.final_folder, r.loose_files, r.direct_sheets) for r in existing
        }) == 1:
            self.rule = replace(existing[0], key=self.rule.key, shop_pairs=pairs)
        self.fields = _Fields(self.rule)
        form.addRow("После Articles", self.fields.stages)
        form.addRow("Папка в !READY", self.fields.folder)
        form.addRow("Сохранить как", self.fields.mode)
        layout.addLayout(form)
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = button("Отмена", "ghostButton")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        self.apply = button("Сгруппировать" if grouping else "Применить", "primaryButton")
        self.apply.clicked.connect(self.accept)
        actions.addWidget(self.apply)
        layout.addLayout(actions)
        self.grouping = grouping

    def accept(self):
        rule = self.fields.read(self.rule)
        if self.grouping:
            rule = replace(rule, name=self.name.text().strip())
        try:
            if not rule.name:
                raise ValueError("Введите название группы")
            rule.validate(self.table.board.settings.working_root)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, self.windowTitle(), str(error))
            return
        self.rule = rule
        super().accept()


class _Row:
    def __init__(self, table, rule, *, parent=None, inherited=False):
        self.table = table
        self.rule = rule
        if parent is not None:
            self.item = QTreeWidgetItem()
            parent.insertChild(max(0, parent.childCount() - 1), self.item)
        else:
            self.item = QTreeWidgetItem(table.tree)
        self.item.setSizeHint(0, QSize(0, t.FIELD_HEIGHT + 2 * t.ITEM_GAP))
        self.fields = _Fields(rule, optional=parent is None and len(rule.shop_pairs) == 1)
        self.category = None
        if parent is not None:
            self.category = _CategoryFilterCombo(empty_text="Выберите категории")
            self.category.setAccessibleName(f"Категории · {_shop_title(rule.shop_pairs[0])}")
            self.update_categories()
            self.category.selection_changed.connect(self._edit_categories)
            table.cell(self.item, 0, self.category)
        elif len(rule.shop_pairs) > 1:
            self.item.setText(0, f"{rule.name}  ·  {len(rule.shop_pairs)}")
            font = self.item.font(0)
            font.setBold(True)
            self.item.setFont(0, font)
            self.item.setToolTip(0, "\n".join(map(_shop_title, rule.shop_pairs)))
            for pair in rule.shop_pairs:
                child = QTreeWidgetItem(self.item)
                table.add_shop(child, pair)
                child.setText(1, "В группе")
                remove = equip_icon(button("", "compactButton"), "split",
                                    "Вынести из группы с тем же маршрутом", icon_only=True)
                remove.clicked.connect(lambda checked=False, pair=pair: table.detach(pair))
                table.cell(child, 4, remove)
        else:
            table.add_shop(self.item, rule.shop_pairs[0], inherited=inherited)
        table.cell(self.item, 1, self.fields.stages)
        table.cell(self.item, 2, self.fields.folder)
        table.cell(self.item, 3, self.fields.mode)
        self.more = equip_icon(button("", "compactButton"), "more", "Действия со строкой", icon_only=True)
        self.more.clicked.connect(self.menu)
        table.cell(self.item, 4, self.more)
        self.fields.stages.currentIndexChanged.connect(self._stage_changed)
        self.fields.folder.textChanged.connect(self._edit)
        self.fields.mode.currentIndexChanged.connect(self._edit)

    def update_categories(self):
        selected = condition_values(self.rule.category)
        choices = {c.casefold(): c for c in self.table.categories}
        choices.update({c.casefold(): c for c in selected})
        values = sorted(choices.values(), key=str.casefold)
        with QSignalBlocker(self.category):
            self.category.set_categories(values)
            for value in selected:
                self.category.set_category_checked(value)
        self._category_title()

    def _category_title(self):
        self.category.lineEdit().setText(", ".join(self.category.checked_values()) or "Выберите категории")
        self.category.lineEdit().setCursorPosition(0)

    def _edit_categories(self):
        self._category_title()
        values = tuple(self.category.checked_values())
        title = _shop_title(self.rule.shop_pairs[0])
        self.rule = replace(self.rule, category=values, name=f"{title} · {', '.join(values) or 'Категории'}")
        self._edit()

    def _stage_changed(self):
        if self.fields.stages.currentData() is None:
            self.table.reset_row(self)
        else:
            self._edit()

    def _edit(self):
        if self.fields.stages.currentData() is None:
            with QSignalBlocker(self.fields.stages):
                self.fields.stages.setCurrentIndex(1)
            self.fields._update_folder()
        self.rule = replace(self.fields.read(self.rule), enabled=True)
        if self.category:
            self.table.category_rules[self.rule.key] = self.rule
        else:
            self.table.shop_rules[self.rule.key] = self.rule
            if len(self.rule.shop_pairs) == 1:
                self.table.inherited.discard(shop_identity(self.rule.shop_pairs[0]))
                self.table._label_shop(self.item)
        self.table.board.update_actions()

    def menu(self):
        menu = QMenu(self.table)
        if self.category:
            menu.addAction("Добавить категорию вручную", self.add_category_value)
            menu.addAction("Удалить строку", lambda: self.table.remove_category(self))
        elif len(self.rule.shop_pairs) > 1:
            menu.addAction("Переименовать", self.rename)
            menu.addAction("Разгруппировать", lambda: self.table.ungroup(self.rule))
        else:
            menu.addAction("Добавить путь для категории", lambda: self.table.new_category(self.rule.shop_pairs[0]))
            menu.addAction("Сбросить маршрут", lambda: self.table.reset_row(self)).setEnabled(
                self.rule.key in self.table.shop_rules)
        menu.exec(self.more.mapToGlobal(self.more.rect().bottomLeft()))
        menu.deleteLater()

    def add_category_value(self):
        value, ok = QInputDialog.getText(self.table, "Новая категория", "Название категории Trigu")
        if ok and value.strip():
            self.table.categories.add(value.strip())
            self.update_categories()
            self.category.set_category_checked(value.strip())

    def rename(self):
        name, ok = QInputDialog.getText(self.table, "Название группы", "Название", text=self.rule.name)
        if ok and name.strip():
            self.rule = replace(self.rule, name=name.strip())
            self._edit()
            self.item.setText(0, f"{self.rule.name}  ·  {len(self.rule.shop_pairs)}")


class RouteTable(QWidget):
    refresh_requested = Signal()

    def __init__(self, board):
        super().__init__(board)
        self.board = board
        self.shop_rules = {}
        self.category_rules = {}
        self.category_rows = {}
        self.inherited = set()
        self.message = ""
        self.catalog = {}
        self.active_pairs = set()
        self.hidden_shops = set()
        self.categories = set()
        self.shop_items = {}
        self.rows = []
        self.needs_build = True
        layout = QVBoxLayout(self)
        inset(layout, t.NONE)
        layout.setSpacing(t.ITEM_GAP)
        filters = QHBoxLayout()
        filters.setSpacing(t.ACTION_GAP)
        self.search = SearchField("Магазин, группа или категория")
        self.market = _Choice()
        self.market.setFixedWidth(t.FILTER_WIDTH)
        self.market.setAccessibleName("Площадка")
        self.market.addItem("Обе площадки", "")
        self.market.addItem("Ozon", "OZON")
        self.market.addItem("WB", "WB")
        self.scope = _Choice()
        self.scope.setFixedWidth(t.SEARCH_WIDTH)
        self.scope.setAccessibleName("Показывать магазины")
        for name in ("Все магазины", "Без маршрута", "В группах", "Скрыты в загрузке", "Из истории",
                     "Активные без скрытых"):
            self.scope.addItem(name)
        self.refresh = equip_icon(button("", "compactButton"), "retry", "Обновить из Trigu", icon_only=True)
        self.refresh.clicked.connect(self.refresh_requested)
        filters.addWidget(self.search, 1)
        filters.addWidget(self.market)
        filters.addWidget(self.scope)
        filters.addWidget(self.refresh)
        layout.addLayout(filters)
        actions = QHBoxLayout()
        actions.setSpacing(t.ACTION_GAP)
        self.select_all = QCheckBox("Выбрать видимые")
        self.select_all.clicked.connect(self._check_visible)
        actions.addWidget(self.select_all)
        self.count = label("", "muted")
        actions.addWidget(self.count, 1)
        self.clear = button("Снять выбор", "ghostButton")
        self.clear.clicked.connect(lambda: self._check_items(self.shop_items.values(), False))
        self.batch = button("Задать путь")
        self.batch.clicked.connect(lambda: self._batch(False))
        self.group = equip_icon(button("Сгруппировать"), "merge", "Сгруппировать отмеченные магазины")
        self.group.clicked.connect(lambda: self._batch(True))
        self.join = button("В группу")
        self.join.clicked.connect(self.join_menu)
        for control in (self.clear, self.batch, self.group, self.join):
            actions.addWidget(control)
        layout.addLayout(actions)

        self.tree = QTreeWidget()
        self.tree.setObjectName("routeTable")
        self.tree.setItemDelegateForColumn(0, _ShopLabel(self.tree))
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setAccessibleName("Направления Trigu")
        self.tree.setHeaderLabels(["Магазин Trigu", "После Articles", "Папка в !READY", "Сохранить как", ""])
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.tree.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.tree.setAlternatingRowColors(True)
        self.tree.setIndentation(t.NAV_ICON_SIZE)
        self.tree.header().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self._shop_width = t.ROUTE_COLUMNS[0]
        self.tree.setColumnWidth(0, self._shop_width)
        self.tree.header().setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.tree.setColumnWidth(4, t.ICON_TARGET + 2 * t.LABEL_GAP)
        self.tree.itemChanged.connect(self._update_selection)
        self.tree.itemExpanded.connect(self._update_selection)
        self.tree.itemCollapsed.connect(self._update_selection)
        layout.addWidget(self.tree, 1)
        self.status = label("", "muted")
        layout.addWidget(self.status)
        self.search.textChanged.connect(self.filter_rows)
        self.market.currentIndexChanged.connect(self.filter_rows)
        self.scope.currentIndexChanged.connect(self.filter_rows)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Keep a manually resized shop column intact.
        if self.tree.columnWidth(0) == self._shop_width:
            columns = t.ROUTE_COLUMNS_COMPACT if event.size().width() < t.COMPACT_BREAKPOINT else t.ROUTE_COLUMNS
            self._shop_width = columns[0]
            self.tree.setColumnWidth(0, self._shop_width)

    def cell(self, item, column, widget):
        container = QWidget()
        box = QHBoxLayout(container)
        inset(box, t.LABEL_GAP)
        box.addWidget(widget)
        self.tree.setItemWidget(item, column, container)

    def add_shop(self, item, pair, *, inherited=False):
        key = shop_identity(pair)
        self.shop_items[key] = item
        if inherited:
            self.inherited.add(key)
        item.setCheckState(0, Qt.CheckState.Unchecked)
        item.setSizeHint(0, QSize(0, t.FIELD_HEIGHT + 2 * t.ITEM_GAP))
        item.setData(0, Qt.ItemDataRole.UserRole, pair)
        self._label_shop(item)
        # A real child makes even a shop with no category paths expandable.
        action = QTreeWidgetItem(item)
        action.setFirstColumnSpanned(True)
        action.setSizeHint(0, QSize(0, t.ACTION_HEIGHT + 2 * t.LABEL_GAP))
        add = equip_icon(button("Путь для категории", "articlesInlineButton"), "add",
                         f"Добавить путь для категории · {_shop_title(pair)}")
        add.clicked.connect(lambda: self.new_category(pair))
        self.cell(action, 0, add)
        add.parentWidget().layout().addStretch()
        for rule in self.category_rules.values():
            if shop_identity(rule.shop_pairs[0]) == key:
                self.category_rows[rule.key] = _Row(self, rule, parent=item)

    def _label_shop(self, item):
        pair = item.data(0, Qt.ItemDataRole.UserRole)
        market, shop = shop_identity(pair)
        parts = ["Ozon" if market == "OZON" else market]
        count = sum(shop_identity(rule.shop_pairs[0]) == (market, shop) for rule in self.category_rules.values())
        if count:
            parts.append(f"Категории · {count}")
        if (market, shop) in self.inherited:
            parts.append("из общего правила")
        if shop in self.hidden_shops:
            parts.append("скрыт")
        if (market, shop) not in self.active_pairs:
            parts.append("история")
        subtitle = " · ".join(parts)
        item.setData(0, Qt.ItemDataRole.UserRole + 1, subtitle)
        title = f"{subtitle} · {pair[1]}"
        item.setText(0, title)
        item.setToolTip(0, title)

    def set_catalog(self, pairs, active, categories, hidden, *, reset=False, message=""):
        if reset:
            self.catalog.clear()
            self.categories.clear()
            self.needs_build = True
        self.message = message
        self.active_pairs = {shop_identity(pair) for pair in active}
        self.hidden_shops = {name.casefold() for name in hidden}
        self.catalog.update({shop_identity(pair): pair for pair in pairs})
        self.catalog.update({shop_identity(pair): pair for pair in active})
        self.categories.update(filter(None, categories))
        if self.isVisible():
            if self.needs_build:
                self.rebuild(clear_checks=True)
            else:
                self._sync_catalog()

    def _sync_catalog(self):
        # Preserve the live fields, focus and checks during Trigu's incremental refresh.
        with QSignalBlocker(self.tree):
            for row in self.category_rows.values():
                row.update_categories()
            for item in self.shop_items.values():
                self._label_shop(item)
            for key in sorted(self.catalog.keys() - self.shop_items.keys()):
                self._add_single(self.catalog[key])
        self.filter_rows()

    def showEvent(self, event):
        super().showEvent(event)
        if self.needs_build:
            self.rebuild()
        else:
            self._sync_catalog()

    def rule_for(self, pair):
        identity = shop_identity(pair)
        return next((rule for rule in self.shop_rules.values()
                     if identity in map(shop_identity, rule.shop_pairs)), None)

    def _add_single(self, pair):
        rule = self.rule_for(pair)
        inherited = False
        if not rule:
            market, shop = pair
            base = next((line.rule for line in self.board.lines if not condition_values(line.rule.category)
                         and line.rule.matches("", shop, market)), None)
            if base:
                inherited = True
                rule = Direction(uuid4().hex, _shop_title(pair), shop_pairs=(pair,), resize=base.resize,
                                 layout=base.layout, final_folder=base.final_folder_for(shop, market),
                                 print_to_ready=base.print_to_ready, loose_files=base.loose_files)
            else:
                rule = Direction(uuid4().hex, _shop_title(pair), shop_pairs=(pair,), enabled=False,
                                 final_folder="", print_to_ready=True)
        self.rows.append(_Row(self, rule, inherited=inherited))

    def rebuild(self, *, clear_checks=False):
        if not self.isVisible():
            self.needs_build = True
            return
        self.needs_build = False
        scroll = self.tree.verticalScrollBar().value()
        selected = set() if clear_checks else set(self.selected_keys())
        expanded = {row.rule.key for row in self.rows if row.item.isExpanded()}
        open_shops = {key for key, item in self.shop_items.items() if item.isExpanded()}
        self.tree.setUpdatesEnabled(False)
        try:
            with QSignalBlocker(self.tree):
                self.shop_items.clear()
                self.category_rows.clear()
                self.inherited.clear()
                self.rows.clear()
                self.tree.clear()
                stores = self.catalog.copy()
                for rule in self.category_rules.values():
                    pair = rule.shop_pairs[0]
                    stores[shop_identity(pair)] = pair
                for rule in self.shop_rules.values():
                    stores.update({shop_identity(pair): pair for pair in rule.shop_pairs})
                    if len(rule.shop_pairs) > 1:
                        row = _Row(self, rule)
                        self.rows.append(row)
                        row.item.setExpanded(rule.key in expanded)
                for key in sorted(stores.keys() - self.shop_items.keys()):
                    self._add_single(stores[key])
                for key in open_shops & self.shop_items.keys():
                    self.shop_items[key].setExpanded(True)
                for key in selected & self.shop_items.keys():
                    self.shop_items[key].setCheckState(0, Qt.CheckState.Checked)
            self.filter_rows()
            self.tree.verticalScrollBar().setValue(scroll)
        finally:
            self.tree.setUpdatesEnabled(True)

    def filter_rows(self):
        market = self.market.currentData()
        query = self.search.text().strip().casefold()
        scope = self.scope.currentIndex()
        with QSignalBlocker(self.tree):
            for row in self.rows:
                group = len(row.rule.shop_pairs) > 1
                visible = False
                for pair in row.rule.shop_pairs:
                    key = shop_identity(pair)
                    item = self.shop_items[key]
                    by_category = query and any(
                        shop_identity(rule.shop_pairs[0]) == key
                        and any(query in cat.casefold() for cat in condition_values(rule.category))
                        for rule in self.category_rules.values()
                    )
                    match = (not market or market == key[0]) and (
                        query in key[1] or by_category or (group and query in row.rule.name.casefold())
                    ) and (True, not row.rule.enabled, group, key[1] in self.hidden_shops,
                           key not in self.active_pairs, key in self.active_pairs and key[1] not in self.hidden_shops)[scope]
                    item.setHidden(not match)
                    if match and by_category:
                        item.setExpanded(True)
                    visible |= bool(match)
                row.item.setHidden(not visible)
                if group and visible and (query or market or scope):
                    row.item.setExpanded(True)
        self._update_selection()

    def selected_keys(self):
        return [key for key, item in self.shop_items.items() if item.checkState(0) == Qt.CheckState.Checked]

    def _visible_items(self):
        return [i for i in self.shop_items.values() if not i.isHidden() and
                (i.parent() is None or i.parent().isExpanded())]

    def _check_items(self, items, checked):
        with QSignalBlocker(self.tree):
            for item in items:
                item.setCheckState(0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self._update_selection()

    def _check_visible(self, checked):
        self._check_items(self._visible_items(), checked)

    def _update_selection(self):
        n = len(self.selected_keys())
        visible = self._visible_items()
        checked = sum(i.checkState(0) == Qt.CheckState.Checked for i in visible)
        self.select_all.setEnabled(bool(visible))
        self.select_all.setCheckState(Qt.CheckState.Unchecked if not checked else (
            Qt.CheckState.Checked if checked == len(visible) else Qt.CheckState.PartiallyChecked))
        self.count.setText(f"Выбрано {n} из {len(self.shop_items)}" if n else
                           f"Магазинов · {len(self.shop_items)}")
        self.clear.setVisible(n > 0)
        self.batch.setEnabled(n > 0)
        self.group.setEnabled(n >= 2)
        self.join.setVisible(n > 0 and any(len(r.shop_pairs) > 1 for r in self.shop_rules.values()))
        self.status.setText(self.message or ("Без подходящего правила → !READY/Готовые" if self.shop_items else
                            "В каталоге пока нет магазинов. Обновите Trigu или проверьте ключ во вкладке API."))

    def _replace_pairs(self, pairs, replacements, *, clear_checks=True):
        selected = set(map(shop_identity, pairs))
        for key, rule in list(self.shop_rules.items()):
            remaining = tuple(p for p in rule.shop_pairs if shop_identity(p) not in selected)
            if not remaining:
                del self.shop_rules[key]
            elif len(remaining) != len(rule.shop_pairs):
                name = rule.name if len(remaining) > 1 else _shop_title(remaining[0])
                self.shop_rules[key] = replace(rule, name=name, shop_pairs=remaining)
        for rule in replacements:
            self.shop_rules[rule.key] = rule
        self.rebuild(clear_checks=clear_checks)
        self.board.update_actions()

    def _batch(self, grouping):
        pairs = tuple(self.shop_items[k].data(0, Qt.ItemDataRole.UserRole) for k in self.selected_keys())
        dialog = _BatchDialog(self, pairs, grouping)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            rules = [dialog.rule] if grouping else [_single(dialog.rule, pair) for pair in pairs]
            self._replace_pairs(pairs, rules)
            if grouping:
                group = self.shop_items[shop_identity(pairs[0])].parent()
                group.setExpanded(True)
                self.tree.scrollToItem(group)
        dialog.deleteLater()

    def join_menu(self):
        menu = QMenu(self)
        for group in self.shop_rules.values():
            if len(group.shop_pairs) > 1:
                folder = sheet_relative_path(group.final_folder) if group.direct_sheets else group.final_folder
                menu.addAction(f"{group.name} → {folder}", lambda checked=False, rule=group: self.join_group(rule))
        menu.exec(self.join.mapToGlobal(self.join.rect().bottomLeft()))
        menu.deleteLater()

    def join_group(self, rule):
        keys = set(self.selected_keys()) - set(map(shop_identity, rule.shop_pairs))
        if keys:
            new = tuple(self.shop_items[key].data(0, Qt.ItemDataRole.UserRole) for key in sorted(keys))
            self._replace_pairs(new, [replace(rule, shop_pairs=rule.shop_pairs + new)])

    def detach(self, pair):
        self._replace_pairs((pair,), [_single(self.rule_for(pair), pair)])

    def ungroup(self, rule):
        self._replace_pairs(rule.shop_pairs, [_single(rule, pair) for pair in rule.shop_pairs])

    def reset_row(self, row):
        self._replace_pairs(row.rule.shop_pairs, [], clear_checks=False)

    def new_category(self, pair):
        key = shop_identity(pair)
        parent = self.shop_items[key]
        base = self.rule_for(pair)
        if not base:
            base = next(row.rule for row in self.rows if row.item is parent)
        rule = replace(_single(base, pair), enabled=True)
        self.category_rules[rule.key] = rule
        # Insert before the trailing add button without recreating any other editors.
        row = _Row(self, rule, parent=parent)
        self.category_rows[rule.key] = row
        self._label_shop(parent)
        parent.setExpanded(True)
        self.tree.scrollToItem(row.item)
        row.category.setFocus()
        self.board.update_actions()

    def remove_category(self, row):
        del self.category_rules[row.rule.key]
        del self.category_rows[row.rule.key]
        parent = row.item.parent()
        parent.removeChild(row.item)
        self._label_shop(parent)
        self.board.update_actions()

    def rules(self):
        return (*self.shop_rules.values(), *self.category_rules.values())

    def validate(self):
        assigned = set()
        for rule in self.rules():
            try:
                if rule.key in self.category_rules:
                    categories = condition_values(rule.category)
                    if not categories:
                        raise ValueError("Выберите хотя бы одну категорию или удалите пустую строку.")
                    for category in categories:
                        key = (shop_identity(rule.shop_pairs[0]), category.strip().casefold())
                        if key in assigned:
                            raise ValueError(f"У категории «{category}» уже есть путь в этом магазине.")
                        assigned.add(key)
                rule.validate(self.board.settings.working_root)
            except (ValueError, OSError) as error:
                self.board.common.setChecked(False)
                self.search.clear()
                self.market.setCurrentIndex(0)
                self.scope.setCurrentIndex(0)
                row = self.category_rows.get(rule.key) or next(r for r in self.rows if r.rule.key == rule.key)
                parent = row.item.parent()
                while parent:
                    parent.setExpanded(True)
                    parent = parent.parent()
                self.tree.scrollToItem(row.item)
                QMessageBox.warning(self, rule.name, str(error))
                (row.category if row.category and not rule.category else row.fields.folder).setFocus()
                return False
        return True
