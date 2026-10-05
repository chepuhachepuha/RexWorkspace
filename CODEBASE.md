# Карта кодовой базы Rex Workspace

> Состояние: сверено с исходниками рабочего дерева на 2026-10-05. Пути относительны корню репозитория. `app.py` — главный, крупный UI-компонент; при его изменении сначала найдите класс страницы или диалога по этому документу.

## Подробная документация

- [Архитектура](docs/architecture.md) — слои, точки входа и зависимости.
- [Модули](docs/modules.md) — навигатор по файлам и соседним изменениям.
- [Workflow](docs/workflows.md) — пошаговые пользовательские и фоновые процессы.
- [Потоки данных](docs/data-flow.md) — модели, хранилища, состояния и инварианты.
- [Внешние сервисы](docs/external-services.md) — библиотеки, локальная файловая система и границы неподключённых интеграций.
- [Руководство по макету конвейера](docs/pipeline-editor-guide.md) — создание профилей, узлов, связей, правил и тестирование маршрута.

## 1. Назначение проекта

Rex Workspace — настольное приложение PySide6, объединяющее работу с PDF-поставками, локальный поиск принтов (RexArticles), пакетный ресайз изображений (RexResizer), визуальный макет маршрута и настройки.

Основные рабочие сценарии:

1. Загрузить PDF поставки → распарсить WB/Ozon → увидеть магазин, артикулы, размеры и места печати.
2. В RexArticles найти локальные файлы принтов по правилам магазина и при необходимости создать ручный override.
3. В RexResizer загрузить изображения/папки → применить пресет или особые размеры → сохранить 300 PPI копии, историю и миниатюру.
4. В «Макете» собрать универсальный граф классификации/распределения и проверить один файл, пачку или папку без операций с файлами.

Ограничения текущей реализации: Яндекс Диск, финальная обработка/переименование, история поставок и сохранение/дублирование профилей конвейера представлены UI-макетами; реального API, отправки и постоянного хранилища профилей нет.

## 2. Архитектура и поток данных

```text
main.py
  ↓ run()
rex_workspace/app.py: MainWindow + страницы/диалоги
  ├─ PdfIngestionService → parsing.py → ParsedDelivery
  │      ├─ SuppliesPage (очередь/маршруты — частично demo state)
  │      └─ ArticlesPage → RexArticlesSearchService → rexarticles_engine.py
  │                                      ↓
  │                           локальные папки + stores.json + overrides
  ├─ ResizerPage → rexresizer_engine.py → Pillow + history.db + previews/
  │                       ↑                 ↑
  │              rexresizer_settings.py ─── settings.json
  └─ PipelineLayoutPage → PipelineCanvas → parse_delivery() (только тест пути)
```

Направление зависимостей: UI зависит от всех доменных модулей; `parsing.py`, `data.py`, модули настроек и движки не зависят от UI-страниц. `rexarticles_engine.py` зависит от `parsing.py` и своих настроек. `rexresizer_engine.py` зависит от своих настроек. Асинхронные операции построены на `QThreadPool` и Qt-сигналах.

## 3. Точки входа

| Путь | Сущность | Использование |
| --- | --- | --- |
| `main.py` | `__main__` → `rex_workspace.app.run()` | Запуск приложения: `python3 main.py`. |
| `rex_workspace/app.py` | `run()` | Однократная миграция данных, нормализация range-записей, создание Qt-приложения и окна. |
| `rex_workspace/app.py` | `create_application()` | Создаёт/переиспользует `QApplication`, задаёт имя и `APP_STYLE`; тесты используют её неявно через `MainWindow`. |
| `tests/test_smoke.py` | `WorkspaceSmokeTests` | Headless smoke-регрессия UI, parser, RexArticles, RexResizer и pipeline. |

## 4. Карта файлов

| Путь | Назначение | Основные сущности | Зависимости |
| --- | --- | --- | --- |
| `main.py` | Тонкий launcher. | `run` | `rex_workspace.app` |
| `rex_workspace/app.py` | Все страницы, виджеты, диалоги, навигация и pipeline editor. | `MainWindow`, `SuppliesPage`, `ArticlesPage`, `ResizerPage`, `PipelineCanvas`, настройки/диалоги | Все модули пакета, PySide6, PyMuPDF (`fitz`) |
| `rex_workspace/data.py` | Dataclass-модели и демонстрационные поставки/маршруты. | `Route`, `SubtypeRule`, `DeliveryPdf`, `Supply`, `DEMO_*` | `dataclasses` |
| `rex_workspace/parsing.py` | Общий parser PDF WB/Ozon и кешируемая асинхронная загрузка. | `ParsedArticle`, `ParsedDelivery`, `WbSupplyParser`, `parse_delivery`, `PdfIngestionService` | PyMuPDF, pdfplumber, PySide6 |
| `rex_workspace/rexarticles_engine.py` | Рекурсивная индексация, matcher-ы, поиск и ручные overrides. | `MATCHERS`, `search_delivery`, `RexArticlesSearchService`, `apply_manual_override` | `parsing`, `rexarticles_settings`, PySide6 |
| `rex_workspace/rexarticles_settings.py` | Изолированное JSON-хранилище RexArticles и одноразовая миграция. | `migrate_legacy_settings`, `load/save_stores`, `load/save_overrides`, `rebuild_local_index` | файловая система, JSON |
| `rex_workspace/rexresizer_engine.py` | Ресайз, SQLite-история/превью, диапазоны и асинхронная обработка. | `resize_to_cm`, `save_history`, `update_print_size`, `calculate_special_sizes`, `ResizeService` | Pillow, SQLite, `rexresizer_settings`, PySide6 |
| `rex_workspace/rexresizer_settings.py` | JSON-конфигурация RexResizer, диапазоны размеров, миграция. | `migrate_legacy_data`, `store_ranges`, `validate_ranges`, `range_preset_info` | файловая система, JSON |
| `rex_workspace/theme.py` | Единственная QSS-строка `APP_STYLE`. | `APP_STYLE` | PySide objectName-ы из `app.py` |
| `rex_workspace/assets/` | SVG/PNG-иконки навигации и интерфейса. | — | `NavigationButton`, UI |
| `tests/test_smoke.py` | Единый набор интеграционных smoke-тестов. | `WorkspaceSmokeTests` | все значимые модули |
| `requirements.txt` | Зависимости запуска. | PySide6, PyMuPDF, pdfplumber, PyYAML, Pillow | Python environment |
| `README.md` | Краткое описание, команда запуска и тестов. | — | актуализировать вместе с пользовательскими workflow |

## 5. Основные классы и функции

### UI и координация (`rex_workspace/app.py`)

| Сущность | Ответственность; кто вызывает; вход → результат |
| --- | --- |
| `MainWindow` | Собирает `Sidebar`, общий `PdfIngestionService` и 7 страниц `QStackedWidget`; Qt запускает его, а sidebar и drag/drop переключают/направляют входные файлы. |
| `SuppliesPage.add_pdf_paths()` / `_parser_result()` | Добавляет PDF в глобальный `DEMO_DELIVERIES`, передаёт пути в общий ingestion и обновляет строку результатом `ParsedDelivery`. Вход: файлы/папки → очередь поставок. |
| `ArticlesPage.add_pdf_paths()` / `run_search()` | Хранит `ParsedDelivery` по пути, рисует дерево поставка→артикулы и передаёт доставки в `RexArticlesSearchService`. Вход: PDF → результаты поиска в дереве. |
| `ArticlesPage._manual_override()` | Просит у пользователя файл и вызывает `apply_manual_override()` для всех одинаковых article/size в доставке; затем перезапускает поиск. |
| `ResizerPage.add_paths()` / `process()` | Создаёт dict-строки через `build_image_data`, формирует задачи и историю, запускает `ResizeService`; по успешному сигналу сохраняет историю. Вход: изображения/папки → `!Измененные размеры/*_print_300dpi.*`, SQLite и preview. |
| `PrintDatabaseDialog` | Редактирует канонические записи `print_sizes`; `_commit_database_row()` вызывает `update_print_size()` и при диапазоне синхронизирует его размеры. Вызывается лениво из `ResizerPage.show_database()`. |
| `PipelineCanvas` | `QGraphicsView` редактора: узлы, связи, grid snap, history, validation и безопасный тест файла/пачки/папки. Поддерживает классификаторы, условия, метки, партии и несколько папок назначения. |
| `PipelineTemplateEditor` | Визуальный редактор шаблона подпапки: текстовые сегменты и выбираемые переменные без ручного ввода фигурных скобок. |
| `PipelineLayoutPage` | Управляет профилями в памяти, назначениями, панелью свойств и shortcuts Delete/Ctrl+Z/Ctrl+Shift+Z. Создание и дублирование работают до закрытия приложения; persistence не подключён. |
| `RexArticlesSettingsWidget`, `RexResizerSettingsWidget`, `SizeRangesDialog` | Редактируют JSON-настройки и запускают пересборку локальных индексов/синхронизацию пресетов с БД. |

### PDF и RexArticles

| Сущность | Ответственность; вызовы; вход → результат |
| --- | --- |
| `parse_delivery()` — `parsing.py` | Вызывает `detect_supply_type()`, WB-parser либо Ozon table-parser; исключения превращает в `ParsedDelivery(status="Требует проверки")`. PDF-путь → неизменяемая модель доставки. |
| `WbSupplyParser.parse()` | Сначала извлекает таблицы через pdfplumber, затем fallback по тексту PyMuPDF. PDF WB → магазин, артикулы, размеры, места печати. |
| `parse_ozon_supply()` | Создаёт in-memory размеченный PDF через `_mark_ozon_pdf()`, затем читает таблицы. PDF Ozon → lists article/size/location. |
| `PdfIngestionService.enqueue()` | Общий сервис для «Поставок» и RexArticles. Дедуплицирует pending-пути, кеширует по `(mtime_ns, size)` и отдаёт `result_ready(path, target, ParsedDelivery)` из worker-pool. |
| `search_delivery()` — `rexarticles_engine.py` | Загружает правило `(store, WB|OZON)`, строит индекс локальной папки, выбирает matcher и возвращает `DeliverySearchResult`. |
| `SimpleMatcher`, `RozenbergMatcher`, `AlekseevMatcher`, `PdfOnlyMatcher`, `KristabellMatcher` | Реализуют разные правила сопоставления имён; все через `BaseMatcher._finish()` учитывают extension filter и ручной override. |
| `apply_manual_override()` | При обычном режиме сохраняет выбранный путь; при `copy_on_override` переименовывает файл внутри root либо копирует внешний в `overrided/`; затем сохраняет mapping. |
| `RexArticlesSearchService.search()` | Запускает `search_delivery()` в четырёх потоках и публикует начало/результаты/окончание batch через сигналы. |

### RexResizer

| Сущность | Ответственность; вызовы; вход → результат |
| --- | --- |
| `build_image_data()` — `rexresizer_engine.py` | Разбирает имя, ищет точную историю `history_entry()` или стабильные `article_defaults()`, применяет preset. Путь изображения → mutable row dict для UI. |
| `resize_to_cm()` | Масштабирует с сохранением пропорций до заданной ширины/высоты в см при 300 PPI; RGBA, JPEG получает белый фон. Вызывается `_ResizeWorker`. |
| `ResizeService` | Асинхронно выполняет resize (до 4 потоков), пытается создать WebP-preview и шлёт result по строке. |
| `save_history()` / `consolidate_print_ranges()` | Сохраняют одну каноническую запись для size range и мигрируют старые построчные записи. `run()` вызывает consolidation на старте. |
| `update_print_size()` | Валидирует и атомарно заменяет редактируемую БД-запись, предотвращает дубликаты, переносит/копирует preview при смене магазина. |
| `calculate_special_sizes()` | От anchor-размера проходит ordered ranges вперёд и назад, применяя независимые delta ширины/высоты; возвращает `SpecialSizePlan`. Вызывается после ручного изменения габарита в `ResizerPage`. |
| `store_ranges()` / `validate_ranges()` — `rexresizer_settings.py` | Читают и валидируют named ranges: название уникально, каждый size находится ровно в одном диапазоне. |
| `range_preset_info()` | Разрешает явный range preset или совместимый legacy per-size preset; отмечает конфликт разнородных legacy-значений. |

## 6. Основные workflow

### Импорт и поиск принтов

`Пользователь добавляет PDF → MainWindow.dropEvent()/ArticlesPage.add_pdf_paths() → PdfIngestionService.enqueue(target="articles") → parse_delivery() worker → ArticlesPage._parser_result() → пользователь «Запустить» → RexArticlesSearchService.search() → search_delivery() → дерево статусов/найденных путей`.

### Импорт в «Поставки»

`PDF/папка → MainWindow.open_pdf_import() → SuppliesPage.add_pdf_paths() → PdfIngestionService.enqueue(target="supplies") → SuppliesPage._parser_result() → обновление DeliveryPdf, демонстрационных suggested/selected paths → DeliveryReviewDialog`.

Последний диалог — только предпросмотр: отправки на Яндекс Диск не происходит.

### Ручное уточнение RexArticles

`«Уточнить» → ArticlesPage._manual_override() → file picker → apply_manual_override() → manual_overrides.json (+ optional copy/rename) → повторный RexArticlesSearchService.search() → обновлённая строка дерева`.

### Ресайз

`Изображения/папка → ResizerPage.add_paths() → build_image_data() + presets/history → пользователь меняет параметры → apply_preset() или calculate_special_sizes() → «Обработать пачку» → ResizeService/_ResizeWorker → resize_to_cm() + create_print_preview() → ResizerPage._item_finished() → save_history()`.

### База принтов и диапазоны

`Настройки диапазонов → SizeRangesDialog/RexResizerSettingsWidget → save_store_ranges()/save_range_presets() → sync_database_range_dimensions()`;

`Редактирование строки БД → PrintDatabaseDialog._commit_database_row() → update_print_size() → sync_article_range_dimensions() → обновление таблицы и previews`.

### Тест маршрута

`«Тест пути» → файл/пачка/папка drag/drop → run_test_paths() → PDF при возможности проходит parse_delivery(), остальные файлы получают базовый контекст → классификаторы/условия/метки/партии → все конечные папки и предупреждения → только отображение`.

## 7. Данные, хранилища и внешние зависимости

| Данные | Где/формат | Кто использует |
| --- | --- | --- |
| PDF-модель | `ParsedDelivery`, `ParsedArticle` dataclass, только память | parser, SuppliesPage, ArticlesPage, pipeline test |
| Очередь demo-поставок | глобальный mutable `DEMO_DELIVERIES` в `data.py` | SuppliesPage, тесты; не persistent |
| Настройки RexArticles | `~/Library/Application Support/Rex Workspace/RexArticles/stores.json`, `config.json`, `manual_overrides.json`, `local_index.json` | settings + engine |
| Настройки RexResizer | `~/Library/Application Support/Rex Workspace/RexResizer/settings.json` | settings + engine + UI |
| История/превью RexResizer | `history.db` (`print_sizes`, `print_previews`) и `previews/<sha256>.webp` в том же каталоге | engine, PrintDatabaseDialog |
| Legacy-данные | `~/Library/Application Support/RexArticles/` и `~/Library/Application Support/RexResizer/` | только one-time migration, источник не менять |
| Локальные принты | рекурсивные папки из `stores.json`; допустимые типы определяет `SUPPORTED_EXTENSIONS` | RexArticles |
| Выход ресайза | соседняя с исходным файлом папка `!Измененные размеры` | ResizerPage / Pillow |
| Внешние библиотеки | PySide6, PyMuPDF, pdfplumber, Pillow | UI/PDF/изображения |

`PyYAML` указан в `requirements.txt`, но текущие Python-модули его не импортируют. API Яндекс Диска отсутствует — UI «подключён» использует статические папки `SuppliesPage.ROOT_FOLDERS`.

## 8. Dependency map

```text
app.py UI
├── data.py (demo models/state)
├── parsing.py (PDF → ParsedDelivery)
│   └── PyMuPDF + pdfplumber
├── rexarticles_engine.py
│   ├── parsing.py
│   └── rexarticles_settings.py → JSON + local filesystem
├── rexresizer_engine.py
│   ├── rexresizer_settings.py → JSON
│   └── Pillow + SQLite + local filesystem
└── theme.py (QSS)
```

## 9. Важные ограничения и инварианты

- Не изменять legacy-каталоги: миграции копируют только отсутствующие файлы в `Rex Workspace`.
- `PdfIngestionService` идентифицирует файл абсолютным resolved path и cache fingerprint `(mtime_ns, size)`; один и тот же pending PDF должен обслуживать все target-ы.
- Parser не должен выбрасывать ошибки в UI/worker: проблемный PDF возвращает `ParsedDelivery(..., «Требует проверки»)`, а не exception.
- Настройки RexArticles сейчас только локальные: не возвращать значение `source="yandex"` без новой реализации облачного пути.
- `manual_overrides` привязан к ключу `store_supply_type` и `article_size`; при copy mode возможны rename/copy реальных файлов.
- Размерный диапазон имеет стабильный `id`, уникальное имя и непересекающиеся `sizes`. В `print_sizes` хранятся канонические range-записи, не отдельные размеры.
- Изменение width/height делает все строки одного article «Особенными» и распространяет расчёт по диапазонам; не обходить `calculate_special_sizes()`/sync-функции точечным SQL.
- Ресайз создаёт файлы рядом с источником и перезаписывает одно preview на пару `(store, base)`; операция не чисто UI.
- Pipeline: node `entry` locked; папка Яндекс Диска — terminal node; ветка с `Переместить` не может быть параллельной; у маршрутизирующих узлов обязаны быть связаны все выходы. Копирующий выход может иметь несколько назначений.
- Скрытые canvases нельзя безусловно центрировать при конструировании: использовать `_needs_initial_center` и `showEvent`, иначе возможны рекурсия/item deleted ошибки.

## 10. Где что менять

- изменение UI/навигации/диалогов → `rex_workspace/app.py`; стили и objectName → `rex_workspace/theme.py` вместе;
- импорт, parser PDF WB/Ozon, cache → `rex_workspace/parsing.py` и тесты в `tests/test_smoke.py`;
- локальный поиск, matcher, ручное уточнение → `rex_workspace/rexarticles_engine.py`; schema/persist settings → `rex_workspace/rexarticles_settings.py`;
- страницы и UX RexArticles → `ArticlesPage`, `RexArticlesSettingsWidget` в `rex_workspace/app.py` + два модуля выше;
- ресайз изображений/300 PPI → `rex_workspace/rexresizer_engine.py` (`resize_to_cm`, `ResizeService`);
- размеры, presets, size ranges → `rex_workspace/rexresizer_settings.py`, `RexResizerSettingsWidget` и `SizeRangesDialog`;
- SQLite history/database/preview → `rex_workspace/rexresizer_engine.py` (`_connect`, `save_history`, `update_print_size`) + `PrintDatabaseDialog`;
- бизнес-логика особенных размеров → `calculate_special_sizes`, `reference_candidates`, `range_deltas` + `ResizerPage._calculate_special_for_row`;
- конвейер/граф/тест пути → `PipelineCanvas`, `PipelineNode`, `PipelineEdge`, `PIPELINE_PROFILES` в `rex_workspace/app.py`;
- отправка/API Яндекс Диска → сейчас нет клиента; начать с `SuppliesPage`, `RoutePreviewDialog`, `YandexFolderPickerDialog` и выделить отдельный service;
- тесты/регрессия → `tests/test_smoke.py`; запуск: `QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -v`.

## 11. Связанные файлы, которые проверять вместе

| При изменении | Проверить также |
| --- | --- |
| `ArticlesPage` | `parsing.py`, `rexarticles_engine.py`, `rexarticles_settings.py`, соответствующие tests |
| matcher или override | `rexarticles_engine.py` + stores/overrides schema в `rexarticles_settings.py` + `RexArticlesSettingsWidget` |
| parser WB/Ozon | `parsing.py` + `PdfIngestionService` consumers в `app.py` + parser smoke-тесты |
| `ResizerPage` | `rexresizer_engine.py`, `rexresizer_settings.py`, `PrintDatabaseDialog`, tests |
| таблица БД принтов | `PrintDatabaseDialog` + `print_sizes`/`update_print_size`/sync functions + preview tests |
| size range/preset | `rexresizer_settings.py` + `calculate_special_sizes`/`save_history`/`consolidate_print_ranges` + settings UI |
| Pipeline Canvas | `PipelineNode`, `PipelineEdge`, `PipelineLayoutPage`, `PIPELINE_PROFILES`, `theme.py`, pipeline tests |
| objectName или layout | `app.py` + matching selector in `theme.py` + UI smoke-test assertions |

## 12. Опасные места

- **Сильная связанность:** `app.py` (~4200 строк) одновременно владеет UI, static demo state, pipeline rules и glue-кодом движков; локальная правка может затронуть другой экран.
- **Глобальное mutable state:** `DEMO_DELIVERIES` меняется `SuppliesPage`; тесты и повторное открытие окна в одном процессе могут видеть прежние добавленные PDF/выбранные пути.
- **Demo против реальности:** `DEMO_*`, `ROOT_FOLDERS`, «подключён Яндекс Диск», History/FinalProcessing и `PIPELINE_PROFILES` не подтверждают реальную синхронизацию, маршрутизацию или persistence.
- **Дублирование правил:** ranges/presets существуют в JSON, а их каноническое отражение — в SQLite; синхронизация делается через engine-функции, не вручную.
- **Побочные эффекты:** `apply_manual_override()` может переместить/скопировать файл; `migrate_*()` пишет в Application Support; `process()` пишет рядом с изображением; `create_print_preview()` заменяет WebP.
- **Асинхронность:** worker objects удерживаются в set намеренно до сигнала завершения. Не удалять эти ссылки и не обновлять Qt widget из worker напрямую.
- **Schema migration:** `_connect()` меняет SQLite schema (`reference_type`, `range_id`) и терпит read-only `OperationalError`; сохранять fallback-поведение для тестовых/ограниченных окружений.
- **Неочевидное:** `rebuild_local_index()` пишет JSON, но `search_delivery()` каждый раз строит фактический индекс через обход файловой системы; не считать JSON-index источником поиска без изменения движка.

## 13. Терминология

| Термин | Значение в проекте |
| --- | --- |
| Поставка / delivery | Один входной PDF и его распарсенные артикулы (`ParsedDelivery`/`DeliveryPdf`). |
| Магазин / store | Имя продавца; вместе с marketplace выбирает настройку поиска. |
| Тип поставки | `WB` или `OZON` в настройках RexArticles; отображение Ozon нормализовано как `Ozon`. |
| Matcher | Алгоритм сопоставления article/size с именем локального файла принта. |
| Override | Ручно назначенный путь к файлу для конкретного article/size. |
| Base / артикул принта | Имя принта без служебного префикса и `[size placement]`, ключ истории RexResizer. |
| Range / диапазон | Именованная непересекающаяся группа размеров с постоянным `id`, например `XS-L`. |
| Особенный | Ручной размер, вычисляемый от близкого reference type по соседним range delta. |
| Preview | Компактный WebP в БД для пары магазин+артикул. |
| Pipeline / макет | Редактируемый в памяти граф маршрута; сейчас не выполняет обработку, а только тестирует путь. |

## 14. Правила обновления `CODEBASE.md`

После значительных изменений архитектуры, добавления/удаления модулей, изменения публичных интерфейсов, основных workflow или зависимостей необходимо обновлять соответствующие разделы `CODEBASE.md`.
