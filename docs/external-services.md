# Внешние сервисы и зависимости

## Подключённые локальные зависимости

| Компонент | Назначение | Точки использования |
| --- | --- | --- |
| PySide6 | Desktop UI, сигналы, thread pools, graphics view. | `app.py`, async services. |
| PyMuPDF (`fitz`) | Чтение текста PDF, markup Ozon, pipeline test. | `parsing.py`, `app.py`. |
| pdfplumber | Извлечение таблиц WB/Ozon. | `parsing.py`. |
| Pillow | Ресайз, 300 PPI output, WebP preview. | `rexresizer_engine.py`. |
| SQLite (stdlib) | База размеров и previews metadata. | `rexresizer_engine.py`. |
| JSON/filesystem (stdlib) | Конфигурации, overrides, миграции, local index. | `*_settings.py`. |

`PyYAML` есть в `requirements.txt`, но текущие исходники его не импортируют.

## Локальная файловая система

- RexArticles рекурсивно читает user-selected local folders.
- Override с copy mode может копировать или переименовывать пользовательский файл.
- RexResizer пишет обработанные изображения в `!Измененные размеры` рядом с исходником.
- RexResizer создаёт/заменяет preview WebP и меняет SQLite database в Application Support.

Эти операции — реальные side effects; не вызывайте их в preview/test сценарии без отдельного пользовательского действия.

## Яндекс Диск: текущая граница

В проекте нет HTTP-клиента, OAuth, SDK или API-вызовов Яндекс Диска. Следующие элементы являются UI mockup:

- статус «Яндекс Диск подключён»;
- `SuppliesPage.ROOT_FOLDERS`;
- `YandexFolderPickerDialog`;
- `DeliveryReviewDialog` / `RoutePreviewDialog`;
- pipeline nodes с `storage == "Яндекс Диск"`.

Pipeline тест интерпретирует Yandex folder как конечную точку, но не выполняет I/O. Перед добавлением настоящей интеграции выделите service/client вне `app.py`, определите credentials storage, операции list/create/upload и обработку ошибок/повторов.

## Неподключённые продуктовые этапы

- Финальная обработка и переименование — только static UI `FinalProcessingPage`.
- История поставок — static table `HistoryPage`, не связана с `history.db` RexResizer.
- Сохранение/дублирование pipeline profile — информационные сообщения, profiles не persistent.
- Cloud search/Yandex Disk search, image processing после RexArticles и финальный output-copy pipeline отсутствуют.
