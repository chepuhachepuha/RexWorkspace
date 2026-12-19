"""Print-only settings, background calculation and non-editable sheet preview."""
from __future__ import annotations

import json
from dataclasses import dataclass
from threading import Event
from time import perf_counter

from PySide6.QtCore import QObject, QPointF, QRunnable, Qt, Signal
from PySide6.QtGui import QImage, QPainterPath, QPixmap, QTransform

from . import design_tokens as t
from .articles.core.logger import log_event, operation
from .mug_layout_canvas import MugLayoutCanvas, outline
from .mug_layout_settings import MugLayoutPreferences, MugLayoutPreferencesStore
from .workspace_settings import APP_DIR


@dataclass(frozen=True)
class PrintPreferences(MugLayoutPreferences):
    max_width_cm: float = 0.
    max_height_cm: float = 0.
    output_format: str = "PNG"


class PrintPreferencesStore(MugLayoutPreferencesStore):
    def __init__(self, path=APP_DIR / "print_layout_settings.json"):
        super().__init__(path)

    def load(self):
        base = super().load()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            width = float(data.get("max_width_cm", 0))
            height = float(data.get("max_height_cm", 0))
            fmt = data.get("output_format", "PNG")
            if not (0 <= width <= 200 and 0 <= height <= 200 and fmt in ("PNG", "TIFF", "PDF")):
                raise ValueError
            return PrintPreferences(**vars(base), max_width_cm=width, max_height_cm=height, output_format=fmt)
        except (OSError, ValueError, TypeError, AttributeError):
            return PrintPreferences(**vars(base))


class PrintSignals(QObject):
    finished = Signal(str, int, object)
    failed = Signal(str, int, str)


class PrintLayoutWorker(QRunnable):
    def __init__(self, group, preset, preferences):
        super().__init__()
        self.group_key = group.key
        self.generation = group.generation
        self.paths = tuple(group.paths)
        self.preset = preset
        self.preferences = preferences
        self.cancel = Event()
        self.signals = PrintSignals()
        self.queued_at = perf_counter()

    def run(self):
        with operation("PRINT", "Расчёт по контурам", queued_at=self.queued_at, files=len(self.paths),
                       group=self.group_key, generation=self.generation) as diagnostic:
            try:
                from .print_layout_engine import pack_prints
                prefs = self.preferences
                result = pack_prints(self.paths, self.preset, prefs.margins, prefs.gap_mm,
                                     prefs.max_width_cm, prefs.max_height_cm, self.cancel.is_set)
            except Exception as error:
                diagnostic.update(status="error", error=error)
                self.signals.failed.emit(self.group_key, self.generation, str(error))
            else:
                if self.cancel.is_set():
                    diagnostic["status"] = "cancelled"
                else:
                    diagnostic.update(sheets=len(result.sheets), errors=len(result.errors),
                                      status="partial" if result.errors else "ok")
                    for issue in result.errors:
                        log_event("PRINT", "Ошибка обработки принта", level="WARNING",
                                  file=issue.name, error=issue.error, group=self.group_key)
                self.signals.finished.emit(self.group_key, self.generation, result)


class PrintCanvas(MugLayoutCanvas):
    """Share sheet navigation, zoom and pan. No editable PrintGraphic objects."""

    def _sync_prints(self, result):
        for index, sheet in enumerate(result.sheets):
            for pos in sheet.placements:
                thumb = pos.preview
                pixels = thumb.tobytes()
                image = QImage(pixels, thumb.width, thumb.height, thumb.width*4, QImage.Format.Format_RGBA8888)
                graphic = self.scene().addPixmap(QPixmap.fromImage(image))
                graphic.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
                graphic.setTransform(QTransform.fromScale(pos.width/thumb.width, pos.height/thumb.height))
                graphic.setPos(self.pages[index].pos() + QPointF(pos.x, pos.y))
                graphic.setZValue(2)
                graphic.setToolTip(pos.item.name)
                graphic.setData(1, pos.item.path)
                path = QPainterPath()
                for contour in pos.outlines:
                    x, y = contour[0]
                    if len(contour) == 1:
                        path.addRect(x, y, 1, 1)
                        continue
                    path.moveTo(x + .5, y + .5)
                    for x, y in contour[1:]:
                        path.lineTo(x + .5, y + .5)
                    path.closeSubpath()
                pen = outline(t.PRINT_OUTLINE, t.BORDER)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                stroke = self.scene().addPath(path, pen)
                stroke.setParentItem(graphic)

    def _request_previews(self):
        # Thumbnails have already been prepared on the calculation thread.
        pass
