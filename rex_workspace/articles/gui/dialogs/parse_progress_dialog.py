import os
from rex_workspace import design_tokens as t
from rex_workspace.theme import ContentHeightDialog, WrappedText, inset, set_ui

from PySide6.QtWidgets import (
    QVBoxLayout, QLabel, QProgressBar, QPushButton
)
from PySide6.QtCore import Qt, Signal


class ParseProgressDialog(ContentHeightDialog):
    """
    Диалог прогресса парсинга.
    Modeless (не блокирует основное окно), всегда сверху.
    """
    
    canceled = Signal()
    
    def __init__(self, total_files, parent=None):
        super().__init__(parent)
        self.total_files = total_files
        self.completed = 0
        self.errors = 0
        
        self.setWindowTitle("Парсинг поставок")
        self.resize(*t.PARSE_PROGRESS_SIZE)
        # Всегда поверх + modeless (не блокирует main window)
        self.setWindowFlags(
            Qt.Window | 
            Qt.WindowStaysOnTopHint | 
            Qt.CustomizeWindowHint | 
            Qt.WindowTitleHint
        )
        self.setModal(False)
        
        self.setup_ui()

    
    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(t.PANEL_INSET)
        inset(layout, t.DIALOG_INSET)
        
        # Заголовок
        self.title_label = QLabel("Парсинг PDF файлов...")
        set_ui(self.title_label, role="dialogTitle")
        layout.addWidget(self.title_label)
        
        # Текущий файл
        self.file_label = WrappedText("Подготовка…", "Текущий PDF")
        layout.addWidget(self.file_label)
        
        # Прогресс-бар
        self.progress_bar = QProgressBar()
        self.progress_bar.setMinimum(0)
        self.progress_bar.setMaximum(self.total_files)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        set_ui(self.progress_bar, density="track")
        layout.addWidget(self.progress_bar)
        
        # Статус
        self.status_label = QLabel(f"0 из {self.total_files}")
        self.status_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.status_label)
        
        # Кнопка отмены
        self.cancel_button = QPushButton("Отмена")
        set_ui(self.cancel_button, role="ghost")
        self.cancel_button.clicked.connect(self.on_cancel)
        layout.addWidget(self.cancel_button, alignment=Qt.AlignRight)
    
    def set_current_file(self, file_path):
        """Устанавливает имя файла, который сейчас парсится."""
        file_name = os.path.basename(file_path)
        self.file_label.setPlainText(f"Разбор: {file_name}")
    
    def on_file_completed(self, file_path):
        """Вызывается когда один PDF успешно распарсен."""
        self.completed += 1
        self.progress_bar.setValue(self.completed)
        self.status_label.setText(
            f"{self.completed} из {self.total_files} "
            f"(ошибок: {self.errors})"
        )
        file_name = os.path.basename(file_path)
        self.file_label.setPlainText(f"Готово: {file_name}")
        
        self._check_done()
    
    def on_file_error(self, file_path):
        """Вызывается при ошибке парсинга."""
        self.errors += 1
        self.completed += 1
        self.progress_bar.setValue(self.completed)
        self.status_label.setText(
            f"{self.completed} из {self.total_files} "
            f"(ошибок: {self.errors})"
        )
        file_name = os.path.basename(file_path)
        self.file_label.setPlainText(f"Ошибка: {file_name}")
        
        self._check_done()
    
    def _check_done(self):
        """Закрывает диалог когда все файлы обработаны."""
        if self.completed >= self.total_files:
            self.close()
    
    def on_cancel(self):
        """Отмена — эмитит сигнал и закрывает диалог."""
        self.canceled.emit()
        self.close()
