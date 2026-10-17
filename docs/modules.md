# Модули и навигатор изменений

| Путь | Назначение | Открыть вместе |
| --- | --- | --- |
| `rex_workspace/app.py` | Qt UI, страницы, диалоги, pipeline canvas и DI в `MainWindow`. | `theme.py`, UI-тесты |
| `rex_workspace/workflow.py` | `WorkflowJob`, `WorkflowStage`, `WorkflowArtifact`, SQLite repository и журнал операций. | `workflow_service.py` |
| `rex_workspace/workflow_service.py` | Координатор checkpoint-ов и рабочих папок, включая явно разрешённые PDF-only ветки. | `pipeline_engine.py`, `file_operations.py` |
| `rex_workspace/pipeline_engine.py` | Чистые `PipelineExecutor`, `ExecutionPlan`, `PlannedAction`. | Pipeline canvas/tests |
| `rex_workspace/file_operations.py` | Безопасный локальный copy/move executor и повторы. | `workflow.py` |
| `rex_workspace/pipeline_profiles.py` | JSON-профили, назначения магазинов, добавление новых встроенных заготовок и миграция удалённых облачных узлов. | `PipelineLayoutPage`, `StoreSetupDialog` |
| `rex_workspace/workspace_settings.py` | `workspace.json`: рабочая папка и очистка устаревшего облачного состояния. | Settings UI |
| `rex_workspace/parsing.py` | WB/Ozon parser и общий PDF cache/service. | `SuppliesPage` |
| `rex_workspace/rexarticles_engine.py` | Поиск, matcher-ы, override и сборка найденных файлов. | `rexarticles_settings.py`, `ArticlesPage` |
| `rex_workspace/rexarticles_settings.py` | Папки принтов, matcher и overrides. | Settings UI |
| `rex_workspace/rexresizer_engine.py` | Resize, история, previews и расчёт размеров. | `rexresizer_settings.py`, `ResizerPage` |
| `rex_workspace/rexresizer_settings.py` | Stores/types/placements/ranges/presets. | RexResizer UI |
| `rex_workspace/mug_layout_engine.py` | Нормализация рамки 21,6 × 9,7 см, alpha-анализ, упаковка, preview и PNG export. | `MugLayoutPage`, тесты автораскладки |
| `rex_workspace/mug_layout_settings.py` | A4/A3, пользовательские размеры холста и постоянные глобальные настройки автораскладки. | `MugLayoutPage` |
| `tests/test_smoke.py` | Регрессия существующего UI и движков. | Меняемый экран/engine |
| `tests/test_workflow.py` | Модели, persistence, executor, coordinator и сквозной workflow. | Новые workflow-модули |

## Публичные контракты

- `WorkflowRepository.save_job()/jobs()/active_jobs()` сохраняет и восстанавливает полное состояние задания; `delete_job()` атомарно удаляет job и журнал операций без файловых side effects.
- `PipelineExecutor.plan(profile_snapshot, context)` возвращает сериализуемый `ExecutionPlan` и ошибки валидации.
- `LocalRouteExecutor.execute(job_id, operations)` не перезаписывает конфликтующий файл и безопасно повторяет уже завершённые операции.
- `WorkflowCoordinator.create_job()/confirm_pdf()/complete_articles()/complete_resize()/refresh_manual_inputs()/confirm_final()` выполняет переходы этапов.
- `PipelineProfileStore.assign(store, marketplace, profile_key)` хранит назначение; активные job не пересчитываются.
- `WorkspaceSettings` содержит только `working_parent` и вычисляемый `working_root`; один экземпляр передаётся workflow и редактору конвейера.
- Узел «Папка» хранит `path_mode`: рабочий режим следует за `working_root`, пользовательский сохраняет абсолютный локальный путь.
- `LocalRouteExecutor` принимает только `storage="Локально"` и абсолютные пути; весь набор операций проверяется до I/O.
- `collect_found_prints(result, destination)` блокирует ненайденные позиции и копирует уникальные найденные файлы.
- `pack_prints(items, preset, margins, gap_mm=..., forced_solo_paths=...)` возвращает детерминированный `LayoutResult`; видимая заливка остаётся внутри `CanvasMargins`, A3 ограничен четырьмя принтами на листе, специальные пары расходятся жёсткими рамками к противоположным краям и центрируются по перпендикулярной оси без глобального зазора, запрещённые смеси ориентаций и третий принт рядом с парой вертикальных рамок на книжном либо горизонтальных рамок на альбомном отбрасываются, а указанные solo-принты получают отдельные листы.
- `export_layout(result, directory, base_name)` последовательно сохраняет нумерованные прозрачные PNG 300 ppi и не удаляет посторонние файлы.

## Проверка

```bash
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -v
python3 -m py_compile rex_workspace/*.py tests/*.py
git diff --check
```
