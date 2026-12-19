"""Editor for the ordered rules in Settings → Directions."""

from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QMessageBox, QPushButton, QVBoxLayout, QWidget, QInputDialog,
)

from . import design_tokens as t
from .directions import (
    Direction, LAYOUT_OPTIONS, MANUAL_LOCAL_FOLDER, PRINT_LAYOUT_FOLDER, READY_FOLDER,
    ShopDestination, condition_values, ready_relative_path,
)
from .direction_nodes import DirectionCanvas, DirectionNode, show_selection
from .articles.gui.dialogs.load_supplies_dialog import _CategoryFilterCombo
from .theme import inset, scroll_content, set_ui
from .workflow import WorkflowStage
from .workflow_service import ROUTE_STAGE_LABELS


@dataclass
class ShopBranchNodes:
    store_node: DirectionNode
    path_node: DirectionNode
    markets: _CategoryFilterCombo
    shops: _CategoryFilterCombo
    path: QLineEdit


class DirectionDialog(QDialog):
    def __init__(self, rule, root, choices, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Направление")
        self.setMinimumWidth(t.ROUTE_CENTER_MINIMUM + t.PANEL_INSET * 2)
        self.root = root
        self.rule = rule
        layout = QVBoxLayout(self)
        inset(layout, t.DIALOG_INSET)
        layout.setSpacing(t.ITEM_GAP)
        header = QHBoxLayout()
        header.setSpacing(t.ACTION_GAP)
        self.name = QLineEdit(rule.name)
        self.name.setAccessibleName("Название направления")
        self.name.setPlaceholderText("Название направления")
        self.enabled = QCheckBox("Включено")
        self.enabled.setChecked(rule.enabled)
        header.addWidget(self.name, 1)
        header.addWidget(self.enabled)
        layout.addLayout(header)

        self.canvas = DirectionCanvas()
        self.graph = QGridLayout(self.canvas)
        inset(self.graph, t.ITEM_GAP)
        self.graph.setSpacing(t.LARGE_GAP)
        self.graph.setAlignment(Qt.AlignmentFlag.AlignTop)
        for column in range(4):
            self.graph.setColumnStretch(column, 1)
        layout.addWidget(scroll_content(self.canvas), 1)
        category_node = self._node("Категории", 0, 0)
        store_node = self._node("Магазины", 0, 1)
        self.sections_node = self._node("Разделы", 0, 2)
        final_node = self._node("Путь по умолчанию", 0, 3)
        self.canvas.connect_nodes(category_node, store_node)
        self.canvas.connect_nodes(store_node, self.sections_node)
        self.canvas.connect_nodes(self.sections_node, final_node)

        categories, self.shops_by_marketplace, platforms = choices
        category_options = (*categories, *condition_values(rule.category), *rule.except_categories)
        self.category = self._condition_field(
            category_node, "Включить", category_options, rule.category, "Любая категория",
            accessible_name="Категории", allow_add=True,
        )
        self.except_categories = self._condition_field(
            category_node, "Кроме", category_options, rule.except_categories, "Без исключений",
            accessible_name="Категории · Кроме", allow_add=True,
        )
        self.platform_options = (*platforms, *condition_values(rule.marketplace),
                                 *(market for branch in rule.shop_destinations for market in branch.marketplaces))
        self.marketplace = self._condition_field(
            store_node, "Площадка", self.platform_options, rule.marketplace, "Любая площадка", allow_add=True,
        )
        saved_shops = condition_values(rule.shop)
        self.shop = self._condition_field(
            store_node, "", (*self._shop_options(), *saved_shops), rule.shop, "Все магазины", accessible_name="Магазины",
        )
        self.resize_prints = QCheckBox("RexResizer")
        self.resize_prints.setChecked(rule.resize)
        self.sections_node.content.addWidget(self.resize_prints)
        self.layout_mode = QComboBox()
        self.layout_mode.setAccessibleName("Раскладка")
        for key, caption in LAYOUT_OPTIONS.items():
            self.layout_mode.addItem(caption, key)
        self.layout_mode.setCurrentIndex(max(0, self.layout_mode.findData(rule.layout)))
        self.sections_node.content.addWidget(self.layout_mode)
        self.manual_fields = []
        self.manual_inbox = self._manual_folder_field("Куда передать принты", rule.manual_inbox)
        self.manual_outbox = self._manual_folder_field("Где принять раскладку", rule.manual_outbox)
        final_row, self.final_folder = self._ready_path_field(rule.final_folder, "Финальная папка по умолчанию")
        self.default_markets = self._condition_field(
            final_node, "Площадка", (*self._branch_platform_options(), *rule.default_marketplaces),
            rule.default_marketplaces, "Площадки направления",
        )
        self.default_shops = self._condition_field(
            final_node, "Магазины", (*self._shop_options(self.default_markets.checked_values()), *rule.default_shops),
            rule.default_shops, "Магазины направления",
        )
        self.default_markets.selection_changed.connect(lambda: self._populate_checks(
            self.default_shops, self._shop_options(self.default_markets.checked_values()),
            self.default_shops.checked_values(),
        ))
        final_node.content.addWidget(final_row)
        self.shop_branches = []
        add_branch = set_ui(QPushButton("Добавить ветку"), role="secondary")
        add_branch.clicked.connect(lambda: self._add_shop_branch())
        final_node.content.addWidget(add_branch)
        self.ready_controls = (final_row, add_branch)
        self.local_path = QLabel(MANUAL_LOCAL_FOLDER)
        self.local_path.setWordWrap(True)
        final_node.content.addWidget(self.local_path)
        for branch in rule.shop_destinations:
            self._add_shop_branch(branch.shops, branch.final_folder, branch.marketplaces)
        self.marketplace.selection_changed.connect(self._refresh_shop_options)
        self.layout_mode.currentIndexChanged.connect(self._toggle_manual)
        self._toggle_manual()
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = set_ui(QPushButton("Отмена"), role="ghost")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        save = set_ui(QPushButton("Сохранить"), role="primary")
        save.setDefault(True)
        save.clicked.connect(self.accept)
        actions.addWidget(save)
        layout.addLayout(actions)
        screen = self.screen().availableGeometry()
        self.resize(min(t.COMPACT_BREAKPOINT, screen.width() - t.LARGE_GAP),
                    min(t.WINDOW_MINIMUM[1], screen.height() - t.LARGE_GAP))

    def _node(self, title, row, column):
        node = DirectionNode(title, self.canvas)
        self.graph.addWidget(node, row, column, Qt.AlignmentFlag.AlignTop)
        return node

    def _condition_field(self, node, title, options, value, placeholder, *, accessible_name=None, allow_add=False):
        caption = accessible_name or title
        combo = _CategoryFilterCombo(empty_text=placeholder)
        combo.setAccessibleName(caption)
        if title:
            label = QLabel(title)
            label.setBuddy(combo)
            node.content.addWidget(label)
        node.content.addWidget(combo)
        node.content.addWidget(show_selection(combo, f"Выбрано · {caption}"))
        self._populate_checks(combo, options, condition_values(value))
        if allow_add:
            add = set_ui(QPushButton("Добавить значение"), role="ghost")
            add.setAccessibleName(f"Добавить значение поля «{caption}»")
            add.clicked.connect(lambda: self._add_condition(combo, caption))
            node.content.addWidget(add)
        return combo

    @staticmethod
    def _populate_checks(combo, options, selected):
        with QSignalBlocker(combo):
            combo.set_categories(list({name.casefold(): name for name in options}.values()))
            for name in selected:
                combo.set_category_checked(name)
        combo.selection_changed.emit()

    def _shop_options(self, markets=()):
        platforms = {platform.casefold() for platform in (markets or self.marketplace.checked_values())}
        return sorted({
            shop
            for platform, shops in self.shops_by_marketplace.items()
            if not platforms or platform.casefold() in platforms
            for shop in shops
        }, key=str.casefold)

    def _refresh_shop_options(self):
        self._populate_checks(self.shop, self._shop_options(), self.shop.checked_values())
        self._populate_checks(self.default_markets, self._branch_platform_options(), self.default_markets.checked_values())
        for branch in self.shop_branches:
            self._populate_checks(branch.markets, self._branch_platform_options(), branch.markets.checked_values())

    def _branch_platform_options(self):
        return self.marketplace.checked_values() or self.platform_options

    @staticmethod
    def _ready_path_field(value, accessible_name):
        row = QWidget()
        layout = QHBoxLayout(row)
        inset(layout, t.NONE)
        layout.setSpacing(t.LABEL_GAP)
        layout.addWidget(QLabel(f"{READY_FOLDER}/"))
        field = QLineEdit(ready_relative_path(value))
        field.setAccessibleName(accessible_name)
        field.setPlaceholderText("Озон/Мелочь")
        layout.addWidget(field, 1)
        return row, field

    def _add_shop_branch(self, selected=(), value="", marketplaces=()):
        row = self.graph.rowCount()
        store_node = self._node("Магазины ветки", row, 2)
        path_node = self._node("Путь ветки", row, 3)
        markets = self._condition_field(
            store_node, "Площадка", (*self._branch_platform_options(), *marketplaces), marketplaces,
            "Площадки направления", accessible_name="Площадки ветки",
        )
        shops = self._condition_field(
            store_node, "", (*self._shop_options(markets.checked_values()), *selected), selected,
            "Выберите магазины", accessible_name="Магазины ветки",
        )
        markets.selection_changed.connect(lambda: self._populate_checks(
            shops, self._shop_options(markets.checked_values()), shops.checked_values(),
        ))
        path_row, path = self._ready_path_field(value, "Финальная папка ветки")
        path_node.content.addWidget(path_row)
        branch = ShopBranchNodes(store_node, path_node, markets, shops, path)
        remove = set_ui(QPushButton("Убрать"), role="ghost")
        remove.setAccessibleName("Убрать ветку")
        remove.clicked.connect(lambda: self._remove_shop_branch(branch))
        path_node.content.addWidget(remove)
        self.shop_branches.append(branch)
        self.canvas.connect_nodes(self.sections_node, store_node, branch=True)
        self.canvas.connect_nodes(store_node, path_node)

    def _remove_shop_branch(self, branch):
        self.shop_branches.remove(branch)
        for node in (branch.store_node, branch.path_node):
            self.canvas.disconnect_node(node)
            self.graph.removeWidget(node)
            node.hide()
            node.deleteLater()

    def _manual_folder_field(self, caption, value):
        row = QWidget()
        field = QLineEdit(value)
        field.setAccessibleName(caption)
        field.setPlaceholderText("Подпапка рабочего каталога")
        layout = QVBoxLayout(row)
        inset(layout, t.NONE)
        layout.setSpacing(t.LABEL_GAP)
        label = QLabel(caption)
        label.setBuddy(field)
        layout.addWidget(label)
        layout.addWidget(field)
        choose = set_ui(QPushButton("Выбрать"), role="secondary")
        choose.clicked.connect(lambda: self._choose_folder(field))
        layout.addWidget(choose)
        self.sections_node.content.addWidget(row)
        self.manual_fields.append(row)
        return field

    def _choose_folder(self, field):
        start = self.root if self.root.is_dir() else self.root.parent
        path = QFileDialog.getExistingDirectory(self, "Выберите подпапку рабочего каталога", str(start))
        if path:
            try:
                field.setText(str(Path(path).resolve().relative_to(self.root.resolve())))
            except ValueError:
                QMessageBox.warning(self, "Направление", "Выберите папку внутри рабочего каталога")

    def _toggle_manual(self):
        manual = self.layout_mode.currentData() == "manual"
        prints = self.layout_mode.currentData() == "print"
        local = self.layout_mode.currentData() == "manual_local" or prints
        self.local_path.setText(
            f"{PRINT_LAYOUT_FOLDER}\nПоставки Trigu сохраняются в подпапки WB и OZON." if prints else MANUAL_LOCAL_FOLDER
        )
        for widget in self.manual_fields:
            widget.setVisible(manual)
        for widget in (*self.ready_controls, self.default_markets, self.default_shops):
            widget.setVisible(not local)
        for branch in self.shop_branches:
            branch.store_node.setVisible(not local)
            branch.path_node.setVisible(not local)
        self.local_path.setVisible(local)

    def _add_condition(self, combo, caption):
        value, accepted = QInputDialog.getText(self, caption, "Введите значение")
        value = value.strip()
        if accepted and value:
            selected = (*combo.checked_values(), value)
            options = [combo.itemText(index) for index in range(combo.count())]
            combo.set_categories(list({name.casefold(): name for name in (*options, value)}.values()))
            for name in selected:
                combo.set_category_checked(name)

    def accept(self):
        rule = replace(
            self.rule, name=self.name.text().strip(), enabled=self.enabled.isChecked(),
            category=tuple(self.category.checked_values()), shop=tuple(self.shop.checked_values()),
            marketplace=tuple(self.marketplace.checked_values()), resize=self.resize_prints.isChecked(),
            default_shops=tuple(self.default_shops.checked_values()),
            default_marketplaces=tuple(self.default_markets.checked_values()),
            except_categories=tuple(self.except_categories.checked_values()),
            shop_destinations=tuple(
                ShopDestination(tuple(branch.shops.checked_values()), ready_relative_path(branch.path.text()),
                                tuple(branch.markets.checked_values()))
                for branch in self.shop_branches
            ),
            layout=self.layout_mode.currentData(), final_folder=ready_relative_path(self.final_folder.text()),
            manual_inbox=self.manual_inbox.text().strip(), manual_outbox=self.manual_outbox.text().strip(),
        )
        try:
            rule.validate(self.root)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Направление", str(error))
            return
        self.rule = rule
        super().accept()


class DirectionCheckDialog(QDialog):
    def __init__(self, workflow, parent=None):
        super().__init__(parent)
        self.workflow = workflow
        self.setWindowTitle("Проверка путей")
        layout = QVBoxLayout(self)
        inset(layout, t.DIALOG_INSET)
        self.supplies = QComboBox()
        self.supplies.setAccessibleName("Поставка")
        layout.addWidget(self.supplies)
        self.preview = scroll_content(QWidget())
        layout.addWidget(self.preview, 1)
        for job in workflow.repository.active_jobs():
            self.supplies.addItem(f"{job.file_name} · {job.store} · {job.marketplace}", job.job_id)
        self.supplies.currentIndexChanged.connect(self._render)
        self.resize(min(t.COMPACT_BREAKPOINT, self.screen().availableGeometry().width() - t.LARGE_GAP), 540)
        self._render()

    def _render(self):
        canvas = DirectionCanvas()
        grid = QGridLayout(canvas)
        grid.setSpacing(t.LARGE_GAP)
        grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        job_id = self.supplies.currentData()
        job = self.workflow.repository.get_job(job_id) if job_id else None
        runs = self.workflow.direction_preview(job) if job else []
        if not runs:
            grid.addWidget(QLabel("Нет поставок с рассчитанным маршрутом"), 0, 0)
        for row, run in enumerate(runs):
            cards = [DirectionNode(run.name)]
            summary = QLabel(f"{', '.join(run.categories)} · {run.position_count} шт.")
            summary.setWordWrap(True)
            summary.setTextFormat(Qt.TextFormat.PlainText)
            cards[0].content.addWidget(summary)
            for stage in map(WorkflowStage, run.stages):
                node = DirectionNode(ROUTE_STAGE_LABELS[stage])
                path = {
                    WorkflowStage.MANUAL_SEND: run.manual_inbox,
                    WorkflowStage.MANUAL_WAIT: run.manual_outbox,
                    WorkflowStage.PRINT_LAYOUT_REVIEW: run.final_path,
                    WorkflowStage.FINAL_REVIEW: run.final_path,
                }.get(stage)
                if path:
                    text = QLabel(path)
                    text.setWordWrap(True)
                    text.setTextFormat(Qt.TextFormat.PlainText)
                    text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                    node.content.addWidget(text)
                cards.append(node)
            if run.error:
                warning = QLabel(run.error)
                warning.setWordWrap(True)
                cards[-1].content.addWidget(warning)
            for column, node in enumerate(cards):
                grid.addWidget(node, row, column, Qt.AlignmentFlag.AlignTop)
            for source, target in zip(cards, cards[1:]):
                canvas.connect_nodes(source, target)
        self.preview.setWidget(canvas)


class DirectionsSettings(QWidget):
    changed = Signal(tuple)

    def __init__(self, settings, choices, parent=None, *, workflow=None):
        super().__init__(parent)
        self.settings = settings
        self.choices = choices
        self.workflow = workflow
        layout = QVBoxLayout(self)
        inset(layout, t.SECTION_GAP)
        layout.setSpacing(t.ITEM_GAP)
        note = QLabel("Правила с категорией проверяются раньше общих. В каждой группе действует порядок списка. Без совпадения предлагается !READY/Готовые.")
        note.setObjectName("muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.list = QListWidget()
        self.list.setAccessibleName("Правила направлений")
        self.list.currentRowChanged.connect(self._update_controls)
        self.list.itemDoubleClicked.connect(self._edit)
        layout.addWidget(self.list, 1)
        actions = QHBoxLayout()
        actions.setSpacing(t.ACTION_GAP)
        self.edit = set_ui(QPushButton("Изменить"), role="secondary")
        self.up = set_ui(QPushButton("Выше"), role="secondary")
        self.down = set_ui(QPushButton("Ниже"), role="secondary")
        self.remove = set_ui(QPushButton("Удалить"), role="ghost")
        add = set_ui(QPushButton("Добавить"), role="primary")
        for widget, action in (
            (self.edit, self._edit), (self.up, lambda: self._move(-1)),
            (self.down, lambda: self._move(1)), (self.remove, self._remove),
            (add, self._add),
        ):
            widget.clicked.connect(action)
            actions.addWidget(widget)
        actions.addStretch()
        if workflow:
            check_paths = set_ui(QPushButton("Проверить пути"), role="secondary")
            check_paths.clicked.connect(self._check_paths)
            actions.addWidget(check_paths)
        layout.addLayout(actions)
        self.set_settings(settings)

    def _check_paths(self):
        dialog = DirectionCheckDialog(self.workflow, self)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def set_settings(self, settings):
        current = self.list.currentRow()
        self.settings = settings
        self.list.clear()
        for rule in settings.directions:
            conditions = " · ".join(", ".join(condition_values(value))
                                    for value in (rule.category, rule.shop, rule.marketplace) if condition_values(value))
            steps = ["RexResizer"] if rule.resize else []
            if rule.layout != "none":
                steps.append(LAYOUT_OPTIONS.get(rule.layout, rule.layout))
            fixed_paths = {"manual_local": MANUAL_LOCAL_FOLDER, "print": PRINT_LAYOUT_FOLDER}
            steps.append(fixed_paths.get(rule.layout, f"{READY_FOLDER}/{ready_relative_path(rule.final_folder)}"))
            title = f"{rule.name} · {conditions or 'Все поставки'}"
            if rule.except_categories:
                title += f"\nКроме категорий · {', '.join(rule.except_categories)}"
            if not rule.enabled:
                title += " · Выключено"
            rows = [title, " → ".join(steps)]
            rows.extend(
                f"{', '.join((*branch.shops, *branch.marketplaces))} → {READY_FOLDER}/{ready_relative_path(branch.final_folder)}"
                for branch in rule.shop_destinations if rule.layout not in fixed_paths
            )
            self.list.addItem("\n".join(rows))
            self.list.item(self.list.count() - 1).setToolTip(self.list.item(self.list.count() - 1).text())
        self.list.setCurrentRow(max(0, min(current, self.list.count() - 1)))
        self._update_controls(self.list.currentRow())

    def _update_controls(self, row):
        if not hasattr(self, "edit"):
            return
        self.edit.setEnabled(row >= 0)
        self.remove.setEnabled(row >= 0)
        self.up.setEnabled(row > 0)
        self.down.setEnabled(0 <= row < self.list.count() - 1)

    def _add(self):
        self._show_editor(Direction(uuid4().hex, ""), len(self.settings.directions))

    def _edit(self, *_):
        row = self.list.currentRow()
        if row >= 0:
            self._show_editor(self.settings.directions[row], row)

    def _show_editor(self, rule, row):
        dialog = DirectionDialog(rule, self.settings.working_root, self.choices(), self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            rules = list(self.settings.directions)
            rules[row:row + 1] = [dialog.rule]
            self.changed.emit(tuple(rules))
            self.list.setCurrentRow(row)

    def _move(self, offset):
        start = self.list.currentRow()
        target = start + offset
        rules = list(self.settings.directions)
        if 0 <= start < len(rules) and 0 <= target < len(rules):
            rules.insert(target, rules.pop(start))
            self.changed.emit(tuple(rules))
            self.list.setCurrentRow(target)

    def _remove(self):
        row = self.list.currentRow()
        if row >= 0 and QMessageBox.question(
            self, "Удалить направление", f"Удалить правило «{self.settings.directions[row].name}»?",
        ) == QMessageBox.StandardButton.Yes:
            rules = list(self.settings.directions)
            rules.pop(row)
            self.changed.emit(tuple(rules))
