from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QPushButton,
                             QHeaderView, QTableWidget, QTableWidgetItem,
                             QLabel, QMessageBox, QInputDialog)
from PySide6.QtCore import Qt
from .. import design_tokens as t
from ..theme import SearchField
from . import config_manager
from . import prints_manager
from .print_specs_window import PrintSpecsDialog

class PrintsListDialog(QDialog):
    def __init__(self, store: str, parent=None):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle(f"База принтов: {store}")
        self.resize(*t.PRINT_LIST_SIZE)
        self.init_ui()
        self.refresh_table()

    def init_ui(self):
        layout = QVBoxLayout()

        # Поиск
        search_bar = QHBoxLayout()
        search_bar.addWidget(QLabel("Поиск принта"))
        self.search_input = SearchField("Поиск по названию принта", self)
        self.search_input.setPlaceholderText("Введите название...")
        self.search_input.textChanged.connect(self.filter_table)
        search_bar.addWidget(self.search_input, 1)
        layout.addLayout(search_bar)

        # Таблица
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Название принта", "Тип", "Расположение"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.doubleClicked.connect(self.open_specs)
        layout.addWidget(self.table)

        # Кнопки
        btns = QHBoxLayout()
        btn_add = QPushButton("Добавить принт")
        btn_add.clicked.connect(self.add_print)
        btn_edit = QPushButton("Изменить размеры")
        btn_edit.clicked.connect(self.open_specs)
        btn_del = QPushButton("Удалить")
        btn_del.clicked.connect(self.delete_print)
        btns.addWidget(btn_add)
        btns.addWidget(btn_edit)
        btns.addWidget(btn_del)
        layout.addLayout(btns)

        self.setLayout(layout)

    def refresh_table(self, filter_text=""):
        self.table.setRowCount(0)
        prints = prints_manager.get_store_prints(self.store)

        for name, data in prints.items():
            if filter_text.lower() not in name.lower():
                continue

            r = self.table.rowCount()
            self.table.insertRow(r)
            self.table.setItem(r, 0, QTableWidgetItem(name))
            self.table.setItem(r, 1, QTableWidgetItem(data.get("type", "")))
            self.table.setItem(r, 2, QTableWidgetItem(data.get("placement", "")))

    def filter_table(self):
        self.refresh_table(self.search_input.text().strip())

    def add_print(self):
        name, ok = QInputDialog.getText(self, "Новый принт", "Название принта:")
        if not ok or not name.strip(): return

        prints = prints_manager.get_store_prints(self.store)
        if name.strip() in prints:
            QMessageBox.warning(self, "Внимание", "Принт с таким названием уже существует в базе магазина.")
            return

        types = config_manager.get_store_types(self.store)          # ✅ Типы конкретного магазина
        places = config_manager.get_store_placements(self.store)

        default_type = types[0] if types else "Обычные"
        default_place = places[0] if places else "Грудь"

        prints_manager.add_print(self.store, name.strip(), default_type, default_place)
        self.refresh_table(self.search_input.text().strip())

    def delete_print(self):
        rows = {i.row() for i in self.table.selectedItems()}
        if not rows:
            QMessageBox.information(self, "Внимание", "Выберите принт для удаления.")
            return

        if QMessageBox.question(self, "Удалить?", f"Удалить выбранные принты из базы {self.store}?",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            for r in sorted(rows, reverse=True):
                name = self.table.item(r, 0).text()
                prints_manager.remove_print(self.store, name)
            self.refresh_table(self.search_input.text().strip())

    def open_specs(self):
        rows = {i.row() for i in self.table.selectedItems()}
        if not rows:
            # Если ничего не выбрано, но вызвано двойным кликом или кнопкой, берем первую строку или игнорируем
            return
        row = min(rows)
        name = self.table.item(row, 0).text()

        dlg = PrintSpecsDialog(self.store, name, self)
        if dlg.exec():
            self.refresh_table(self.search_input.text().strip())
