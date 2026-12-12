import os
from rex_workspace import design_tokens as t
from rex_workspace.theme import inset, set_ui

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QTextEdit, QPushButton,
    QHBoxLayout, QMessageBox, QFileDialog, QComboBox, QLabel,
)
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFontDatabase, QTextCursor
from rex_workspace.articles.core.logger import get_log_file_path, list_log_files


class LogWindow(QDialog):
    """Окно для отображения логов с авто-обновлением."""
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Логи программы")
        self.resize(900, 600)
        self.setObjectName("logWindow")
        self.log_file = get_log_file_path()
        
        
        self.setup_ui()
        self._refresh_log_dates()
        self.setup_auto_refresh()
        self.refresh_logs()

    
    def setup_ui(self):
        """Build the log viewer."""
        layout = QVBoxLayout(self)
        inset(layout, t.DIALOG_INSET)
        layout.setSpacing(t.ITEM_GAP)

        date_layout = QHBoxLayout()
        date_label = QLabel("Журнал:")
        date_layout.addWidget(date_label)
        self.log_date_combo = QComboBox()
        self.log_date_combo.currentIndexChanged.connect(
            self._on_log_date_changed
        )
        date_label.setBuddy(self.log_date_combo)
        date_layout.addWidget(self.log_date_combo)
        date_layout.addStretch()
        layout.addLayout(date_layout)
        
        # Текстовое поле для логов
        self.text_edit = QTextEdit()
        self.text_edit.setObjectName("logText")
        self.text_edit.setReadOnly(True)
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        font.setPixelSize(t.TYPE_CAPTION[0])
        self.text_edit.setFont(font)
        layout.addWidget(self.text_edit)
        
        # Статус-бар
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        set_ui(self.status_label, role="caption")
        layout.addWidget(self.status_label)
        
        # Кнопки
        button_layout = QHBoxLayout()
        button_layout.setSpacing(t.ITEM_GAP)
        
        self.save_button = set_ui(QPushButton("Сохранить TXT"), role="primary")
        self.save_button.clicked.connect(self.save_logs_to_file)
        
        # Кнопка "Обновить"
        self.refresh_button = QPushButton("Обновить")
        self.refresh_button.clicked.connect(self.refresh_log_dates_and_content)
        button_layout.addWidget(self.refresh_button)
        
        # Кнопка "Очистить" — тёмно-красный акцент (предупреждающее действие)
        self.clear_button = set_ui(QPushButton("Очистить"), role="destructive")
        self.clear_button.clicked.connect(self.clear_logs)
        button_layout.addWidget(self.clear_button)
        
        button_layout.addStretch()
        
        # Кнопка авто-обновления
        self.auto_refresh_checkbox = QPushButton("Автообновление включено")
        self.auto_refresh_checkbox.setCheckable(True)
        self.auto_refresh_checkbox.setChecked(True)
        self.auto_refresh_checkbox.clicked.connect(self.toggle_auto_refresh)
        button_layout.addWidget(self.auto_refresh_checkbox)
        
        # Кнопка "Закрыть"
        self.close_button = QPushButton("Закрыть")
        self.close_button.clicked.connect(self.close)
        button_layout.addWidget(self.close_button)
        button_layout.addWidget(self.save_button)
        
        layout.addLayout(button_layout)
    
    def setup_auto_refresh(self):
        """Настраивает таймер авто-обновления логов (каждые 500мс)."""
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(500)
        self.refresh_timer.timeout.connect(self._auto_refresh_logs)
        self.refresh_timer.start()

    def _refresh_log_dates(self):
        selected_path = self.log_date_combo.currentData() or self.log_file
        entries = list_log_files()
        today_path = get_log_file_path()
        today_date = os.path.splitext(os.path.basename(today_path))[0]
        if not any(path == today_path for _date, path in entries):
            entries.append((today_date, today_path))
        self.log_date_combo.blockSignals(True)
        self.log_date_combo.clear()
        for date_label, path in sorted(
            entries,
            key=lambda item: item[0],
            reverse=True,
        ):
            label = (
                f"Сегодня ({date_label})"
                if path == today_path else date_label
            )
            self.log_date_combo.addItem(label, path)
        index = self.log_date_combo.findData(selected_path)
        self.log_date_combo.setCurrentIndex(index if index >= 0 else 0)
        self.log_date_combo.blockSignals(False)
        self.log_file = self.log_date_combo.currentData() or today_path

    def refresh_log_dates_and_content(self):
        self._refresh_log_dates()
        self.refresh_logs()

    def _on_log_date_changed(self, _index):
        self.log_file = self.log_date_combo.currentData() or get_log_file_path()
        self.refresh_logs()
    
    def _auto_refresh_logs(self):
        """Авто-обновление логов (без скролла если пользователь читает)."""
        if not self.isVisible() or self.log_file != get_log_file_path():
            return
        
        cursor = self.text_edit.textCursor()
        at_end = cursor.atEnd()
        
        self.refresh_logs(scroll_to_end=at_end)
    
    def refresh_logs(self, scroll_to_end=True):
        """Обновляет содержимое логов."""
        if not os.path.exists(self.log_file):
            self.text_edit.setPlainText("Логов пока нет.")
            self.status_label.setText("Файл логов не существует")
            return
        
        try:
            with open(self.log_file, 'r', encoding='utf-8', errors='replace') as f:
                content = f.read()
            
            if self.text_edit.toPlainText() != content:
                self.text_edit.setPlainText(content)
                
                if scroll_to_end:
                    cursor = self.text_edit.textCursor()
                    cursor.movePosition(QTextCursor.MoveOperation.End)
                    self.text_edit.setTextCursor(cursor)
            
            line_count = content.count('\n') + 1
            file_size = os.path.getsize(self.log_file)
            size_str = self._format_size(file_size)
            self.status_label.setText(
                f"📄 {line_count} строк | 💾 {size_str} | "
                f"🕒 Обновлено: {self._get_current_time()}"
            )
            
        except UnicodeDecodeError:
            try:
                with open(self.log_file, 'r', encoding='cp1251', errors='replace') as f:
                    content = f.read()
                self.text_edit.setPlainText(content)
            except Exception:
                try:
                    with open(self.log_file, 'rb') as f:
                        raw = f.read()
                    content = raw.decode('utf-8', errors='replace')
                    self.text_edit.setPlainText(content)
                except Exception as e2:
                    self.text_edit.setPlainText(
                        f"Не удалось прочитать логи:\n{e2}"
                    )
        
        except Exception as e:
            self.text_edit.setPlainText(f"Ошибка чтения логов: {e}")
            self.status_label.setText(f"Ошибка: {e}")
    
    def toggle_auto_refresh(self):
        """Включает/выключает авто-обновление."""
        if self.auto_refresh_checkbox.isChecked():
            self.refresh_timer.start()
            self.auto_refresh_checkbox.setText("Автообновление включено")
        else:
            self.refresh_timer.stop()
            self.auto_refresh_checkbox.setText("Автообновление выключено")
    
    def save_logs_to_file(self):
        """Сохраняет текущие логи в выбранный TXT файл."""
        content = self.text_edit.toPlainText()
        if not content or content == "Логов пока нет.":
            QMessageBox.information(self, "Информация", "Нет логов для сохранения")
            return
        
        import datetime
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        default_name = f"logs_export_{timestamp}.txt"
        
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Сохранить логи",
            default_name,
            "Текстовые файлы (*.txt);;Все файлы (*.*)"
        )
        
        if not file_path:
            return
        
        try:
            with open(file_path, 'w', encoding='utf-8') as f:
                f.write(content)
            QMessageBox.information(
                self, "Успех",
                f"Логи сохранены в:\n{file_path}"
            )
        except Exception as e:
            QMessageBox.critical(
                self, "Ошибка",
                f"Не удалось сохранить логи:\n{e}"
            )
    
    def clear_logs(self):
        """Очищает файл логов."""
        if not os.path.exists(self.log_file):
            QMessageBox.information(self, "Информация", "Файл логов не существует")
            return
        
        reply = QMessageBox.question(
            self,
            "Подтверждение",
            "Очистить все логи?",
            QMessageBox.Yes | QMessageBox.No
        )
        
        if reply != QMessageBox.Yes:
            return
        
        try:
            with open(self.log_file, 'w', encoding='utf-8') as f:
                f.write("")
            self.refresh_logs()
            QMessageBox.information(self, "Успех", "Логи очищены")
        except Exception as e:
            QMessageBox.critical(
                self,
                "Ошибка",
                f"Не удалось очистить логи:\n{e}"
            )
    
    def _format_size(self, size_bytes: int) -> str:
        """Форматирует размер файла в читаемый вид."""
        if size_bytes < 1024:
            return f"{size_bytes} Б"
        elif size_bytes < 1024 * 1024:
            return f"{size_bytes / 1024:.1f} КБ"
        else:
            return f"{size_bytes / (1024 * 1024):.2f} МБ"
    
    def _get_current_time(self) -> str:
        """Возвращает текущее время в формате ЧЧ:ММ:СС."""
        import datetime
        return datetime.datetime.now().strftime("%H:%M:%S")
