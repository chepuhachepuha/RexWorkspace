"""Read-only comparison of Trigu photos and the original Articles search results."""

from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QRect, Qt, QThreadPool, Slot
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QHeaderView, QStackedWidget, QStyledItemDelegate, QTableWidget, QTableWidgetItem,
)

from . import design_tokens as t
from .resizer.mockup_preview import MockupImages
from .print_preview import PrintPreview
from .theme import label
from .workflow import DirectionRun, WorkflowJob


@dataclass(frozen=True)
class ComparisonRow:
    caption: str
    photo_url: str
    print_path: str
    original_path: str = ""


def comparison_rows(job: WorkflowJob, run: DirectionRun | None) -> list[ComparisonRow]:
    # file_categories retains the numbered Articles copies even when run.files
    # has since been replaced by resized files or multi-print sheets.
    copies = {}
    if run:
        copies = {Path(path).name: path for path in run.file_categories}
        if not run.stage_index:
            copies.update((Path(path).name, path) for path in run.files)
    rows = []
    positions = job.articles_state.get("positions") or job.search_results
    for index, position in enumerate(positions):
        original = position.get("copied_file") or position.get("matched_path") or ""
        copy = copies.get(Path(original).name, "")
        if run and not copy:
            category = position.get("category") or "Категория не указана"
            if len(copies) == run.position_count or category not in run.categories:
                continue
        article, size, location = job.articles[index] if index < len(job.articles) else ("", "", "")
        caption = " · ".join(filter(None, (
            position.get("article") or article, position.get("size") or size, position.get("location") or location,
        )))
        rows.append(ComparisonRow(
            caption or f"Позиция {index + 1}", position.get("photo_url") or "",
            copy or original, original if copy and copy != original else "",
        ))
    return rows


class _ComparisonDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        # Only visible cells trigger file reads and photo requests.
        view = self.parent()
        row = view.rows[index.row()]
        photo = index.column() == 0
        pixmap = view.photo(row) if photo else view.print_preview(row)
        rect = option.rect.adjusted(t.ITEM_GAP, t.ITEM_GAP, -t.ITEM_GAP, -t.ITEM_GAP)
        caption = rect.adjusted(0, rect.height() - option.fontMetrics.height(), 0, 0)
        rect.setBottom(caption.top() - t.ITEM_GAP)
        painter.save()
        painter.setPen(QColor(t.TEXT))
        text = option.fontMetrics.elidedText(index.data(), Qt.TextElideMode.ElideMiddle, caption.width())
        painter.drawText(caption, Qt.AlignmentFlag.AlignCenter, text)
        if pixmap is None or pixmap.isNull():
            message = "Фото недоступно" if row.photo_url else "Нет фото Trigu"
            if not photo:
                message = "Принт недоступен"
            painter.setPen(QColor(t.MUTED))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "Загрузка…" if pixmap is None else message)
        else:
            size = pixmap.size().scaled(rect.size(), Qt.AspectRatioMode.KeepAspectRatio)
            target = QRect(rect.topLeft(), size)
            target.moveCenter(rect.center())
            if not photo and pixmap.hasAlphaChannel():
                painter.fillRect(target, QColor(t.NEUTRAL[55]))
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(target, pixmap)
        painter.restore()


class FinalComparison(QStackedWidget):
    def __init__(self):
        super().__init__()
        self.route = None
        self.rows = []
        self.photos = MockupImages(self)
        self.photos.ready.connect(self._photo_ready)
        self.failed_photos = set()
        self.prints = OrderedDict()
        self.loading = None
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Фото Trigu", "Найденный принт"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setItemDelegate(_ComparisonDelegate(self))
        self.addWidget(self.table)
        empty = label("Для этого результата нет данных поиска.", "muted")
        empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.addWidget(empty)
        self.setCurrentIndex(1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        side = min(t.RESIZER_PREVIEW_WIDTH, event.size().width() // 2)
        self.table.verticalHeader().setDefaultSectionSize(side + self.table.fontMetrics().height() + t.ITEM_GAP)

    def set_rows(self, route, rows):
        if route == self.route and rows == self.rows:
            return
        self.route, self.rows = route, rows
        self.photos.retain_routes({route})
        self.failed_photos.clear()
        self.prints.clear()
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            for column, (caption, tip) in enumerate((
                (row.caption, row.caption), (Path(row.print_path).name, row.print_path),
            )):
                item = QTableWidgetItem(caption)
                item.setToolTip(tip)
                self.table.setItem(index, column, item)
        self.table.scrollToTop()
        self.setCurrentIndex(0 if rows else 1)

    def photo(self, row):
        if not row.photo_url or row.photo_url in self.failed_photos:
            return QPixmap()
        return self.photos.get((self.route, "final", row.photo_url))

    def _photo_ready(self, key, pixmap):
        if key[0] == self.route:
            if pixmap.isNull():
                self.failed_photos.add(key[2])
            self.table.viewport().update()

    def showEvent(self, event):
        super().showEvent(event)
        self.failed_photos.clear()
        self.prints.clear()

    def print_preview(self, row):
        if row in self.prints:
            self.prints.move_to_end(row)
            return self.prints[row]
        if self.loading is None:
            # Repaint after each read so a fast scroll skips off-screen rows.
            self.loading = PrintPreview(row, row.print_path, row.original_path)
            self.loading.signals.ready.connect(self._print_ready)
            QThreadPool.globalInstance().start(self.loading)
        return None

    @Slot(object, QImage)
    def _print_ready(self, row, image):
        self.loading = None
        if row in self.rows:
            self.prints[row] = QPixmap.fromImage(image)
            if len(self.prints) > 32:
                self.prints.popitem(last=False)
        self.table.viewport().update()
