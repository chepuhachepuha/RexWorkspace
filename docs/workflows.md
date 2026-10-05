# Workflow

## PDF → RexArticles

`Пользователь добавляет PDF` → `MainWindow.dropEvent()` или `ArticlesPage.add_pdf_paths()` → `PdfIngestionService.enqueue(paths, "articles")` → `parse_delivery()` в worker → `ArticlesPage._parser_result()` создаёт строку поставки и строки артикулов → пользователь нажимает «Запустить» → `RexArticlesSearchService.search()` → `search_delivery()` → UI показывает «Найден»/«Не найден» и путь файла.

## PDF → «Поставки»

`PDF/папка` → `MainWindow.open_pdf_import()` → `SuppliesPage.add_pdf_paths()` → `PdfIngestionService.enqueue(paths, "supplies")` → `SuppliesPage._parser_result()` обновляет `DeliveryPdf` → пользователь выбирает demo-папки и открывает `DeliveryReviewDialog`.

На этом процесс заканчивается: `RoutePreviewDialog` не вызывает Яндекс Диск API.

## Ручной override принта

`«Уточнить» у артикула` → `ArticlesPage._manual_override()` → file picker → `apply_manual_override(store, supply_type, article_sizes, path)` → `manual_overrides.json`; если `copy_on_override=True`, файл переименовывается внутри configured root либо копируется в `overrided/` → повторный поиск доставки.

## Пакетный ресайз

`Изображения/папка` → `ResizerPage.add_paths()` → `build_image_data()` восстанавливает history/defaults/preset → пользователь меняет size/store/type/placement или width/height → `apply_preset()` либо `calculate_special_sizes()` → `ResizerPage.process()` → `ResizeService` / `_ResizeWorker` → `resize_to_cm()` + `create_print_preview()` → `ResizerPage._item_finished()` → `save_history()`.

Выход создаётся рядом с исходным файлом: `!Измененные размеры/<stem>_print_300dpi.<ext>`.

## База принтов и диапазоны

`Настройки RexResizer → SizeRangesDialog` → `save_store_ranges()` → `RexResizerSettingsWidget.save_sizes()` → `save_range_presets()` + `sync_database_range_dimensions()`.

`Редактирование строки PrintDatabaseDialog` → `_commit_database_row()` → `update_print_size()` → при известном range: `sync_article_range_dimensions()` → таблица и preview обновляются.

## Тест маршрута

`«Тест пути»` → `PipelineCanvas.set_test_mode(True)` → файл/пачка/папка → `run_test_paths()` → PDF parser либо базовый контекст произвольного файла → обход graph по marketplace, категориям, условиям и меткам → вычисление всех папок → подсветка рёбер и `PipelineLayoutPage.show_test_result()`.

Результат только визуальный. У тестового режима нет filesystem side effects.
