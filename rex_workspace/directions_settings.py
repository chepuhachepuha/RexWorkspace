"""Editable delivery lines and supply route previews."""

from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QSignalBlocker, Qt, Signal, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QVBoxLayout, QWidget, QInputDialog, QFrame, QSizePolicy,
)

from . import design_tokens as t
from .directions import (
    Direction, PROCESSING_STAGES, PRINT_LAYOUT_FOLDER, READY_FOLDER,
    ShopDestination, condition_values, ready_relative_path, sheet_relative_path,
)
from .direction_nodes import DirectionCanvas, DirectionNode, show_selection
from .route_table import RouteTable, update_sheet_mode
from .articles.gui.dialogs.load_supplies_dialog import _CategoryFilterCombo
from .theme import Symbol, button, equip_icon, inset, label, scroll_content, set_ui
from .workflow import WorkflowStage
from .workflow_service import ROUTE_STAGE_LABELS, WorkflowCoordinator
from .workspace_settings import load_direction_config, save_direction_config


@dataclass
class ShopBranchNodes:
    store_node: DirectionNode
    path_node: DirectionNode
    markets: _CategoryFilterCombo
    shops: _CategoryFilterCombo
    path: QLineEdit


class StagePicker(QWidget):
    """Resizer works on individual prints. Either layout produces sheets."""

    changed = Signal()

    def __init__(self, stages, *, horizontal):
        super().__init__()
        self.stages = stages
        self.add_buttons = {}
        self.remove_buttons = {}
        self.cards = {}
        self.badges = {}
        layout = QVBoxLayout(self)
        inset(layout, t.NONE)
        layout.setSpacing(t.ITEM_GAP)
        self.chain = QWidget()
        chain = QHBoxLayout(self.chain) if horizontal else QVBoxLayout(self.chain)
        inset(chain, t.NONE)
        chain.setSpacing(t.ITEM_GAP)
        layout.addWidget(self.chain)
        self.options = QWidget()
        options = QHBoxLayout(self.options) if horizontal else QVBoxLayout(self.options)
        inset(options, t.NONE)
        options.setSpacing(t.ACTION_GAP)
        layout.addWidget(self.options)
        self.prompt = label("", "muted")
        options.addWidget(self.prompt)
        self.arrow = None
        for key, title in PROCESSING_STAGES.items():
            if horizontal and key == "print":
                self.arrow = Symbol("arrow-right", t.ICON_SIZE)
                chain.addWidget(self.arrow)
            card = QFrame()
            card.setObjectName("processingStage")
            row = QHBoxLayout(card)
            inset(row, t.ITEM_GAP)
            row.setSpacing(t.ITEM_GAP)
            badge = set_ui(label(""), role="badge")
            row.addWidget(badge)
            row.addWidget(Symbol({"resize": "resizer", "print": "print-layout", "mug": "mug-layout"}[key], t.ICON_SIZE))
            row.addWidget(set_ui(label(title), role="emphasis"), 1)
            remove = equip_icon(set_ui(QPushButton(), role="icon", density="dense"),
                                "trash", f"Убрать этап «{title}»", icon_only=True)
            remove.clicked.connect(lambda checked=False, key=key: self._remove(key))
            row.addWidget(remove)
            chain.addWidget(card, 1)
            self.cards[key] = card
            self.badges[key] = badge
            self.remove_buttons[key] = remove
            add = equip_icon(button(title), "add", f"Добавить этап «{title}»")
            add.clicked.connect(lambda checked=False, key=key: self._add(key))
            self.add_buttons[key] = add
            options.addWidget(add)
        if horizontal:
            options.addStretch()
        self._refresh()

    def _refresh(self):
        self.chain.setVisible(bool(self.stages))
        self.options.setVisible(len(self.stages) < 2)
        self.prompt.setText("Перед раскладкой" if self.layout_key else "Добавить этап")
        for key in PROCESSING_STAGES:
            selected = key in self.stages
            self.cards[key].setVisible(selected)
            if selected:
                self.badges[key].setText(str(self.stages.index(key) + 1))
            self.add_buttons[key].setVisible(not selected and (key == "resize" or not self.layout_key))
        if self.arrow:
            self.arrow.setVisible(len(self.stages) == 2)

    @property
    def layout_key(self):
        return next((stage for stage in self.stages if stage != "resize"), None)

    def _add(self, key):
        if key in self.stages or (key != "resize" and self.layout_key):
            return
        self.stages = (key, *self.stages) if key == "resize" else (*self.stages, key)
        self._refresh()
        self.changed.emit()

    def _remove(self, key):
        self.stages = tuple(stage for stage in self.stages if stage != key)
        self._refresh()
        self.changed.emit()


class _DirectionFields:
    """Shared controls for the in-place line and standalone direction editor."""

    def _build_fields(self, rule, root, choices, *, inline):
        self.root = root
        self.rule = rule
        self.inline = inline
        self.canvas = DirectionCanvas()
        self.graph = QGridLayout(self.canvas)
        inset(self.graph, t.NONE if inline else t.ITEM_GAP)
        self.graph.setSpacing(t.ITEM_GAP if inline else t.LARGE_GAP)
        self.graph.setAlignment(Qt.AlignmentFlag.AlignTop)
        for column in range(2 if inline else 4):
            self.graph.setColumnStretch(column, 1)
        self.category_node = category_node = self._node("Категории", 0, 0)
        self.store_node = store_node = self._node("Магазины", 0, 1)
        self.sections_node = self._node("Этапы обработки", 0, 2)
        self.final_node = final_node = self._node("Результат", 0, 3)
        if not inline:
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
        self.stage_picker = StagePicker(rule.processing_stages, horizontal=inline)
        self.sections_node.content.addWidget(self.stage_picker)
        self.loose_files = QComboBox()
        self.loose_files.setAccessibleName("Как сохранять результат")
        self.loose_files.addItem("В папке поставки", False)
        self.loose_files.addItem("Отдельными файлами", True)
        update_sheet_mode(self.loose_files, rule.layout == "print")
        self.loose_files.setCurrentIndex(2 if rule.direct_sheets else int(rule.loose_files))
        self.loose_files.setToolTip("Для всех веток линии. К отдельным файлам добавляется имя поставки и уникальный номер.")
        final_node.content.addWidget(self.loose_files)
        final_row, self.final_folder = self._ready_path_field(rule.final_folder, "Финальная папка по умолчанию")
        self.path_controls = QWidget()
        self.path_controls.content = QVBoxLayout(self.path_controls)
        inset(self.path_controls.content, t.NONE)
        self.path_controls.content.setSpacing(t.ITEM_GAP)
        final_node.content.addWidget(self.path_controls)
        market_column, shop_column, path_column = self._columns(self.path_controls, (2, 3, 4))
        self.default_markets = self._condition_field(
            market_column, "Площадка", (*self._branch_platform_options(), *rule.default_marketplaces),
            rule.default_marketplaces, "Все площадки", accessible_name="Площадки пути по умолчанию",
        )
        self.default_shops = self._condition_field(
            shop_column, "Магазины", (*self._shop_options(self.default_markets.checked_values()), *rule.default_shops),
            rule.default_shops, "Все магазины", accessible_name="Магазины пути по умолчанию",
        )
        self.default_markets.selection_changed.connect(lambda: self._populate_checks(
            self.default_shops, self._shop_options(self.default_markets.checked_values()),
            self.default_shops.checked_values(),
        ))
        if inline:
            path_column.content.addWidget(QLabel(f"Папка в {READY_FOLDER}"))
        path_column.content.addWidget(final_row)
        self.shop_branches = []
        add_branch = set_ui(QPushButton("Добавить ветку"), role="secondary")
        add_branch.clicked.connect(lambda: self._add_shop_branch())
        self.path_controls.content.addWidget(add_branch)
        self.add_branch = add_branch
        self.local_path = QLabel(f"Листы сохраняются в подпапку {PRINT_LAYOUT_FOLDER} каждого пути. "
                                 f"Например, {READY_FOLDER}/Озон/{PRINT_LAYOUT_FOLDER}.")
        self.local_path.setWordWrap(True)
        final_node.content.addWidget(self.local_path)
        for branch in rule.shop_destinations:
            self._add_shop_branch(branch.shops, branch.final_folder, branch.marketplaces)
        self.marketplace.selection_changed.connect(self._refresh_shop_options)
        self.loose_files.currentIndexChanged.connect(self._update_destination)
        self.stage_picker.changed.connect(self._update_destination)
        self._update_destination()

    def _node(self, title, row, column):
        node = DirectionNode(title, self.canvas)
        if self.inline:
            # Only the selected part of the route is expanded.
            span = 2 if not row and column >= 2 else 1
            self.graph.addWidget(node, row, 0 if span == 2 else column % 2, 1, span, Qt.AlignmentFlag.AlignTop)
        else:
            self.graph.addWidget(node, row, column, Qt.AlignmentFlag.AlignTop)
        return node

    def _columns(self, node, weights):
        if not self.inline:
            return [node] * len(weights)
        row = QHBoxLayout()
        row.setSpacing(t.ITEM_GAP)
        columns = []
        for weight in weights:
            field = QWidget()
            field.content = QVBoxLayout(field)
            inset(field.content, t.NONE)
            field.content.setSpacing(t.ITEM_GAP)
            row.addWidget(field, weight, Qt.AlignmentFlag.AlignTop)
            columns.append(field)
        node.content.addLayout(row)
        return columns

    def _condition_field(self, node, title, options, value, placeholder, *, accessible_name=None, allow_add=False):
        caption = accessible_name or title
        combo = _CategoryFilterCombo(empty_text=placeholder)
        combo.setAccessibleName(caption)
        if title:
            label = QLabel(title)
            label.setBuddy(combo)
            node.content.addWidget(label)
        row = QHBoxLayout()
        row.setSpacing(t.LABEL_GAP)
        row.addWidget(combo, 1)
        node.content.addLayout(row)
        node.content.addWidget(show_selection(combo, f"Выбрано · {caption}"))
        self._populate_checks(combo, options, condition_values(value))
        if allow_add:
            add = equip_icon(set_ui(QPushButton(), role="icon"), "add",
                             f"Добавить значение поля «{caption}»", icon_only=True)
            add.clicked.connect(lambda: self._add_condition(combo, caption))
            row.addWidget(add)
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
        market_column, shop_column = self._columns(store_node, (2, 3))
        markets = self._condition_field(
            market_column, "" if self.inline else "Площадка", (*self._branch_platform_options(), *marketplaces), marketplaces,
            "Все площадки", accessible_name="Площадки ветки",
        )
        shops = self._condition_field(
            shop_column, "", (*self._shop_options(markets.checked_values()), *selected), selected,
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
        path_row.layout().addWidget(remove)
        self.shop_branches.append(branch)
        if self.inline:
            self._watch_branch(branch)
        else:
            self.canvas.connect_nodes(self.sections_node, store_node, branch=True)
            self.canvas.connect_nodes(store_node, path_node)

    def _remove_shop_branch(self, branch):
        self.shop_branches.remove(branch)
        if self.inline:
            self.edited.emit()
        for node in (branch.store_node, branch.path_node):
            self.canvas.disconnect_node(node)
            self.graph.removeWidget(node)
            node.hide()
            node.deleteLater()

    def _update_destination(self):
        prints = self.stage_picker.layout_key == "print"
        update_sheet_mode(self.loose_files, prints)
        for branch in self.shop_branches:
            visible = not self.inline or self.part == "path"
            branch.store_node.setVisible(visible)
            branch.path_node.setVisible(visible)
        self.local_path.setVisible(self.loose_files.currentIndex() == 2)

    def _add_condition(self, combo, caption):
        value, accepted = QInputDialog.getText(self, caption, "Введите значение")
        value = value.strip()
        if accepted and value:
            selected = (*combo.checked_values(), value)
            options = [combo.itemText(index) for index in range(combo.count())]
            combo.set_categories(list({name.casefold(): name for name in (*options, value)}.values()))
            for name in selected:
                combo.set_category_checked(name)

    def values(self):
        return replace(
            self.rule, name=self.name.text().strip(), enabled=self.enabled.isChecked(),
            loose_files=self.loose_files.currentIndex() == 1,
            print_to_ready=self.loose_files.currentIndex() != 2 if self.stage_picker.layout_key == "print" else self.rule.print_to_ready,
            category=tuple(self.category.checked_values()), shop=tuple(self.shop.checked_values()),
            marketplace=tuple(self.marketplace.checked_values()), resize="resize" in self.stage_picker.stages,
            default_shops=tuple(self.default_shops.checked_values()),
            default_marketplaces=tuple(self.default_markets.checked_values()),
            except_categories=tuple(self.except_categories.checked_values()),
            shop_destinations=tuple(
                ShopDestination(tuple(branch.shops.checked_values()), ready_relative_path(branch.path.text()),
                                tuple(branch.markets.checked_values()))
                for branch in self.shop_branches
            ),
            layout=self.stage_picker.layout_key or "none", final_folder=ready_relative_path(self.final_folder.text()),
        )


class DirectionDialog(_DirectionFields, QDialog):
    def __init__(self, rule, root, choices, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Направление")
        self.setMinimumWidth(t.ROUTE_CENTER_MINIMUM + t.PANEL_INSET * 2)
        layout = QVBoxLayout(self)
        inset(layout, t.DIALOG_INSET)
        layout.setSpacing(t.ITEM_GAP)
        header = QHBoxLayout()
        self.name = QLineEdit(rule.name)
        self.name.setAccessibleName("Название направления")
        self.enabled = QCheckBox("Включено")
        self.enabled.setChecked(rule.enabled)
        header.addWidget(self.name, 1)
        header.addWidget(self.enabled)
        layout.addLayout(header)
        self._build_fields(rule, root, choices, inline=False)
        layout.addWidget(scroll_content(self.canvas), 1)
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

    def accept(self):
        rule = self.values()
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
        self.fixed = QCheckBox("Показать уже подтверждённый маршрут этой поставки")
        self.fixed.toggled.connect(self._render)
        layout.addWidget(self.fixed)
        self.hint = label("", "muted")
        layout.addWidget(self.hint)
        self.preview = scroll_content(QWidget())
        layout.addWidget(self.preview, 1)
        for job in workflow.repository.active_jobs():
            self.supplies.addItem(f"{job.file_name} · {job.store} · {job.marketplace}", job.job_id)
        self.supplies.currentIndexChanged.connect(self._render)
        self.resize(min(t.COMPACT_BREAKPOINT, self.screen().availableGeometry().width() - t.LARGE_GAP), t.STORE_ROUTES_SIZE[1])
        self._render()

    def _render(self):
        canvas = DirectionCanvas()
        grid = QGridLayout(canvas)
        grid.setSpacing(t.LARGE_GAP)
        grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        job_id = self.supplies.currentData()
        job = self.workflow.repository.get_job(job_id) if job_id else None
        accepted = bool(job and (job.direction_runs or job.stage == WorkflowStage.FINAL_REVIEW))
        self.fixed.setVisible(accepted)
        if accepted and self.fixed.isChecked():
            self.hint.setText("Маршрут зафиксирован после подтверждения в Articles.")
        else:
            self.hint.setText("Проверка по текущим настройкам, включая несохранённые изменения. Поставка и файлы не изменятся.")
            if accepted:
                job = replace(job, direction_runs=[], stage=WorkflowStage.ARTICLES_REVIEW)
        runs = self.workflow.direction_preview(job) if job else []
        if not runs:
            grid.addWidget(QLabel("Нет поставок с рассчитанным маршрутом"), 0, 0)
        for row, run in enumerate(runs):
            cards = [DirectionNode(f"Articles → {run.name}")]
            summary = QLabel(f"{', '.join(run.categories)} · {run.position_count} шт.")
            summary.setWordWrap(True)
            summary.setTextFormat(Qt.TextFormat.PlainText)
            cards[0].content.addWidget(summary)
            for stage in map(WorkflowStage, run.stages):
                node = DirectionNode(ROUTE_STAGE_LABELS[stage])
                path = {
                    WorkflowStage.MANUAL_SEND: run.manual_inbox,
                    WorkflowStage.MANUAL_WAIT: run.manual_outbox,
                    WorkflowStage.PRINT_LAYOUT_REVIEW: run.final_path if stage.value == run.stages[-1] else "",
                    WorkflowStage.FINAL_REVIEW: run.final_path,
                }.get(stage)
                if path:
                    if run.loose_files:
                        node.content.addWidget(label("Отдельные файлы", "muted"))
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


class LineEditor(_DirectionFields, QFrame):
    """Create choice models only for the line being edited."""

    edited = Signal()

    def __init__(self, line, choices):
        super().__init__(line)
        self.setObjectName("directionEditor")
        self.part = ""
        self.name = line.name
        self.enabled = line.enabled
        self._building = True
        self._build_fields(line.rule, line.board.settings.working_root, choices, inline=True)
        self._building = False
        layout = QVBoxLayout(self)
        inset(layout, t.NONE)
        layout.addWidget(self.canvas)
        for combo in (self.category, self.except_categories, self.marketplace, self.shop,
                      self.default_markets, self.default_shops):
            combo.selection_changed.connect(self.edited)
        self.final_folder.textChanged.connect(self.edited)
        self.stage_picker.changed.connect(self.edited)
        self.loose_files.currentIndexChanged.connect(self.edited)

    def _watch_branch(self, branch):
        branch.markets.selection_changed.connect(self.edited)
        branch.shops.selection_changed.connect(self.edited)
        branch.path.textChanged.connect(self.edited)
        if not self._building:
            self.edited.emit()
            branch.path.setFocus()

    def select(self, part):
        self.part = part
        self.category_node.setVisible(part == "filters")
        self.store_node.setVisible(part == "filters")
        self.sections_node.setVisible(part == "stages")
        self.final_node.setVisible(part == "path")
        self._update_destination()


def _choices_text(values, noun, compact):
    values = condition_values(values)
    if compact and len(values) > 3:
        return f"{noun} — {len(values)}"
    return ", ".join(values)


def _filter_text(rule, compact=False):
    exclusions = _choices_text(rule.except_categories, "исключений", compact)
    if exclusions and (not compact or len(rule.except_categories) <= 3):
        exclusions = f"кроме {exclusions}"
    return " · ".join(filter(None, (
        _choices_text(rule.category, "Категорий", compact), exclusions,
        _choices_text(rule.shop, "Магазинов", compact), ", ".join(condition_values(rule.marketplace)),
    ))) or "Все поставки"


def _path_text(rule, compact=False):
    path_for = sheet_relative_path if rule.direct_sheets else ready_relative_path
    rows = []
    default = ShopDestination(rule.default_shops, rule.final_folder, rule.default_marketplaces)
    for branch in (*rule.shop_destinations, default):
        prefix = ", ".join(filter(None, (
            _choices_text(branch.shops, "Магазинов", compact), *branch.marketplaces,
        )))
        if not prefix and rule.shop_destinations:
            if branch is default:
                prefix = "Остальные"
            elif not compact:
                prefix = "Выберите магазин"
        rows.append((prefix + " → " if prefix else "") + f"{READY_FOLDER}/{path_for(branch.final_folder)}")
    return "\n".join(rows)


class LineStep(QPushButton):
    """An entire step is a button, including its wrapped selection."""

    def __init__(self, caption, parent):
        super().__init__(parent)
        self.setObjectName("lineStep")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        set_ui(self, role="secondary")
        policy = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        layout = QVBoxLayout(self)
        inset(layout, t.ITEM_GAP)
        layout.setSpacing(t.LABEL_GAP)
        top = QHBoxLayout()
        top.setSpacing(t.LABEL_GAP)
        self.caption = label(caption, "stepCaption")
        top.addWidget(self.caption, 1)
        self.action_icon = Symbol("edit", t.ICON_SIZE)
        self.collapsed_icon = "edit"
        self.toggled.connect(self._update_icon)
        top.addWidget(self.action_icon)
        layout.addLayout(top)
        self.value = label("")
        layout.addWidget(self.value)
        for widget in (self.caption, self.value, self.action_icon):
            widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        for widget in (self.caption, self.value):
            policy = widget.sizePolicy()
            policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
            widget.setSizePolicy(policy)
        layout.addStretch()

    def _update_icon(self):
        asset = "tree-chevron-up" if self.isChecked() else self.collapsed_icon
        if self.action_icon.asset != asset:
            self.action_icon.asset = asset
            self.action_icon.refresh()

    def describe(self, caption, text, details=None, *, can_add=False):
        self.collapsed_icon = "add" if can_add else "edit"
        self._update_icon()
        self.caption.setText(caption)
        self.value.setText(text.replace("/", "/\u200b"))
        self.setAccessibleName(f"{caption} · {details or text}")
        self.setToolTip(details or text)
        self.updateGeometry()

    def heightForWidth(self, width):
        return self.layout().totalHeightForWidth(width)

    def hasHeightForWidth(self):
        return True


class DirectionLine(QFrame):
    def __init__(self, board, rule):
        super().__init__()
        self.board = board
        self.rule = rule
        self.editor = None
        self.setObjectName("directionLine")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        layout = QVBoxLayout(self)
        inset(layout, t.PANEL_INSET)
        layout.setSpacing(t.ITEM_GAP)
        header = QHBoxLayout()
        header.setSpacing(t.ITEM_GAP)
        self.enabled = QCheckBox()
        self.enabled.setChecked(rule.enabled)
        self.enabled.toggled.connect(self._rename_or_toggle)
        header.addWidget(self.enabled)
        self.name = QLineEdit(rule.name)
        self.name.setPlaceholderText("Название линии")
        self.name.setAccessibleName("Название линии")
        self.name.textChanged.connect(self._rename_or_toggle)
        self.name.editingFinished.connect(self._finish_rename)
        self.name.hide()
        self.title = label("", "sectionTitle")
        header.addWidget(self.title, 1)
        header.addWidget(self.name, 1)
        self.status = label("", "muted")
        header.addWidget(self.status)
        self.more = equip_icon(set_ui(QPushButton(), role="icon", density="dense"),
                               "more", "Действия с линией", icon_only=True)
        self.more.clicked.connect(self._menu)
        header.addWidget(self.more)
        layout.addLayout(header)
        track = QHBoxLayout()
        track.setSpacing(t.ITEM_GAP)
        track.addWidget(Symbol("supplies", t.NAV_ICON_SIZE))
        track.addWidget(label("Articles", "muted"))
        self.steps = {}
        for part, stretch in (("filters", 3), ("stages", 3), ("path", 4)):
            track.addWidget(Symbol("arrow-right", t.ICON_SIZE))
            step = LineStep("", self)
            step.clicked.connect(lambda checked, part=part: self.board.expand(self, part if checked else ""))
            self.steps[part] = step
            track.addWidget(step, stretch)
        layout.addLayout(track)
        self.refresh()

    def refresh(self):
        rule = self.rule
        self.title.setText(rule.name or "Новая линия")
        self.enabled.setAccessibleName(f"Включить линию «{rule.name}»")
        self.status.setText("Выключена" if not rule.enabled else "")
        self.steps["filters"].describe("Категории и магазины", _filter_text(rule, compact=True), _filter_text(rule))
        stages = [PROCESSING_STAGES.get(key, key) for key in rule.processing_stages]
        self.steps["stages"].describe(
            "Этапы обработки", " → ".join(stages) or "Добавить этап", can_add=len(stages) < 2,
        )
        caption = "Назначение" if rule.direct_sheets else (
            "Отдельные файлы" if rule.loose_files else "Папка поставки"
        )
        self.steps["path"].describe(caption, _path_text(rule, compact=True), _path_text(rule))

    def _rename_or_toggle(self):
        self.rule = replace(self.rule, name=self.name.text().strip(), enabled=self.enabled.isChecked())
        self.refresh()
        self.board.update_actions()

    def _edited(self):
        self.rule = self.editor.values()
        self.refresh()
        self.board.update_actions()

    def select(self, part):
        for name, step in self.steps.items():
            step.setChecked(part == name)
        if part:
            if self.editor is None:
                self.editor = LineEditor(self, self.board.choices())
                self.editor.edited.connect(self._edited)
                self.layout().addWidget(self.editor)
            self.editor.select(part)
            self.editor.show()
        elif self.editor:
            self.editor.hide()
            self.layout().removeWidget(self.editor)
            self.editor.deleteLater()
            self.editor = None

    def rename(self):
        self.title.hide()
        self.name.show()
        self.name.selectAll()
        self.name.setFocus()

    def _finish_rename(self):
        self.name.hide()
        self.title.show()

    def _menu(self):
        menu = QMenu(self)
        row = self.board.lines.index(self)
        menu.addAction("Переименовать", self.rename)
        menu.addAction("Поднять", lambda: self.board.move_line(self, -1)).setEnabled(row > 0)
        menu.addAction("Опустить", lambda: self.board.move_line(self, 1)).setEnabled(row + 1 < len(self.board.lines))
        menu.addAction("Дублировать", lambda: self.board.duplicate_line(self))
        menu.addSeparator()
        menu.addAction("Удалить линию", lambda: self.board.remove_line(self))
        menu.exec(self.more.mapToGlobal(self.more.rect().bottomLeft()))
        menu.deleteLater()


class DirectionsSettings(QWidget):
    changed = Signal(tuple)

    def __init__(self, settings, choices, parent=None, *, workflow=None):
        super().__init__(parent)
        self.choices = choices
        self.workflow = workflow
        self.lines = []
        self.active = None
        layout = QVBoxLayout(self)
        inset(layout, t.SECTION_GAP)
        layout.setSpacing(t.ITEM_GAP)
        bar = QHBoxLayout()
        bar.setSpacing(t.ACTION_GAP)
        self.common = button("Общие правила")
        self.common.setCheckable(True)
        bar.addWidget(self.common)
        self.add = equip_icon(button("Добавить линию"), "add", "Добавить линию")
        self.add.clicked.connect(self._add)
        bar.addWidget(self.add)
        if workflow:
            check = button("Проверить пути")
            check.clicked.connect(self._check_paths)
            bar.addWidget(check)
        bar.addStretch()
        self.config = button("Файл")
        self.config.setAccessibleName("Файл направлений")
        menu = QMenu(self.config)
        menu.addAction("Сохранить в файл…", self._export_config)
        menu.addAction("Загрузить из файла…", self._import_config)
        self.config.setMenu(menu)
        bar.addWidget(self.config)
        self.discard = button("Отменить", "ghostButton")
        self.discard.clicked.connect(lambda: self.set_settings(self.settings, reset=True))
        bar.addWidget(self.discard)
        self.save = button("Сохранить", "primaryButton")
        self.save.clicked.connect(self._save)
        bar.addWidget(self.save)
        layout.addLayout(bar)
        self.note = label("", "muted")
        layout.addWidget(self.note)
        self.table = RouteTable(self)
        layout.addWidget(self.table, 1)
        body = QWidget()
        self.stack = QVBoxLayout(body)
        inset(self.stack, t.ITEM_GAP)
        self.stack.setSpacing(t.PANEL_INSET)
        self.stack.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.fallback = label("Articles    →    Остальные поставки    →    !READY/Готовые", "muted")
        self.stack.addWidget(self.fallback)
        self.area = scroll_content(body)
        self.area.setObjectName("directionBoard")
        layout.addWidget(self.area, 1)
        self.common.toggled.connect(self._switch_view)
        self._switch_view(False)
        self.set_settings(settings)

    def _switch_view(self, common):
        self.common.setText("← Магазины Trigu" if common else "Общие правила")
        self.add.setVisible(common)
        self.area.setVisible(common)
        self.table.setVisible(not common)
        self.note.setText(
            "Правила категорий действуют для всех подходящих магазинов. Путь категории внутри магазина имеет приоритет."
            if common else "Раскройте магазин, чтобы задать пути по категориям. Отметьте несколько магазинов для группировки."
        )

    def rules(self):
        return (*(line.rule for line in self.lines), *self.table.rules())

    def set_settings(self, settings, *, reset=False):
        previous = getattr(self, "settings", None)
        self.settings = settings
        if previous and previous.directions == settings.directions and not reset:
            if self.active and self.active.editor:
                self.active.editor.root = settings.working_root
            self.update_actions()
            return
        self._replace_rules(settings.directions)
        self._saved_rules = self.rules()
        self._switch_view(self.common.isChecked())
        self.update_actions()

    def _replace_rules(self, rules):
        self.active = None
        for line in self.lines:
            self.stack.removeWidget(line)
            line.hide()
            line.deleteLater()
        self.lines.clear()
        self.table.shop_rules.clear()
        self.table.category_rules.clear()
        for rule in rules:
            if rule.shop_pairs:
                target = self.table.category_rules if condition_values(rule.category) else self.table.shop_rules
                target[rule.key] = rule
            else:
                self._insert(len(self.lines), rule)
        self.table.rebuild(clear_checks=True)

    def _export_config(self):
        if not self._validate():
            return
        name, _ = QFileDialog.getSaveFileName(
            self, "Сохранить направления", "Rex-направления.json", "Направления (*.json)")
        if not name:
            return
        path = Path(name)
        if not path.suffix:
            path = path.with_suffix(".json")
            if path.exists() and QMessageBox.question(
                self, "Сохранить направления", f"Заменить файл «{path.name}»?"
            ) != QMessageBox.StandardButton.Yes:
                return
        try:
            save_direction_config(path, self.rules())
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, "Сохранить направления", str(error))
            return
        self.note.setText(f"Направления сохранены в файл «{path.name}».")

    def _import_config(self):
        name, _ = QFileDialog.getOpenFileName(self, "Загрузить направления", "", "Направления (*.json)")
        if not name:
            return
        try:
            rules = load_direction_config(Path(name), self.settings.working_root)
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, "Загрузить направления", str(error))
            return
        if self.save.isEnabled() and QMessageBox.question(
            self, "Загрузить направления", "Заменить несохранённые изменения правилами из файла?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        self.common.setChecked(False)
        self.table.search.clear()
        self.table.scope.setCurrentIndex(0)
        self.table.market.setCurrentIndex(0)
        self._replace_rules(rules)
        self.update_actions()
        hint = ("Нажмите «Сохранить», чтобы заменить текущие направления, или «Отменить» для возврата."
                if self.save.isEnabled() else "Настройки уже совпадают.")
        self.note.setText(f"Загружено правил из файла «{Path(name).name}» — {len(rules)}. {hint}")

    def _insert(self, index, rule):
        line = DirectionLine(self, rule)
        self.lines.insert(index, line)
        self.stack.insertWidget(index, line)
        return line

    def update_actions(self):
        dirty = self.rules() != self._saved_rules
        self.save.setEnabled(dirty)
        self.discard.setVisible(dirty)
        if self.common.isChecked():
            self.table.needs_build = True
        self.fallback.setToolTip(str(self.settings.working_root / READY_FOLDER / "Готовые"))

    def expand(self, line, part):
        self.common.setChecked(True)
        if self.active and self.active is not line:
            self.active.select("")
        self.active = line if part else None
        line.select(part)
        if part:
            QTimer.singleShot(0, line, lambda: self.area.verticalScrollBar().setValue(line.y()))

    def _add(self):
        name = f"Линия {len(self.lines) + 1}"
        line = self._insert(len(self.lines), Direction(uuid4().hex, name, print_to_ready=True))
        self.expand(line, "filters")
        line.rename()
        self.update_actions()

    def move_line(self, line, offset):
        index = self.lines.index(line)
        target = index + offset
        if not 0 <= target < len(self.lines):
            return
        self.lines.insert(target, self.lines.pop(index))
        self.stack.removeWidget(line)
        self.stack.insertWidget(target, line)
        self.update_actions()
        self.area.ensureWidgetVisible(line)

    def duplicate_line(self, line):
        copy = replace(line.rule, key=uuid4().hex, name=f"{line.rule.name} · копия", enabled=False)
        duplicate = self._insert(self.lines.index(line) + 1, copy)
        self.expand(duplicate, "filters")
        duplicate.rename()
        self.update_actions()

    def remove_line(self, line):
        if self.active is line:
            self.active = None
        self.lines.remove(line)
        self.stack.removeWidget(line)
        line.hide()
        line.deleteLater()
        self.update_actions()

    def _validate(self):
        if not self.table.validate():
            return False
        for line in self.lines:
            rule = line.rule
            if not rule.enabled and rule in self.settings.directions:
                continue
            try:
                rule.validate(self.settings.working_root)
            except (OSError, ValueError) as error:
                self.common.setChecked(True)
                QMessageBox.warning(self, rule.name or "Новая линия", str(error))
                if not rule.name:
                    line.rename()
                    self.area.ensureWidgetVisible(line.name)
                else:
                    self.expand(line, "path")
                return False
        return True

    def _save(self):
        if self._validate():
            self.changed.emit(self.rules())

    def _check_paths(self):
        if not self._validate():
            return
        preview = WorkflowCoordinator(self.workflow.repository, replace(self.settings, directions=self.rules()))
        dialog = DirectionCheckDialog(preview, self)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()
