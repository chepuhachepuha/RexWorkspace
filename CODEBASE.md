# Карта кодовой базы Rex Workspace

> Состояние сверено с рабочим деревом на 2026-10-15. `app.py` содержит представление и Qt-сигналы; состояние workflow, планирование и файловые операции находятся в отдельных модулях.

## Документация

- [Архитектура](docs/architecture.md)
- [Модули](docs/modules.md)
- [Workflow](docs/workflows.md)
- [Потоки данных](docs/data-flow.md)
- [Внешние сервисы](docs/external-services.md)
- [Редактор конвейера](docs/pipeline-editor-guide.md)

## Назначение

Rex Workspace — настольное PySide6-приложение для локального прохождения PDF-поставки через настраиваемые checkpoint-ы:

1. разбор и назначение исходного PDF;
2. локальный поиск и проверка RexArticles, если ветка профиля его содержит;
3. автораскладку кружек или RexResizer, только если соответствующий узел присутствует в выбранной ветке;
4. ручные раскладки и финальные назначения.

Приложение работает только с локальными файлами. Облачные назначения из старых профилей автоматически переводятся в состояние `Требует настройки` и не исполняются до выбора локальной папки.

## Архитектура

```text
main.py → rex_workspace.app.run()
                 ↓
      MainWindow + страницы Qt
                 ↓
        WorkflowCoordinator
       ├─ WorkflowRepository ── workflow.db
       ├─ PipelineProfileStore ─ pipeline_profiles.json
       ├─ WorkspaceSettings ─── workspace.json
       ├─ PipelineExecutor ──── ExecutionPlan
       └─ LocalRouteExecutor ── filesystem + operation journal
                 ↓
       RexArticles / RexResizer engines
```

UI зависит от координатора и движков. `workflow.py`, `pipeline_engine.py`, `file_operations.py`, `pipeline_profiles.py` и `workspace_settings.py` не зависят от Qt-страниц.

## Точки входа

| Путь | Сущность | Назначение |
| --- | --- | --- |
| `main.py` | `__main__` | Запуск `python3 main.py`. |
| `rex_workspace/app.py` | `run()` | Миграции RexArticles/RexResizer, создание приложения и окна. |
| `rex_workspace/app.py` | `MainWindow` | Создаёт общие repository/settings/profile store/coordinator и восемь страниц. |
| `tests/test_smoke.py` | `WorkspaceSmokeTests` | Регрессия существующего UI, parser и движков. |
| `tests/test_workflow.py` | workflow test cases | Persistence, route executor, coordinator и UI-очереди. |

## Карта файлов

| Путь | Ответственность | Основные сущности |
| --- | --- | --- |
| `rex_workspace/app.py` | UI, диалоги, навигация и визуальный редактор. | `MainWindow`, страницы этапов, `StoreSetupDialog`, `PipelineCanvas` |
| `rex_workspace/workflow.py` | Модели workflow и SQLite. | `WorkflowJob`, `WorkflowStage`, `WorkflowArtifact`, `WorkflowRepository` |
| `rex_workspace/workflow_service.py` | Переходы и рабочие папки job. | `WorkflowCoordinator` |
| `rex_workspace/pipeline_engine.py` | Независимый расчёт и валидация графа. | `PipelineExecutor`, `ExecutionPlan`, `PlannedAction` |
| `rex_workspace/file_operations.py` | Локальные copy/move, конфликты и повторы. | `LocalRouteExecutor`, `OperationResult` |
| `rex_workspace/pipeline_profiles.py` | Профили и назначения магазинов. | `PipelineProfileStore` |
| `rex_workspace/workspace_settings.py` | Общие пути приложения. | `WorkspaceSettings`, `load/save_workspace_settings` |
| `rex_workspace/parsing.py` | WB/Ozon parser и асинхронный cache. | `ParsedDelivery`, `parse_delivery`, `PdfIngestionService` |
| `rex_workspace/rexarticles_engine.py` | Indexing, matchers, override, сборка файлов. | `search_delivery`, `collect_found_prints`, `RexArticlesSearchService` |
| `rex_workspace/rexarticles_settings.py` | Настройки RexArticles. | stores/overrides/index helpers |
| `rex_workspace/rexresizer_engine.py` | Resize, previews, история и размеры. | `ResizeService`, `resize_to_cm`, `save_history` |
| `rex_workspace/rexresizer_settings.py` | Presets, ranges, stores/types/placements. | load/save/validation helpers |
| `rex_workspace/mug_layout_engine.py` | Анализ alpha, нормализация, упаковка и экспорт листов кружек. | `CanvasPreset`, `PrintItem`, `LayoutResult`, `pack_prints` |
| `rex_workspace/mug_layout_settings.py` | Встроенные и пользовательские пресеты холста. | `MugLayoutPresetStore`, `BUILTIN_PRESETS` |
| `rex_workspace/data.py` | UI-адаптеры очередей и legacy demo fixtures. | `RouteDestination`, `DeliveryPdf`, `FinalRouteReview` |

`DEMO_DELIVERIES` и `DEMO_FINAL_RESULTS` сохранены только как legacy fixtures для прямого конструирования отдельных страниц. Рабочий `MainWindow` всегда передаёт coordinator, поэтому его очереди загружаются из SQLite.

## Workflow и checkpoint-ы

### 1. PDF_REVIEW

`SuppliesPage.add_pdf_paths()` → `PdfIngestionService` → `ParsedDelivery` → `WorkflowCoordinator.create_job()` → `PipelineExecutor.plan()`.

Если связка магазин/marketplace неизвестна, `StoreSetupDialog` требует название, явный выбор профиля и существующую папку принтов. Сохранение создаёт настройку RexArticles с matcher `Simple` и назначение профиля; отмена не создаёт workflow и убирает PDF из очереди. Ошибка parser-а и некорректный граф оставляют `Требует проверки`. Подтверждение выполняет PDF-actions через `LocalRouteExecutor`.

В очереди длинные названия переносятся внутри карточки. Центральная панель показывает отдельные блоки папок, RexArticles и опционального RexResizer; полный путь папки переносится, а карандаш открывает её редактор. Удаление выбранной поставки очищает job и журнал SQLite, не затрагивая файлы.

### 2. ARTICLES_REVIEW

`ArticlesPage` показывает только jobs своего этапа. `search_delivery()` использует локальную папку магазина; `apply_manual_override()` сохраняет ручное соответствие. `collect_found_prints()` запрещает продолжение при ненайденной позиции и собирает уникальные файлы непосредственно в `<working>/<имя PDF без расширения>`.

В таблице RexArticles столбец «Далее» показывает ближайший этап из сохранённого `ExecutionPlan`: автораскладку кружек, RexResizer, ручную работу или итоговую папку. Полные локальные пути доступны во всплывающей подсказке; изменение профиля после создания job не меняет это значение.

### 3. MUG_LAYOUT_REVIEW / RESIZER

Кружечная ветка типовых профилей после RexArticles переходит в `MUG_LAYOUT_REVIEW`, минуя RexResizer и ручную работу. `MugLayoutPage` показывает задание отдельной группой, блокирует экспорт при наличии неподдерживаемых файлов и сохраняет PNG в `<working>/<имя поставки>/Автораскладка`. После подтверждения создаётся артефакт `mug_layout`, который продолжает путь по финальным узлам профиля.

Этап существует только при наличии узла RexResizer в снимке профиля. `ResizerPage` группирует файлы по рабочим папкам job и отдельно добавленным файлам: выбор группы фильтрует таблицу, «Обработать пачку» запускает выбранную группу, а «Обработать все» — все разрешённые флажками группы. Общие магазин и тип применяются только к текущей области. Уже готовые папки требуют явного включения для повторной обработки. PDF/TIFF отображаются красным, пропускаются при resize и передаются дальше без блокировки workflow.

### 4. MANUAL_WAIT / FINAL_REVIEW

Координатор вычисляет `input_path` ручного узла и запрещает совпадающие активные пути. `FinalProcessingPage` пересканирует каталоги и следит за ними через `QFileSystemWatcher`. После подтверждения готовые принты и ручные раскладки проходят final-actions; job становится `COMPLETED`.

`HistoryPage` читает завершённые и ошибочные jobs из workflow repository.

## Автораскладка принтов кружек

Помимо автономной загрузки, страница принимает задания этапа `MUG_LAYOUT_REVIEW` и после подтверждения возвращает экспортированные PNG в workflow.

`MugLayoutPage` — автономный инструмент вне workflow. Единая кнопка загрузки добавляет файлы или папки; каждая папка рекурсивно собирается в отдельную группу, а отдельные файлы образуют виртуальную группу. Общий пресет, глобальный зазор и четыре поля редактируются в немодальном окне настроек и сразу пересчитывают группы. Каждый принт приводится к жёсткой рамке 21,6 × 9,7 см при 300 ppi: прозрачная часть рамки может выходить за любой край, но alpha-bbox всегда остаётся внутри полей. Рамки не пересекаются и обычно сохраняют глобальный зазор; лист A3 в любой ориентации ограничен четырьмя принтами. Пара вертикальных принтов на книжном листе или горизонтальных на альбомном разносится жёсткими рамками к противоположным краям без требования глобального зазора. Вертикальная пара при этом центрируется по высоте холста, а горизонтальная — по ширине. Общий блок листа центрируется на вертикальной оси холста, кроме единственного вертикального принта — он прижимается к левому полю. На книжном листе запрещена комбинация двух горизонтальных рамок с третьей вертикальной, а специальные пары из двух вертикальных рамок на книжном или двух горизонтальных на альбомном закрывают лист для любого третьего принта. Предпросмотр поддерживает адаптивные режимы одного листа и плиток; миниатюры готовятся в worker и кэшируются в группе для мгновенного переключения. Правый клик удаляет принт или принудительно переносит его на отдельный лист; эти действия имеют отдельную undo/redo-историю для каждой группы. Экспорт создаёт подпапку на группу и нумерует PNG от заданного для неё базового имени.

## Хранилища

Все пути ниже находятся в `~/Library/Application Support/Rex Workspace/`:

| Файл/каталог | Данные |
| --- | --- |
| `workflow.db` | Jobs, этапы, profile snapshots, планы, артефакты, ошибки и журнал операций. |
| `pipeline_profiles.json` | Редактируемые профили и назначения `store + marketplace`. |
| `workspace.json` | Общий рабочий каталог. Устаревший `local_yandex_root` удаляется при запуске. |
| `RexArticles/` | `stores.json`, overrides и индекс. |
| `RexResizer/` | `settings.json`, `history.db`, `previews/`. |
| `mug_layout_presets.json` | Пользовательские размеры холста автораскладки. |
| `mug_layout_settings.json` | Выбранный пресет, глобальный зазор, поля и постоянная папка экспорта. |

Начальные `PIPELINE_PROFILES` применяются при первом заполнении. Новые встроенные профили с `builtin_revision` добавляются по отсутствующему ключу; повышение ревизии заменяет только одноимённый системный профиль, сохраняя его назначения. Пользовательские профили не заменяются. `WorkflowJob.profile_snapshot` не меняется при последующем редактировании профиля.

Встроенные правила распределения включают профили с Resize, без Resize для PNG, с ручной раскладкой и PDF-only маршрут `Сторонее/Шульпинчик`. Их классификатор сначала проверяет стикеры (`стики`, `ст+шк` или формат меньше A4), затем A4-поставки; режим `first` исключает одновременное попадание файла в обе категории. Узел входа явно разрешает ветки без RexArticles для стикеров и внешней обработки.

Узел «Папка» имеет `path_mode`: `working` динамически использует общий `<working_parent>/Найденные_принты_все`, `custom` — выбранный абсолютный путь. Старые пути `{working}/...` автоматически считаются рабочими без обязательной перезаписи профиля. Пустой шаблон подпапки позволяет копировать исходный PDF прямо в общий рабочий корень.

## Безопасность файловых операций

- Допускаются только назначения `storage="Локально"` с абсолютным путём; остальные отклоняются до любых файловых операций.
- Все копирования выполняются до единственного перемещения источника.
- Уже скопированный одинаковый файл считается завершённым; повтор сверяет сохранённую сигнатуру результата.
- Отличающийся destination не перезаписывается; ошибка остаётся на текущем checkpoint-е.
- Удаление строки из интерфейса не удаляет пользовательские файлы.
- Тест пути в `PipelineCanvas` использует `PipelineExecutor`, но не выполняет I/O.

## Инварианты существующих движков

- `parse_delivery()` возвращает `ParsedDelivery` даже при ошибке.
- Ручной override RexArticles продолжает применяться ко всем одинаковым article/size.
- RexResizer сохраняет отдельные defaults/history и обрабатывает только отмеченные поддерживаемые изображения.
- Для скрытого `PipelineCanvas` начальное центрирование выполняется только в `showEvent()` через `_needs_initial_center`.

## Проверка

```bash
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -v
python3 -m py_compile rex_workspace/*.py tests/*.py
git diff --check
```
