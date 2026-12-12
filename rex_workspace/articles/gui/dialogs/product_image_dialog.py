from PySide6.QtCore import QTimer, Qt, QUrl
from PySide6.QtGui import QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QDialog, QLabel, QVBoxLayout


_IMAGE_CACHE: dict[str, QPixmap] = {}


class ProductImageDialog(QDialog):
    """Small asynchronous preview for an image supplied by the Trigu API."""

    def __init__(self, photo_url: str, article: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Фото товара — {article}")
        self.setMinimumSize(320, 320)
        self._photo_url = str(photo_url or "").strip()
        self._reply = None
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(self._on_timeout)

        layout = QVBoxLayout(self)
        self.image_label = QLabel("Загрузка изображения…", self)
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setWordWrap(True)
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
            self.image_label.setText("Не удалось загрузить изображение товара.")
            reply.deleteLater()
            return
        pixmap = QPixmap()
        if not pixmap.loadFromData(reply.readAll()):
            self.image_label.setText("Сервис вернул изображение в неподдерживаемом формате.")
            reply.deleteLater()
            return
        _IMAGE_CACHE[self._photo_url] = pixmap
        self._show_pixmap(pixmap)
        reply.deleteLater()

    def _show_pixmap(self, pixmap: QPixmap):
        scaled = pixmap.scaled(
            700, 700, Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.image_label.setPixmap(scaled)
        self.resize(max(320, scaled.width() + 28), max(320, scaled.height() + 28))

    def closeEvent(self, event):
        if self._reply and self._reply.isRunning():
            self._reply.abort()
        super().closeEvent(event)
