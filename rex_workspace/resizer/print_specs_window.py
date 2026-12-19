from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QPushButton,
                             QTableWidget, QTableWidgetItem, QComboBox, QHeaderView,
                             QLabel, QMessageBox)
from PySide6.QtCore import Qt
from . import config_manager
from .. import design_tokens as t
from ..theme import set_ui
from . import prints_manager

class PrintSpecsDialog(QDialog):
    def __init__(self, store: str, print_name: str, parent=None):
        super().__init__(parent)
        self.store = store
        self.print_name = print_name
        self.setWindowTitle(f"Спецификации: {print_name}")
        self.resize(*t.PRINT_SPECS_SIZE)
        self.init_ui()
        self.load_data()

    def init_ui(self):
        layout = QVBoxLayout()

        info = QHBoxLayout()
        info.addWidget(QLabel("Магазин:"))
        self.lbl_store = QLabel(self.store)
        self.lbl_store.setObjectName("sectionTitle")
        info.addWidget(self.lbl_store)
        info.addWidget(QLabel("Принт:"))
        self.lbl_print = QLabel(self.print_name)
        self.lbl_print.setObjectName("sectionTitle")
        info.addWidget(self.lbl_print)
        layout.addLayout(info)

        row_type = QHBoxLayout()
        row_type.addWidget(QLabel("Тип:"))
        self.cmb_type = QComboBox()
        self.cmb_type.addItems(config_manager.get_store_types(self.store))
        row_type.addWidget(self.cmb_type, 1)
        layout.addLayout(row_type)

        row_place = QHBoxLayout()
        row_place.addWidget(QLabel("Расположение:"))
        self.cmb_place = QComboBox()
        self.cmb_place.addItems(config_manager.get_store_placements(self.store))
        row_place.addWidget(self.cmb_place, 1)
        layout.addLayout(row_place)

        self.tbl_sizes = QTableWidget(0, 3)
        self.tbl_sizes.setHorizontalHeaderLabels(["Размер футболки", "Ширина (см)", "Высота (см)"])
        self.tbl_sizes.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.tbl_sizes)

        btns = QHBoxLayout()
        btn_add = QPushButton("Добавить размер")
        btn_add.clicked.connect(lambda: self.add_row())
        btn_del = QPushButton("Удалить размер")
        btn_del.clicked.connect(self.delete_row)
        btns.addWidget(btn_add)
        btns.addWidget(btn_del)
        layout.addLayout(btns)

        self.btn_save = QPushButton("Сохранить")
        set_ui(self.btn_save, role="primary")
        self.btn_save.clicked.connect(self.save_data)
        layout.addWidget(self.btn_save)

        self.setLayout(layout)

    def load_data(self):
        specs = prints_manager.get_print_specs(self.store, self.print_name)
        if specs:
            self.cmb_type.setCurrentText(specs.get("type", "Обычные"))
            self.cmb_place.setCurrentText(specs.get("placement", "Грудь"))
            for size, dims in specs.get("sizes", {}).items():
                r = self.tbl_sizes.rowCount()
                self.tbl_sizes.insertRow(r)
                self.tbl_sizes.setItem(r, 0, QTableWidgetItem(str(size)))
                w_str = str(dims[0]) if dims[0] is not None else ""
                h_str = str(dims[1]) if dims[1] is not None else ""
                self.tbl_sizes.setItem(r, 1, QTableWidgetItem(w_str))
                self.tbl_sizes.setItem(r, 2, QTableWidgetItem(h_str))

    def add_row(self):
        r = self.tbl_sizes.rowCount()
        self.tbl_sizes.insertRow(r)
        for c in range(3):
            item = QTableWidgetItem()
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.tbl_sizes.setItem(r, c, item)

    def delete_row(self):
        rows = {i.row() for i in self.tbl_sizes.selectedItems()}
        for r in sorted(rows, reverse=True):
            self.tbl_sizes.removeRow(r)

    def save_data(self):
        sizes = {}
        for r in range(self.tbl_sizes.rowCount()):
            item_size = self.tbl_sizes.item(r, 0)
            item_w = self.tbl_sizes.item(r, 1)
            item_h = self.tbl_sizes.item(r, 2)
            if not item_size: continue

            size = item_size.text().strip()
            if not size: continue

            try:
                w_str = item_w.text().strip() if item_w else ""
                h_str = item_h.text().strip() if item_h else ""
                w = float(w_str) if w_str else None
                h = float(h_str) if h_str else None
                if w is not None or h is not None:
                    sizes[size] = [w, h]
            except ValueError:
                pass

        prints_manager.save_print_specs(
            self.store, self.print_name,
            self.cmb_type.currentText(),
            self.cmb_place.currentText(),
            sizes
        )
        QMessageBox.information(self, "Успех", "Спецификации сохранены!")
        self.accept()
