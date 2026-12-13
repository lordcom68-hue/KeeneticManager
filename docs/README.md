# Документация Keenetic Manager

| Если нужно… | Откройте |
| --- | --- |
| Скачать готовую программу | [Windows x64, portable и установщик](../README.md#скачать) |
| Подключить роутер и настроить мониторинг | [Руководство пользователя](USER_GUIDE_RU.md) |
| Сравнить старый и новый интерфейс | [Скриншоты](screenshots/README.md) |
| Понять, что изменилось в 1.1.0-rc1 | [Добавлено, переделано, убрано](CHANGES_1.1.0-rc1_RU.md) |
| Посмотреть порядок разработки и номера рабочих сборок | [История разработки 1.1.0-rc1](DEVELOPMENT_HISTORY_RU.md) |
| Подготовить диагностический ZIP | [Обезличивание и проверка перед отправкой](DIAGNOSTIC_PRIVACY_RU.md) |
| Найти описание версии | [Журнал изменений](CHANGELOG.md), [заметки 1.1.0-rc4](release_notes/RELEASE_NOTES_1.1.0-rc4.md), [заметки 1.1.0-rc3](release_notes/RELEASE_NOTES_1.1.0-rc3.md), [заметки 1.1.0-rc2](release_notes/RELEASE_NOTES_1.1.0-rc2.md), [заметки 1.1.0-rc1](release_notes/RELEASE_NOTES_1.1.0-rc1.md), [GitHub Releases](https://github.com/lordcom68-hue/KeeneticManager/releases) |
| Собрать или доработать программу | [Сборка](../BUILD.md), [архитектура](architecture.md), [границы модулей](MODULARITY_RU.md), [RCI-команды](rci_commands.md) |
| Узнать планы | [Дорожная карта](ROADMAP.md) |

## Устройство репозитория

- `core/` — подключение к роутеру, мониторинг, хранение профилей и бизнес-логика.
- `ui/` — окна Qt, вкладки, темы, диалоги и контроллеры интерфейса.
- `tests/` — автоматические проверки; `tools/` — сборочные и обслуживающие сценарии.
- `packaging/` — конфигурации установщика и Windows-пакетов.
- `docs/release_notes/` — примечания к текущему и прошлым выпускам.
- [`workbench/future-version`](https://github.com/lordcom68-hue/KeeneticManager/tree/workbench/future-version) — исторические рабочие архивы, не готовые установщики.

[Проверки Windows на GitHub Actions](https://github.com/lordcom68-hue/KeeneticManager/actions/workflows/quality.yml) включают тесты и запуск portable; они не проверяют установщик.

## Технические заметки

- [Проверка первых изменений интерфейса и подключения](WORKSPACE_REVIEW_RU.md).
- [Исправления надёжности](HARDENING_RU.md) и [замеры оптимизации](OPTIMIZATION_RU.md).
- [Оценка Keenetic SDK](keenetic_sdk_assessment.md).
- [Отдельный сценарий WAN/WISP для Hopper KN-3811](WAN_WISP_AUTOMATION_HOPPER_KN3811.md): не нужен для запуска Keenetic Manager.
