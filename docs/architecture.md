# Архитектура Rex Workspace

## Назначение

Rex Workspace — PySide6-приложение для PDF-поставок, поиска локальных принтов и ресайза изображений. Реально работают parser, локальный RexArticles и RexResizer. Страницы Яндекс Диска, финальной обработки, истории и сохранения pipeline-профилей пока не подключены к внешней инфраструктуре.

## Точки входа

| Путь | Сущность | Роль |
| --- | --- | --- |
| `main.py` | `__main__` | Запускает `rex_workspace.app.run()`. |
| `rex_workspace/app.py` | `run()` | Мигрирует legacy-данные, нормализует диапазоны БД, создаёт окно и запускает Qt event loop. |
| `rex_workspace/app.py` | `MainWindow` | Собирает sidebar, общий parser-service и все страницы. |
| `tests/test_smoke.py` | `WorkspaceSmokeTests` | Проверяет интеграцию UI и ключевую бизнес-логику headless. |

## Слои

```text
main.py
  ↓
app.py — presentation + orchestration
  ├── parsing.py — PDF → ParsedDelivery
  ├── rexarticles_engine.py — локальный поиск → DeliverySearchResult
  │     └── rexarticles_settings.py — JSON-конфигурация/overrides
  ├── rexresizer_engine.py — resize/history/previews
  │     └── rexresizer_settings.py — JSON-конфигурация/ranges
  ├── data.py — demo models and state
  └── theme.py — QSS
```

`app.py` зависит от остальных модулей. Движки не зависят от UI-страниц; взаимодействие с UI из фоновых операций идёт только Qt-сигналами.

## Состав главного окна

`MainWindow.pages` содержит семь страниц в фиксированном порядке:

1. `SuppliesPage` — импорт/распределение PDF.
2. `ArticlesPage` — поиск принтов.
3. `ResizerPage` — пакетный ресайз и база принтов.
4. `FinalProcessingPage` — демонстрационный экран.
5. `HistoryPage` — демонстрационная история.
6. `PipelineLayoutPage` — in-memory редактор маршрутов.
7. `SettingsPage` — общие настройки, RexArticles и RexResizer.

## Асинхронность

- `PdfIngestionService`: максимум 4 worker-а; кеш результата по resolved path + `(mtime_ns, size)`; один pending PDF может отдать результат нескольким `target`.
- `RexArticlesSearchService`: максимум 4 worker-а для `search_delivery()`.
- `ResizeService`: максимум 4 worker-а; публикует исход строки, успех и ошибку.

Worker-объекты намеренно удерживаются в `set` до их сигнала завершения. UI обновляется в signal handlers, не в `QRunnable.run()`.

## Pipeline editor

`PipelineLayoutPage` создаёт отдельный `PipelineCanvas` для каждого профиля. Профили можно создавать, дублировать и дополнять назначениями, но они существуют только в памяти. Canvas поддерживает history, grid 16 px, классификаторы, условия И/ИЛИ, метки, сборку партий, множественные папки назначения и test mode. `run_test_paths()` принимает файл, пачку или папку; PDF использует реальный `parse_delivery()`, остальные файлы получают базовые свойства. Тест ничего не копирует, не перемещает и не отправляет.

Шаблоны подпапок хранятся как список текстовых и variable-сегментов. `PipelineTemplateEditor` показывает переменные плашками; legacy-строки с `{token}` преобразуются при загрузке узла.

При изменении lifecycle canvas сохраняйте отложенное центрирование `_needs_initial_center` → `showEvent()`: hidden `QStackedWidget` canvas нельзя безопасно центрировать сразу при создании.
