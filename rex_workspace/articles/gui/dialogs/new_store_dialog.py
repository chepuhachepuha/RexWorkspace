import os
from copy import deepcopy
import sys
from rex_workspace import design_tokens as t
from rex_workspace.theme import equip_icon, inset, set_ui

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QComboBox, QFileDialog, QMessageBox, QGridLayout, QWidget,
    QFrame, QRadioButton
)
from PySide6.QtCore import Qt

from rex_workspace.articles.supply_detector import detect_supply_type
from rex_workspace.articles.core.store_manager import load_stores, save_stores
from rex_workspace.articles.core.pdf_cache import get_pdf_text


class NewStoreDialog(QDialog):
    """Диалог для добавления нового магазина или нового типа поставки."""

    def __init__(self, parent, pdf_path=None, existing_store=False, existing_types=None,
                 store_name=None, supply_type=None):
        super().__init__(parent)
        self.pdf_path = pdf_path
        self.existing_store = existing_store
        self.existing_types = existing_types or []
        self.result = None
        self.stores = load_stores()

        self.pdf_text = get_pdf_text(pdf_path) if pdf_path else ""

        initial = detect_supply_type(pdf_path) if pdf_path else {
            "store_name": store_name or "UNKNOWN", "supply_type": supply_type or "WB",
        }
        self.store_name = initial["store_name"]
        self.supply_type = initial["supply_type"]

        self.setWindowTitle("Настройки магазина")
        self.setMinimumWidth(550)
        self.setModal(True)

        self.setup_ui()
        set_ui(self.save_button, role="primary")

    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(t.PANEL_INSET)
        inset(layout, t.DIALOG_INSET)

        # Заголовок
        if self.existing_store:
            title_text = f"Магазин '{self.store_name}' уже существует.\nДобавьте путь для нового типа поставки."
        else:
            title_text = "Обнаружен новый магазин"

        self.title_label = QLabel(title_text)
        self.title_label.setWordWrap(True)
        set_ui(self.title_label, role="dialogTitle")
        layout.addWidget(self.title_label)

        mode_layout = QHBoxLayout()
        self.create_mode = QRadioButton("Создать новый магазин")
        self.profile_mode = QRadioButton("Использовать существующий профиль")
        self.profile_mode.setEnabled(bool(self.stores))
        mode_layout.addWidget(self.create_mode)
        mode_layout.addWidget(self.profile_mode)
        mode_layout.addStretch()
        layout.addLayout(mode_layout)

        # Форма
        form_layout = QGridLayout()
        form_layout.setSpacing(t.ITEM_GAP)
        form_layout.setHorizontalSpacing(t.PANEL_INSET)

        # Магазин
        store_label = QLabel("Магазин:")
        form_layout.addWidget(store_label, 0, 0)

        self.store_name_input = QLineEdit(self.store_name)
        form_layout.addWidget(self.store_name_input, 0, 1, 1, 2)
        store_label.setBuddy(self.store_name_input)

        # Тип поставки — ОБЫЧНЫЙ QComboBox (без анимации)
        type_label = QLabel("Тип поставки:")
        form_layout.addWidget(type_label, 1, 0)

        self.type_combo = QComboBox()  # ✅ Обычный, без подкласса
        self.type_combo.addItems(["WB", "OZON"])
        self.type_combo.setCurrentText(self.supply_type)

        # ✅ ВАЖНО: убираем внутренний frame Qt
        self.type_combo.setFrame(False)
        self.type_combo.setEditable(False)

        self.type_combo.currentTextChanged.connect(self.on_type_changed)
        form_layout.addWidget(self.type_combo, 1, 1)
        type_label.setBuddy(self.type_combo)

        self.source_label = QLabel("Источник файлов:")
        form_layout.addWidget(self.source_label, 2, 0)

        self.source_combo = QComboBox()
        self.source_combo.addItem("Локально или сетевая папка", "local")
        self.source_combo.setFrame(False)
        self.source_combo.currentIndexChanged.connect(self.on_source_changed)
        form_layout.addWidget(self.source_combo, 2, 1, 1, 2)
        self.source_label.setBuddy(self.source_combo)

        # Папка
        self.folder_label = QLabel("Папка с принтами:")
        form_layout.addWidget(self.folder_label, 3, 0)

        self.folder_input = QLineEdit()
        self.folder_input.setReadOnly(True)
        form_layout.addWidget(self.folder_input, 3, 1)
        self.folder_label.setBuddy(self.folder_input)

        self.browse_button = equip_icon(set_ui(QPushButton(), role="icon"), "more", "Выбрать папку", icon_only=True)
        self.browse_button.setFixedSize(t.ICON_TARGET, t.ICON_TARGET)
        self.browse_button.clicked.connect(self.choose_folder)
        form_layout.addWidget(self.browse_button, 3, 2)

        layout.addLayout(form_layout)

        self.create_widgets = [
            store_label, self.store_name_input, type_label, self.type_combo,
            self.source_label, self.source_combo, self.folder_label,
            self.folder_input, self.browse_button,
        ]
        self.manual_source_widgets = [
            self.source_label, self.source_combo, self.folder_label,
            self.folder_input, self.browse_button,
        ]

        self.template_container = QFrame()
        template_layout = QGridLayout(self.template_container)
        template_layout.setContentsMargins(0, 0, 0, 0)
        template_layout.setSpacing(t.ITEM_GAP)
        template_layout.addWidget(QLabel("Профиль-шаблон:"), 0, 0)
        self.template_store_combo = QComboBox()
        self.template_store_combo.setFrame(False)
        template_layout.addWidget(self.template_store_combo, 0, 1)
        self.template_info = QLabel()
        self.template_info.setWordWrap(True)
        set_ui(self.template_info, role="caption")
        template_layout.addWidget(self.template_info, 1, 0, 1, 2)
        layout.addWidget(self.template_container)

        self.profile_container = QFrame()
        profile_layout = QGridLayout(self.profile_container)
        profile_layout.setContentsMargins(0, 0, 0, 0)
        profile_layout.setSpacing(t.ITEM_GAP)
        profile_layout.addWidget(QLabel("Профиль магазина:"), 0, 0)
        self.profile_store_combo = QComboBox()
        self.profile_store_combo.addItems(sorted(self.stores, key=str.casefold))
        self.profile_store_combo.setFrame(False)
        profile_layout.addWidget(self.profile_store_combo, 0, 1)
        profile_layout.addWidget(QLabel("Тип профиля:"), 1, 0)
        self.profile_type_combo = QComboBox()
        self.profile_type_combo.setFrame(False)
        profile_layout.addWidget(self.profile_type_combo, 1, 1)
        self.profile_info = QLabel()
        self.profile_info.setWordWrap(True)
        set_ui(self.profile_info, role="caption")
        profile_layout.addWidget(self.profile_info, 2, 0, 1, 2)
        layout.addWidget(self.profile_container)

        self.profile_store_combo.currentTextChanged.connect(
            self._refresh_profile_types
        )
        self.profile_type_combo.currentTextChanged.connect(
            self._refresh_profile_info
        )
        self.template_store_combo.currentIndexChanged.connect(
            self._refresh_template_info
        )

        # Информация о существующих типах
        if self.existing_store and self.existing_types:
            self.existing_info_label = QLabel(
                f"Уже добавленные типы: {', '.join(self.existing_types)}"
            )
            self.existing_info_label.setWordWrap(True)
            set_ui(self.existing_info_label, role="caption")
            layout.addWidget(self.existing_info_label)
        else:
            self.existing_info_label = None

        # Разделитель
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setFrameShadow(QFrame.Sunken)
        layout.addWidget(line)

        # Кнопки
        button_layout = QHBoxLayout()
        button_layout.addStretch()

        self.cancel_button = set_ui(QPushButton("Отмена"), role="ghost")
        self.cancel_button.clicked.connect(self.reject)
        button_layout.addWidget(self.cancel_button)

        self.save_button = QPushButton("Сохранить")
        self.save_button.clicked.connect(self.save)
        button_layout.addWidget(self.save_button)

        layout.addLayout(button_layout)

        self.create_mode.toggled.connect(self._on_mode_changed)
        if self.store_name == "UNKNOWN" and self.stores:
            self.profile_mode.setChecked(True)
        else:
            self.create_mode.setChecked(True)
        if self.store_name in self.stores:
            self.profile_store_combo.setCurrentText(self.store_name)
        self._refresh_profile_types(self.profile_store_combo.currentText())
        self._refresh_template_profiles()
        self._on_mode_changed()

    def _on_mode_changed(self, *_):
        temporary = self.profile_mode.isChecked()
        for widget in self.create_widgets:
            widget.setVisible(not temporary)
        self.template_container.setVisible(not temporary)
        self.profile_container.setVisible(temporary)
        if self.existing_info_label:
            self.existing_info_label.setVisible(not temporary)
        if not temporary:
            self._update_manual_source_visibility()
        self.save_button.setText("Использовать" if temporary else "Сохранить")
        self.title_label.setText(
            "Выберите существующий профиль для текущего PDF"
            if temporary else (
                f"Магазин '{self.store_name}' уже существует.\n"
                "Добавьте путь для нового типа поставки."
                if self.existing_store else "Обнаружен новый магазин"
            )
        )

    def _refresh_template_profiles(self):
        current = self.template_store_combo.currentData()
        supply_type = self.type_combo.currentText()
        available = [
            name for name, data in self.stores.items()
            if supply_type in data
        ]
        self.template_store_combo.blockSignals(True)
        self.template_store_combo.clear()
        self.template_store_combo.addItem("Не использовать", None)
        for name in sorted(available, key=str.casefold):
            self.template_store_combo.addItem(name, name)
        index = self.template_store_combo.findData(current)
        self.template_store_combo.setCurrentIndex(index if index >= 0 else 0)
        self.template_store_combo.blockSignals(False)
        self._refresh_template_info()

    def _refresh_template_info(self, *_):
        template_store = self.template_store_combo.currentData()
        supply_type = self.type_combo.currentText()
        type_data = self.stores.get(template_store, {}).get(supply_type, {})
        if not type_data:
            self.template_info.setText(
                "Без шаблона: укажите источник и папку вручную."
            )
        else:
            self.template_info.setText(
                "Будет создана точная копия настроек профиля "
                f"«{template_store}» для {supply_type}.\n"
                f"Папка: {type_data.get('path', '')}"
            )
        self._update_manual_source_visibility()

    def _update_manual_source_visibility(self):
        use_template = bool(self.template_store_combo.currentData())
        show_manual_source = self.create_mode.isChecked() and not use_template
        for widget in self.manual_source_widgets:
            widget.setVisible(show_manual_source)

    def _refresh_profile_types(self, store_name):
        current = self.profile_type_combo.currentText()
        self.profile_type_combo.blockSignals(True)
        self.profile_type_combo.clear()
        store_data = self.stores.get(store_name, {})
        available = [
            value for value in ("WB", "OZON") if value in store_data
        ]
        self.profile_type_combo.addItems(available)
        preferred = self.supply_type if self.supply_type in available else current
        if preferred in available:
            self.profile_type_combo.setCurrentText(preferred)
        self.profile_type_combo.blockSignals(False)
        self._refresh_profile_info()

    def _refresh_profile_info(self, *_):
        store_name = self.profile_store_combo.currentText()
        supply_type = self.profile_type_combo.currentText()
        data = self.stores.get(store_name, {}).get(supply_type, {})
        if not data:
            self.profile_info.setText("У выбранного профиля нет доступного типа.")
            return
        source = "Локальная или подключённая сетевая папка"
        self.profile_info.setText(
            f"Источник: {source}\nПапка: {data.get('path', '')}"
        )

    def on_type_changed(self, new_type):
        new_store = self.extract_store_by_type(new_type)
        self.store_name_input.setText(new_store)
        self._refresh_template_profiles()

    def on_source_changed(self):
        self.folder_label.setText("Папка с принтами:")
        self.folder_input.clear()

    def extract_store_by_type(self, supply_type):
        lines = self.pdf_text.splitlines()

        if supply_type == "WB":
            for line in lines:
                stripped = line.strip()
                if stripped.startswith("Магазин:"):
                    return stripped[len("Магазин:"):].strip()
        elif supply_type == "OZON":
            for line in lines:
                stripped = line.strip()
                if stripped.startswith("Склад:"):
                    return stripped[len("Склад:"):].strip()

        return "UNKNOWN"

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(
            self, "Выберите папку с принтами магазина"
        )
        if folder:
            self.folder_input.setText(folder)

    def save(self):
        if self.profile_mode.isChecked():
            store_name = self.profile_store_combo.currentText()
            supply_type = self.profile_type_combo.currentText()
            type_data = self.stores.get(store_name, {}).get(supply_type)
            if not type_data:
                QMessageBox.warning(
                    self, "Ошибка", "Выберите магазин и тип существующего профиля"
                )
                return
            self.result = {
                "store_name": store_name,
                "supply_type": supply_type,
                "folder": type_data.get("path", ""),
                "source": type_data.get("source", "local"),
                "temporary_profile": True,
            }
            self.accept()
            return

        store_name = self.store_name_input.text().strip()
        supply_type = self.type_combo.currentText()
        template_store = self.template_store_combo.currentData()
        source = self.source_combo.currentData()
        folder = self.folder_input.text().strip()

        if not store_name or store_name == "UNKNOWN":
            QMessageBox.warning(
                self, "Ошибка",
                "Не удалось определить название магазина"
            )
            return

        if (not template_store
                and (not folder or (source == "local" and not os.path.isdir(folder)))):
            QMessageBox.warning(
                self, "Ошибка",
                "Выберите корректную папку с принтами"
            )
            return

        stores = load_stores()

        if store_name in stores and supply_type in stores[store_name]:
            reply = QMessageBox.question(
                self, "Подтверждение",
                f"Магазин '{store_name}' уже имеет тип '{supply_type}'.\nПерезаписать путь?",
                QMessageBox.Yes | QMessageBox.No
            )
            if reply != QMessageBox.Yes:
                return

        if store_name not in stores:
            stores[store_name] = {}
        if template_store:
            template_data = stores.get(template_store, {}).get(supply_type)
            if not template_data:
                QMessageBox.warning(
                    self, "Ошибка",
                    "У выбранного профиля нет настроек для этого типа поставки"
                )
                return
            stores[store_name][supply_type] = deepcopy(template_data)
            folder = template_data.get("path", "")
            source = template_data.get("source", "local")
        else:
            stores[store_name][supply_type] = {
                "path": folder,
                "matcher": "Simple",
                "copy_on_override": False,
                "override_path": "",
                "source": source,
                "png_only": False,
                "size_ranges": [],
                "additional_sources": [],
            }

        save_stores(stores)

        self.result = {
            "store_name": store_name,
            "supply_type": supply_type,
            "folder": folder,
            "source": source,
        }
        self.accept()
