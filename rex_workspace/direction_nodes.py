"""Connected cards for editing a supply direction."""

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QLabel, QSizePolicy, QVBoxLayout, QWidget

from . import design_tokens as t
from .theme import WrappedText, inset


class DirectionNode(QFrame):
    def __init__(self, title, parent=None):
        super().__init__(parent)
        self.setObjectName("panel")
        self.setAccessibleName(title)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.setMinimumWidth(t.DIRECTION_NODE_MIN_WIDTH)
        self.content = QVBoxLayout(self)
        inset(self.content, t.PANEL_INSET)
        self.content.setSpacing(t.ITEM_GAP)
        heading = QLabel(title)
        heading.setObjectName("sectionTitle")
        self.content.addWidget(heading)


class DirectionCanvas(QWidget):
    """Draw links in the gaps between the direction's interactive cards."""

    def __init__(self):
        super().__init__()
        self.links = []

    def connect_nodes(self, source, target, *, branch=False):
        self.links.append((source, target, branch))
        self.update()

    def disconnect_node(self, node):
        self.links[:] = [link for link in self.links if node not in link[:2]]
        self.update()

    def event(self, event):
        if event.type() == QEvent.Type.LayoutRequest:
            self.update()
        return super().event(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(t.CONTROL_MARK), t.BORDER))
        for source, target, branch in self.links:
            if not source.isVisible() or not target.isVisible():
                continue
            src = source.geometry()
            dst = target.geometry()
            start = QPointF(src.right(), src.top() + t.ROW_HEIGHT)
            end = QPointF(dst.left(), dst.top() + t.ROW_HEIGHT)
            if branch:
                start = QPointF(src.center().x(), src.bottom())
                gutter = src.left() - t.PANEL_INSET
                line = QPainterPath(start)
                line.lineTo(start.x(), start.y() + t.LABEL_GAP)
                line.lineTo(gutter, start.y() + t.LABEL_GAP)
                line.lineTo(gutter, end.y())
                line.lineTo(end)
            else:
                middle = (start.x() + end.x()) / 2
                line = QPainterPath(start)
                line.cubicTo(middle, start.y(), middle, end.y(), end.x(), end.y())
            painter.drawPath(line)
        painter.end()


def show_selection(combo, caption):
    """Keep every checked label readable below the selector."""
    summary = WrappedText("", caption)
    summary.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def refresh():
        values = combo.checked_values()
        summary.setPlainText("\n".join(values))
        summary.setVisible(bool(values))

    combo.selection_changed.connect(refresh)
    combo.model().modelReset.connect(refresh)
    refresh()
    return summary
