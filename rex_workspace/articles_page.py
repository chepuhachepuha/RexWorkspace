"""Embed the original RexArticles workflow in the Workspace shell."""

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMessageBox, QLabel, QAbstractItemView

from .articles.gui.main_window import MainWindow as OriginalArticlesWindow
from .articles.gui.settings_window import SettingsWindow
from .articles.core.store_manager import get_type_data
from .articles.core.cancellation import CancellationToken
from .articles.article_corrections import get_corrected_article
from .theme import set_ui
from .parsing import ParsedArticle, ParsedDelivery
from .workflow import WorkflowStage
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
    settings_requested = Signal()
    pdf_import_requested = Signal(object)
    busy_changed = Signal(bool)

    def __init__(self, ingestion=None, workflow=None, parent=None):
        self.workflow = workflow
        self.ingestion = ingestion
        super().__init__()
        self.setParent(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setObjectName("embeddedArticles")
        self.tree_view.setObjectName("rexArticlesTree")
        self.tree_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._sync_output_folder()
        self.tree_view.header().setStretchLastSection(False)
        self.refresh_workflow_jobs()

    def setup_toolbar(self):
        super().setup_toolbar()
        self.path_button.hide()
        heading = QLabel("RexArticles")
        heading.setObjectName("pageTitle")
        self.centralWidget().layout().insertWidget(0, heading)

        logs = QAction("Логи", self)
        logs.triggered.connect(self.open_logs)
        self._add_action_button(logs, self.action_bar.leading)
        cancel = QAction("Отменить", self)
        cancel.triggered.connect(self.cancel_processing)
        self._add_action_button(cancel, self.action_bar.trailing, "ghost")
        self.continue_action = QAction("Подтвердить и продолжить", self)
        self.continue_action.setEnabled(False)
        self.continue_action.triggered.connect(self.confirm_workflow_results)
        self.continue_button = self._add_action_button(self.continue_action, self.action_bar.trailing)
        self.continue_action.changed.connect(self._style_run_actions)

    def _style_run_actions(self):
        ready = self.continue_action.isEnabled()
        set_ui(self.run_button, role="secondary" if ready else "primary")
        set_ui(self.continue_button, role="primary" if ready else "secondary")

    def _sync_output_folder(self):
        settings = self.workflow.settings if self.workflow else load_workspace_settings()
        self.output_folder = str(settings.working_root.parent)

    def open_settings(self):
        self.settings_requested.emit()

    def run_all(self):
        self._sync_output_folder()
        self.load_config()
        self._sync_output_folder()
        self.matcher_cache.clear()
        self.continue_action.setEnabled(False)
        super().run_all()

    def _set_actions_enabled(self, enabled):
        super()._set_actions_enabled(enabled)
        self.run_action.setText("Выполняется…" if not enabled else "Запустить")
        self.busy_changed.emit(not enabled)
        if not enabled:
            self.continue_action.setEnabled(False)

    def add_pdf_paths(self, paths):
        from .app import collect_pdf_paths
        before = len(self.pdf_files)
        self.add_pdfs_to_table(collect_pdf_paths(paths))
        return len(self.pdf_files) - before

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

    def _on_parse_error(self, item, error):
        super()._on_parse_error(item, error)
        self.active_parse_workers = max(0, self.active_parse_workers - 1)
        self._persist_item(item)

    def on_parse_canceled(self):
        super().on_parse_canceled()
        self.active_parse_workers = 0

    def showEvent(self, event):
        super().showEvent(event)
        self.load_config()
        self._sync_output_folder()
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
        super().add_trigu_supplies(supplies)
        for item in self.delivery_items:
            self._persist_item(item)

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
            item.workflow_id = job.job_id
        job.store = item.store_name
        job.marketplace = item.supply_type
        job.articles = tuple((child.article, child.size, child.location) for child in item.child_items)
        job.articles_state = {
            "positions": [{"article": child.article, "detected_article": child.detected_article,
                "size": child.size, "location": child.location, "status": child.status,
                "copied_file": child.copied_file, "photo_url": child.photo_url} for child in item.child_items],
            "trigu_number": getattr(item, "trigu_number", ""),
        }
        job.status = item.status
        if item.output_folder:
            job.print_folder = item.output_folder
        self.workflow.repository.save_job(job)

    def refresh_workflow_jobs(self):
        if not self.workflow or self.is_searching or self.active_parse_workers:
            return
        existing = {getattr(item, "workflow_id", "") for item in self.delivery_items}
        for job in self.workflow.jobs_for(WorkflowStage.ARTICLES_REVIEW):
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
            item.trigu_number = state.get("trigu_number", "")
            self.tree_model.update_delivery_status(item, job.status)
            self.pdf_files.append(job.source_path)
            self.delivery_items.append(item)
        self._update_continue()

    def _update_continue(self):
        self.continue_action.setEnabled(bool(self.delivery_items) and not self.is_searching and all(
            item.child_count() and all(child.status == "Найден" and child.copied_file and Path(child.copied_file).is_file()
                for child in item.child_items) for item in self.delivery_items))

    def _on_delivery_finished(self, item):
        super()._on_delivery_finished(item)
        self._persist_item(item)

    def _on_article_copied(self, item, index, file_path):
        super()._on_article_copied(item, index, file_path)
        item.output_folder = str(Path(file_path).parent)
        self._persist_item(item)

    def _on_search_finished(self):
        super()._on_search_finished()
        self._update_continue()

    def _on_search_error(self, error):
        super()._on_search_error(error)
        for item in self.delivery_items:
            self._persist_item(item)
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
        self._update_continue()
        if not self.workflow or not self.continue_action.isEnabled():
            return
        for item in list(self.delivery_items):
            self._persist_item(item)
            self.workflow.accept_articles_folder(item.workflow_id, item.output_folder)
        self.tree_model.beginResetModel()
        self.tree_model.root_item.child_items.clear()
        self.delivery_items.clear()
        self.pdf_files.clear()
        self.tree_model.endResetModel()
        self._update_continue()

    def cancel_processing(self):
        self.cancel_flag.cancel()
        self.shutdown_token.cancel()
        self.thread_pool.waitForDone()
        QApplication.processEvents()
        self.shutdown_token = CancellationToken()
        self.active_parse_workers = 0
        self.is_searching = False
        self._set_actions_enabled(True)
        self.continue_action.setEnabled(False)
        for item in self.delivery_items:
            self._persist_item(item)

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
