"""Browse confirmed outputs without collecting unrelated files in shared directories."""

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QMimeData, QUrl, Qt
from PySide6.QtGui import QDesktopServices, QDrag, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QListWidget, QListWidgetItem, QMessageBox,
    QSplitter, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from . import design_tokens as t
from .directions import READY_FOLDER
from .theme import SearchField, WrappedText, button, equip_icon, inset, label
from .workflow import ExecutionPlan, WorkflowStage


@dataclass(frozen=True)
class ReadyBranch:
    title: str
    directory: Path
    files: tuple[Path, ...] | None

    def paths(self):
        if self.files is not None:
            return self.files
        # The older, unbranched workflow copied a whole directory.
        return tuple(sorted(
            path for path in self.directory.rglob("*")
            if path.is_file() and not path.is_symlink()
            and not any(part.startswith(".") for part in path.relative_to(self.directory).parts)
        ))


def ready_branches(job):
    for run in job.direction_runs:
        if run.stage != WorkflowStage.COMPLETED or not run.final_path:
            continue
        folder = Path(run.final_path)
        files = []
        for path in map(Path, run.files):
            if path.is_relative_to(folder):
                files.append(path)
            else:
                # Before final paths were recorded, runs retained their tool inputs.
                base = Path(run.manual_outbox) if run.manual_outbox else None
                files.append(folder / (path.relative_to(base) if base and path.is_relative_to(base) else path.name))
        yield ReadyBranch(f"{run.name} · {', '.join(run.categories)}", folder, tuple(files))
    if not job.direction_runs and job.stage == WorkflowStage.COMPLETED:
        for action in ExecutionPlan.from_dict(job.execution_plan).final_actions:
            if action.artifact_kind == "prints" and action.storage == "Локально" and Path(action.path).is_absolute():
                yield ReadyBranch("Папка поставки", Path(action.path), None)


class OutputFiles(QListWidget):
    def __init__(self):
        super().__init__()
        self.setAccessibleName("Итоговые файлы")
        self.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)

    def mime_for_selection(self):
        items = self.selectedItems() or [self.item(row) for row in range(self.count())]
        paths = [Path(item.data(Qt.ItemDataRole.UserRole)) for item in items]
        if not paths:
            return None
        for path in paths:
            if not path.is_file() or path.is_symlink():
                QMessageBox.warning(self, "Готовые файлы", f"Файл недоступен. Проверьте папку.\n{path}")
                return None
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
        return mime

    def startDrag(self, supported_actions):
        mime = self.mime_for_selection()
        if mime:
            drag = QDrag(self)
            drag.setMimeData(mime)
            drag.exec(Qt.DropAction.CopyAction)


class ReadyResultsDialog(QDialog):
    def __init__(self, workflow, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Готовые файлы")
        self.resize(*t.REVIEW_SIZE)
        self.ready_root = workflow.settings.working_root / READY_FOLDER
        layout = QVBoxLayout(self)
        inset(layout, t.DIALOG_INSET)
        layout.setSpacing(t.ITEM_GAP)
        bar = QHBoxLayout()
        self.search = SearchField("Поставка, магазин, категория или путь")
        bar.addWidget(self.search, 1)
        ready = equip_icon(button("Открыть !READY"), "folder", "Открыть !READY")
        ready.setToolTip(str(self.ready_root))
        ready.setEnabled(self.ready_root.is_dir() and not self.ready_root.is_symlink())
        ready.clicked.connect(lambda: self._open(self.ready_root))
        bar.addWidget(ready)
        layout.addLayout(bar)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabel("Поставки и направления")
        self.tree.setAccessibleName("Поставки и направления")
        self.folders = []
        self.files = OutputFiles()
        split = QSplitter()
        split.addWidget(self.tree)
        split.addWidget(self.files)
        split.setSizes([t.ROUTE_CENTER_MINIMUM, t.FORM_WIDTH])
        layout.addWidget(split, 1)
        self.location = WrappedText("", "Папки результата")
        layout.addWidget(self.location)
        actions = QHBoxLayout()
        self.count = label("", "muted")
        actions.addWidget(self.count, 1)
        self.open_folder = button("Открыть папку")
        self.open_folder.clicked.connect(self._open_current)
        actions.addWidget(self.open_folder)
        self.copy = button("Копировать все файлы", "primaryButton")
        self.copy.clicked.connect(self._copy)
        actions.addWidget(self.copy)
        layout.addLayout(actions)
        QShortcut(QKeySequence.StandardKey.Copy, self.files, activated=self._copy,
                  context=Qt.ShortcutContext.WidgetShortcut)
        self.files.itemSelectionChanged.connect(self._selection)
        self.files.itemDoubleClicked.connect(lambda item: self._open(Path(item.data(Qt.ItemDataRole.UserRole)).parent))
        self.tree.currentItemChanged.connect(self._display)
        self.search.textChanged.connect(self._filter)
        jobs = workflow.repository.jobs(WorkflowStage.ROUTING, WorkflowStage.COMPLETED)
        for job in sorted(jobs, key=lambda j: j.updated_at, reverse=True):
            branches = tuple(ready_branches(job))
            if not branches:
                continue
            title = f"{job.file_name} · {job.store} · {job.marketplace}"
            if job.stage == WorkflowStage.ROUTING:
                title += " · частично"
            item = QTreeWidgetItem(self.tree, [title])
            item.setToolTip(0, title)
            for branch in branches:
                child = QTreeWidgetItem(item, [branch.title])
                child.setToolTip(0, f"{branch.title}\n{branch.directory}")
                child.setData(0, Qt.ItemDataRole.UserRole, branch)
            item.setExpanded(True)
        self._filter("")

    def _filter(self, query):
        query = query.strip().casefold().replace("\\", "/")
        first = None
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            visible = False
            for n in range(item.childCount()):
                child = item.child(n)
                matches = query in f"{item.text(0)} {child.toolTip(0)}".casefold().replace("\\", "/")
                child.setHidden(not matches)
                visible |= matches
            item.setHidden(not visible)
            if visible and first is None:
                first = item
        if self.tree.currentItem() is first:
            self._display(first)
        else:
            self.tree.setCurrentItem(first)

    def _display(self, item):
        self.files.clear()
        self.folders = []
        if not item:
            self.location.setPlainText("Нет совпадений" if self.tree.topLevelItemCount()
                                       else "Здесь появятся файлы после подтверждения результата.")
            self._selection()
            return
        items = [item] if item.parent() else [
            item.child(i) for i in range(item.childCount()) if not item.child(i).isHidden()
        ]
        branches = [value.data(0, Qt.ItemDataRole.UserRole) for value in items]
        self.folders = list(dict.fromkeys(branch.directory for branch in branches))
        for path in dict.fromkeys(path for branch in branches for path in branch.paths()):
            row = QListWidgetItem(path.name)
            row.setData(Qt.ItemDataRole.UserRole, str(path))
            row.setToolTip(str(path))
            self.files.addItem(row)
        self._selection()

    def _selection(self):
        items = self.files.selectedItems()
        selected = len(items)
        folders = list(dict.fromkeys(
            Path(item.data(Qt.ItemDataRole.UserRole)).parent for item in items
        )) if items else self.folders
        if len(folders) == 1:
            self.location.setPlainText(str(folders[0]))
        elif folders:
            self.location.setPlainText(f"Папок — {len(folders)}. Выберите направление или файл, чтобы открыть папку.")
        self.count.setText(f"Файлов — {self.files.count()}")
        self.copy.setEnabled(bool(self.files.count()))
        self.copy.setText(f"Копировать выбранные ({selected})" if selected else "Копировать все файлы")
        self.open_folder.setEnabled(len(folders) == 1)

    def _copy(self):
        mime = self.files.mime_for_selection()
        if mime:
            QApplication.clipboard().setMimeData(mime)
            self.count.setText(f"Скопировано — {len(mime.urls())}")

    def _open_current(self):
        selected = self.files.selectedItems()
        self._open(Path(selected[0].data(Qt.ItemDataRole.UserRole)).parent if selected else self.folders[0])

    def _open(self, path):
        if not path.is_dir() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            QMessageBox.warning(self, "Готовые файлы", f"Не удалось открыть папку\n{path}")
