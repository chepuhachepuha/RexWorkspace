# Потоки данных и хранилища

## Workflow-модели

| Модель | Назначение |
| --- | --- |
| `WorkflowJob` | Поставка, снимок профиля, текущий этап, артефакты, план, ошибки и подтверждения. |
| `WorkflowStage` | `PDF_REVIEW`, `ARTICLES_REVIEW`, `MUG_LAYOUT_REVIEW`, `RESIZER_REVIEW`, `MANUAL_WAIT`, `FINAL_REVIEW`, `COMPLETED`. |
| `WorkflowArtifact` | PDF, найденные принты, результат resize или ручная раскладка. |
| `PlannedAction` | Этап, вид артефакта, storage, action, путь и node key. |
| `ExecutionPlan` | PDF/final actions, manual inputs и признаки RexArticles/RexResizer/автораскладки. |

## Постоянные данные

Корень: `~/Library/Application Support/Rex Workspace/`.

- `workflow.db` — jobs и журнал файловых операций;
- `pipeline_profiles.json` — профили и назначения `магазин + marketplace`;
- `workspace.json` — рабочий каталог;
- `RexArticles/stores.json`, `manual_overrides.json` — папки поиска и overrides;
- `RexResizer/settings.json`, `history.db`, `previews/` — настройки и история resize.
- `mug_layout_presets.json` — пользовательские размеры холстов автораскладки.
- `mug_layout_settings.json` — выбранный пресет, глобальный зазор, поля и папка экспорта; список исходников и готовая раскладка не сохраняются.

Встроенные профили записываются только при первом создании `pipeline_profiles.json`. При создании job профиль копируется в `profile_snapshot`; дальнейшие изменения файла не влияют на активную поставку.

Папка с `path_mode="working"` разрешает `{working}` через актуальный `WorkspaceSettings.working_root`. Папка с `path_mode="custom"` использует собственный абсолютный путь. Расчёт сохраняется в `ExecutionPlan` задания, поэтому последующая смена общего пути не переписывает активную поставку.

При запуске устаревшие `yandex_token.age`, `yandex_identity.txt` и поле `local_yandex_root` безвозвратно удаляются. Старые облачные узлы профилей сохраняют прежний путь в `legacy_path`, очищают рабочий `path` и блокируются до выбора локальной папки.

## Поток поставки

Основной поток: `PDF → ParsedDelivery → WorkflowJob + ExecutionPlan → PDF operations → найденные принты → optional mug layout/resize → manual scan → final operations → COMPLETED`.

Для явно разрешённой PDF-only ветки: `PDF → ParsedDelivery → PDF operations → COMPLETED`. Такой маршрут используется для стикеров и сторонней обработки, которые не должны попадать в RexArticles.

Автономный поток автораскладки: `папки/PNG/JPG → группы + ручные solo-ограничения → сохранённые пресет/глобальный зазор/поля → EXIF/alpha-анализ → рамка 2551 × 1146 + CanvasMargins → LayoutResult группы → одиночный/плиточный preview → сохранённая папка экспорта → подпапки с прозрачными PNG 300 ppi`. Workflow-режим дополнительно читает задания `MUG_LAYOUT_REVIEW`, сохраняет PNG в папке job и регистрирует артефакт `mug_layout` в `workflow.db`.

Найденные RexArticles принты сохраняются в `<working>/<имя PDF без расширения>/`. Недопустимые символы имени заменяются, а одноимённая существующая папка переиспользуется. Сохранённые пути старых jobs остаются действительными и автоматически не переносятся.

## Журнал операций

Ключ операции включает job, источник, назначение и действие. Перед записью executor проверяет разрешённый путь и существующий destination:

- одинаковый файл считается уже выполненным, а сигнатура журналированного результата проверяется повторно;
- отличающийся файл вызывает конфликт без перезаписи;
- сначала выполняются все копии, затем одно перемещение источника;
- ошибка сохраняется в job, этап не меняется.

## Инварианты

- Parser error остаётся `Требует проверки` и блокирует подтверждение PDF.
- Ненайденный принт блокирует сборку RexArticles.
- Профиль без RexResizer не создаёт RESIZER checkpoint.
- Ветка без RexArticles разрешена только флагом `allow_without_articles` в конфигурации входного узла.
- Любое нелокальное назначение и любой относительный путь отклоняются до I/O.
- Ручной путь уникален среди активных поставок.
- Удаление UI-строки не удаляет артефакты пользователя.
