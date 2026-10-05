# Потоки данных и хранилища

## Модели в памяти

| Модель | Модуль | Значение |
| --- | --- | --- |
| `ParsedArticle` | `parsing.py` | `article`, `size`, `location`. |
| `ParsedDelivery` | `parsing.py` | PDF-path, marketplace, store, articles, status/error. |
| `ArticleSearchResult` / `DeliverySearchResult` | `rexarticles_engine.py` | Результаты локального поиска. |
| `DeliveryPdf` | `data.py` | Изменяемая строка очереди раздела поставок. |
| `Route`, `SubtypeRule`, `Supply` | `data.py` | Demo-модели интерфейса. |
| Resizer row `dict` | `rexresizer_engine.py` | Путь, base, size, store/type/placement, dimensions, статус, manual state. |
| `SpecialSizePlan` | `rexresizer_engine.py` | Reference type, расчёт для размеров, warnings. |

## PDF data flow

`PDF` → `detect_supply_type()` → WB: `WbSupplyParser` или Ozon: `_mark_ozon_pdf()` + `parse_ozon_supply()` → `ParsedDelivery` → `PdfIngestionService` cache → `SuppliesPage` или `ArticlesPage`.

Ключ parser-cache — абсолютный resolved path. Cache действителен, пока совпадают `mtime_ns` и размер файла.

## RexArticles persistence

`~/Library/Application Support/Rex Workspace/RexArticles/`:

- `stores.json` — `{store: {WB|OZON: {path, matcher, copy_on_override, override_path, source, png_only}}}`;
- `manual_overrides.json` — mapping `store_supply_type` → `article_size` → local path;
- `config.json` — display aliases и warnings миграции;
- `local_index.json` — снимок, создаваемый кнопкой индексации, но не источник поиска.

Фактический поиск всегда рекурсивно проходит configured folders в `build_local_index()`.

## RexResizer persistence

`~/Library/Application Support/Rex Workspace/RexResizer/`:

- `settings.json` — stores, types, placements, legacy presets, `size_ranges`, `range_presets`;
- `history.db` — SQLite tables `print_sizes` и `print_previews`;
- `previews/` — WebP с SHA-256 именем от `(store, base)`.

Legacy source: `~/Library/Application Support/RexResizer/`; `migrate_legacy_data()` только копирует отсутствующие `settings.json`/`history.db`.

## Размерные диапазоны

`size_ranges` — упорядоченный список объектов `{id, name, sizes}`. `id` стабилен и используется как `range_id` в SQLite. `validate_ranges()` запрещает пустые/повторные имена, пустые ranges, дубли и overlap членов.

`save_history()` и `consolidate_print_ranges()` должны сохранять одну каноническую запись range вместо записи каждого размера. `history_entry()` при необходимости находит individual size внутри range.

## In-memory и demo state

- `DEMO_DELIVERIES` — глобальный mutable список. Его изменения живут только до завершения процесса и могут пережить несколько `MainWindow` в том же Python process.
- `SuppliesPage.ROOT_FOLDERS` — статическое дерево имитации Яндекс Диска.
- `PIPELINE_PROFILES` — статические начальные графы. Изменения canvas не сохраняются.
- Pipeline test context — свойства файла: расширение, имя/путь, текст, размеры страниц, Parser store/marketplace, московская дата/период, категория и метки. Условия читают контекст, а узлы «Классификатор» и «Метка» дополняют его только в памяти.
- Шаблон папки — упорядоченные сегменты `{type: text|variable, value: ...}`; UI не требует ручного ввода служебных скобок.

## Инварианты

- Ошибка parser-а — данные статуса `Требует проверки`, а не exception в UI.
- Один pending PDF обслуживает все запрошенные target-ы.
- Изменение width/height в ResizerPage переводит article в «Особенные» и должно распространяться через расчёт ranges.
- Preview уникален по `(store, base)` и заменяется при повторной обработке.
- `update_print_size()` не должен допустить второй записи того же canonical size/range у одного article.
