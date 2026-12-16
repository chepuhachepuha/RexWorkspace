# Модули

| Модуль | Назначение |
| --- | --- |
| `app.py` | Страницы, диалоги, навигация и Qt-сигналы. |
| `design_tokens.py`, `theme.py` | Семантические значения, тема Qt, роли виджетов, группировка действий и общие функции компоновки. |
| `workflow.py` | `WorkflowJob`, `DirectionRun`, этапы, назначения и SQLite repository. |
| `workflow_service.py` | Предпросмотр и подтверждение направлений, передача файлов, регистрация папок магазинов. |
| `directions.py`, `directions_settings.py` | Правила направлений и их редактор. |
| `file_operations.py` | Локальные файловые операции с журналом. |
| `workspace_settings.py` | Общая рабочая папка и порядок правил. |
| `parsing.py` | Разбор WB/Ozon PDF. |
| `rexarticles_*` | Поиск принтов и настройки магазинов. |
| `articles/` | Оригинальные parser, matcher, sources/indexer, Trigu, corrections, overrides, workers и настройки. |
| `articles_page.py` | Встроенные ArticlesPage/ArticlesSettingsWidget и связь с SQLite workflow. |
| `resizer/` | Встроенный RexResizer. `image_core.py` меняет размеры, `database.py` хранит настройки принтов по магазинам, `config_manager.py` хранит таблицы размеров для магазина, типа и расположения. |
| `mug_layout_*` | Автораскладка кружек для самостоятельной работы и направлений. |

`mug_layout_engine.py` рассчитывает автоматическую упаковку, проверяет ручные позиции и экспортирует итоговые листы. `mug_layout_canvas.py` отображает позиции в сцене Qt и подгружает изображения видимых принтов с ограничением кэша 64 МиБ. Страница хранит результат и историю ручных правок отдельно для каждой папки.

Пресеты RexResizer задают параметры обработки. Этапы и назначения определяются правилами «Направления».

`parsing.py` адаптирует оригинальные WB/Ozon parser к `ParsedDelivery`. `rexarticles_engine.py` сохраняет совместимый API старых callers; рабочая страница использует SearchWorker из `articles/gui/main_window.py`. Исходная папка RexArticles во время работы приложения не требуется.
