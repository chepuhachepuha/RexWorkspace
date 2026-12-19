"""Read-only hover previews for layout file lists and sheet graphics."""

from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QRect, Qt, QThreadPool, QTimer, Slot
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QFrame, QVBoxLayout

from . import design_tokens as t
from .print_preview import PrintPreview
from .resizer.mockup_preview import MockupImages, articles_photo_keys, mockup_label, show_thumbnail
from .theme import inset, label
from .workflow import WorkflowStage


def layout_photo_urls(job, run):
    """Match the numbered Articles output, independent of the tool's output order."""
    resized = WorkflowStage.RESIZER_REVIEW.value in run.stages[:run.stage_index]
    urls = {}
    for position in job.articles_state.get("positions", ()):
        if not position.get("copied_file"):
            continue
        path = Path(position["copied_file"])
        name = f"{path.stem}_print_300dpi{path.suffix}" if resized else path.name
        urls[name] = None if name in urls else position.get("photo_url")
    return {
        Path(path).name: url for path in run.files
        if (url := run.file_photos.get(path) or urls.get(Path(path).name))
    }


class LayoutHover(QObject):
    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.photos = MockupImages(self)
        self.photos.ready.connect(self._photo_ready)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(t.HOVER_DELAY_MS)
        self.timer.timeout.connect(self._show)
        self.popup = QFrame(page, Qt.WindowType.ToolTip | Qt.WindowType.WindowTransparentForInput)
        self.popup.setObjectName("softPanel")
        self.popup.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.popup.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        layout = QVBoxLayout(self.popup)
        inset(layout, t.ITEM_GAP)
        layout.setSpacing(t.LABEL_GAP)
        self.image = mockup_label(t.RESIZER_MOCKUP_THUMBNAIL, self.popup)
        self.caption = label("", "muted")
        self.caption.setFixedWidth(self.image.width())
        layout.addWidget(self.image)
        layout.addWidget(self.caption)
        self.target = self.photo_key = self.source = None
        self.generation = 0
        for view in (page.print_list, page.canvas):
            view.viewport().setMouseTracking(True)
            view.viewport().installEventFilter(self)
            view.verticalScrollBar().valueChanged.connect(self.dismiss)
            view.horizontalScrollBar().valueChanged.connect(self.dismiss)
        page.print_list.model().modelAboutToBeReset.connect(self.dismiss)

    def dismiss(self):
        self.generation += 1
        self.timer.stop()
        self.popup.hide()
        self.image.clear()
        self.target = self.photo_key = self.source = None

    def eventFilter(self, widget, event):
        kind = event.type()
        if kind == QEvent.Type.MouseMove and not event.buttons():
            self._move(widget, event.position().toPoint())
        elif kind == QEvent.Type.ToolTip and self.target:
            return True
        elif kind in (QEvent.Type.Leave, QEvent.Type.Hide, QEvent.Type.MouseButtonPress,
                      QEvent.Type.Wheel, QEvent.Type.NativeGesture, QEvent.Type.Resize,
                      QEvent.Type.ContextMenu, QEvent.Type.WindowDeactivate):
            self.dismiss()
        return False

    def _move(self, widget, point):
        page = self.page
        source = None
        if widget is page.print_list.viewport():
            item = page.print_list.itemAt(point)
            if not item:
                self.dismiss()
                return
            path = item.data(Qt.ItemDataRole.UserRole)
            caption = item.toolTip()
            anchor = page.print_list.visualItemRect(item)
        else:
            graphic = page.canvas.itemAt(point)
            if graphic and graphic.parentItem():
                graphic = graphic.parentItem()
            if not graphic or not graphic.data(1) or page.canvas.space_pressed:
                self.dismiss()
                return
            path = graphic.data(1)
            caption = graphic.toolTip() or Path(path).name
            anchor = QRect(point.x(), point.y(), t.ITEM_GAP, t.ITEM_GAP)
            if hasattr(graphic, "pixmap"):
                source = graphic.pixmap()
        target = (widget, path, caption)
        self.anchor = anchor
        if target == self.target:
            return
        self.dismiss()
        self.target, self.source = target, source
        self.timer.start()

    def _show(self):
        group = self.page.current_group()
        if not self.target or not group or not self.page.isVisible():
            return
        widget, path, caption = self.target
        self.caption.setText(caption)
        self.image.setText("Загрузка…")
        self.popup.adjustSize()
        show_thumbnail(self.popup, widget, self.anchor)
        if group.workflow_id:
            url = group.photo_urls.get(Path(path).name)
            if url:
                self.photo_key = ((group.workflow_id, group.source_node), path, url)
        else:
            self.photo_key = articles_photo_keys(self.page.workflow).get(Path(path))
        if self.photo_key:
            pixmap = self.photos.get(self.photo_key)
            if pixmap is None:
                return
            self._photo_ready(self.photo_key, pixmap)
        else:
            self._show_print()

    def _photo_ready(self, key, pixmap):
        if key == self.photo_key and self.target:
            if pixmap.isNull():
                self._show_print()
            else:
                self._display(pixmap, photo=True)

    def _show_print(self):
        if self.source is not None:
            self._display(self.source)
            return
        worker = PrintPreview(self.generation, self.target[1])
        worker.signals.ready.connect(self._print_ready)
        QThreadPool.globalInstance().start(worker)

    @Slot(object, QImage)
    def _print_ready(self, generation, image):
        if generation == self.generation and self.target:
            self._display(QPixmap.fromImage(image))

    def _display(self, pixmap, *, photo=False):
        if pixmap.isNull():
            self.image.setText("Принт недоступен")
            return
        self.image.setAccessibleName("Фото Trigu" if photo else "Принт")
        scaled = pixmap.scaled(self.image.size(), Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
        if not photo and scaled.hasAlphaChannel():
            background = QPixmap(scaled.size())
            background.fill(QColor(t.NEUTRAL[55]))
            with QPainter(background) as painter:
                painter.drawPixmap(0, 0, scaled)
            scaled = background
        self.image.setPixmap(scaled)
