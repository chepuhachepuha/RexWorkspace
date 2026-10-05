# Модули и навигатор изменений

| Путь | Назначение | Открыть вместе |
| --- | --- | --- |
| `main.py` | Минимальный launcher. | `rex_workspace/app.py` |
| `rex_workspace/app.py` | UI, диалоги, orchestration, pipeline editor. | `theme.py`, тесты соответствующего экрана |
| `rex_workspace/data.py` | Dataclass-модели и mutable demo state. | `SuppliesPage` в `app.py` |
| `rex_workspace/parsing.py` | WB/Ozon parser и общий PDF cache/service. | `ArticlesPage`, `SuppliesPage`, parser tests |
| `rex_workspace/rexarticles_engine.py` | Indexing, matcher-ы, поиск, override. | `rexarticles_settings.py`, `ArticlesPage` |
| `rex_workspace/rexarticles_settings.py` | JSON stores/config/overrides, migration. | `RexArticlesSettingsWidget`, engine |
| `rex_workspace/rexresizer_engine.py` | Pillow resize, SQLite history, preview, range calculations. | `rexresizer_settings.py`, `ResizerPage`, database dialog |
| `rex_workspace/rexresizer_settings.py` | JSON config, range validation, presets, migration. | RexResizer engine/settings UI |
| `rex_workspace/theme.py` | `APP_STYLE`, selectors по Qt objectName. | Любой UI-класс при смене objectName/layout |
| `tests/test_smoke.py` | Smoke-покрытие продукта. | Меняемый модуль |

## Быстрый выбор точки изменения

- UI, sidebar, page, dialog → `rex_workspace/app.py`; QSS одновременно в `rex_workspace/theme.py`.
- PDF WB/Ozon, parser fallback, cache → `rex_workspace/parsing.py`.
- Matcher или локальная индексация → `rex_workspace/rexarticles_engine.py`.
- Папки/правила RexArticles и overrides schema → `rex_workspace/rexarticles_settings.py` + `RexArticlesSettingsWidget`.
- 300 PPI, форматы, output files → `rex_workspace/rexresizer_engine.py` (`resize_to_cm`, `ResizeService`).
- Stores/types/placements/ranges/presets → `rex_workspace/rexresizer_settings.py` + settings widgets.
- SQLite `print_sizes`, previews, редактор записи → engine functions `print_sizes`, `save_history`, `update_print_size` + `PrintDatabaseDialog`.
- Особенные размеры → `reference_candidates`, `range_deltas`, `calculate_special_sizes`, `ResizerPage._calculate_special_for_row`.
- Pipeline nodes/edges/validation/test path → `PipelineNode`, `PipelineEdge`, `PipelineCanvas`, `PipelineLayoutPage`, `PIPELINE_PROFILES`.
- Яндекс Диск → отдельного клиента нет; нынешние UI touchpoints: `SuppliesPage`, `YandexFolderPickerDialog`, `RoutePreviewDialog`.

## Важные публичные сущности

| Модуль | Сущность | Контракт |
| --- | --- | --- |
| `parsing.py` | `parse_delivery(path)` | Всегда возвращает `ParsedDelivery`, включая ошибочный PDF. |
| `parsing.py` | `PdfIngestionService.enqueue(paths, target)` | Асинхронно шлёт `result_ready(path, target, result)`. |
| `rexarticles_engine.py` | `search_delivery(delivery)` | Возвращает `DeliverySearchResult`; ищет только локальные файлы. |
| `rexarticles_engine.py` | `apply_manual_override(...)` | Может изменять файловую систему при copy mode. |
| `rexresizer_engine.py` | `build_image_data(path)` | Формирует mutable UI-row с recovered defaults/history. |
| `rexresizer_engine.py` | `save_history(rows)` | Схлопывает члены range в каноническую запись. |
| `rexresizer_engine.py` | `update_print_size(base, original_size, values)` | Валидирует/заменяет запись и корректирует preview при смене store. |
| `rexresizer_engine.py` | `calculate_special_sizes(...)` | Возвращает `SpecialSizePlan` или warnings. |

## Проверка

Основная команда: `QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -v`.

Дополнительно: `python3 -m py_compile rex_workspace/*.py tests/test_smoke.py` и `git diff --check`.
