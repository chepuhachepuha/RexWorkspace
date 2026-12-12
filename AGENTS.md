# Навигация для ИИ-агентов

Перед изменением кода начните с [CODEBASE.md](CODEBASE.md), затем откройте профильный документ:

- [Архитектура](docs/architecture.md)
- [Модули](docs/modules.md)
- [Workflow](docs/workflows.md)
- [Потоки данных](docs/data-flow.md)
- [Внешние сервисы](docs/external-services.md)

При любом изменении интерфейса руководствуйтесь [дизайн-системой Rex Workspace](docs/DESIGN_SYSTEM.md) и используйте утверждённые дизайн-токены.

Работайте по текущим исходникам, а не только по документации: UI Яндекс Диска, финальная обработка, история и сохранение pipeline-профилей сейчас не являются подключёнными сервисами.

Для проверки используйте: `QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -v`, `python3 -m py_compile rex_workspace/*.py tests/test_smoke.py` и `git diff --check`.

После значительных изменений архитектуры, публичных интерфейсов, workflow, файловой структуры или зависимостей обновляйте `CODEBASE.md` и соответствующий файл в `docs/`.
