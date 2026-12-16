"""Embed the original RexArticles workflow in the Workspace shell."""

from pathlib import Path
import sqlite3

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMessageBox, QLabel, QAbstractItemView

from .articles.gui.main_window import MainWindow as OriginalArticlesWindow
from .articles.gui.widgets.supply_tree import SEARCH_ERROR_STATUS
from .articles.core.logger import log_event, operation
from .articles.gui.settings_window import SettingsWindow
from .articles.core.store_manager import get_type_data
from .articles.core.cancellation import CancellationToken
from .articles.article_corrections import get_corrected_article
from .theme import set_ui
from .parsing import ParsedArticle, ParsedDelivery
from .workflow import WorkflowStage
from .workflow_service import ROUTE_STAGE_LABELS
from .workspace_settings import load_workspace_settings


class ArticlesSettingsWidget(SettingsWindow):
    """The original settings panels hosted in the Workspace settings page."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.update_check_button.parentWidget().hide()

    def showEvent(self, event):
        super().showEvent(event)
        # A store may have been added by either PDF entry point.
        from .articles.core.store_manager import load_stores
        self.stores = load_stores()
        self.refresh_store_buttons()
        if self.stores:
            self.select_store(self.selected_store if self.selected_store in self.stores else next(iter(self.stores)))

    def hideEvent(self, event):
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._auto_save()
        super().hideEvent(event)


class ArticlesPage(OriginalArticlesWindow):
    output_folder_key = "workspace_articles_output_folder"
    embedded_workspace = True
    pdf_import_requested = Signal(object)
    busy_changed = Signal(bool)
    trigu_catalog_changed = Signal(object)
    imported = Signal()

    def __init__(self, ingestion=None, workflow=None, parent=None):
        self.workflow = workflow
        self.ingestion = ingestion
        super().__init__()
        self.setParent(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setObjectName("embeddedArticles")
        self.tree_view.setObjectName("rexArticlesTree")
        self.tree_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tree_view.header().setStretchLastSection(False)
        self.refresh_workflow_jobs()

    def setup_toolbar(self):
        super().setup_toolbar()
        heading = QLabel("RexArticles")
        heading.setObjectName("pageTitle")
        self.centralWidget().layout().insertWidget(0, heading)

        cancel = QAction("Отменить", self)
        cancel.triggered.connect(self.cancel_processing)
        self._add_action_button(cancel, self.action_bar.trailing, "ghost")
        self.continue_action = QAction("Подтвердить и продолжить", self)
        self.continue_action.setEnabled(False)
        self.continue_action.triggered.connect(self.review_ready_results)
        self.continue_button = self._add_action_button(self.continue_action, self.action_bar.trailing)
        self.continue_action.changed.connect(self._style_run_actions)

    def _style_run_actions(self):
        ready = self.continue_action.isEnabled()
        set_ui(self.run_button, role="secondary" if ready else "primary")
        set_ui(self.continue_button, role="primary" if ready else "secondary")

    def _load_output_folder(self, configured):
        selected = Path(str(configured)).expanduser() if configured else None
        settings = self.workflow.settings if self.workflow else load_workspace_settings()
        self.output_folder = str(selected if selected and selected.is_dir() else settings.working_root.parent)
        return configured

    def _update_path_button_text(self):
        super()._update_path_button_text()
        self.path_button.setText("Папка результатов")

    def _sync_output_folder(self):
        if not self.is_searching:
            self._load_output_folder(self._output_folder_setting)
            self._update_path_button_text()

    def run_all(self):
        if not self.is_searching:
            self.load_config()
            self._update_path_button_text()
            self.matcher_cache.clear()
            self.continue_action.setEnabled(False)
        super().run_all()

    def _set_actions_enabled(self, enabled):
        super()._set_actions_enabled(enabled)
        self.path_button.setEnabled(enabled)
        self.run_action.setText("Выполняется…" if not enabled else "Запустить")
        self.busy_changed.emit(not enabled)
        if not enabled:
            self.continue_action.setEnabled(False)

    def add_pdf_paths(self, paths):
        with operation("ARTICLES", "Добавление PDF в очередь") as diagnostic:
            from .app import collect_pdf_paths
            before = len(self.pdf_files)
            pdfs = collect_pdf_paths(paths)
            self.add_pdfs_to_table(pdfs)
            diagnostic.update(discovered=len(pdfs), added=len(self.pdf_files) - before)
            return len(self.pdf_files) - before

    def load_supplies(self):
        previous = self.supply_pages.currentWidget()
        super().load_supplies()
        screen = self.supply_pages.currentWidget()
        if screen is not previous:
            screen.supplies_loaded.connect(lambda: self.trigu_catalog_changed.emit(screen.available_supplies))

    def dragEnterEvent(self, event):
        from .app import collect_pdf_paths
        if event.mimeData().hasUrls() and collect_pdf_paths([url.toLocalFile() for url in event.mimeData().urls()]):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        if self.add_pdf_paths([url.toLocalFile() for url in event.mimeData().urls()]):
            event.acceptProposedAction()
        else:
            event.ignore()

    def _on_parse_finished(self, item, articles, sizes, locations, store):
        super()._on_parse_finished(item, articles, sizes, locations, store)
        self.active_parse_workers = max(0, self.active_parse_workers - 1)
        if not self.cancel_flag.is_cancelled():
            self._persist_item(item)
            self.imported.emit()

    def _on_parse_error(self, item, error):
        super()._on_parse_error(item, error)
        self.active_parse_workers = max(0, self.active_parse_workers - 1)
        self._persist_item(item)
        self.imported.emit()

    def on_parse_canceled(self):
        super().on_parse_canceled()
        self.active_parse_workers = 0

    def showEvent(self, event):
        super().showEvent(event)
        if not self.is_searching:
            self.load_config()
            self._update_path_button_text()
            self.matcher_cache.clear()
            self.tree_model.refresh_store_display_names(self.store_display_names)
            for item in self.delivery_items:
                item.folder = get_type_data(item.store_name, item.supply_type).get("path", item.folder)
        self.refresh_workflow_jobs()

    def clear_table(self):
        previous = list(self.delivery_items)
        super().clear_table()
        if self.workflow and previous and not self.delivery_items:
            for item in previous:
                if getattr(item, "workflow_id", ""):
                    self.workflow.repository.delete_job(item.workflow_id)
        self._update_continue()

    def add_trigu_supplies(self, supplies):
        with operation("ARTICLES", "Импорт поставок Trigu") as diagnostic:
            before = len(self.delivery_items)
            super().add_trigu_supplies(supplies)
            diagnostic["added"] = len(self.delivery_items) - before
            for item in self.delivery_items:
                self._persist_item(item)
            self.refresh_directions()
            self._update_continue()
            self.imported.emit()

    def _persist_item(self, item):
        if not self.workflow:
            return
        job_id = getattr(item, "workflow_id", "")
        job = self.workflow.repository.get_job(job_id) if job_id else None
        if job is None:
            parsed = ParsedDelivery(item.pdf_path, item.supply_type, item.store_name,
                tuple(ParsedArticle(child.article, child.size, child.location) for child in item.child_items), "Готово" if item.child_count() else "Требует проверки")
            job = self.workflow.create_job(parsed)
            job.stage = WorkflowStage.ARTICLES_REVIEW
            if item.trigu_number:
                job.file_name = item.pdf_path
            item.workflow_id = job.job_id
        job.store = item.store_name
        job.marketplace = item.supply_type
        job.articles = tuple((child.article, child.size, child.location) for child in item.child_items)
        job.articles_state = {
            "positions": [{"article": child.article, "detected_article": child.detected_article,
                "size": child.size, "location": child.location, "status": child.status,
                "copied_file": child.copied_file, "photo_url": child.photo_url,
                "category": child.category} for child in item.child_items],
            "trigu_number": item.trigu_number,
            "trigu_shop": item.trigu_shop,
            "trigu_marketplace": item.trigu_marketplace,
        }
        job.status = item.status
        if item.output_folder:
            job.print_folder = item.output_folder
        self.workflow.repository.save_job(job)

    def refresh_workflow_jobs(self):
        if not self.workflow or self.is_searching or self.active_parse_workers:
            return
        jobs = self.workflow.jobs_for(WorkflowStage.ARTICLES_REVIEW)
        active = {job.job_id for job in jobs}
        removed = [item for item in self.delivery_items
                   if getattr(item, "workflow_id", "") and item.workflow_id not in active]
        if removed:
            self.tree_model.beginResetModel()
            self.delivery_items[:] = [item for item in self.delivery_items if item not in removed]
            self.tree_model.root_item.child_items[:] = [item for item in self.tree_model.root_item.child_items if item not in removed]
            removed_paths = {item.pdf_path for item in removed}
            self.pdf_files[:] = [path for path in self.pdf_files if path not in removed_paths]
            self.tree_model.endResetModel()
        existing = {getattr(item, "workflow_id", "") for item in self.delivery_items}
        for job in jobs:
            if job.job_id in existing:
                continue
            settings = get_type_data(job.store, job.marketplace)
            item = self.tree_model.add_delivery(job.source_path, job.store, job.marketplace,
                settings.get("path", ""), self._display_store_name(job.store))
            item.workflow_id = job.job_id
            item.output_folder = job.print_folder or None
            state = job.articles_state
            positions = state.get("positions", [])
            self.tree_model.add_articles(item, [value[0] for value in job.articles],
                [value[1] for value in job.articles], [value[2] for value in job.articles],
                article_transform=None if positions else lambda article: get_corrected_article(job.store, job.marketplace, article))
            for child, value in zip(item.child_items, positions):
                child.detected_article = value.get("detected_article", child.article)
                child.status = value.get("status", "Ожидание")
                child.copied_file = value.get("copied_file")
                child.photo_url = value.get("photo_url", "")
                child.category = value.get("category", "")
            item.trigu_number = state.get("trigu_number", "")
            item.trigu_shop = state.get("trigu_shop", "")
            item.trigu_marketplace = state.get("trigu_marketplace", "")
            item.update_counts()
            self.tree_model.update_delivery_status(item, job.status)
            self.pdf_files.append(job.source_path)
            self.delivery_items.append(item)
        self.refresh_directions()
        self._update_continue()

    def _ready_items(self):
        if self.is_searching or self.active_parse_workers:
            return []
        return [
            item for item in self.delivery_items
            if item.output_folder
            and item.status not in (SEARCH_ERROR_STATUS, "Поиск...") and item.child_count()
            and all(child.status == "Найден" and child.copied_file and Path(child.copied_file).is_file()
                    for child in item.child_items)
        ]

    def _update_continue(self):
        self.continue_action.setEnabled(bool(self._ready_items()))

    def refresh_directions(self):
        if not self.workflow:
            return
        for item in self.delivery_items:
            job = self.workflow.repository.get_job(getattr(item, "workflow_id", ""))
            if job:
                runs = self.workflow.direction_preview(job)
                item.processing_path = " · ".join(dict.fromkeys(
                    ROUTE_STAGE_LABELS[run.stage] for run in runs
                )) or "Финальная обработка"
                self.tree_model.update_delivery_status(item, item.status)

    def select_direction(self, job_id, _key):
        for item in self.delivery_items:
            if getattr(item, "workflow_id", "") == job_id:
                index = self.tree_model.index(item.row(), 0)
                self.tree_view.setCurrentIndex(index)
                self.tree_view.scrollTo(index)
                break

    def review_ready_results(self):
        if not self.workflow:
            return
        ready = self._ready_items()
        if not ready:
            return
        lines = []
        for item in ready:
            job = self.workflow.repository.get_job(item.workflow_id)
            if job:
                lines.append(job.file_name)
                lines.extend(
                    f"  {run.name} · {run.position_count} шт. → {ROUTE_STAGE_LABELS[run.stage]}"
                    for run in self.workflow.direction_preview(job)
                )
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Передача найденных принтов")
        dialog.setText(f"Передать проверенные принты? Поставок: {len(ready)}")
        dialog.setDetailedText("\n".join(lines))
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)
        with operation("UI", "Решение о передаче найденных принтов", deliveries=len(ready)) as decision:
            accepted = dialog.exec() == QMessageBox.StandardButton.Yes
            decision["status"] = "accepted" if accepted else "cancelled"
        if accepted:
            self.confirm_workflow_results()

    def _on_delivery_finished(self, item):
        super()._on_delivery_finished(item)
        if not self._save_search_item(item):
            super()._on_delivery_failed(item)

    def _on_delivery_failed(self, item):
        super()._on_delivery_failed(item)
        self._save_search_item(item)

    def _on_article_copied(self, item, index, file_path):
        super()._on_article_copied(item, index, file_path)
        item.output_folder = str(Path(file_path).parent)
        self._save_search_item(item)

    def _save_search_item(self, item):
        try:
            self._persist_item(item)
        except (OSError, sqlite3.Error) as error:
            log_event(
                "SEARCH", "Не удалось сохранить состояние поиска в Workspace",
                level="ERROR", supply=item.pdf_path, error=error,
            )
            return False
        return True

    def _on_search_finished(self):
        super()._on_search_finished()
        self._update_continue()

    def on_article_clicked(self, item):
        super().on_article_clicked(item)
        self._persist_item(item.parent())
        self._update_continue()

    def on_override_clicked(self, item, index):
        super().on_override_clicked(item, index)
        self._persist_item(item)
        self._update_continue()

    def confirm_workflow_results(self):
        with operation("ARTICLES", "Подтверждение результатов поиска") as diagnostic:
            if not self.workflow:
                return
            completed = []
            errors = []
            for item in self._ready_items():
                try:
                    self._persist_item(item)
                    self.workflow.accept_articles_folder(item.workflow_id, item.output_folder)
                except Exception as error:
                    errors.append(f"{item.pdf_path}: {error}")
                else:
                    completed.append(item)
            if completed:
                self.tree_model.beginResetModel()
                self.tree_model.root_item.child_items[:] = [
                    item for item in self.tree_model.root_item.child_items if item not in completed
                ]
                self.delivery_items[:] = [item for item in self.delivery_items if item not in completed]
                removed_paths = {item.pdf_path for item in completed}
                self.pdf_files[:] = [path for path in self.pdf_files if path not in removed_paths]
                self.tree_model.endResetModel()
            self._update_continue()
            diagnostic.update(completed=len(completed), failed=len(errors), status="partial" if errors else "ok")
            if errors:
                QMessageBox.warning(self, "Передача найденных принтов", "\n".join(errors))

    def cancel_processing(self):
        with operation("ARTICLES", "Отмена обработки Articles") as diagnostic:
            diagnostic.update(search_running=self.is_searching, parse_workers=self.active_parse_workers,
                              search_id=getattr(self, "_search_operation_id", None))
            self.cancel_flag.cancel()
            self.shutdown_token.cancel()
            self.thread_pool.waitForDone()
            QApplication.processEvents()
            self.shutdown_token = CancellationToken()
            self._pending_restart_item = None
            self.active_parse_workers = 0
            self.is_searching = False
            self._set_actions_enabled(True)
            self.continue_action.setEnabled(False)
            for item in self.delivery_items:
                self._save_search_item(item)

    def stop_workers(self):
        self._shutdown_started = True
        self.cancel_flag.cancel()
        self.shutdown_token.cancel()
        self.thread_pool.clear()
        self.image_download_pool.clear()
        self.thread_pool.waitForDone()
        self.image_download_pool.waitForDone()

    def closeEvent(self, event):
        self.stop_workers()
        event.accept()
