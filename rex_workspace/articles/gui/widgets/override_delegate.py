"""Render and operate the existing actions for RexArticles tree rows."""

from dataclasses import dataclass
from functools import partial

from PySide6.QtCore import QEvent, QRect, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QMenu, QStyle, QStyledItemDelegate

from rex_workspace import design_tokens as t
from rex_workspace.theme import icon, paint_icon
from .supply_tree import SupplyArticleItem, SupplyDeliveryItem


@dataclass(frozen=True)
class RowAction:
    text: str
    asset: str
    invoke: object


class OverrideButtonDelegate(QStyledItemDelegate):
    override_clicked = Signal(object, int)
    restart_clicked = Signal(object)
    photo_clicked = Signal(object, int)

    def _actions(self, item):
        if isinstance(item, SupplyDeliveryItem):
            return [RowAction("Повторить поиск поставки", "retry", partial(self.restart_clicked.emit, item))]
        if not isinstance(item, SupplyArticleItem):
            return []
        parent, row = item.parent(), item.row()
        actions = [
            RowAction("Выбрать принт вручную", "search", partial(self.override_clicked.emit, parent, row)),
        ]
        if item.photo_url:
            actions.insert(0, RowAction("Фото товара", "photo", partial(self.photo_clicked.emit, parent, row)))
        return actions

    @staticmethod
    def _action_rects(cell, count):
        width = t.DENSE_TARGET
        origin = cell.right() + 1 - t.ITEM_GAP - count * width - max(0, count - 1) * t.LABEL_GAP
        top = cell.y() + (cell.height() - width) // 2
        return [QRect(origin + i * (width + t.LABEL_GAP), top, width, width) for i in range(count)]

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        actions = self._actions(index.internalPointer())
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        mouse_over = option.state & QStyle.StateFlag.State_MouseOver
        for action, rect in zip(actions, self._action_rects(option.rect, len(actions))):
            painter.setBrush(QColor(t.HOVER if mouse_over else t.SURFACE_ALT))
            painter.drawRoundedRect(rect, t.RADIUS_SMALL, t.RADIUS_SMALL)
            paint_icon(painter, action.asset, rect)
        painter.restore()

    def editorEvent(self, event, model, option, index):
        if event.type() != QEvent.Type.MouseButtonRelease or event.button() != Qt.MouseButton.LeftButton:
            return False
        actions = self._actions(index.internalPointer())
        for action, rect in zip(actions, self._action_rects(option.rect, len(actions))):
            if rect.contains(event.position().toPoint()):
                action.invoke()
                return True
        return False

    def create_menu(self, view, index, correct_article):
        item = index.internalPointer() if index.isValid() else None
        actions = self._actions(item)
        if isinstance(item, SupplyArticleItem):
            actions.append(RowAction("Уточнить артикул", "edit", partial(correct_article, item)))
        if not actions:
            return None
        menu = QMenu(view)
        for action in actions:
            menu.addAction(icon(action.asset), action.text, action.invoke)
        return menu

    def attach_menu(self, view, correct_article):
        def open_menu(index, position):
            menu = self.create_menu(view, index, correct_article)
            if menu is not None:
                menu.aboutToHide.connect(menu.deleteLater)
                menu.popup(view.viewport().mapToGlobal(position))

        def current_row_menu():
            index = view.currentIndex()
            if index.isValid():
                view.scrollTo(index)
                open_menu(index, view.visualRect(index).center())

        view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        view.customContextMenuRequested.connect(lambda position: open_menu(view.indexAt(position), position))
        view.row_menu_requested.connect(current_row_menu)
