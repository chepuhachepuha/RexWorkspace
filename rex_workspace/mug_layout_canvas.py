"""Interactive scene for the mug layout editor."""

from collections import OrderedDict
from math import ceil, floor, log2, sqrt

from PySide6.QtCore import QEvent, QLineF, QObject, QPoint, QPointF, QRectF, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QImage, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QGraphicsItem, QGraphicsRectItem, QGraphicsSimpleTextItem, QGraphicsScene, QGraphicsView, QMenu

from . import design_tokens as t
from .mug_layout_engine import PRINT_HEIGHT_PX, PRINT_WIDTH_PX, manual_placement_error, normalize_image


class PreviewSignals(QObject):
    ready = Signal(object, object, object)


class PreviewJob(QRunnable):
    def __init__(self, token, key):
        super().__init__()
        self.token = token
        self.key = key
        self.signals = PreviewSignals()

    def run(self):
        path, _, resolution = self.key
        image = QImage()
        try:
            height = max(1, round(resolution * PRINT_HEIGHT_PX / PRINT_WIDTH_PX))
            preview = normalize_image(path, frame_size=(resolution, height))
            image = QImage(preview.tobytes(), preview.width, preview.height,
                           preview.width * 4, QImage.Format.Format_RGBA8888).copy()
        except (OSError, ValueError):
            pass
        self.signals.ready.emit(self.token, self.key, image)


def outline(color, width=1):
    pen = QPen(QColor(color))
    pen.setCosmetic(True)
    pen.setWidth(width)
    return pen


class PrintGraphic(QGraphicsItem):
    rect = QRectF(-PRINT_WIDTH_PX / 2, -PRINT_HEIGHT_PX / 2, PRINT_WIDTH_PX, PRINT_HEIGHT_PX)

    def __init__(self, view, sheet_index, placement):
        super().__init__()
        self.view = view
        self.sheet_index = sheet_index
        self.placement = placement
        self.setZValue(2)
        self.source = placement.item.path, placement.item.source_stamp
        self.setData(1, placement.item.path)

    def boundingRect(self):
        return self.rect

    def paint(self, painter, option, widget=None):
        view = self.view
        selected = self is view.selected
        sheet = view.drop_sheet if self is view.dragged else self.sheet_index
        painter.save()
        if sheet is not None:
            clip = QPainterPath()
            clip.addPolygon(self.mapFromScene(view.pages[sheet].sceneBoundingRect()))
            painter.setClipPath(clip, Qt.ClipOperation.IntersectClip)
        image = view.preview_for(self)
        if image is not None and not image.isNull():
            painter.drawImage(self.rect, image)
        else:
            painter.fillRect(self.rect, QColor(t.SURFACE_ALT))
        painter.restore()
        painter.setPen(outline(t.DANGER if selected and view.drop_error else t.ACCENT if selected else t.CONTROL_MARK,
                               2 if selected else 1))
        painter.drawRect(self.rect)


class MugLayoutCanvas(QGraphicsView):
    remove_requested = Signal(str)
    solo_requested = Signal(str)
    pose_requested = Signal(int, int, object)
    active_changed = Signal(int)
    selection_changed = Signal(bool)
    feedback = Signal(str)
    CACHE_LIMIT = 64 * 1024 * 1024
    SNAP_DISTANCE = 8
    GRID_MIN_SPACING = 16

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setObjectName("mugLayoutCanvas")
        self.setBackgroundBrush(QColor(t.INSET_SURFACE))
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.MinimalViewportUpdate)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.viewport().grabGesture(Qt.GestureType.PinchGesture)
        self.result = None
        self.token = None
        self.pages = []
        self.page_bounds = QRectF()
        self.prints = {}
        self.active_index = 0
        self.mode = "single"
        self.resolution = 256
        self.fit_camera = True
        self.message = ""
        self.selected = self.dragged = None
        self.drop_sheet = None
        self.drop_error = ""
        self.snap_guides = None
        self.pan_position = None
        self.space_pressed = False
        self.allow_remove = True
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)
        self.pending = {}
        self.cache = OrderedDict()
        self.cache_bytes = 0
        self.failed = set()
        self.preview_timer = QTimer(self)
        self.preview_timer.setSingleShot(True)
        self.preview_timer.timeout.connect(self._queue_visible)
        self.edge_timer = QTimer(self)
        self.edge_timer.setInterval(25)
        self.edge_timer.timeout.connect(self._edge_scroll)

    def set_result(self, result, token, index, forced_solo_paths=(), message="", selected_path=None):
        if self.token == token and self.result is result:
            self.message = message
            self._set_active(index)
            self.viewport().update()
            return
        keep_scene = (self.token == token and result is not None and self.result is not None
                      and len(self.pages) == len(result.sheets))
        self._cancel_drag()
        self.pan_position = None
        self.viewport().unsetCursor()
        self._select(None)
        self.result, self.token, self.message = result, token, message
        self.forced_solo_paths = frozenset(forced_solo_paths)
        if keep_scene:
            self._sync_prints(result)
            self._set_active(index)
            self._select(self.prints.get(selected_path))
            self._request_previews()
            self.viewport().update()
            return
        self.scene().clear()
        self.pages.clear()
        self.page_bounds = QRectF()
        self.prints.clear()
        self.active_index = index
        if result and result.sheets:
            heights = [getattr(sheet, "height_px", result.preset.height_px) for sheet in result.sheets]
            w, h = result.preset.width_px, max(heights)
            gap = max(w, h) * 0.09
            columns = ceil(sqrt(len(result.sheets) * h / w))
            left, top, right, _ = result.margins.content_rect(result.preset)
            for sheet_index, height in enumerate(heights):
                row, col = divmod(sheet_index, columns)
                origin = QPointF(col * (w + gap), row * (h + gap))
                page = QGraphicsRectItem(0, 0, w, height)
                page.setData(0, sheet_index)
                page.setPos(origin)
                page.setBrush(QColor(t.PAPER))
                self.scene().addItem(page)
                self.pages.append(page)
                self.page_bounds = self.page_bounds.united(page.sceneBoundingRect())
                bottom = height - result.margins.bottom_px
                guide = QGraphicsRectItem(left, top, right - left, bottom - top, page)
                guide.setPen(outline(t.CONTROL_MARK))
                number = self.scene().addSimpleText(str(sheet_index + 1))
                number.setBrush(QColor(t.MUTED))
                number.setScale(gap / 45)
                number.setPos(origin + QPointF(0, -gap * .8))
            self._sync_prints(result)
            self._set_active(index)
            self.setSceneRect(self.page_bounds.adjusted(-w, -h, w, h))
        else:
            self.setSceneRect(QRectF())
        self._select(self.prints.get(selected_path))
        self.focus_sheet(index, self.mode)

    def _sync_prints(self, result):
        unused = set(self.prints)
        for index, sheet in enumerate(result.sheets):
            for placement in sheet.placements:
                path = placement.item.path
                unused.discard(path)
                graphic = self.prints.get(path)
                if graphic is None:
                    graphic = PrintGraphic(self, index, placement)
                    self.scene().addItem(graphic)
                    self.prints[path] = graphic
                elif graphic.sheet_index == index and graphic.placement == placement:
                    continue
                graphic.sheet_index = index
                graphic.placement = placement
                self._restore_pose(graphic)
        for path in unused:
            self.scene().removeItem(self.prints.pop(path))

    def _set_active(self, index):
        old_index, self.active_index = self.active_index, index
        for i in {old_index, index}:
            if 0 <= i < len(self.pages):
                self.pages[i].setPen(outline(t.ACCENT if i == index else t.DIVIDER, 2 if i == index else 1))

    def focus_sheet(self, index, mode):
        self._set_active(index)
        self.mode = mode
        self.fit_camera = True
        self._fit()

    def _fit(self):
        if self.pages and self.viewport().width() > 24 and self.viewport().height() > 24:
            rect = self.pages[self.active_index].sceneBoundingRect()
            if self.mode == "tiles":
                rect = self.page_bounds
            pad = max(rect.width(), rect.height()) * .035
            self.fitInView(rect.adjusted(-pad, -pad, pad, pad), Qt.AspectRatioMode.KeepAspectRatio)
        self._request_previews()
        self.viewport().update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.fit_camera:
            self._fit()
        else:
            self._request_previews()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "pages"):
            self.setBackgroundBrush(QColor(t.INSET_SURFACE))
            for index, page in enumerate(self.pages):
                active = index == self.active_index
                page.setPen(outline(t.ACCENT if active else t.DIVIDER, 2 if active else 1))
                for guide in page.childItems():
                    guide.setPen(outline(t.CONTROL_MARK))
            for item in self.scene().items():
                if isinstance(item, QGraphicsSimpleTextItem):
                    item.setBrush(QColor(t.MUTED))

    def drawBackground(self, painter, rect):
        super().drawBackground(painter, rect)
        # Double the world-space pitch as the view zooms out to bound the dot count.
        pitch = 2 ** ceil(log2(self.GRID_MIN_SPACING / self.transform().m11()))
        dots = QPolygonF([
            QPointF(x * pitch, y * pitch)
            for y in range(ceil(rect.top() / pitch), floor(rect.bottom() / pitch) + 1)
            for x in range(ceil(rect.left() / pitch), floor(rect.right() / pitch) + 1)
        ])
        painter.setPen(outline(t.DIVIDER, 2))
        painter.drawPoints(dots)

    def drawForeground(self, painter, rect):
        if self.snap_guides:
            index, snap_x, snap_y = self.snap_guides
            page = self.pages[index].sceneBoundingRect()
            center = page.center()
            pen = outline(t.ACCENT)
            pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            if snap_x:
                painter.drawLine(QLineF(center.x(), page.top(), center.x(), page.bottom()))
            if snap_y:
                painter.drawLine(QLineF(page.left(), center.y(), page.right(), center.y()))
        if not self.pages and self.message:
            painter.save()
            painter.resetTransform()
            painter.setPen(QColor(t.MUTED))
            painter.drawText(self.viewport().rect(), Qt.AlignmentFlag.AlignCenter, self.message)
            painter.restore()

    def _zoom(self, position, factor):
        current = self.transform().m11()
        minimum = min(.01, self.viewport().width() / (self.page_bounds.width() * 2),
                      self.viewport().height() / (self.page_bounds.height() * 2))
        scale = max(minimum, min(4.0, current * factor)) / current
        anchor = self.mapToScene(position)
        self.scale(scale, scale)
        offset = self.mapToScene(position) - anchor
        center = self.mapToScene(self.viewport().rect().center())
        self.centerOn(center - offset)
        self.fit_camera = False
        self._request_previews()

    def wheelEvent(self, event):
        if self.pages:
            delta = event.angleDelta().y() or event.pixelDelta().y()
            self._zoom(event.position().toPoint(), 1.2 ** (delta / 120))
        event.accept()

    def viewportEvent(self, event):
        if event.type() == QEvent.Type.NativeGesture and event.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
            if self.pages:
                self._zoom(event.position().toPoint(), max(.1, 1 + event.value()))
            return True
        if event.type() == QEvent.Type.Gesture:
            pinch = event.gesture(Qt.GestureType.PinchGesture)
            if pinch and pinch.lastScaleFactor() > 0 and self.pages:
                self._zoom(pinch.centerPoint().toPoint(), pinch.scaleFactor() / pinch.lastScaleFactor())
                return True
        return super().viewportEvent(event)

    def _request_previews(self):
        if not self.preview_timer.isActive():
            self.preview_timer.start(30)

    def _key(self, graphic):
        return (*graphic.source, self.resolution)

    def preview_for(self, graphic):
        key = self._key(graphic)
        for candidate in (key, *((*key[:2], size) for size in (1024, 256, 128, 64, 32, 16, 8) if size != key[2])):
            if candidate in self.cache:
                self.cache.move_to_end(candidate)
                return self.cache[candidate]
        return None

    def _queue_visible(self):
        if len(self.pending) >= 2 or not self.pages or not self.isVisible():
            return
        visible = self.mapToScene(self.viewport().rect()).boundingRect()
        prints = [item for item in self.scene().items(visible) if isinstance(item, PrintGraphic)]
        desired = 1024 if self.transform().m11() * PRINT_WIDTH_PX > 320 else 256
        while desired > 8 and len(prints) * desired * desired * 4 > self.CACHE_LIMIT // 2:
            desired //= 2
        self.resolution = desired
        limit = self.CACHE_LIMIT // (desired * desired * 8)
        for item in prints[:limit]:
            key = self._key(item)
            if key in self.cache or key in self.failed or key in self.pending:
                continue
            worker = PreviewJob(self.token, key)
            self.pending[key] = worker
            worker.signals.ready.connect(self._preview_ready)
            self.pool.start(worker)
            if len(self.pending) >= 2:
                break

    def _preview_ready(self, token, key, image):
        self.pending.pop(key, None)
        if token == self.token:
            if image.isNull():
                self.failed.add(key)
            else:
                while self.cache and self.cache_bytes + image.sizeInBytes() > self.CACHE_LIMIT:
                    _, old = self.cache.popitem(last=False)
                    self.cache_bytes -= old.sizeInBytes()
                self.cache[key] = image
                self.cache_bytes += image.sizeInBytes()
                for item in self.scene().items(self.mapToScene(self.viewport().rect()).boundingRect()):
                    if isinstance(item, PrintGraphic) and item.source == key[:2]:
                        item.update()
        self._request_previews()

    def showEvent(self, event):
        super().showEvent(event)
        self._request_previews()

    def _restore_pose(self, item):
        item.setPos(self.pages[item.sheet_index].pos() + QPointF(*item.placement.center))
        item.setRotation(item.placement.rotation)
        item.setZValue(3 if item is self.selected else 2)

    def _select(self, item):
        previous = self.selected
        self.selected = item
        if previous:
            previous.setZValue(2)
            previous.update()
        if item:
            item.setZValue(3)
            item.update()
        self.selection_changed.emit(item is not None)

    def _sheet_at(self, point):
        return next((item.data(0) for item in self.scene().items(point) if item.data(0) is not None), None)

    def _print_at(self, position):
        sheet = self._sheet_at(self.mapToScene(position))
        return next((item for item in self.items(position)
                     if isinstance(item, PrintGraphic) and item.sheet_index == sheet), None)

    def mousePressEvent(self, event):
        position = event.position().toPoint()
        if event.button() == Qt.MouseButton.MiddleButton or (
            event.button() == Qt.MouseButton.LeftButton and (self.space_pressed or not self._print_at(position))
        ):
            self.pan_position = position
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            self._select(None)
        elif event.button() == Qt.MouseButton.LeftButton:
            item = self._print_at(position)
            self._select(item)
            self.active_changed.emit(item.sheet_index)
            self.dragged = item
            self.drag_start = position
            self.drag_offset = item.pos() - self.mapToScene(position)
            self.drag_moved = False
            self.drop_sheet = item.sheet_index
            self.drop_error = ""
            item.setZValue(5)
            self.edge_timer.start()
        else:
            return super().mousePressEvent(event)
        self.setFocus()
        event.accept()

    def _pan(self, delta):
        self.fit_camera = False
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
        self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
        self._request_previews()

    def mouseMoveEvent(self, event):
        position = event.position().toPoint()
        if self.pan_position is not None:
            self._pan(position - self.pan_position)
            self.pan_position = position
        elif self.dragged:
            if self.drag_moved or (position - self.drag_start).manhattanLength() >= 4:
                self.drag_moved = True
                self._drag_to(position)
        else:
            super().mouseMoveEvent(event)

    def _drag_to(self, position):
        point = self.mapToScene(position)
        previous = self.drop_sheet
        self.drop_sheet = self._sheet_at(point)
        item = self.dragged
        scene_center = point + self.drag_offset
        guides = None
        self.drop_error = "Перенесите принт на лист"
        if self.drop_sheet is not None:
            page = self.pages[self.drop_sheet]
            self.drop_pose, self.drop_error, axes = self._drop_at_center(
                item.placement, self.drop_sheet, scene_center - page.pos(),
            )
            scene_center = page.pos() + QPointF(*self.drop_pose.center)
            if any(axes):
                guides = (self.drop_sheet, *axes)
            self.pages[self.drop_sheet].setPen(outline(t.DANGER if self.drop_error else t.ACCENT, 2))
        if previous is not None and previous != self.drop_sheet:
            self.pages[previous].setPen(outline(t.ACCENT if previous == self.active_index else t.DIVIDER))
        item.setPos(scene_center)
        item.update()
        self._set_snap_guides(guides)
        self.feedback.emit(self.drop_error)

    def _drop_at_center(self, placement, sheet, center):
        target = self.pages[sheet].rect().center()
        offset = center - target
        tolerance = self.SNAP_DISTANCE / self.transform().m11()
        snap_x, snap_y = abs(offset.x()) <= tolerance, abs(offset.y()) <= tolerance
        trials = [(snap_x, snap_y)]
        if snap_x and snap_y:
            trials.extend(sorted(((True, False), (False, True)),
                                 key=lambda axes: abs(offset.x()) if axes[0] else abs(offset.y())))
        if snap_x or snap_y:
            trials.append((False, False))
        for x, y in trials:
            pose = placement.with_pose(
                (target.x() if x else center.x(), target.y() if y else center.y()), placement.rotation,
            )
            error = manual_placement_error(self.result, sheet, pose)
            if not error:
                return pose, "", (x, y)
        return pose, error, (False, False)

    def _set_snap_guides(self, guides):
        if guides == self.snap_guides:
            return
        previous, self.snap_guides = self.snap_guides, guides
        for state in (previous, guides):
            if state:
                rect = self.mapFromScene(self.pages[state[0]].sceneBoundingRect()).boundingRect()
                self.viewport().update(rect.adjusted(-2, -2, 2, 2))

    def _edge_scroll(self):
        if not self.dragged or not self.drag_moved:
            return
        point = self.viewport().mapFromGlobal(QCursor.pos())
        edge = 30
        dx = 14 if point.x() < edge else -14 if point.x() > self.viewport().width() - edge else 0
        dy = 14 if point.y() < edge else -14 if point.y() > self.viewport().height() - edge else 0
        if dx or dy:
            self._pan(QPoint(dx, dy))
            self._drag_to(point)

    def _cancel_drag(self):
        self.edge_timer.stop()
        self._set_snap_guides(None)
        if self.dragged:
            item, self.dragged = self.dragged, None
            self._restore_pose(item)
            item.update()
            if self.drop_sheet is not None and self.drop_sheet != self.active_index:
                self.pages[self.drop_sheet].setPen(outline(t.DIVIDER))
            self._set_active(self.active_index)
        self.drop_sheet = None
        self.drop_error = ""

    def mouseReleaseEvent(self, event):
        if self.pan_position is not None:
            self.pan_position = None
            self.viewport().unsetCursor()
            if self.mode == "tiles":
                sheet = self._sheet_at(self.mapToScene(event.position().toPoint()))
                if sheet is not None:
                    self.active_changed.emit(sheet)
            return
        if self.dragged and event.button() == Qt.MouseButton.LeftButton:
            if self.drag_moved:
                self._drag_to(event.position().toPoint())
            source, target = self.dragged.sheet_index, self.drop_sheet
            accepted = self.drag_moved and target is not None and not self.drop_error
            pose = self.drop_pose if accepted else None
            self._cancel_drag()
            if accepted:
                self.pose_requested.emit(source, target, pose)
            return
        super().mouseReleaseEvent(event)

    def rotate_selection(self, delta):
        if self.selected is None or self.dragged is not None:
            return
        index, pose = self.selected.sheet_index, self.selected.placement
        self.pose_requested.emit(index, index, pose.with_pose(pose.center, pose.rotation + delta))

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Space:
            self.space_pressed = True
        elif event.key() == Qt.Key.Key_Escape and self.dragged:
            self._cancel_drag()
            self.feedback.emit("")
        else:
            return super().keyPressEvent(event)
        event.accept()

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key.Key_Space:
            self.space_pressed = False
            event.accept()
        else:
            super().keyReleaseEvent(event)

    def focusOutEvent(self, event):
        self.space_pressed = False
        self.pan_position = None
        self.viewport().unsetCursor()
        if self.dragged:
            self._cancel_drag()
            self.feedback.emit("")
        super().focusOutEvent(event)

    def contextMenuEvent(self, event):
        item = self._print_at(event.pos())
        if item is None:
            return
        self._select(item)
        path = item.placement.item.path
        menu = QMenu(self)
        solo = menu.addAction("Переместить отдельно")
        solo.setEnabled(path not in self.forced_solo_paths)
        remove = menu.addAction("Удалить из раскладки")
        remove.setEnabled(self.allow_remove)
        action = menu.exec(event.globalPos())
        if action is solo:
            self.solo_requested.emit(path)
        elif action is remove:
            self.remove_requested.emit(path)
