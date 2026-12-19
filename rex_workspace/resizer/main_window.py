import os
import re
import threading
import hashlib
import math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from PySide6.QtCore import QEvent, Qt, QThread, Signal, QFileSystemWatcher, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QPixmap
from PIL import Image
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QFileDialog, QHeaderView, QHBoxLayout, QLabel,
    QInputDialog, QMessageBox, QProgressBar, QPushButton,
    QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
    QListWidget, QScrollArea, QSizePolicy, QStackedWidget, QStyle,
)

from . import config_manager
from . import database
from . import image_core
from .image_core import IMAGE_EXTENSIONS
from .mockup_preview import MockupImages, mockup_label, show_mockup
from .special_sizes import (
    AXES, AXIS_LABELS, SPECIAL_TYPE, Anchor, calculate_sizes, closest_references,
    positive_number, reference_tables, size_key,
)
from .. import design_tokens as t
from ..directions import READY_FOLDER
from ..articles.core.logger import current_operation_id, elapsed_ms, log_event, operation
from ..theme import ActionBar, CellComboBox, ElidedComboBox, EmptyState, StatusCell, StatusListItem, equip_icon, inset, set_ui
from ..workflow import WorkflowStage

BLOCKING_EXTENSIONS = {'.pdf', '.tif', '.tiff'}
OUTPUT_FOLDER_NAME = '!Измененные размеры'
LEGACY_OUTPUT_FOLDER_NAME = 'Измененные размеры'


class StorePresetComboBox(CellComboBox):
    def showPopup(self):
        if not self.count():
            return
        view = self.view()
        available = self.screen().availableGeometry()
        margin = 2 * t.BORDER
        bounds = available.adjusted(margin, margin, -margin, -margin)
        popup = view.window()
        if popup is not self.window():
            popup.setMaximumSize(bounds.size())
        metrics = view.fontMetrics()
        longest_name = max(metrics.horizontalAdvance(self.itemText(index)) for index in range(self.count()))
        scrollbar = view.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent, widget=view)
        content_width = longest_name + 2 * (t.ITEM_GAP + view.frameWidth()) + scrollbar
        view.setMinimumWidth(min(max(self.width(), content_width), bounds.width() - 2 * t.BORDER))
        rows_height = sum(view.sizeHintForRow(row) for row in range(self.count())) + 2 * view.frameWidth()
        scroller = view.style().pixelMetric(QStyle.PixelMetric.PM_MenuScrollerHeight, widget=view)
        popup_inset = 2 * (scroller + t.BORDER)
        view.setMinimumHeight(rows_height if rows_height + popup_inset <= bounds.height() else 0)
        view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setMaxVisibleItems(self.count())
        super().showPopup()
        popup = view.window()
        if popup is not self.window():
            size = popup.size().boundedTo(bounds.size())
            popup.setGeometry(
                max(bounds.left(), min(popup.geometry().left(), bounds.right() - size.width() + 1)),
                max(bounds.top(), min(popup.geometry().top(), bounds.bottom() - size.height() + 1)),
                size.width(),
                size.height(),
            )


class ImagePreviewDialog(QDialog):
    IMAGES_WIDTH = 2 * t.RESIZER_PREVIEW_WIDTH + t.PANEL_INSET
    MAX_WIDTH = IMAGES_WIDTH + t.RESIZER_HISTORY_WIDTH + 2 * t.DIALOG_INSET + t.PANEL_INSET

    def __init__(self, image_path, base_name, history_scope="", parent=None, *, mockups=None, photo_key=None):
        super().__init__(parent)
        self.setWindowTitle(f"Предпросмотр: {Path(image_path).name}")
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        available = self.screen().availableGeometry()
        compact = available.width() < self.MAX_WIDTH

        image_size, dpi = self._image_metadata(image_path)
        pixmap = QPixmap(image_path)
        image_width = image_height = t.RESIZER_PREVIEW_WIDTH

        layout = QVBoxLayout(self) if compact else QHBoxLayout(self)
        inset(layout, t.DIALOG_INSET)
        layout.setSpacing(t.PANEL_INSET)
        previews = QWidget()
        pair = QHBoxLayout(previews)
        inset(pair, t.NONE)
        pair.setSpacing(t.PANEL_INSET)
        narrow = available.width() < self.IMAGES_WIDTH + 2 * t.DIALOG_INSET
        if narrow:
            viewport = QScrollArea()
            viewport.setWidgetResizable(True)
            viewport.setWidget(previews)
            layout.addWidget(viewport)
        else:
            layout.addWidget(previews)
        self.photo_key = photo_key
        self.mockup_label = mockup_label(t.RESIZER_MOCKUP_SIZE, self)
        pair.addWidget(self.mockup_label)

        image_label = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        image_label.setObjectName("imagePreview")
        image_label.setFixedSize(image_width, image_height)
        pair.addWidget(image_label)

        info_panel = QWidget()
        if not compact:
            info_panel.setFixedWidth(t.RESIZER_HISTORY_WIDTH)
        info_layout = QVBoxLayout(info_panel)
        inset(info_layout, t.NONE)
        info_layout.setSpacing(t.LABEL_GAP)
        name_label = QLabel(f"<b>{Path(image_path).name}</b>")
        name_label.setWordWrap(True)
        name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        info_layout.addWidget(name_label)
        dimensions = f"{image_size[0]} × {image_size[1]} px" if image_size else "не удалось определить"
        info_layout.addWidget(QLabel(f"Исходный размер: {dimensions}"))
        if image_size:
            width_cm = image_size[0] / 300 * 2.54
            height_cm = image_size[1] / 300 * 2.54
            info_layout.addWidget(QLabel(f"Размер при 300 PPI: {width_cm:.1f} × {height_cm:.1f} см"))
        info_layout.addWidget(QLabel(f"DPI: {dpi}"))
        info_layout.addWidget(QLabel("<b>Данные из истории</b>"))

        history = database.get_print_sizes(base_name, history_scope)
        if not history:
            empty = QLabel("В истории данных нет")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setObjectName("muted")
            info_layout.addWidget(empty, 1)
        else:
            table = QTableWidget(0, 6)
            table.setHorizontalHeaderLabels(["Размер", "Ш", "В", "Магазин", "Тип", "Расп."])
            table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
            table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            table.verticalHeader().hide()
            header = table.horizontalHeader()
            header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            header.setMinimumSectionSize(header.sectionSizeHint(3) + t.LABEL_GAP)
            header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
            for size, values in history.items():
                row = table.rowCount()
                table.insertRow(row)
                cells = [size, values.get("width"), values.get("height"), values.get("store"), values.get("type"), values.get("placement")]
                for column, value in enumerate(cells):
                    item = QTableWidgetItem("" if value is None else str(value))
                    item.setToolTip(item.text())
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    table.setItem(row, column, item)
            info_layout.addWidget(table, 1)
        layout.addWidget(info_panel, 1)
        self.ensurePolished()
        width = min(available.width(), self.IMAGES_WIDTH + 2 * t.DIALOG_INSET if compact else self.MAX_WIDTH)
        extra = 2 * t.DIALOG_INSET
        if narrow:
            extra += viewport.horizontalScrollBar().sizeHint().height()
        if compact:
            info_height = info_layout.totalHeightForWidth(width - 2 * t.DIALOG_INSET)
            extra += t.PANEL_INSET + max(info_height, info_panel.sizeHint().height())
        target = min(round((image_height + extra) * t.RESIZER_PREVIEW_HEIGHT_SCALE), available.height())
        image_height = max(t.RESIZER_MOCKUP_THUMBNAIL, target - extra)
        self.mockup_label.setFixedHeight(image_height)
        image_label.setFixedHeight(image_height)
        if narrow:
            viewport.setFixedHeight(image_height + viewport.horizontalScrollBar().sizeHint().height())
        self.resize(width, target)
        if mockups is not None and photo_key:
            mockups.ready.connect(self._mockup_ready)
            show_mockup(self.mockup_label, mockups.get(photo_key))
        else:
            self.mockup_label.setText("Для позиции нет фото Trigu")
        if pixmap.isNull():
            image_label.setText("Не удалось загрузить изображение")
        else:
            image_label.setPixmap(pixmap.scaled(
                image_label.size(), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ))

    def _mockup_ready(self, key, pixmap):
        if key == self.photo_key:
            if pixmap.isNull():
                self.mockup_label.setText("Не удалось загрузить фото Trigu")
            else:
                show_mockup(self.mockup_label, pixmap)
            if pixmap.isNull():
                self.mockup_label.setText("Не удалось загрузить фото Trigu")

    @staticmethod
    def _image_metadata(image_path):
        try:
            with Image.open(image_path) as image:
                size = image.size
                raw_dpi = image.info.get("dpi")
                if raw_dpi:
                    dpi = " × ".join(str(round(value, 1)) for value in raw_dpi[:2])
                else:
                    dpi = "не указано"
                return size, dpi
        except Exception:
            return None, "не указано"


class Worker(QThread):
    progress = Signal(int)
    completed = Signal(object)
    error = Signal(str)

    def __init__(self, tasks, parent=None):
        super().__init__(parent)
        self.tasks = tasks
        self.parent_id = current_operation_id()
        self.queued_at = perf_counter()

    def run(self):
        with operation("RESIZER", "Изменение размеров", queued_at=self.queued_at, files=len(self.tasks),
                       parent_id=self.parent_id) as diagnostic:
            batch_id = current_operation_id()
            saved = [None] * len(self.tasks)
            lock, completed = threading.Lock(), 0

            def done(index, future):
                nonlocal completed
                result = future.result()
                with lock:
                    saved[index] = result
                    completed += 1
                    self.progress.emit(completed)

            def resize(task):
                started = perf_counter()
                try:
                    image_core.resize_to_cm(task['path'], task['width'], task['height'], task['output'])
                except Exception as error:
                    log_event("RESIZER", "Ошибка обработки файла", level="ERROR", file=Path(task['path']).name,
                              duration_ms=elapsed_ms(started), error=error, operation_id=batch_id)
                    self.error.emit(f"Ошибка {Path(task['path']).name}: {error}")
                    return None
                duration = elapsed_ms(started)
                if duration >= 1000:
                    log_event("RESIZER", "Длительная обработка файла", file=Path(task['path']).name, duration_ms=duration, operation_id=batch_id)
                return True

            with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 2)) as executor:
                for index, task in enumerate(self.tasks):
                    future = executor.submit(resize, task)
                    future.add_done_callback(lambda completed_future, i=index: done(i, completed_future))
            try:
                database.save_batch_overrides([
                    task["override"] for task, success in zip(self.tasks, saved)
                    if success and task.get("override")
                ], [
                    task["special_edit"] for task, success in zip(self.tasks, saved)
                    if success and task.get("special_edit")
                ])
            except Exception as error:
                diagnostic.update(status="error", error=error, reason="history_write")
                self.error.emit(f"Не удалось сохранить историю: {error}")
                self.completed.emit([False] * len(saved))
            else:
                successes = [result is not None for result in saved]
                failed = successes.count(False)
                diagnostic.update(saved=len(saved) - failed, failed=failed, status="partial" if failed else "ok")
                self.completed.emit(successes)


class _PrintTable(QTableWidget):
    labels = ("", "Файл", "Размер футболки", "Магазин", "Тип", "Расположение", "Ширина (см)", "Высота (см)", "")
    short_labels = {2: "Размер", 6: "Ш, см", 7: "В, см"}

    def __init__(self):
        super().__init__(0, len(self.labels))
        self.setObjectName("resizerTable")
        self.setHorizontalHeaderLabels(self.labels)
        self.setWordWrap(False)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(t.FIELD_HEIGHT)
        header = self.horizontalHeader()
        header.setMinimumSectionSize(t.DENSE_TARGET)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        self._compact = None

    build_row = None

    def cellWidget(self, row, column):
        if self.build_row and 0 <= row < self.rowCount() and super().cellWidget(row, 0) is None:
            self.build_row(row)
            for index in (0, 3, 4, 5, 8):
                widget = super().cellWidget(row, index)
                if widget is not None:
                    widget.setGeometry(self.visualRect(self.model().index(row, index)))
        return super().cellWidget(row, column)

    def paintEvent(self, event):
        # Create editors only for rows entering the viewport.
        if self.build_row:
            first = max(0, self.rowAt(0))
            last = self.rowAt(self.viewport().height() - 1)
            for row in range(first, self.rowCount() if last < 0 else last + 1):
                self.cellWidget(row, 0)
        super().paintEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        available = self.viewport().width()
        compact = available < sum(t.RESIZER_COLUMNS) + t.RESIZER_FILE_MINIMUM
        if compact != self._compact:
            self._compact = compact
            for column, short in self.short_labels.items():
                item = self.horizontalHeaderItem(column)
                item.setText(short if compact else self.labels[column])
                item.setToolTip(self.labels[column])
            widths = t.RESIZER_COMPACT_COLUMNS if compact else t.RESIZER_COLUMNS
            for column, width in enumerate(widths):
                if width:
                    self.setColumnWidth(column, max(width, self.horizontalHeader().sectionSizeHint(column)))
        occupied = sum(self.columnWidth(i) for i in range(self.columnCount()) if i != 1)
        self.setColumnWidth(1, max(t.RESIZER_FILE_MINIMUM, available - occupied - 2))


class ResizerPage(QWidget):
    def __init__(self, parent=None, *, workflow=None):
        super().__init__(parent)
        self.workflow = workflow
        self.setAcceptDrops(True)
        self.folder_groups = []
        self.single_files = []
        self.active_group = None
        self._special_choices = {}
        self._special_state = {}
        self._auto_candidate_paths = set()
        self.worker = None
        self._running_direction = None
        self.mug_export_running = lambda key: False
        self._closing = False
        self.mockups = MockupImages(self)
        self.mockups.ready.connect(self._hover_ready)
        self._hover_button = None
        self._hover_key = None
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._hover_timer.setInterval(300)
        self._hover_timer.timeout.connect(self._show_mockup_thumbnail)
        self._thumbnail = mockup_label(t.RESIZER_MOCKUP_THUMBNAIL, self, popup=True)
        self._build_ui()
        self.table.verticalScrollBar().valueChanged.connect(self._dismiss_mockup)
        self.table.horizontalScrollBar().valueChanged.connect(self._dismiss_mockup)
        self.watch_timer = QTimer(self)
        self.watch_timer.setSingleShot(True)
        self.watch_timer.setInterval(700)
        self.watch_timer.timeout.connect(self._scan_auto_root)
        self.watcher = QFileSystemWatcher(self)
        self.watcher.directoryChanged.connect(lambda _path: self.watch_timer.start())
        QTimer.singleShot(0, self._configure_auto_read)

    def stop_worker(self):
        self._closing = True
        self._dismiss_mockup()
        self.mockups.retain_routes(set())
        self.watch_timer.stop()
        self.watcher.blockSignals(True)
        if self.worker is not None:
            self.worker.wait()

    def _build_ui(self):
        root = QVBoxLayout(self)
        inset(root, t.NONE)
        self.views = QStackedWidget()
        root.addWidget(self.views)
        self.work_area = QWidget()
        self.views.addWidget(self.work_area)
        main = QVBoxLayout(self.work_area)
        inset(main, t.PAGE_INSET)
        main.setSpacing(t.ITEM_GAP)
        header = QHBoxLayout()
        title = QLabel("RexResizer")
        title.setObjectName("pageTitle")
        header.addWidget(title, 1)
        self.add_folder = QPushButton("Добавить папку")
        equip_icon(self.add_folder, "folder", "Добавить папку принтов")
        self.add_folder.clicked.connect(self._import_folder)
        header.addWidget(self.add_folder)
        main.addLayout(header)
        top = ActionBar()
        top.setObjectName("mainToolbar")
        top.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.database_button = QPushButton("База принтов")
        equip_icon(self.database_button, "database", "База принтов")
        set_ui(self.database_button, role="secondary")
        self.database_button.clicked.connect(self.open_database)
        top.leading.addWidget(self.database_button)
        clear_button = QPushButton("Очистить таблицу")
        equip_icon(clear_button, "trash", "Очистить таблицу")
        set_ui(clear_button, role="secondary")
        clear_button.clicked.connect(self.clear_table)
        top.leading.addWidget(clear_button)
        main.addWidget(top)

        self.global_store = ElidedComboBox()
        self.global_type = ElidedComboBox()
        for caption, combo, width in (
            ("Магазин для всех:", self.global_store, t.RESIZER_TOOLBAR_STORE_WIDTH),
            ("Тип для всех:", self.global_type, t.RESIZER_TOOLBAR_TYPE_WIDTH),
        ):
            label = QLabel(caption)
            label.setBuddy(combo)
            combo.setFixedWidth(width)
            top.leading.addWidget(label)
            top.leading.addWidget(combo)
        self.global_store.currentTextChanged.connect(self.apply_global_store)
        self.global_type.currentTextChanged.connect(self.apply_global_type)
        self.process_current = QPushButton("Обработать пачку")
        self.process_current.clicked.connect(self.start_processing)
        self.process_all = QPushButton("Обработать все")
        self.process_all.clicked.connect(self.start_processing_all)
        set_ui(self.process_current, role="primary")
        set_ui(self.process_all, role="secondary")
        top.trailing.addWidget(self.process_current)
        top.trailing.addWidget(self.process_all)
        self.open_workflow_result = set_ui(QPushButton("Открыть результат"), role="secondary")
        self.open_workflow_result.clicked.connect(self._open_direction_result)
        self.confirm_workflow = set_ui(QPushButton("Подтвердить и продолжить"), role="primary")
        self.confirm_workflow.clicked.connect(self._confirm_direction)
        top.trailing.addWidget(self.open_workflow_result)
        top.trailing.addWidget(self.confirm_workflow)
        self.open_workflow_result.hide()
        self.confirm_workflow.hide()

        self.warning_banner = QLabel()
        self.warning_banner.setWordWrap(True)
        self.warning_banner.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        set_ui(self.warning_banner, role="message", tone="warning")
        self.warning_banner.hide()

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setObjectName("resizerBodySplitter")
        self.folder_panel = QWidget()
        side = QVBoxLayout(self.folder_panel)
        side.setContentsMargins(0, 0, t.ITEM_GAP, 0)
        side.addWidget(QLabel("Поставки"))
        self.folder_list = QListWidget()
        self.folder_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.folder_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.folder_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.folder_list.currentRowChanged.connect(self._on_folder_selected)
        self.folder_list.itemChanged.connect(self._folder_check_changed)
        side.addWidget(self.folder_list)
        self.bypass_toggle = set_ui(QPushButton(), role="secondary")
        self.bypass_toggle.setCheckable(True)
        self.bypass_toggle.toggled.connect(self._show_bypass)
        self.bypass_list = QListWidget()
        self.bypass_list.setAccessibleName("Поставки без ресайза")
        self.bypass_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.bypass_list.itemChanged.connect(self._bypass_checked)
        side.addWidget(self.bypass_toggle)
        side.addWidget(self.bypass_list)
        self._show_bypass(False)
        self.exclude_tag_button = QPushButton('Исключить [обозначение]')
        self.exclude_tag_button.setToolTip('Не загружать автоматически папки с таким обозначением в названии')
        self.exclude_tag_button.clicked.connect(self._exclude_selected_folder_tag)
        self.exclude_tag_button.setEnabled(False)
        side.addWidget(self.exclude_tag_button)
        remove_folder = QPushButton('Убрать выбранную папку')
        self.remove_folder = remove_folder
        remove_folder.clicked.connect(self._remove_selected_folder)
        side.addWidget(remove_folder)
        splitter.addWidget(self.folder_panel)
        self.table = _PrintTable()
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.itemChanged.connect(self._on_item_changed)
        right_panel = QWidget()
        right = QVBoxLayout(right_panel)
        right.setContentsMargins(0, 0, 0, 0)
        right.addWidget(self.warning_banner)
        self.special_warning = QLabel()
        self.special_warning.setWordWrap(True)
        set_ui(self.special_warning, role="message", tone="warning")
        self.special_warning.hide()
        right.addWidget(self.special_warning)
        self.choose_special_anchor = set_ui(QPushButton("Выбрать исходный размер"), role="secondary")
        self.choose_special_anchor.clicked.connect(self._choose_special_anchor)
        self.choose_special_anchor.hide()
        right.addWidget(self.choose_special_anchor, alignment=Qt.AlignmentFlag.AlignLeft)
        self.table.setAccessibleName("Параметры принтов")
        self.empty = EmptyState("resizer", "Добавьте принты",
                                "Перетащите изображения сюда или добавьте папку с принтами.")
        QVBoxLayout(self.table.viewport()).addWidget(self.empty)
        right.addWidget(self.table)
        splitter.addWidget(right_panel)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([t.RESIZER_SPLIT, t.WINDOW_DEFAULT[0] - t.RESIZER_SPLIT])
        main.addWidget(splitter, stretch=1)
        self.progress = QProgressBar()
        self.progress.hide()
        main.addWidget(self.progress)
        self.init_combos()
        self._refresh_sidebar()

    def init_combos(self):
        self.stores = config_manager.get_stores()
        store = self.global_store.currentText()
        self.global_store.blockSignals(True)
        self.global_store.clear()
        self.global_store.addItems([""] + self.stores)
        self.global_store.setCurrentText(store)
        self.global_store.blockSignals(False)
        self.global_store.setToolTip(self.global_store.currentText())
        self._sync_global_type()

    def _sync_global_type(self, config=None):
        config = config_manager.load_config() if config is None else config
        stores = {row["store"] for row in self._shown_files() if not row.get("unsupported")}
        selected = next(iter(stores)) if len(stores) == 1 else self.global_store.currentText()
        types = config["stores"].get(selected, {}).get("types", config_manager.DEFAULT_TYPES)
        current = self.global_type.currentText()
        self.global_type.blockSignals(True)
        self.global_type.clear()
        self.global_type.addItems([""] + types)
        self.global_type.setCurrentText(current)
        self.global_type.blockSignals(False)
        self.global_type.setToolTip(self.global_type.currentText())

    @database.batch_read()
    def refresh_settings(self):
        self._closing = False
        self.watcher.blockSignals(False)
        self.init_combos()
        if not self.worker or not self.worker.isRunning():
            config = config_manager.load_config()
            for data in self.single_files:
                self._resolve_data(data, config)
            for group in self.folder_groups:
                direction = group.get("direction")
                if direction:
                    _, run = self._direction_run(direction)
                    if run and self.workflow.outputs_ready(run):
                        continue
                for data in group["files"]:
                    if not data.get("unsupported"):
                        self._resolve_data(data, config)
                        if data.get("trigu_shop") and not data.get("store_selected"):
                            preset = config_manager.preset_for_supply(data["supply_store"], data["trigu_shop"], config)
                            self._set_store(data, preset, config)
        self._configure_auto_read()
        if self.workflow:
            self.refresh_directions()
        else:
            self._render()

    @database.batch_read()
    def refresh_directions(self):
        if not self.workflow:
            return
        jobs = []
        bypass = []
        for job in self.workflow.jobs_for(WorkflowStage.ROUTING):
            for run in job.direction_runs:
                if run.stage == WorkflowStage.RESIZER_REVIEW:
                    jobs.append((job, run))
                elif self.workflow.can_add_resize(run):
                    bypass.append((job, run))
        self.bypass_list.clear()
        for job, run in sorted(bypass, key=lambda pair: pair[0].file_name.casefold()):
            title = f"{job.file_name} · {run.name}"
            item = StatusListItem(title)
            item.setData(Qt.ItemDataRole.UserRole, (job.job_id, run.key))
            item.setToolTip(f"{title}\n{', '.join(run.categories)}\n{run.final_path}\nОтметьте, чтобы добавить ресайз")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.bypass_list.addItem(item)
        if not bypass:
            self.bypass_toggle.setChecked(False)
        self._show_bypass(self.bypass_toggle.isChecked())
        wanted = {(job.job_id, run.key) for job, run in jobs}
        self.folder_groups[:] = [
            group for group in self.folder_groups
            if not group.get("direction") or group["direction"] in wanted
        ]
        existing = {group.get("direction") for group in self.folder_groups}
        config = config_manager.load_config()
        for job, run in jobs:
            key = (job.job_id, run.key)
            if key in existing:
                continue
            supply_store = job.store if job.store != "Не определён" else ""
            trigu_shop = job.articles_state.get("trigu_shop") or (
                supply_store if job.articles_state.get("trigu_number") else ""
            )
            trigu_shop = trigu_shop.strip()
            store = config_manager.preset_for_supply(supply_store, trigu_shop, config)
            files = [
                self._make_data(path, store, config, trigu_shop=trigu_shop, supply_store=supply_store)
                if Path(path).suffix.casefold() in IMAGE_EXTENSIONS else self._make_unsupported_data(path)
                for path in run.files
            ]
            # Older active jobs retain the original numbered files in Articles state.
            positions = {}
            for position in job.articles_state.get("positions", ()):
                if source := position.get("copied_file"):
                    positions.setdefault(Path(source).name, []).append(position.get("photo_url"))
            for data in files:
                path = data["path"]
                matches = positions.get(Path(path).name, ())
                legacy_url = matches[0] if len(matches) == 1 else None
                if url := run.file_photos.get(path) or legacy_url:
                    data["photo_key"] = (key, path, url)
            self.folder_groups.append({
                'direction': key,
                'path': str(Path(run.files[0]).parent),
                'name': f"{job.file_name} · {run.name}", 'files': files,
                'blocked_files': [item['name'] for item in files if item.get('unsupported')],
            })
        self._refresh_sidebar({(job.job_id, run.key): run for job, run in jobs})
        self._render()

    def _show_bypass(self, expanded):
        count = self.bypass_list.count()
        self.bypass_toggle.setVisible(bool(count))
        self.bypass_toggle.setText(f"{'▾' if expanded else '▸'} Без ресайза ({count})")
        self.bypass_list.setVisible(bool(count) and expanded)

    def _bypass_checked(self, item):
        if item.checkState() == Qt.CheckState.Checked:
            key = item.data(Qt.ItemDataRole.UserRole)
            QTimer.singleShot(0, lambda: self._toggle_resize(key, True))

    def _toggle_resize(self, key, enabled):
        try:
            if self._running_direction == key or self.mug_export_running(key):
                raise ValueError("Дождитесь завершения обработки.")
            self.workflow.set_optional_resize(*key, enabled)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "RexResizer", str(error))
        self.refresh_directions()
        if enabled:
            self.select_direction(*key)

    def select_direction(self, job_id, key):
        group = next((group for group in self.folder_groups if group.get("direction") == (job_id, key)), None)
        if group:
            self._select_group(group)

    def _active_direction(self):
        return self.active_group.get("direction") if isinstance(self.active_group, dict) else None

    def _direction_run(self, key):
        job = self.workflow.repository.get_job(key[0])
        run = next((run for run in job.direction_runs if run.key == key[1]), None) if job else None
        return job, run

    def _update_direction_controls(self):
        key = self._active_direction()
        run = self._direction_run(key)[1] if key else None
        ready = bool(run and self.workflow.outputs_ready(run))
        self.open_workflow_result.setVisible(ready)
        self.confirm_workflow.setVisible(bool(key))
        self.confirm_workflow.setEnabled(ready and not self._running_direction)
        self.remove_folder.setEnabled(not key)
        set_ui(self.process_current, role="secondary" if ready else "primary")
        set_ui(self.confirm_workflow, role="primary" if ready else "secondary")

    def _open_direction_result(self):
        key = self._active_direction()
        run = self._direction_run(key)[1] if key else None
        if run and self.workflow.outputs_ready(run):
            path = Path(next(iter(run.tool_outputs))).parent
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _confirm_direction(self):
        key = self._active_direction()
        if not key or self._running_direction:
            return
        try:
            self.workflow.confirm_tool(*key, WorkflowStage.RESIZER_REVIEW)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "RexResizer", str(error))
        self.refresh_directions()

    def _invalidate_direction(self):
        key = self._active_direction()
        if key:
            self.workflow.clear_tool_outputs(*key, WorkflowStage.RESIZER_REVIEW)
            self._update_direction_controls()

    def open_database(self):
        from .database_window import DatabaseWindow
        if self.views.currentWidget() is not self.work_area or (self.worker and self.worker.isRunning()):
            return
        log_event("UI", "Открытие базы принтов")
        stores = {self._history_scope(data) for data in self._shown_files() if data.get("store")}
        editor = DatabaseWindow(self.views, store=next(iter(stores)) if len(stores) == 1 else "")
        self.views.addWidget(editor)
        editor.back_requested.connect(self._close_database)
        self.views.setCurrentWidget(editor)
        editor.search_input.setFocus()

    def _close_database(self):
        editor = self.views.currentWidget()
        self.views.setCurrentWidget(self.work_area)
        self.views.removeWidget(editor)
        editor.deleteLater()
        self.init_combos()
        config = config_manager.load_config()
        for data in self._all_prints():
            self._resolve_data(data, config)
        self._render()
        self.database_button.setFocus()

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls(): event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls(): event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if self.add_paths(paths):
            event.acceptProposedAction()
        else:
            event.ignore()

    def _import_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Добавить папку принтов")
        if folder:
            self.add_paths([folder])

    def add_paths(self, paths) -> bool:
        with operation("RESIZER", "Импорт папок и файлов") as diagnostic:
            folders, files, blocked = [], [], []
            for path in paths:
                if os.path.isdir(path): folders.append(path)
                elif self._is_image(path): files.append(path)
                elif os.path.isfile(path) and Path(path).suffix.lower() in BLOCKING_EXTENSIONS:
                    blocked.append(Path(path).name)
            self._add_folders(folders)
            self._add_single_files(files)
            diagnostic.update(folders=len(folders), files=len(files), unsupported=len(blocked),
                              status="partial" if blocked else "ok")
            if blocked:
                QMessageBox.warning(
                    self, 'Формат не поддерживается',
                    'PDF и TIFF нельзя изменять в RexResizer: ' + ', '.join(blocked),
                )
            return bool(folders or files or blocked)

    @staticmethod
    def _is_image(path):
        return os.path.isfile(path) and Path(path).suffix.lower() in IMAGE_EXTENSIONS

    @staticmethod
    def _folder_fingerprint(folder):
        parts = []
        try:
            for item in sorted(Path(folder).iterdir(), key=lambda value: value.name.casefold()):
                if item.is_file() and item.suffix.lower() in IMAGE_EXTENSIONS | BLOCKING_EXTENSIONS:
                    stat = item.stat()
                    parts.append(f"{item.name.casefold()}|{stat.st_size}|{stat.st_mtime_ns}")
        except OSError:
            return ""
        return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()

    def _has_processed_outputs(self, folder):
        source = Path(folder)
        try:
            source_images = [item for item in source.iterdir() if self._is_image(item)]
        except OSError:
            return False
        expected = {f"{item.stem}_print_300dpi{item.suffix}".casefold() for item in source_images}
        if not expected:
            return False
        personalization = config_manager.get_personalization()
        if not personalization['create_root_output_folder']:
            candidates = [source / OUTPUT_FOLDER_NAME, source / LEGACY_OUTPUT_FOLDER_NAME]
        else:
            output_roots = [source.parent / OUTPUT_FOLDER_NAME, source.parent / LEGACY_OUTPUT_FOLDER_NAME]
            base_name = source.name
            if personalization['read_store_from_folder'] and self._folder_store_tag(base_name):
                base_name = self._folder_name_without_store_tag(base_name)
            pattern = re.compile(rf"^{re.escape(base_name)}(?: \d+)?$", re.IGNORECASE)
            candidates = []
            for output_root in output_roots:
                if not output_root.is_dir():
                    continue
                try:
                    first_level = [item for item in output_root.iterdir() if item.is_dir()]
                except OSError:
                    first_level = []
                candidates.extend(item for item in first_level if pattern.match(item.name))
                for route in first_level:
                    try:
                        candidates.extend(
                            item for item in route.iterdir()
                            if item.is_dir() and pattern.match(item.name)
                        )
                    except OSError:
                        continue
        found = set()
        for candidate in candidates:
            if not candidate.is_dir():
                continue
            try:
                found.update(
                    item.name.casefold() for item in candidate.iterdir()
                    if item.is_file() and item.suffix.lower() in IMAGE_EXTENSIONS
                    and item.stem.casefold().endswith('_print_300dpi')
                )
            except OSError:
                continue
        return expected.issubset(found)

    def _configure_auto_read(self):
        if self._closing:
            return
        watched = self.watcher.directories() if hasattr(self, 'watcher') else []
        if watched:
            self.watcher.removePaths(watched)
        personalization = config_manager.get_personalization()
        root = config_manager.get_found_prints_folder()
        enabled = (
            personalization['read_store_from_folder']
            and personalization['auto_read_found_prints']
            and root and Path(root).is_dir()
        )
        if not enabled:
            return
        self.watcher.addPath(str(Path(root).resolve()))
        self._scan_auto_root()

    def _scan_auto_root(self):
        personalization = config_manager.get_personalization()
        root_text = config_manager.get_found_prints_folder()
        if not (personalization['read_store_from_folder'] and personalization['auto_read_found_prints'] and root_text):
            return
        root = Path(root_text)
        if not root.is_dir():
            return
        workflow_folders = self.workflow.repository.print_source_folders() if self.workflow else set()
        ready = self.workflow.settings.working_root.resolve() / READY_FOLDER if self.workflow else None
        excluded_tags = {
            config_manager._normalize_folder_store_tag(value)
            for value in config_manager.get_excluded_folder_tags()
        }
        known = {group['path']: group for group in self.folder_groups}
        candidates = []
        processed_paths = set()
        candidate_paths = set()
        changed_groups = False
        try:
            folders = sorted((item for item in root.iterdir() if item.is_dir()), key=lambda item: item.name.casefold())
        except OSError:
            return
        for folder in folders:
            if folder.name.startswith('.') or folder.name.casefold() in {
                OUTPUT_FOLDER_NAME.casefold(), LEGACY_OUTPUT_FOLDER_NAME.casefold()
            }:
                continue
            resolved = folder.resolve()
            if resolved in workflow_folders or (ready and resolved.is_relative_to(ready)):
                continue
            path = str(resolved)
            tag = self._folder_store_tag(folder.name)
            if tag and config_manager._normalize_folder_store_tag(tag) in excluded_tags:
                existing = known.get(path)
                if existing and existing.get('automatic'):
                    self.folder_groups.remove(existing)
                    changed_groups = True
                continue
            candidate_paths.add(path)
            fingerprint = self._folder_fingerprint(folder)
            existing = known.get(path)
            if existing:
                if existing.get('direction'):
                    continue
                if fingerprint and fingerprint != existing.get('fingerprint'):
                    self.folder_groups.remove(existing)
                    candidates.append(path)
                    changed_groups = True
                else:
                    processed_now = False if existing.get('force_reprocess') else self._has_processed_outputs(path)
                    if existing.get('processed') != processed_now:
                        existing['processed'] = processed_now
                        changed_groups = True
                continue
            if self._has_processed_outputs(path):
                processed_paths.add(path)
            candidates.append(path)
        for group in list(self.folder_groups):
            if group.get('automatic') and group['path'] not in candidate_paths:
                self.folder_groups.remove(group)
                changed_groups = True
        self._auto_candidate_paths = candidate_paths
        if candidates:
            self._add_folders(candidates, automatic=True, processed_paths=processed_paths)
        elif changed_groups:
            self.active_group = None
            self._refresh_sidebar()
            self._render()
        self._refresh_watched_folders()

    def _refresh_watched_folders(self):
        if not hasattr(self, 'watcher'):
            return
        current = set(self.watcher.directories())
        personalization = config_manager.get_personalization()
        root = config_manager.get_found_prints_folder()
        enabled = personalization['read_store_from_folder'] and personalization['auto_read_found_prints']
        desired = {str(Path(root).resolve())} if enabled and root and Path(root).is_dir() else set()
        if enabled:
            desired.update(self._auto_candidate_paths)
            if personalization['create_root_output_folder'] and root:
                output_root = Path(root) / OUTPUT_FOLDER_NAME
                if output_root.is_dir():
                    desired.add(str(output_root.resolve()))
                    try:
                        first_level = [item for item in output_root.iterdir() if item.is_dir()]
                    except OSError:
                        first_level = []
                    desired.update(str(item.resolve()) for item in first_level)
                    for item in first_level:
                        try:
                            desired.update(str(child.resolve()) for child in item.iterdir() if child.is_dir())
                        except OSError:
                            continue
            elif not personalization['create_root_output_folder']:
                desired.update(
                    str((Path(path) / OUTPUT_FOLDER_NAME).resolve())
                    for path in self._auto_candidate_paths
                    if (Path(path) / OUTPUT_FOLDER_NAME).is_dir()
                )
        remove = list(current - desired)
        add = [path for path in desired - current if Path(path).is_dir()]
        if remove:
            self.watcher.removePaths(remove)
        if add:
            self.watcher.addPaths(add)

    def _make_data(self, path, store="", config=None, *, trigu_shop="", supply_store=""):
        name = Path(path).name
        data = {
            "path": str(path), "name": name, "store": store,
            "manual_values": {},
            "trigu_shop": trigu_shop, "supply_store": supply_store,
        }
        self._set_store(data, store, config, initial=True)
        return data

    def _set_store(self, data, store, config=None, *, initial=False, select_preset=False):
        if not initial and data["store"] == store:
            return
        data.pop("special_anchor", None)
        data.pop("special_opt_out", None)
        config = config_manager.load_config() if config is None else config
        settings = config["stores"].get(store, {})
        types = settings.get("types", config_manager.DEFAULT_TYPES)
        placements = settings.get("placements", config_manager.DEFAULT_PLACEMENTS)
        parsed = image_core.parse_filename(
            Path(data["path"]).name, [*config_manager.DEFAULT_PLACEMENTS, *placements],
            default_placement="",
        )
        data.update(store=store, base=parsed["base"], filename_placement=parsed["placement"] or "",
                    manual_values={}, preset_selected=select_preset,
                    preset_scope=config_manager.preset_history_scope(config, store) if store in config["stores"] else "")
        if select_preset:
            if data.get("type") not in types:
                data["type"] = ""
            if data.get("placement") not in placements:
                data["placement"] = ""
        if not data.get("size_edited"):
            data["size"] = parsed["size"] or ""
        self._resolve_data(data, config)

    def _resolve_data(self, data, config=None):
        config = config_manager.load_config() if config is None else config
        stores = config["stores"]
        scope = data.get("preset_scope")
        if data["store"] not in stores or config_manager.preset_history_scope(config, data["store"]) != scope:
            data["store"] = next((
                name for name in stores if scope and config_manager.preset_history_scope(config, name) == scope
            ), "")
        store = stores.get(data["store"], {})
        types = store.get("types", config_manager.DEFAULT_TYPES)
        placements = store.get("placements", config_manager.DEFAULT_PLACEMENTS)
        selected = data["preset_selected"]
        saved = {} if selected else database.get_override(data["base"], data["size"], self._history_scope(data)) or {}
        manual = data["manual_values"]
        saved_fields = saved.get("fields", ())
        image_type = (
            manual.get("type") or (saved.get("type") if "type" in saved_fields else "")
            or (data.get("type") if selected else "")
            or ("Обычные" if "Обычные" in types else next(iter(types), ""))
        )
        placement = (
            manual.get("placement") or (data.get("placement") if selected else "") or data["filename_placement"]
            or (saved.get("placement") if "placement" in saved_fields else "")
            or ("Грудь" if "Грудь" in placements else next(iter(placements), ""))
        )
        sizes = config_manager.get_sizes_for(data["store"], image_type, placement, config)
        size = data["size"]
        dimensions = sizes.get(size)
        if dimensions is None:
            dimensions = next((value for key, value in sizes.items() if key.casefold() == size.casefold()), (None, None))
        saved_dimensions_apply = (
            (not saved.get("placement") or saved["placement"] == placement)
            and ("type" not in saved_fields or not saved.get("type") or saved["type"] == image_type)
        )
        data.update(type=image_type, placement=placement)
        for axis, value in zip(("width", "height"), dimensions):
            if saved_dimensions_apply and axis in saved_fields:
                value = saved[axis]
            value = manual.get(axis, value)
            data[axis] = "" if value is None else str(value)
        axes = {"width", "height"}
        data["manual"] = bool(axes & manual.keys()) or (
            saved_dimensions_apply and bool(axes.intersection(saved_fields))
            and "type" not in saved_fields and "type" not in manual
        )
        data["preset_dimensions"] = tuple(data[axis] for axis in AXES)
        data["legacy_axes"] = axes.intersection(saved_fields) if saved_dimensions_apply and not selected else set()
        data["legacy_manual"] = data["manual"]

    @staticmethod
    def _make_unsupported_data(path):
        name = Path(path).name
        return {
            'path': str(path), 'name': name, 'base': '', 'size': '',
            'store': '', 'type': '', 'placement': '', 'width': '', 'height': '',
            'manual': False,
            'unsupported': True, 'format': Path(path).suffix.lstrip('.').upper(),
        }

    @database.batch_read()
    def _add_folders(self, folders, automatic=False, processed_paths=None):
        processed_paths = set(processed_paths or [])
        known = {group['path'] for group in self.folder_groups}
        added = []
        config = config_manager.load_config()
        for folder in folders:
            folder = os.path.abspath(folder)
            if folder in known: continue
            try:
                items = sorted(Path(folder).iterdir(), key=lambda item: [int(part) if part.isdigit() else part.casefold() for part in re.split(r'(\d+)', item.name)])
                paths = [str(item) for item in items if self._is_image(item)]
                unsupported_paths = [
                    str(item) for item in items
                    if item.is_file() and item.suffix.lower() in BLOCKING_EXTENSIONS
                ]
            except OSError:
                paths = []
                unsupported_paths = []
            if paths or unsupported_paths:
                folder_name = Path(folder).name
                personalization = config_manager.get_personalization()
                store_tag = self._folder_store_tag(folder_name) if personalization['read_store_from_folder'] else None
                mapped_store = config_manager.get_folder_store_alias(store_tag) if store_tag else None
                if mapped_store not in self.stores:
                    mapped_store = None
                image_data = {
                    path: self._make_data(path, mapped_store or '', config=config)
                    for path in paths
                }
                unsupported_data = {
                    path: self._make_unsupported_data(path) for path in unsupported_paths
                }
                files = [
                    image_data.get(str(item)) or unsupported_data.get(str(item))
                    for item in items
                    if str(item) in image_data or str(item) in unsupported_data
                ]
                group = {
                    'path': folder, 'name': folder_name, 'files': files,
                    'store_tag': store_tag, 'mapped_store': mapped_store,
                    'blocked_files': [Path(path).name for path in unsupported_paths], 'excluded': False,
                    'processed': folder in processed_paths, 'automatic': automatic,
                    'force_reprocess': False,
                    'fingerprint': self._folder_fingerprint(folder),
                }
                self.folder_groups.append(group)
                added.append(group)
        self._refresh_sidebar()
        if added:
            self.active_group = added[-1] if self._sidebar_visible() else None
            self._refresh_sidebar()
            self._render()
        self._refresh_watched_folders()
        self._update_warning_banner()

    def _add_single_files(self, paths):
        if not paths:
            return
        existing = {data['path'] for data in self.single_files}
        config = config_manager.load_config()
        self.single_files.extend(self._make_data(os.path.abspath(path), config=config) for path in paths if os.path.abspath(path) not in existing)
        self._refresh_sidebar()
        self._render()

    @staticmethod
    def _folder_store_tag(folder_name):
        matches = [match for match in re.finditer(r'\[([^\[\]]+)\]', folder_name) if match.group(1).strip()]
        return matches[-1].group(1).strip() if matches else None

    @staticmethod
    def _folder_name_without_store_tag(folder_name):
        matches = [match for match in re.finditer(r'\[([^\[\]]+)\]', folder_name) if match.group(1).strip()]
        if not matches:
            return folder_name
        selected = matches[-1]
        cleaned = folder_name[:selected.start()] + folder_name[selected.end():]
        cleaned = re.sub(r'\s+', ' ', cleaned).strip(' _-')
        return cleaned or selected.group(1).strip()

    def _sidebar_visible(self):
        return bool(self.bypass_list.count()) or len(self.folder_groups) >= 2 or any(
            group.get('automatic') or group.get('blocked_files') or group.get('processed') or group.get('direction')
            for group in self.folder_groups
        )

    def _shown_files(self):
        if self._sidebar_visible() and isinstance(self.active_group, dict):
            return self.active_group['files']
        if self._sidebar_visible() and self.active_group == 'single':
            return self.single_files
        return self.single_files + [data for group in self.folder_groups for data in group['files']]

    def _refresh_sidebar(self, runs=None):
        self.folder_groups.sort(key=lambda group: (
            1 if group.get('blocked_files') else 2 if group.get('processed') else 0,
            group['name'].casefold(),
        ))
        visible = self._sidebar_visible()
        self.folder_panel.setVisible(visible)
        self.process_all.setVisible(visible and bool(self.single_files or any(
            not group.get('direction') for group in self.folder_groups
        )))
        self.folder_list.blockSignals(True)
        self.folder_list.clear()
        if not visible:
            self.active_group = None
            self.folder_list.blockSignals(False)
            return
        if self.active_group not in self.folder_groups and not (self.active_group == 'single' and self.single_files):
            self.active_group = self.folder_groups[0] if self.folder_groups else ('single' if self.single_files else None)
        for group in self.folder_groups:
            run = None
            if group.get('direction'):
                run = runs.get(group["direction"]) if runs is not None else self._direction_run(group['direction'])[1]
                ready = bool(run and self.workflow.outputs_ready(run))
                status = "Проверьте результат" if ready else "Ожидает ресайза"
                if run and run.error:
                    status = run.error
                prefix = '✓ ' if ready else '⚠ ' if group.get('blocked_files') else ''
            elif group.get('blocked_files'):
                status, prefix = 'Содержит PDF/TIFF — они будут пропущены', '⚠ '
            elif group.get('processed'):
                status, prefix = 'Обработана ранее — включите, чтобы обработать повторно', '✓ '
            elif group.get('excluded'):
                status, prefix = 'Временно исключена', ''
            else:
                status, prefix = 'Готова к обработке', ''
            item = StatusListItem(prefix + group['name'])
            self.folder_list.addItem(item)
            item.setData(Qt.ItemDataRole.UserRole, group['path'])
            item.setToolTip(f"{group['name']}\n{status}")
            if run and run.optional_resize and not run.tool_outputs:
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked)
                item.setToolTip(item.toolTip() + "\nСнимите галочку, чтобы вернуть в «Без ресайза»")
            elif group.get('blocked_files') or group.get('direction'):
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                item.setData(Qt.ItemDataRole.CheckStateRole, None)
                if group.get('blocked_files'):
                    item.tone = "WARNING"
            else:
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(
                    Qt.CheckState.Unchecked if group.get('excluded') or group.get('processed')
                    else Qt.CheckState.Checked
                )
            if group.get('processed') and not group.get('blocked_files'):
                item.tone = "SUCCESS"
        if self.single_files:
            self.folder_list.addItem('Отдельные файлы')
        selected = -1
        if self.active_group == 'single':
            selected = len(self.folder_groups)
        elif self.active_group:
            selected = self.folder_groups.index(self.active_group)
        self.folder_list.setCurrentRow(selected)
        self.folder_list.blockSignals(False)
        self._sync_exclude_tag_button()
        self._update_warning_banner()

    def _folder_check_changed(self, item):
        row = self.folder_list.row(item)
        if not 0 <= row < len(self.folder_groups):
            return
        group = self.folder_groups[row]
        if key := group.get('direction'):
            if item.checkState() == Qt.CheckState.Unchecked:
                QTimer.singleShot(0, lambda: self._toggle_resize(key, False))
            return
        if group.get('processed') and item.checkState() == Qt.CheckState.Checked:
            group['processed'] = False
            group['excluded'] = False
            group['force_reprocess'] = True
        else:
            group['excluded'] = item.checkState() != Qt.CheckState.Checked
        QTimer.singleShot(0, self._refresh_sidebar)

    def _update_warning_banner(self):
        group = self.active_group if isinstance(self.active_group, dict) else None
        if not group or not group.get('blocked_files'):
            self.warning_banner.hide()
            return
        names = ', '.join(group['blocked_files'][:3])
        if len(group['blocked_files']) > 3:
            names += f" и ещё {len(group['blocked_files']) - 3}"
        if group.get('direction'):
            self.warning_banner.setText(f"RexResizer не поддерживает файлы направления: {names}")
        else:
            self.warning_banner.setText(f"⚠ PDF/TIFF не обрабатываются. Уберите их из списка: {names}")
        self.warning_banner.show()

    def _on_folder_selected(self, row):
        if row < 0:
            return
        self.active_group = 'single' if self.single_files and row == len(self.folder_groups) else self.folder_groups[row]
        self._render(switching=True)
        self._sync_exclude_tag_button()
        self._update_warning_banner()

    def _sync_exclude_tag_button(self):
        group = self.active_group if isinstance(self.active_group, dict) else None
        tag = group.get('store_tag') if group else None
        self.exclude_tag_button.setEnabled(bool(tag))
        self.exclude_tag_button.setText(f'Исключить [{tag}]' if tag else 'Исключить [обозначение]')

    def _exclude_selected_folder_tag(self):
        group = self.active_group if isinstance(self.active_group, dict) else None
        tag = group.get('store_tag') if group else None
        if not tag:
            return
        answer = QMessageBox.question(
            self, 'Исключить обозначение?',
            f'Не загружать автоматически все папки с обозначением [{tag}]?\n'
            'Их по-прежнему можно будет добавить вручную.',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        config_manager.exclude_folder_tag(tag)
        self._scan_auto_root()

    def _remove_selected_folder(self):
        row = self.folder_list.currentRow()
        if 0 <= row < len(self.folder_groups):
            self._remove_group(self.folder_groups[row])

    def _select_group(self, group):
        if self.folder_panel.isHidden():
            self.active_group = group
            self._render(switching=True)
        else:
            self.folder_list.setCurrentRow(self.folder_groups.index(group))

    def _remove_group(self, group):
        if group.get('direction'):
            return
        self.folder_groups.remove(group)
        self.active_group = None
        self._refresh_sidebar()
        self._render()
        self._refresh_watched_folders()
        self._update_warning_banner()

    def clear_table(self):
        answer = QMessageBox.question(
            self,
            "Очистить таблицу?",
            "Будут удалены все файлы из таблицы и список добавленных папок. "
            "Файлы на диске не будут затронуты.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.folder_groups[:] = [group for group in self.folder_groups if group.get('direction')]
        self.single_files.clear()
        self.active_group = None
        self.table.setRowCount(0)
        self.progress.hide()
        self._refresh_sidebar()
        self._render()
        self._refresh_watched_folders()
        self._update_warning_banner()

    def _render(self, *, switching=False):
        self._dismiss_mockup()
        if not switching:
            self._source_photos = self._articles_photo_keys() if self.single_files or any(
                not group.get("direction") for group in self.folder_groups
            ) else {}
            self.mockups.retain_routes({
                *(group["direction"] for group in self.folder_groups if group.get("direction")),
                *(key[0] for key in self._source_photos.values()),
            })
        source_photos = getattr(self, "_source_photos", {})
        config = config_manager.load_config()
        if not switching:
            self._refresh_special_sizes(config)
        colors = {}
        for category in ('types', 'placements'):
            saved_colors = config.get('value_colors', {}).get(category, {})
            colors[category] = {
                config_manager.normalize_value_name(name): str(color)
                for name, color in saved_colors.items()
                if config_manager.normalize_value_name(name) and color
            }
        files = self._shown_files()
        self.empty.setVisible(not files)
        blocked = self.table.blockSignals(True)
        updates = self.table.updatesEnabled()
        self.table.setUpdatesEnabled(False)
        try:
            self.table.build_row = None
            unsupported = any(data.get("unsupported") for data in files)
            reuse = switching and not unsupported and not getattr(self, "_has_unsupported", False)
            self._has_unsupported = unsupported
            if not reuse:
                self.table.setRowCount(0)
            else:
                self.table.setCurrentCell(-1, -1)
                self.table.scrollToTop()
            self.table.setRowCount(len(files))
            for row, data in enumerate(files):
                if data.get("unsupported"):
                    self._add_unsupported_row(row, data)
                    continue
                self._add_print_items(row, data)

            def build_row(row):
                data = files[row]
                photo_key = data.get("photo_key")
                if photo_key is None and source_photos:
                    photo_key = source_photos.get(Path(data["path"]).resolve())
                self._add_row(row, data, config, colors, photo_key)

            if reuse:
                for row in range(len(files)):
                    if self.table.cellWidget(row, 0) is not None:
                        build_row(row)
            self.table.build_row = build_row
        finally:
            self.table.blockSignals(blocked)
            self.table.setUpdatesEnabled(updates)
        self._update_special_warning()
        self._sync_global_type(config)
        self._update_direction_controls()

    def _all_prints(self):
        return [
            data for data in self.single_files + [item for group in self.folder_groups for item in group["files"]]
            if not data.get("unsupported")
        ]

    @staticmethod
    def _history_scope(data):
        return (data.get("trigu_shop") or data["preset_scope"]) if data["store"] else ""

    def _special_scope(self, data):
        return (self._history_scope(data), data["base"], data["placement"])

    @staticmethod
    def _reference_tables(config, data):
        return reference_tables(config["stores"].get(data["store"], {}).get("presets", {}), data["placement"])

    def _refresh_special_sizes(self, config):
        rows = self._all_prints()
        scopes = {self._special_scope(data) for data in rows if data["store"] and data["placement"]}
        self._special_state = database.get_special_state(scopes)
        self._special_choices = {scope: choices for scope, choices in self._special_choices.items() if scope in scopes}
        for data in rows:
            anchor = data.get("special_anchor")
            scope = self._special_scope(data)
            if anchor is not None and scope in scopes:
                anchors, _ = self._special_state.setdefault(scope, ({}, {}))
                if anchor.width is None and anchor.height is None:
                    anchors.pop(size_key(anchor.size), None)
                else:
                    anchors[size_key(anchor.size)] = anchor
        curves = {}
        for data in rows:
            manual = data["manual_values"]
            scope = self._special_scope(data)
            anchors, saved_choices = self._special_state.get(scope, ({}, {}))
            curve = None
            if anchors and not data.get("special_opt_out"):
                key = (scope, data["store"])
                if key not in curves:
                    tables = self._reference_tables(config, data)
                    choices = saved_choices | self._special_choices.get(scope, {})
                    curves[key] = calculate_sizes(tables, anchors.values(), choices)
                curve = curves[key]
            manual_dimensions = any(axis in manual for axis in AXES)
            data["special_active"] = manual_dimensions or curve is not None
            data["special_conflicts"] = curve.conflicts if curve else {}
            issues = []
            dimensions = curve.for_size(data["size"]) if curve else (None, None)
            key = size_key(data["size"])
            anchor_at_size = anchors.get(key)
            for index, axis in enumerate(AXES):
                if axis in manual:
                    data[axis] = manual[axis]
                elif not data["special_active"] or (
                    axis in data["legacy_axes"] and getattr(anchor_at_size, axis, None) is None
                ):
                    data[axis] = data["preset_dimensions"][index]
                else:
                    value = dimensions[index]
                    data[axis] = "" if value is None else str(value)
                if curve and axis in curve.conflicts:
                    issues.append(f"{AXIS_LABELS[axis]} зависит от выбора исходного размера")
                elif curve and not data[axis] and key in curve.invalid_sizes[axis]:
                    issues.append(f"Для поля «{AXIS_LABELS[axis]}» не получилось положительное конечное число")
                elif curve and any(size_key(size) == key for size in curve.missing_bases[axis]):
                    issues.append(f"Нет эталонного значения «{AXIS_LABELS[axis].lower()}» для исходного размера")
                elif curve and not data[axis] and any(getattr(anchor, axis) is not None for anchor in anchors.values()):
                    issues.append(f"Нет значения «{AXIS_LABELS[axis].lower()}» для этого размера футболки")
            anchor = data.get("special_anchor") or anchor_at_size
            if anchor and (anchor.width is not None or anchor.height is not None) and not anchor.reference:
                issues.append("Не выбран эталон для расчёта остальных размеров")
            if manual_dimensions and data["store"] and not key:
                issues.append("Укажите размер футболки для расчёта остальных размеров")
            data["special_issues"] = tuple(issues)

    def _update_special_warning(self):
        rows = self._shown_files()
        affected = sum(bool(data.get("special_issues")) for data in rows)
        self.special_warning.setText(
            f"«Особенные» · проверьте расчёт в строках с подсказками ({affected})" if affected else ""
        )
        self.special_warning.setVisible(bool(affected))
        self.choose_special_anchor.setVisible(any(data.get("special_conflicts") for data in rows))

    def _choose_special_anchor(self):
        rows = self._shown_files()
        selected = self.table.currentRow()
        data = rows[selected] if 0 <= selected < len(rows) else None
        if not data or not data.get("special_conflicts"):
            data = next((row for row in rows if row.get("special_conflicts")), None)
        if not data:
            return
        scope = self._special_scope(data)
        anchors, _ = self._special_state[scope]
        choices = {}
        for axis, keys in data["special_conflicts"].items():
            labels = [f"{anchors[key].size.upper()} · {getattr(anchors[key], axis):g} см" for key in keys]
            value, ok = QInputDialog.getItem(
                self, "Исходный размер футболки", f"{data['base']} · {AXIS_LABELS[axis]}", labels, editable=False,
            )
            if ok:
                choices[axis] = keys[labels.index(value)]
        if choices:
            self._special_choices.setdefault(scope, {}).update(choices)
            self._invalidate_special_scope(scope)
            self._render()

    def _invalidate_special_scope(self, scope):
        for group in self.folder_groups:
            if not any(
                not data.get("unsupported") and self._special_scope(data) == scope
                for data in group["files"]
            ):
                continue
            if direction := group.get("direction"):
                self.workflow.clear_tool_outputs(*direction, WorkflowStage.RESIZER_REVIEW)
            elif group.get("processed"):
                group.update(processed=False, force_reprocess=True)
        self._refresh_sidebar()
        self._update_direction_controls()

    def _articles_photo_keys(self):
        if not self.workflow:
            return {}
        matches = {}
        for job in self.workflow.jobs_for(WorkflowStage.ARTICLES_REVIEW):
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

    def _combo(self, values, current, color_category=None, initial_color=None, *, combo_type=CellComboBox):
        combo = combo_type()
        combo.addItems(values)
        if current and combo.findText(current) < 0: combo.addItem(current)
        combo.setCurrentText(current)
        if color_category:
            combo.currentTextChanged.connect(
                lambda value, widget=combo, category=color_category: self._apply_combo_color(widget, category, value)
            )
            self._set_combo_color(combo, initial_color)
        return combo

    @staticmethod
    def _apply_combo_color(combo, category, value):
        color = config_manager.get_value_color(category, value)
        ResizerPage._set_combo_color(combo, color)

    @staticmethod
    def _set_combo_color(combo, color):
        if not color:
            combo.setStyleSheet("")
            return
        background = QColor(color)
        channels = (background.redF(), background.greenF(), background.blueF())
        linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in channels]
        luminance = sum(value * weight for value, weight in zip(linear, (.2126, .7152, .0722)))
        foreground = t.NEUTRAL[8] if luminance > .20 else t.NEUTRAL[100]
        combo.setStyleSheet(f"QComboBox {{ background-color: {color}; color: {foreground}; }}")

    def _add_print_items(self, row, data):
        filename = QTableWidgetItem(data["name"])
        filename.setToolTip(f'{data["name"]}\n{data["store"]}' if data["store"] else data["name"])
        self.table.setItem(row, 1, filename)
        size_item = QTableWidgetItem(data['size'])
        size_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table.setItem(row, 2, size_item)
        for column, axis in enumerate(AXES, start=6):
            item = StatusCell(data[axis])
            self.table.setItem(row, column, item)
            self._set_dimension_warning(item, data)

    def _add_row(self, row, data, config, colors, photo_key=None):
        if data.get('unsupported'):
            self._add_unsupported_row(row, data)
            return
        store_config = config["stores"].get(data["store"], {})
        types = store_config.get("types", config_manager.DEFAULT_TYPES)
        places = store_config.get("placements", config_manager.DEFAULT_PLACEMENTS)
        display_type = SPECIAL_TYPE if data.get("special_active") else data["type"]
        current_store = data["store"] if data["store"] in self.stores else ""
        preview = QTableWidget.cellWidget(self.table, row, 0)
        if preview is not None:
            preview.print_data = data
            preview.mockup_source = (data["path"], photo_key)
            preview.photo_key = photo_key
            for column, choices, current, category in (
                (3, ["", *self.stores], current_store, None),
                (4, types, display_type, "types"),
                (5, places, data["placement"], "placements"),
            ):
                combo = self.table.cellWidget(row, column)
                values = list(choices)
                if current and current not in values:
                    values.append(current)
                blocked = combo.blockSignals(True)
                if values != [combo.itemText(i) for i in range(combo.count())]:
                    combo.clear()
                    combo.addItems(values)
                combo.setCurrentText(current)
                combo.blockSignals(blocked)
                if category:
                    color = colors[category].get(config_manager.normalize_value_name(current))
                    if combo.styleSheet() or color:
                        self._set_combo_color(combo, color)
                else:
                    combo.setToolTip(current or "Выберите магазин, чтобы применить его пресет")
            self.table.cellWidget(row, 8).setEnabled(not self._active_direction())
            return
        preview = QPushButton()
        preview.print_data = data
        equip_icon(preview, "photo", "Предпросмотр", icon_only=True)
        set_ui(preview, role="icon", density="dense")
        preview.mockup_source = (data['path'], photo_key)
        preview.photo_key = photo_key
        preview.setToolTip("")
        preview.installEventFilter(self)
        preview.clicked.connect(lambda _: self.show_image_preview(
            preview.print_data["path"], preview.print_data["base"],
            self._history_scope(preview.print_data), photo_key=preview.photo_key,
        ))
        self.table.setCellWidget(row, 0, preview)
        shop = self._combo(["", *self.stores], current_store, combo_type=StorePresetComboBox)
        shop.setAccessibleName("Магазин")
        shop.setToolTip(shop.currentText() or "Выберите магазин, чтобы применить его пресет")
        shop.currentTextChanged.connect(lambda value: self._store_changed(preview.print_data, value))
        self.table.setCellWidget(row, 3, shop)

        type_color = colors['types'].get(config_manager.normalize_value_name(display_type))
        image_type = self._combo(types, display_type, 'types', type_color)
        image_type.setAccessibleName("Тип принта")
        image_type.currentTextChanged.connect(lambda value: self._field_changed(preview.print_data, 'type', value))
        self.table.setCellWidget(row, 4, image_type)
        placement_color = colors['placements'].get(config_manager.normalize_value_name(data['placement']))
        placement = self._combo(places, data['placement'], 'placements', placement_color)
        placement.setAccessibleName("Расположение принта")
        placement.currentTextChanged.connect(lambda value: self._field_changed(preview.print_data, 'placement', value))
        self.table.setCellWidget(row, 5, placement)
        remove = QPushButton('×')
        set_ui(remove, role="destructive", density="dense")
        remove.setAccessibleName("Удалить файл из списка")
        remove.setToolTip('Удалить файл из списка')
        remove.clicked.connect(lambda _: self._remove_file(preview.print_data))
        remove.setEnabled(not self._active_direction())
        self.table.setCellWidget(row, 8, remove)

    def _add_unsupported_row(self, row, data):
        preview = set_ui(QPushButton("—"), role="icon", density="dense")
        preview.setEnabled(False)
        self.table.setCellWidget(row, 0, preview)
        values = [data['name'], data.get('format', ''), '', '', '', '', '']
        for column, value in enumerate(values, start=1):
            item = StatusCell(str(value))
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            item.tone = "WARNING"
            if column == 2:
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, column, item)
        remove = QPushButton('×')
        set_ui(remove, role="destructive", density="dense")
        remove.setAccessibleName("Убрать неподдерживаемый файл из списка")
        remove.setToolTip('Убрать неподдерживаемый файл из списка')
        remove.clicked.connect(lambda _, item=data: self._remove_file(item))
        remove.setEnabled(not self._active_direction())
        self.table.setCellWidget(row, 8, remove)

    def _store_changed(self, data, value):
        self._invalidate_direction()
        data["store_selected"] = True
        self._learn_folder_store(data, value)
        self._set_store(data, value, select_preset=True)
        self._render()

    def _field_changed(self, data, field, value):
        self._invalidate_direction()
        self._apply_preset_selection(data, **{field: value})
        self._render()

    def _apply_preset_selection(self, data, config=None, **fields):
        manual = data["manual_values"]
        data.pop("special_anchor", None)
        if "type" in fields:
            data["special_opt_out"] = fields["type"] != SPECIAL_TYPE
        elif "placement" in fields:
            data.pop("special_opt_out", None)
        manual.pop("width", None)
        manual.pop("height", None)
        manual.update(fields)
        data["preset_selected"] = True
        self._resolve_data(data, config)

    def _learn_folder_store(self, source, store):
        if not store or not config_manager.get_personalization()['read_store_from_folder']:
            return
        group = self._group_for_data(source)
        if not group or not group.get('store_tag'):
            return
        if config_manager.remember_folder_store_alias(group["store_tag"], store):
            group['mapped_store'] = store
            config = config_manager.load_config()
            for data in group['files']:
                if not data.get("unsupported"):
                    self._set_store(data, store, config, select_preset=True)

    def _on_item_changed(self, item):
        files = self._shown_files()
        if item.row() >= len(files) or item.column() not in (2, 6, 7):
            return
        data = files[item.row()]
        if data.get("unsupported"):
            return
        log_event("UI", "Изменение параметра принта", field={2: "size", 6: "width", 7: "height"}[item.column()])
        self._invalidate_direction()
        if item.column() == 2:
            manual = {axis: data["manual_values"][axis] for axis in AXES if axis in data["manual_values"]}
            keep_manual = not size_key(data["size"])
            data["size"] = item.text().strip()
            data["size_edited"] = True
            self._apply_preset_selection(data)
            self._render()
            if keep_manual and manual:
                data["manual_values"].update(manual)
                axis, value = next(iter(manual.items()))
                self._edit_special_dimension(data, axis, value)
        else:
            field = "width" if item.column() == 6 else "height"
            self._edit_special_dimension(data, field, item.text().strip())

    def _edit_special_dimension(self, data, field, value):
        data["manual_values"][field] = value
        data.pop("special_opt_out", None)
        scope = self._special_scope(data)
        key = size_key(data["size"])
        config = config_manager.load_config()
        shown_before = [id(row) for row in self._shown_files()]
        if scope[0] and scope[2] and key:
            anchors, _ = self._special_state.get(scope, ({}, {}))
            previous = data.get("special_anchor") or anchors.get(key)
            for other in self._all_prints():
                if (other is not data and other.get("special_anchor") and self._special_scope(other) == scope
                        and size_key(other["size"]) == key):
                    other.pop("special_anchor")
                    for axis in AXES:
                        if axis in other["manual_values"]:
                            data["manual_values"].setdefault(axis, other["manual_values"].pop(axis))
            values = {
                axis: positive_number(data["manual_values"][axis]) if axis in data["manual_values"]
                else getattr(previous, axis, None)
                for axis in AXES
            }
            tables = self._reference_tables(config, data)
            matches = closest_references(tables, key, values)
            reference = ""
            if len(matches) == 1:
                reference = matches[0]
            elif matches:
                reference, ok = QInputDialog.getItem(
                    self, "Эталон для «Особенных»", f"{data['base']} · {scope[2]} · {data['size']}",
                    matches, editable=False,
                )
                if not ok:
                    reference = ""
            data["special_anchor"] = Anchor(data["size"], values["width"], values["height"], reference)
            self._invalidate_special_scope(scope)
        self._refresh_special_sizes(config)
        if shown_before == [id(row) for row in self._shown_files()]:
            self._update_special_cells()
        else:
            self._render()

    def _update_special_cells(self):
        self.table.blockSignals(True)
        colors = config_manager.get_value_colors("types")
        for row, data in enumerate(self._shown_files()):
            if data.get("unsupported"):
                continue
            combo = QTableWidget.cellWidget(self.table, row, 4)
            if combo is not None:
                image_type = SPECIAL_TYPE if data["special_active"] else data["type"]
                combo.blockSignals(True)
                if combo.findText(image_type) < 0:
                    combo.addItem(image_type)
                combo.setCurrentText(image_type)
                combo.blockSignals(False)
                self._set_combo_color(combo, colors.get(config_manager.normalize_value_name(image_type)))
            for column, axis in enumerate(AXES, start=6):
                item = self.table.item(row, column)
                item.setText(data[axis])
                self._set_dimension_warning(item, data)
        self.table.blockSignals(False)
        self._update_special_warning()

    @staticmethod
    def _set_dimension_warning(item, data):
        issues = data.get("special_issues", ())
        item.setToolTip("\n".join(issues))
        item.tone = "WARNING" if issues else None

    def _remove_file(self, data):
        for group in self.folder_groups:
            if data in group['files']:
                if group.get('direction'):
                    return
                group['files'].remove(data)
                if data.get('unsupported'):
                    group['blocked_files'] = [
                        item['name'] for item in group['files'] if item.get('unsupported')
                    ]
                break
        else:
            if data in self.single_files: self.single_files.remove(data)
        self._refresh_sidebar()
        self._render()

    def apply_global_store(self, value):
        if value:
            self._invalidate_direction()
            config = config_manager.load_config()
            for data in self._shown_files():
                if not data.get("unsupported"):
                    data["store_selected"] = True
                    self._learn_folder_store(data, value)
                    self._set_store(data, value, config, select_preset=True)
            self._render()

    def apply_global_type(self, value):
        if value:
            self._invalidate_direction()
            config = config_manager.load_config()
            for data in self._shown_files():
                if not data.get("unsupported"):
                    self._apply_preset_selection(data, config, type=value)
            self._render()

    def eventFilter(self, watched, event):
        source = getattr(watched, "mockup_source", None)
        if source and event.type() == QEvent.Type.Enter:
            self._dismiss_mockup()
            self._hover_button = watched
            self._hover_timer.start()
        elif watched is self._hover_button and event.type() in {
            QEvent.Type.Leave, QEvent.Type.Hide, QEvent.Type.MouseButtonPress,
        }:
            self._dismiss_mockup()
        return super().eventFilter(watched, event)

    def _dismiss_mockup(self, *_):
        self._hover_timer.stop()
        self._hover_button = self._hover_key = None
        self._thumbnail.hide()
        self._thumbnail.clear()

    def hideEvent(self, event):
        self._dismiss_mockup()
        super().hideEvent(event)

    def _show_mockup_thumbnail(self):
        if self._hover_button and self.isVisible() and self._hover_button.isVisible():
            self._hover_key = self._current_photo_key(*self._hover_button.mockup_source)
            if not self._hover_key:
                return
            pixmap = self.mockups.get(self._hover_key)
            if pixmap is not None and pixmap.isNull():
                return
            show_mockup(self._thumbnail, pixmap)
            anchor = self._hover_button
            position = anchor.mapToGlobal(anchor.rect().topRight())
            bounds = anchor.screen().availableGeometry()
            position.setX(max(bounds.left(), min(position.x() + t.ITEM_GAP, bounds.right() - self._thumbnail.width() + 1)))
            position.setY(max(bounds.top(), min(position.y(), bounds.bottom() - self._thumbnail.height() + 1)))
            self._thumbnail.move(position)
            self._thumbnail.show()

    def _hover_ready(self, key, pixmap):
        if key == self._hover_key and self._thumbnail.isVisible():
            if pixmap.isNull():
                self._dismiss_mockup()
            else:
                show_mockup(self._thumbnail, pixmap)

    def show_image_preview(self, path, base_name, history_scope="", *, photo_key=None):
        self._dismiss_mockup()
        photo_key = self._current_photo_key(path, photo_key)
        dialog = ImagePreviewDialog(path, base_name, history_scope, self, mockups=self.mockups, photo_key=photo_key)
        try:
            dialog.exec()
        finally:
            dialog.mockup_label.clear()
            dialog.deleteLater()

    def _current_photo_key(self, path, photo_key):
        if photo_key and photo_key[0][1] != "articles":
            return photo_key
        return self._articles_photo_keys().get(Path(path).resolve())

    def _group_for_data(self, data):
        for group in self.folder_groups:
            if any(item is data for item in group['files']):
                return group
        return None

    def _make_tasks(self, files, direction_output=None):
        tasks = []
        personalization = config_manager.get_personalization()
        output_folder = config_manager.get_output_folder()
        root_mode = personalization['create_root_output_folder'] and not output_folder and direction_output is None
        routing_enabled = root_mode and personalization['read_store_from_folder']
        output_names = {}
        routes_for_data = {}
        name_counts = {}
        if root_mode:
            for data in files:
                group = self._group_for_data(data)
                if not group:
                    continue
                effective_type = SPECIAL_TYPE if data.get("special_active") or data["manual"] else (data["type"] or "Обычные")
                route = None
                if routing_enabled and group.get('store_tag') and data['store']:
                    route = config_manager.get_store_output_route(data['store'], effective_type)
                routes_for_data[id(data)] = route
                output_key = (id(group), route or '')
                if output_key in output_names:
                    continue
                base_name = group['name']
                if personalization['read_store_from_folder'] and group.get('store_tag'):
                    base_name = self._folder_name_without_store_tag(base_name)
                source = Path(group['path'])
                count_key = (str(source.parent), route or '', base_name.casefold())
                name_counts[count_key] = name_counts.get(count_key, 0) + 1
                number = name_counts[count_key]
                output_names[output_key] = base_name if number == 1 else f'{base_name} {number}'
        for data in files:
            if data.get('unsupported'):
                continue
            try:
                width = float(data['width']) if data['width'] else None
                height = float(data['height']) if data['height'] else None
            except ValueError:
                raise ValueError(f"Проверьте размеры файла: {data['name']}")
            group = self._group_for_data(data)
            if width is None and height is None:
                continue
            path = Path(data['path'])
            if any(value is not None and (not math.isfinite(value) or value <= 0) for value in (width, height)):
                raise ValueError(f"Проверьте размеры файла: {data['name']}")
            if direction_output is not None:
                destination = direction_output
            elif root_mode and group:
                source = Path(group['path'])
                route = routes_for_data.get(id(data))
                destination = source.parent / OUTPUT_FOLDER_NAME
                if route:
                    destination /= route
                destination /= output_names[(id(group), route or '')]
            else:
                destination = Path(output_folder) if output_folder else path.parent / OUTPUT_FOLDER_NAME
            destination.mkdir(parents=True, exist_ok=True)
            task = {
                "path": str(path), "width": width, "height": height,
                "output": str(destination / f"{path.stem}_print_300dpi{path.suffix}"),
                "base": data["base"], "size": data["size"], "store": data["store"],
                "type": SPECIAL_TYPE if data.get("special_active") or data["manual"] else data["type"],
                "placement": data["placement"], "group_path": group["path"] if group else "",
            }
            if data["store"] and data["manual_values"]:
                task["override"] = (self._history_scope(data), data["base"], data["size"], {
                    "width": width, "height": height, "type": data["type"], "placement": data["placement"],
                    "fields": frozenset(data["manual_values"]),
                })
            scope = self._special_scope(data)
            anchor = data.get("special_anchor")
            choices = self._special_choices.get(scope)
            if scope[0] and scope[2] and (anchor is not None or choices):
                saved_choices = self._special_state.get(scope, ({}, {}))[1]
                task["special_edit"] = (scope, anchor, saved_choices | choices if choices else None)
            tasks.append(task)
        return tasks

    def start_processing(self):
        key = self._active_direction()
        if isinstance(self.active_group, dict):
            problem = self._group_processing_problem(self.active_group)
            if problem:
                QMessageBox.warning(self, 'Папка не будет обработана', problem)
                return
        self._run(self._shown_files(), direction=key)

    def start_processing_all(self):
        eligible_groups = [group for group in self.folder_groups if not group.get('direction') and not self._group_processing_problem(group)]
        files = self.single_files + [data for group in eligible_groups for data in group['files']]
        self._run(files)

    @staticmethod
    def _group_processing_problem(group):
        if group.get('direction') and group.get('blocked_files'):
            return "В направлении есть файлы неподдерживаемых форматов."
        if group.get('excluded'):
            return 'Папка временно исключена из обработки в боковом списке.'
        if group.get('processed'):
            return 'Папка уже успешно обработана и не изменялась.'
        return ''

    def _run(self, files, *, direction=None):
        with operation("RESIZER", "Подготовка обработки", routed=bool(direction)) as diagnostic:
            if self.worker is not None and self.worker.isRunning():
                diagnostic.update(status="blocked", reason="already_running")
                return
            if not files:
                diagnostic.update(status="blocked", reason="empty_selection")
                QMessageBox.information(self, 'Внимание', 'Сначала загрузите файлы или перетащите их сюда')
                return
            try:
                output = None
                if direction:
                    job, run = self._direction_run(direction)
                    output = self.workflow.tool_directory(job, run, WorkflowStage.RESIZER_REVIEW) / uuid4().hex
                tasks = self._make_tasks(files, direction_output=output)
                if direction:
                    if len(tasks) != len(run.files):
                        raise ValueError("Укажите размеры для каждого принта направления.")
                    self.workflow.clear_tool_outputs(*direction, WorkflowStage.RESIZER_REVIEW)
            except (OSError, ValueError) as error:
                diagnostic.update(status="blocked", error=error)
                QMessageBox.warning(self, 'Внимание', str(error))
                return
            diagnostic["tasks"] = len(tasks)
            if not tasks:
                diagnostic.update(status="blocked", reason="missing_sizes")
                QMessageBox.warning(self, 'Внимание', 'Заполните хотя бы один размер')
                return
            self.progress.setMaximum(len(tasks))
            self.progress.setValue(0)
            self.progress.show()
            self.add_folder.setEnabled(False)
            self.process_current.setEnabled(False)
            self.process_all.setEnabled(False)
            if self.worker is not None:
                self.worker.wait()
                self.worker.deleteLater()
            self.worker = Worker(tasks, self)
            self._running_tasks = tasks
            self._running_direction = direction
            if direction:
                for widget in (self.table, self.global_store, self.global_type, self.choose_special_anchor):
                    widget.setEnabled(False)
                self._update_direction_controls()
            self.worker.progress.connect(self.progress.setValue)
            self.worker.error.connect(self._show_processing_error)
            self.worker.completed.connect(self._finished)
            self.worker.start()

    def _show_processing_error(self, error):
        if not self._closing:
            QMessageBox.warning(self, 'Ошибка', error)

    def _finished(self, successes):
        if self._closing:
            return
        self.progress.hide()
        self.add_folder.setEnabled(True)
        self.process_current.setEnabled(True)
        self.process_all.setEnabled(True)
        direction = self._running_direction
        self._running_direction = None
        self._clear_saved_special_edits(successes)
        if direction:
            for widget in (self.table, self.global_store, self.global_type, self.choose_special_anchor):
                widget.setEnabled(True)
            try:
                if len(successes) != len(self._running_tasks) or not all(successes):
                    raise ValueError("Часть файлов не обработана. Проверьте параметры и запустите ресайз повторно.")
                self.workflow.record_tool_outputs(
                    *direction, WorkflowStage.RESIZER_REVIEW, [task['output'] for task in self._running_tasks],
                )
            except (OSError, ValueError) as error:
                self.workflow.record_tool_error(*direction, WorkflowStage.RESIZER_REVIEW, error)
                QMessageBox.warning(self, "RexResizer", str(error))
            self.refresh_directions()
            return
        grouped = {}
        for task, success in zip(self._running_tasks, successes):
            if task.get('group_path'):
                grouped.setdefault(task['group_path'], []).append(success)
        for path, results in grouped.items():
            group = next((value for value in self.folder_groups if value['path'] == path), None)
            if group and results and all(results):
                group['force_reprocess'] = False
                group['processed'] = self._has_processed_outputs(path)
                group['fingerprint'] = self._folder_fingerprint(path)
        self._refresh_sidebar()
        self._render()
        if successes and all(successes):
            QMessageBox.information(self, 'Готово', 'Обработка завершена. Файлы сохранены.')
        else:
            QMessageBox.warning(self, 'Обработка завершена', 'Часть файлов не обработана. Такие папки не отмечены как готовые.')

    def _clear_saved_special_edits(self, successes):
        saved = {
            task["path"]: task["special_edit"]
            for task, success in zip(self._running_tasks, successes) if success and task.get("special_edit")
        }
        if not saved:
            return
        config = config_manager.load_config()
        for data in self._all_prints():
            edit = saved.get(data["path"])
            if not edit or self._special_scope(data) != edit[0]:
                continue
            scope, anchor, choices = edit
            if choices and all(
                choices.get(axis) == key for axis, key in self._special_choices.get(scope, {}).items()
            ):
                self._special_choices.pop(scope, None)
            if anchor is not None and anchor == data.get("special_anchor"):
                data.pop("special_anchor")
                for axis in AXES:
                    data["manual_values"].pop(axis, None)
                self._resolve_data(data, config)
