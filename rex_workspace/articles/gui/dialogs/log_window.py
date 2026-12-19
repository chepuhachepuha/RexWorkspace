"""Display the shared diagnostics without loading an entire log into Qt."""

from datetime import datetime
import os
from shutil import copyfile

from PySide6.QtCore import QTimer
from PySide6.QtGui import QFontDatabase, QTextCursor
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QMessageBox,
    QPlainTextEdit, QPushButton, QVBoxLayout,
)

from rex_workspace import design_tokens as t
from rex_workspace.articles.core.logger import (
    clear_log_file, format_bytes, get_log_file_path, list_log_files, log_event,
)
from rex_workspace.theme import inset, set_ui


class LogWindow(QDialog):
    _READ_LIMIT = 256 * 1024

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Логи программы")
        self.resize(*t.LOG_SIZE)
        self.setObjectName("logWindow")
        self.log_file = get_log_file_path()
        self._today_path = self.log_file
        self._file_state = None
        self._build_ui()
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(1500)
        self.refresh_timer.timeout.connect(self._auto_refresh_logs)
        self.refresh_log_dates_and_content()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        inset(layout, t.DIALOG_INSET)
        layout.setSpacing(t.ITEM_GAP)

        date_row = QHBoxLayout()
        date_label = QLabel("Журнал")
        self.log_date_combo = QComboBox()
        date_label.setBuddy(self.log_date_combo)
        self.log_date_combo.currentIndexChanged.connect(self._on_log_date_changed)
        date_row.addWidget(date_label)
        date_row.addWidget(self.log_date_combo)
        date_row.addStretch()
        layout.addLayout(date_row)

        self.text_edit = QPlainTextEdit()
        self.text_edit.setObjectName("logText")
        self.text_edit.setReadOnly(True)
        self.text_edit.setMaximumBlockCount(1500)
        self.text_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        font.setPixelSize(t.TYPE_CAPTION[0])
        self.text_edit.setFont(font)
        layout.addWidget(self.text_edit)

        self.status_label = set_ui(QLabel(), role="caption")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        buttons = QHBoxLayout()
        buttons.setSpacing(t.ACTION_GAP)
        self.refresh_button = QPushButton("Обновить")
        self.refresh_button.clicked.connect(self.refresh_log_dates_and_content)
        buttons.addWidget(self.refresh_button)
        self.clear_button = set_ui(QPushButton("Очистить"), role="destructive")
        self.clear_button.clicked.connect(self.clear_logs)
        buttons.addWidget(self.clear_button)
        buttons.addStretch()
        self.auto_refresh_checkbox = QPushButton("Автообновление включено")
        self.auto_refresh_checkbox.setCheckable(True)
        self.auto_refresh_checkbox.setChecked(True)
        self.auto_refresh_checkbox.toggled.connect(self.toggle_auto_refresh)
        buttons.addWidget(self.auto_refresh_checkbox)
        self.close_button = QPushButton("Закрыть")
        self.close_button.clicked.connect(self.close)
        buttons.addWidget(self.close_button)
        self.save_button = set_ui(QPushButton("Сохранить TXT"), role="primary")
        self.save_button.clicked.connect(self.save_logs_to_file)
        buttons.addWidget(self.save_button)
        layout.addLayout(buttons)

    def showEvent(self, event):
        super().showEvent(event)
        if self.auto_refresh_checkbox.isChecked():
            self.refresh_timer.start()

    def hideEvent(self, event):
        self.refresh_timer.stop()
        super().hideEvent(event)

    def _refresh_log_dates(self):
        today = get_log_file_path()
        selected = today if self.log_file == self._today_path else self.log_file
        self._today_path = today
        entries = list_log_files()
        if not any(path == today for _, path in entries):
            entries.insert(0, (os.path.basename(today).removesuffix(".log"), today))
        self.log_date_combo.blockSignals(True)
        self.log_date_combo.clear()
        for date_label, path in entries:
            self.log_date_combo.addItem(f"Сегодня ({date_label})" if path == today else date_label, path)
        index = self.log_date_combo.findData(selected)
        self.log_date_combo.setCurrentIndex(index if index >= 0 else self.log_date_combo.findData(today))
        self.log_date_combo.blockSignals(False)
        self.log_file = self.log_date_combo.currentData() or today

    def refresh_log_dates_and_content(self):
        self._refresh_log_dates()
        self.refresh_logs()

    def _on_log_date_changed(self, _index):
        self.log_file = self.log_date_combo.currentData() or self._today_path
        self.refresh_logs()

    def _auto_refresh_logs(self):
        if self._today_path != get_log_file_path():
            self.refresh_log_dates_and_content()
        elif self.log_file == self._today_path:
            bar = self.text_edit.verticalScrollBar()
            if bar.value() == bar.maximum() and not self.text_edit.textCursor().hasSelection():
                previous = self._file_state
                self.refresh_logs()
                if previous and self._file_state and previous[0] != self._file_state[0]:
                    self._refresh_log_dates()

    def refresh_logs(self):
        try:
            stat = os.stat(self.log_file)
            identity = (self.log_file, stat.st_dev, stat.st_ino)
            state = (identity, stat.st_size, stat.st_mtime_ns)
            if state == self._file_state:
                return
            previous_identity, offset, _ = self._file_state or (None, 0, None)
            tail_start = max(0, stat.st_size - self._READ_LIMIT)
            replace = identity != previous_identity or stat.st_size <= offset or offset < tail_start
            with open(self.log_file, "rb") as stream:
                stream.seek(tail_start if replace else offset)
                if replace and tail_start:
                    stream.readline(self._READ_LIMIT)
                content = stream.read(max(0, stat.st_size - stream.tell())).decode("utf-8", errors="replace")
            if replace:
                self.text_edit.setPlainText(content)
            else:
                cursor = self.text_edit.textCursor()
                cursor.movePosition(QTextCursor.MoveOperation.End)
                cursor.insertText(content)
            self.text_edit.moveCursor(QTextCursor.MoveOperation.End)
            self._file_state = state
            self.status_label.setText(
                f"{format_bytes(stat.st_size)} · Показаны последние записи. TXT сохраняет выбранный файл целиком."
            )
        except FileNotFoundError:
            self._file_state = None
            self.text_edit.clear()
            self.status_label.setText("Логов пока нет.")
        except OSError as error:
            self.status_label.setText(f"Ошибка чтения логов: {error}")

    def toggle_auto_refresh(self, enabled):
        if enabled:
            self.refresh_timer.start()
            self.auto_refresh_checkbox.setText("Автообновление включено")
        else:
            self.refresh_timer.stop()
            self.auto_refresh_checkbox.setText("Автообновление выключено")

    def save_logs_to_file(self):
        if not os.path.isfile(self.log_file) or not os.path.getsize(self.log_file):
            QMessageBox.information(self, "Логи", "Нет логов для сохранения")
            return
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить логи", f"logs_export_{stamp}.txt", "Текстовые файлы (*.txt);;Все файлы (*.*)",
        )
        if not path:
            log_event("UI", "Экспорт логов", outcome="cancelled")
            return
        try:
            copyfile(self.log_file, path)
        except OSError as error:
            log_event("UI", "Экспорт логов", level="ERROR", error=error)
            QMessageBox.critical(self, "Ошибка", f"Не удалось сохранить логи:\n{error}")
        else:
            log_event("UI", "Экспорт логов", outcome="saved")
            QMessageBox.information(self, "Логи", f"Логи сохранены в:\n{path}")

    def clear_logs(self):
        if not os.path.isfile(self.log_file):
            QMessageBox.information(self, "Логи", "Файл логов не существует")
            return
        reply = QMessageBox.question(self, "Подтверждение", "Очистить выбранный журнал?")
        if reply != QMessageBox.StandardButton.Yes:
            log_event("UI", "Очистка журнала", outcome="cancelled")
            return
        try:
            clear_log_file(self.log_file)
        except OSError as error:
            log_event("UI", "Очистка журнала", level="ERROR", error=error)
            QMessageBox.critical(self, "Ошибка", f"Не удалось очистить логи:\n{error}")
        else:
            self.refresh_logs()
            QMessageBox.information(self, "Логи", "Журнал очищен")
