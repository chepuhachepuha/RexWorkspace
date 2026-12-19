"""Workflow-scoped Trigu image previews with a memory-only cache."""

from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QObject, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QGuiApplication, QImageReader, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QLabel

from .. import design_tokens as t
from ..articles.core.logger import log_event
from ..workflow import WorkflowStage


def articles_photo_keys(workflow):
    if not workflow:
        return {}
    matches = {}
    for job in workflow.jobs_for(WorkflowStage.ARTICLES_REVIEW):
        for position in job.articles_state.get("positions", ()):
            source = position.get("copied_file")
            if position.get("status") != "Найден" or not source:
                continue
            path = Path(source).resolve()
            key = ((job.job_id, "articles"), str(path), position.get("photo_url"))
            matches.setdefault(path, []).append(key)
    return {
        path: keys[0] for path, keys in matches.items()
        if len(keys) == 1 and keys[0][2]
    }


class MockupImages(QObject):
    ready = Signal(object, QPixmap)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.network = QNetworkAccessManager(self)
        self.images = OrderedDict()
        self.pending = {}

    def get(self, key):
        if key in self.images:
            self.images.move_to_end(key)
            return self.images[key]
        if key in self.pending:
            return None
        url = QUrl(key[2])
        if url.scheme() not in {"http", "https"} or not url.host():
            return QPixmap()
        request = QNetworkRequest(url)
        request.setRawHeader(b"Accept", b"image/*")
        request.setTransferTimeout(20_000)
        reply = self.network.get(request)
        self.pending[key] = reply
        reply.downloadProgress.connect(
            lambda received, total: reply.abort() if max(received, total) > 16 * 1024 * 1024 else None
        )
        reply.finished.connect(lambda: self._finish(key, reply))
        return None

    def _finish(self, key, reply):
        if self.pending.get(key) is not reply:
            reply.deleteLater()
            return
        del self.pending[key]
        pixmap = QPixmap()
        if reply.error() == QNetworkReply.NetworkError.NoError:
            buffer = QBuffer()
            buffer.setData(reply.readAll())
            buffer.open(QIODevice.OpenModeFlag.ReadOnly)
            reader = QImageReader(buffer)
            reader.setAutoTransform(True)
            size = reader.size()
            limit = 2 * t.RESIZER_MOCKUP_SIZE
            if size.isValid() and (size.width() > limit or size.height() > limit):
                reader.setScaledSize(size.scaled(QSize(limit, limit), Qt.AspectRatioMode.KeepAspectRatio))
            pixmap = QPixmap.fromImage(reader.read())
        if not pixmap.isNull():
            self.images[key] = pixmap
            if len(self.images) > 64:
                self.images.popitem(last=False)
        else:
            log_event(
                "RESIZER", "Не удалось загрузить мокап Trigu", level="WARNING",
                host=reply.url().host(), network_error=reply.error().name,
                http_status=reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute),
            )
        reply.deleteLater()
        self.ready.emit(key, pixmap)

    def retain_routes(self, routes):
        for key in list(self.images):
            if key[0] not in routes:
                del self.images[key]
        for key in list(self.pending):
            if key[0] not in routes:
                self.pending.pop(key).abort()


def mockup_label(size, parent=None, *, popup=False):
    flags = Qt.WindowType.ToolTip if popup else Qt.WindowType.Widget
    label = QLabel(parent, flags)
    label.setObjectName("imagePreview")
    label.setAccessibleName("Мокап товара")
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setFixedSize(size, size)
    label.setWordWrap(True)
    if popup:
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    return label


def show_mockup(label, pixmap):
    if pixmap is None:
        label.setText("Загрузка мокапа…")
    elif pixmap.isNull():
        label.setText("Мокап недоступен")
    else:
        label.setPixmap(pixmap.scaled(
            label.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        ))


def show_thumbnail(popup, widget, rect):
    """Place a hover preview beside the target, including on secondary screens."""
    origin = widget.mapToGlobal(rect.topLeft())
    screen = QGuiApplication.screenAt(widget.mapToGlobal(rect.center())) or widget.screen()
    bounds = screen.availableGeometry()
    x = origin.x() + rect.width() + t.ITEM_GAP
    if x + popup.width() > bounds.right() + 1:
        x = origin.x() - popup.width() - t.ITEM_GAP
    popup.move(
        max(bounds.left(), min(x, bounds.right() - popup.width() + 1)),
        max(bounds.top(), min(origin.y(), bounds.bottom() - popup.height() + 1)),
    )
    popup.show()
