# Карта кодовой базы Rex Workspace

## Назначение

Rex Workspace — локальное PySide6-приложение с фиксированным рабочим маршрутом:

`PDF → проверка назначения → RexArticles → финальная обработка`.

RexResizer и автораскладка кружек доступны как самостоятельные инструменты. Профили, ноды, назначения профилей магазинам и редактор конвейера удалены.

## Архитектура

```text
main.py → rex_workspace.app.run()
                 ↓
      MainWindow + страницы Qt
                 ↓
        WorkflowCoordinator
       ├─ WorkflowRepository ── workflow.db
       ├─ WorkspaceSettings ─── workspace.json
       └─ LocalRouteExecutor ── filesystem + operation journal
                 ↓
       RexArticles / самостоятельный RexResizer / автораскладка
```

## Основные файлы

| Путь | Ответственность |
| --- | --- |
| `rex_workspace/app.py` | UI, навигация и страницы инструментов. |
| `rex_workspace/design_tokens.py`, `rex_workspace/theme.py` | Токены, общая тема Qt, роли и переиспользуемые элементы UI. [Дизайн-система](docs/DESIGN_SYSTEM.md). |
| `rex_workspace/workflow.py` | Задания, этапы, назначения и SQLite repository. |
| `rex_workspace/workflow_service.py` | Фиксированные переходы между этапами. |
| `rex_workspace/file_operations.py` | Безопасные локальные copy/move и журнал операций. |
| `rex_workspace/parsing.py` | WB/Ozon parser и асинхронный разбор PDF. |
| `rex_workspace/rexarticles_engine.py` | Поиск и сбор найденных принтов. |
| `rex_workspace/articles/` | Перенесённый исходный RexArticles: Parser, matcher, SQLite-индексы, Trigu, настройки и UI. |
| `rex_workspace/articles_page.py` | Встраивание оригинального окна и настроек, persistence и передача готовых результатов. |
| `rex_workspace/rexresizer_engine.py` | Самостоятельная пакетная обработка изображений. |
| `rex_workspace/mug_layout_engine.py` | Самостоятельная автораскладка кружек. |

## Workflow

1. Parser определяет магазин, маркетплейс и артикулы.
2. Для нового магазина пользователь указывает только имя и локальную папку принтов RexArticles.
3. PDF получает редактируемое локальное назначение и после подтверждения переходит в RexArticles.
4. Articles принимает также прямой импорт PDF/папки и Trigu. «Запустить» выполняет оригинальную индексацию и сборку каждой позиции в `<working>/<имя поставки>` с номерами, размером и СПИНА. Частичный результат включает `ненайденные.txt`.
5. Явное подтверждение полностью найденной поставки передаёт уже собранную папку в финальную обработку.

`WorkflowJob.articles_state` хранит исходные/уточнённые артикулы, статусы, фото, номер Trigu и итоговые пути. Перенесённые модули используют пакетные импорты и отдельный каталог данных Workspace. Оригинальные регрессионные тесты находятся в `tests/articles_original/`, проверки связки с workflow — в `tests/test_articles_integration.py`.

Старые `profile_key` и `profile_snapshot` игнорируются при чтении существующих заданий. Файл `pipeline_profiles.json` больше не читается и не создаётся.

## Хранилища

Корень: `~/Library/Application Support/Rex Workspace/`.

- `workflow.db` — задания, этапы, назначения, артефакты и журнал операций;
- `workspace.json` — общий рабочий каталог;
- `RexArticles/` — магазины, overrides и индекс;
- `RexResizer/` — настройки и история;
- `mug_layout_presets.json`, `mug_layout_settings.json` — настройки автораскладки.

## Проверка

```bash
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -v
python3 -m py_compile rex_workspace/*.py tests/*.py
git diff --check
```
