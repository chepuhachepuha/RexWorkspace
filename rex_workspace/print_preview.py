"""Background print previews shared by final comparison and layout hover."""

from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Qt, Signal
from PySide6.QtGui import QImage, QImageReader

from . import design_tokens as t
from .resizer.print_formats import DOCUMENT_EXTENSIONS, document_preview


def read_print(path: str) -> QImage:
    limit = 2 * t.RESIZER_PREVIEW_WIDTH
    if Path(path).suffix.casefold() in DOCUMENT_EXTENSIONS:
        _, _, width, height, pixels, _ = document_preview(path, limit)
        return QImage(pixels, width, height, width * 4, QImage.Format.Format_RGBA8888_Premultiplied).copy()
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    size = reader.size()
    if max(size.width(), size.height()) > limit:
        reader.setScaledSize(size.scaled(limit, limit, Qt.AspectRatioMode.KeepAspectRatio))
    return reader.read()


class _PrintSignals(QObject):
    ready = Signal(object, QImage)


class PrintPreview(QRunnable):
    def __init__(self, key, *paths):
        super().__init__()
        self.key, self.paths = key, paths
        self.signals = _PrintSignals()

    def run(self):
        image = QImage()
        for path in self.paths:
            if not path:
                continue
            try:
                image = read_print(path)
            except (ValueError, RuntimeError, OSError, IndexError, ArithmeticError):
                continue
            if not image.isNull():
                break
        self.signals.ready.emit(self.key, image)
