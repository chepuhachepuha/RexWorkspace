"""Spreadsheet viewport with frozen panes and Google cell formatting."""
from bisect import bisect_right
from itertools import accumulate

from PySide6.QtCore import QEvent, QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QAbstractScrollArea, QToolTip

from . import design_tokens as t
from .order_counts import address, scalar


def rgb(color, fallback):
    if color is None:
        return QColor(fallback)
    return QColor.fromRgbF(*(color.get(channel, 0) for channel in ("red", "green", "blue")))


class SheetGrid(QAbstractScrollArea):
    selected = Signal(int, int)
    edit_requested = Signal(str)
    zoom_requested = Signal(int)
    select_bindings = Signal()
    delete_bindings = Signal()
    move_requested = Signal(int, int)

    def __init__(self):
        super().__init__()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Ячейки Google Sheets")
        self.model = None
        self.scale = 1.0
        self.highlights = set()
        self.binding_labels = None
        self.binding_points = None
        self.start = self.end = (0, 0)
        self.gutter = t.ROW_HEIGHT + t.PANEL_INSET
        self.header = t.DENSE_TARGET

    def load(self, model):
        self.model = model
        self.binding_labels = None
        self.binding_points = None
        self.highlights.clear()
        self.start = self.end = (0, 0)
        self.horizontalScrollBar().setValue(0)
        self.verticalScrollBar().setValue(0)
        self.geometry_changed()

    def geometry_changed(self):
        if not self.model:
            return
        grid = self.model.grid
        self.xs = list(accumulate((round(self.scale * self.model.widths.get(i, 100))
                                   for i in range(grid["columnCount"])), initial=0))
        self.ys = list(accumulate((round(self.scale * self.model.heights.get(i, 21))
                                   for i in range(grid["rowCount"])), initial=0))
        self.fx = grid.get("frozenColumnCount", 0)
        self.fy = grid.get("frozenRowCount", 0)
        width, height = self.viewport().width()-self.gutter, self.viewport().height()-self.header
        if self.xs[self.fx] > width - t.ROW_HEIGHT:
            self.fx = 0
        if self.ys[self.fy] > height - t.ROW_HEIGHT:
            self.fy = 0
        for bar, size, positions, fixed in (
            (self.horizontalScrollBar(), width, self.xs, self.fx),
            (self.verticalScrollBar(), height, self.ys, self.fy),
        ):
            bar.setRange(0, max(0, positions[-1]-size))
            bar.setPageStep(max(1, size-positions[fixed]))
            bar.setSingleStep(t.ROW_HEIGHT)
        self.viewport().update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.geometry_changed()

    def scrollContentsBy(self, dx, dy):
        self.viewport().update()

    def wheelEvent(self, event):
        if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier):
            self.zoom_requested.emit(1 if event.angleDelta().y() > 0 else -1)
            event.accept()
        else:
            super().wheelEvent(event)

    def hit(self, point):
        x, y = point.x()-self.gutter, point.y()-self.header
        if not self.model or x < 0 or y < 0:
            return None
        if x >= self.xs[self.fx]:
            x += self.horizontalScrollBar().value()
        if y >= self.ys[self.fy]:
            y += self.verticalScrollBar().value()
        if x < self.xs[-1] and y < self.ys[-1]:
            return tuple(self.model.span(bisect_right(self.ys, y)-1, bisect_right(self.xs, x)-1)[:2])

    def focus_cell(self, row, col):
        self.binding_points = None
        rect = self.model.span(row, col)
        self.start = self.end = tuple(rect[:2])
        for index, fixed, axis, bar in (
            (rect[1], self.fx, self.xs, self.horizontalScrollBar()),
            (rect[0], self.fy, self.ys, self.verticalScrollBar()),
        ):
            if index >= fixed:
                offset = axis[index] - axis[fixed]
                if not bar.value() <= offset < bar.value()+bar.pageStep()-t.ROW_HEIGHT:
                    bar.setValue(offset)
        self.selected.emit(*self.start)
        self.viewport().update()

    def selection(self):
        a, b = self.model.span(*self.start), self.model.span(*self.end)
        return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]

    def mousePressEvent(self, event):
        point = self.hit(event.position())
        if point:
            self.binding_points = None
            if self.binding_labels is not None and event.modifiers() & Qt.ShiftModifier:
                self.end = point
                self.viewport().update()
                return
            self.start = self.end = point
            self.viewport().update()
            self.selected.emit(*point)

    def mouseMoveEvent(self, event):
        point = self.hit(event.position())
        if point and event.buttons() & Qt.MouseButton.LeftButton:
            self.end = point
            self.viewport().update()

    def mouseDoubleClickEvent(self, event):
        if self.binding_labels is None and self.hit(event.position()):
            self.edit_requested.emit("")

    def viewportEvent(self, event):
        if event.type() == QEvent.Type.ToolTip and self.binding_labels is not None:
            point = self.hit(event.pos())
            if point in self.binding_labels:
                QToolTip.showText(event.globalPos(), self.binding_labels[point][1], self.viewport())
                return True
        return super().viewportEvent(event)

    def keyPressEvent(self, event):
        if not self.model:
            return
        row, col, bottom, right = self.model.span(*self.start)
        moves = {Qt.Key.Key_Left: (row, col-1), Qt.Key.Key_Right: (row, right),
                 Qt.Key.Key_Up: (row-1, col), Qt.Key.Key_Down: (bottom, col)}
        if self.binding_labels is not None:
            if event.key() in (Qt.Key_Backspace, Qt.Key_Delete):
                self.delete_bindings.emit()
                return
            if event.key() == Qt.Key_A and event.modifiers() & (Qt.ControlModifier | Qt.MetaModifier):
                self.select_bindings.emit()
                return
            if event.key() in moves and event.modifiers() & Qt.AltModifier:
                r, c = moves[event.key()]
                self.move_requested.emit((r > row) - (r < row), (c > col) - (c < col))
                return
            if event.key() not in moves:
                super().keyPressEvent(event)
                return
        if event.key() in moves:
            r, c = moves[event.key()]
            if 0 <= r < len(self.ys)-1 and 0 <= c < len(self.xs)-1:
                self.focus_cell(r, c)
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_F2):
            self.edit_requested.emit("")
        elif event.key() in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
            self.edit_requested.emit("\b")
        elif event.text().isprintable() and event.text():
            self.edit_requested.emit(event.text())
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self.viewport())
        painter.fillRect(self.viewport().rect(), QColor(t.SURFACE))
        if not self.model:
            return
        width, height = self.viewport().width(), self.viewport().height()
        divider_x = self.gutter+self.xs[self.fx]
        divider_y = self.header+self.ys[self.fy]
        xparts = [(0, self.fx, self.gutter, divider_x, 0),
                  (self.fx, len(self.xs)-1, divider_x, width, self.horizontalScrollBar().value())]
        yparts = [(0, self.fy, self.header, divider_y, 0),
                  (self.fy, len(self.ys)-1, divider_y, height, self.verticalScrollBar().value())]
        selection = self.selection()
        bounds = {}
        for merge in self.model.merges:
            for r in range(merge[0], merge[2]):
                for c in range(merge[1], merge[3]):
                    bounds[r, c] = merge
        for first, end, left, right, dx in xparts:
            x = self.gutter-dx
            cols = range(max(first, bisect_right(self.xs, left-x)-1), min(end, bisect_right(self.xs, right-x)))
            painter.setClipRect(QRect(left, 0, right-left, self.header))
            painter.setPen(QColor(t.MUTED))
            painter.setFont(self.font())
            for c in cols:
                painter.drawText(QRect(x+self.xs[c], 0, self.xs[c+1]-self.xs[c], self.header),
                                 Qt.AlignmentFlag.AlignCenter, address(0, c)[:-1])
            for begin, stop, top, bottom, dy in yparts:
                y = self.header-dy
                rows = range(max(begin, bisect_right(self.ys, top-y)-1), min(stop, bisect_right(self.ys, bottom-y)))
                painter.setClipRect(QRect(0, top, self.gutter, bottom-top))
                painter.setPen(QColor(t.MUTED))
                painter.setFont(self.font())
                for r in rows:
                    painter.drawText(QRect(0, y+self.ys[r], self.gutter, self.ys[r+1]-self.ys[r]),
                                     Qt.AlignmentFlag.AlignCenter, str(r+1))
                painter.setClipRect(QRect(left, top, right-left, bottom-top))
                painted = set()
                for r in rows:
                    for c in cols:
                        i, j, k, l = bounds.get((r, c), (r, c, r+1, c+1))
                        if (i, j) in painted:
                            continue
                        painted.add((i, j))
                        rect = QRect(x+self.xs[j], y+self.ys[i], self.xs[l]-self.xs[j], self.ys[k]-self.ys[i])
                        if not rect.isEmpty():
                            selected = selection[0] <= i < selection[2] and selection[1] <= j < selection[3]
                            if self.binding_points is not None:
                                selected = (i, j) in self.binding_points
                            self.paint_cell(painter, rect, i, j, selected)

    def paint_cell(self, painter, rect, row, col, selected):
        cell = self.model.cells.get((row, col), {})
        style = cell.get("effectiveFormat", {})
        text = style.get("textFormat", {})
        name = address(row, col)
        preview = self.model.preview
        value = preview.values.get(name, scalar(cell))
        display = preview.display.get(name, value if name in preview.values else cell.get("formattedValue", value))
        background = style.get("backgroundColor")
        binding = None
        if self.binding_labels is not None:
            binding = self.binding_labels.get((row, col))
            if isinstance(value, (int, float)) or str(value).startswith("="):
                display = None
        if name in preview.fills:
            fill = preview.fills[name] or {}
            background = fill.get("rgbColor")
        painter.fillRect(rect, rgb(background, "white"))
        if binding:
            painter.fillRect(rect, QColor(t.WARNING_SURFACE if binding[2] else t.SELECTED))
        if not self.model.grid.get("hideGridlines"):
            painter.setPen(QColor("lightgray"))
            painter.drawRect(rect.adjusted(0, 0, -1, -1))
        for edge, border in style.get("borders", {}).items():
            kind = border.get("style", "NONE")
            if kind == "NONE":
                continue
            pen = QPen(rgb(border.get("color"), "black"), {"SOLID_THICK": 3, "SOLID_MEDIUM": 2}.get(kind, 1))
            if kind in ("DOTTED", "DASHED"):
                pen.setStyle(Qt.PenStyle.DotLine if kind == "DOTTED" else Qt.PenStyle.DashLine)
            painter.setPen(pen)
            sides = {"top": (rect.topLeft(), rect.topRight()), "bottom": (rect.bottomLeft(), rect.bottomRight()),
                     "left": (rect.topLeft(), rect.bottomLeft()), "right": (rect.topRight(), rect.bottomRight())}
            painter.drawLine(*sides[edge])
        if binding:
            font = self.font()
            font.setPixelSize(max(1, round(t.TYPE_CAPTION[0] * self.scale)))
            width = max(0, rect.width()-t.ITEM_GAP)
            while font.pixelSize() > round((t.TYPE_CAPTION[0]-t.CONTROL_FRAME)*self.scale) and font.pixelSize() > 1:
                if QFontMetrics(font).horizontalAdvance(binding[0]) <= width:
                    break
                font.setPixelSize(font.pixelSize()-1)
            painter.setFont(font)
            painter.setPen(QColor(t.WARNING if binding[2] else t.TEXT))
            message = QFontMetrics(font).elidedText(binding[0], Qt.ElideRight, width)
            painter.drawText(rect, Qt.AlignCenter, message)
        elif display is not None:
            font = QFont(text.get("fontFamily", "Arial"))
            font.setPixelSize(max(1, round(text.get("fontSize", 10)*self.scale*4/3)))
            font.setBold(text.get("bold", False))
            font.setItalic(text.get("italic", False))
            font.setUnderline(text.get("underline", False))
            font.setStrikeOut(text.get("strikethrough", False))
            painter.setFont(font)
            painter.setPen(rgb(text.get("foregroundColor"), "black"))
            align = Qt.AlignmentFlag
            horizontal = style.get("horizontalAlignment", "RIGHT" if isinstance(value, (int, float)) else "LEFT")
            flags = {"CENTER": align.AlignHCenter, "RIGHT": align.AlignRight}.get(horizontal, align.AlignLeft)
            flags |= {"TOP": align.AlignTop, "MIDDLE": align.AlignVCenter}.get(style.get("verticalAlignment"), align.AlignBottom)
            if style.get("wrapStrategy") == "WRAP":
                flags = int(flags) | int(Qt.TextFlag.TextWordWrap)
            painter.drawText(rect.adjusted(2, 0, -2, 0), flags, str(display))
        if name in preview.values and self.model.raw(name) != value:
            painter.fillRect(QRect(rect.left(), rect.top(), t.LABEL_GAP, rect.height()), QColor(t.SUCCESS))
        shift = self.model.marked_shift(row, col)
        if shift:
            colors = (t.ACCENT_ACTIVE, t.SUCCESS, t.WARNING, t.INFO)
            index = self.model.shift_config["names"].index(shift)
            painter.fillRect(QRect(rect.left(), rect.top(), rect.width(), t.CONTROL_FRAME),
                             QColor(colors[index % len(colors)]))
        if selected or name in self.highlights or name in preview.conflicts:
            color = QColor(t.WARNING if name in self.highlights or name in preview.conflicts else t.ACCENT_ACTIVE)
            painter.setPen(QPen(color, t.CONTROL_FRAME))
            painter.drawRect(rect.adjusted(1, 1, -1, -1))
            color.setAlpha(65)
            painter.fillRect(rect, color)
