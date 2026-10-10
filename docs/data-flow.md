# Потоки данных и хранилища

## Workflow-модели

| Модель | Назначение |
| --- | --- |
| `WorkflowJob` | Поставка, снимок профиля, текущий этап, артефакты, план, ошибки и подтверждения. |
| `WorkflowStage` | `PDF_REVIEW`, `ARTICLES_REVIEW`, `RESIZER_REVIEW`, `MANUAL_WAIT`, `FINAL_REVIEW`, `COMPLETED`. |
| `WorkflowArtifact` | PDF, найденные принты, результат resize или ручная раскладка. |
| `PlannedAction` | Этап, вид артефакта, storage, action, путь и node key. |
| `ExecutionPlan` | PDF/final actions, manual inputs и признаки RexArticles/RexResizer. |

## Постоянные данные

Корень: `~/Library/Application Support/Rex Workspace/`.

- `workflow.db` — jobs и журнал файловых операций;
- `pipeline_profiles.json` — профили и назначения `магазин + marketplace`;
- `workspace.json` — рабочий каталог и локальный корень Яндекс Диска;
- `yandex_token.age` и `yandex_identity.txt` — зашифрованный OAuth-токен и локальный age-ключ с правами `0600`;
- `RexArticles/stores.json`, `manual_overrides.json` — папки поиска и overrides;
- `RexResizer/settings.json`, `history.db`, `previews/` — настройки и история resize.
- `mug_layout_presets.json` — пользовательские размеры холстов автораскладки.
- `mug_layout_settings.json` — выбранный пресет, глобальный зазор, поля и папка экспорта; список исходников и готовая раскладка не сохраняются.

Встроенные профили записываются только при первом создании `pipeline_profiles.json`. При создании job профиль копируется в `profile_snapshot`; дальнейшие изменения файла не влияют на активную поставку.

Поток выбора облачной папки: `SettingsPage → проверка токена → YandexTokenStore → YandexDiskService → YandexFolderPickerDialog → ленивые GET /resources`. Проводник читает только папки; выбранный путь записывается в профиль или ручное назначение.

## Поток поставки

`PDF → ParsedDelivery → WorkflowJob + ExecutionPlan → PDF operations → найденные принты → optional resize → manual scan → final operations → COMPLETED`.

Независимый поток автораскладки: `папки/PNG/JPG → группы + ручные solo-ограничения → сохранённые пресет/глобальный зазор/поля → EXIF/alpha-анализ → рамка 2551 × 1146 + CanvasMargins → LayoutResult группы → одиночный/плиточный preview → сохранённая папка экспорта → подпапки с прозрачными PNG 300 ppi`. Он не читает и не записывает `workflow.db`.

Рабочие файлы изолируются в `<working>/jobs/<job_id>/`. Человекочитаемое имя показывается в UI, но не используется как идентификатор.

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
- Относительный или выходящий через `..` Yandex-путь отклоняется.
- Ручной путь уникален среди активных поставок.
- Удаление UI-строки не удаляет артефакты пользователя.
