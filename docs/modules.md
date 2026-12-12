# Модули

| Модуль | Назначение |
| --- | --- |
| `app.py` | Страницы, диалоги, навигация и Qt-сигналы. |
| `design_tokens.py`, `theme.py` | Семантические значения, тема Qt, роли виджетов, группировка действий и общие функции компоновки. |
| `workflow.py` | `WorkflowJob`, `WorkflowStage`, `PlannedAction`, `ExecutionPlan`, repository. |
| `workflow_service.py` | Фиксированный workflow и регистрация папок магазинов. |
| `file_operations.py` | Локальные файловые операции с журналом. |
| `workspace_settings.py` | Общая рабочая папка. |
| `parsing.py` | Разбор WB/Ozon PDF. |
| `rexarticles_*` | Поиск принтов и настройки магазинов. |
| `articles/` | Оригинальные parser, matcher, sources/indexer, Trigu, corrections, overrides, workers и настройки. |
| `articles_page.py` | Встроенные ArticlesPage/ArticlesSettingsWidget и связь с SQLite workflow. |
| `rexresizer_*` | Самостоятельный RexResizer. |
| `mug_layout_*` | Самостоятельная автораскладка кружек. |

Модулей профилей и нодового движка в проекте нет.

`parsing.py` адаптирует оригинальные WB/Ozon parser к `ParsedDelivery`. `rexarticles_engine.py` сохраняет совместимый API старых callers; рабочая страница использует SearchWorker из `articles/gui/main_window.py`. Исходная папка RexArticles во время работы приложения не требуется.
