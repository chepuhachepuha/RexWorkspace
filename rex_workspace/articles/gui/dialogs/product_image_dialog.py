from PySide6.QtCore import QSize, QTimer, Qt, QUrl
from PySide6.QtGui import QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QDialog, QLabel, QSizePolicy, QVBoxLayout

from rex_workspace import design_tokens as t
from rex_workspace.theme import inset, set_ui


_IMAGE_CACHE: dict[str, QPixmap] = {}


class ProductImageDialog(QDialog):
    """Small asynchronous preview for an image supplied by the Trigu API."""

    def __init__(self, photo_url: str, article: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Фото товара — {article}")
        self.setMinimumSize(320, 320)
        self._photo_url = str(photo_url or "").strip()
        self._reply = None
        self._source_pixmap = QPixmap()
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(self._on_timeout)

        layout = QVBoxLayout(self)
        inset(layout, t.DIALOG_INSET)
        self.image_label = QLabel("Загрузка изображения…", self)
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setWordWrap(True)
        self.image_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        layout.addWidget(self.image_label)

        if self._photo_url in _IMAGE_CACHE:
            self._show_pixmap(_IMAGE_CACHE[self._photo_url])
        else:
            self._load_image()

    def _load_image(self):
        self._network = QNetworkAccessManager(self)
        request = QNetworkRequest(QUrl(self._photo_url))
        self._reply = self._network.get(request)
        self._reply.finished.connect(self._on_finished)
        self._timeout.start(20_000)

    def _on_timeout(self):
        if self._reply and self._reply.isRunning():
            self._reply.abort()

    def _on_finished(self):
        self._timeout.stop()
        reply = self._reply
        self._reply = None
        if reply is None:
            return
        if reply.error() != QNetworkReply.NetworkError.NoError:
            set_ui(self.image_label, tone="danger")
            self.image_label.setText("Не удалось загрузить изображение товара.")
            reply.deleteLater()
            return
        pixmap = QPixmap()
        if not pixmap.loadFromData(reply.readAll()):
            set_ui(self.image_label, tone="danger")
            self.image_label.setText("Сервис вернул изображение в неподдерживаемом формате.")
            reply.deleteLater()
            return
        _IMAGE_CACHE[self._photo_url] = pixmap
        self._show_pixmap(pixmap)
        reply.deleteLater()

    def _show_pixmap(self, pixmap: QPixmap):
        self._source_pixmap = pixmap
        limit = self.screen().availableGeometry().size() - QSize(2 * t.DIALOG_INSET, 2 * t.DIALOG_INSET + t.ROW_HEIGHT)
        target = pixmap.size().scaled(limit.boundedTo(QSize(700, 700)), Qt.AspectRatioMode.KeepAspectRatio)
        self.resize((target + QSize(2 * t.DIALOG_INSET, 2 * t.DIALOG_INSET)).expandedTo(self.minimumSize()))
        self._fit_image()

    def _fit_image(self):
        if not self._source_pixmap.isNull():
            target = self.image_label.contentsRect().size().boundedTo(self._source_pixmap.size())
            self.image_label.setPixmap(self._source_pixmap.scaled(
                target, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            ))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_image()

    def closeEvent(self, event):
        if self._reply and self._reply.isRunning():
            self._reply.abort()
        super().closeEvent(event)
