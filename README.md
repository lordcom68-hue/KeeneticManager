<p align="center">
  <img src="assets/keenetic_manager.svg" width="88" alt="Keenetic Manager">
</p>

# Keenetic Manager

Неофициальное приложение для **Windows x64**: подключайтесь к роутерам Keenetic по локальной сети или через KeenDNS, переключайтесь между сохранёнными роутерами и следите за их состоянием.

## Скачать

**[v1.1.0-rc1 · предрелиз](https://github.com/lordcom68-hue/KeeneticManager/releases/tag/v1.1.0-rc1)**

| Файл | Как использовать |
| --- | --- |
| **[Portable ZIP](https://github.com/lordcom68-hue/KeeneticManager/releases/download/v1.1.0-rc1/KeeneticManager-1.1.0-rc1-portable.zip)** | Без установки. Распакуйте **весь** архив в отдельную папку и запустите `KeeneticManager.exe`. |
| [Установщик EXE](https://github.com/lordcom68-hue/KeeneticManager/releases/download/v1.1.0-rc1/KeeneticManager-1.1.0-rc1-Setup.exe) | Устанавливает **Keenetic Manager Preview** отдельно от обычной версии. |
| [Исходники ZIP](https://github.com/lordcom68-hue/KeeneticManager/releases/download/v1.1.0-rc1/KeeneticManager-1.1.0-rc1-source.zip) | Для чтения кода и [самостоятельной сборки](BUILD.md). Для обычного запуска не нужен. |
| [Контрольные суммы SHA-256](https://github.com/lordcom68-hue/KeeneticManager/releases/download/v1.1.0-rc1/SHA256SUMS.txt) | Чтобы проверить, что скачанный файл совпадает с опубликованным. |

Для portable и установщика Python отдельно ставить не нужно. Если пробуете впервые, начните с **portable**: тестовые данные появятся рядом с программой в папке `data`. Сборки не подписаны; Windows может показать предупреждение SmartScreen.

**Первый запуск:** нажмите **+**, укажите локальный адрес или KeenDNS и выберите **Подключиться**. Цветная точка показывает, отвечает ли роутер с этого ПК; она не заменяет вход и не доказывает, что у роутера есть Интернет.

## Как выглядит

![Светлый системный монитор Keenetic Manager 1.1.0-rc1 с демонстрационным роутером](docs/screenshots/current-light.png)

[Старый интерфейс, светлая и тёмная темы нового](docs/screenshots/README.md). На снимках тестовые данные, не сеть пользователя.

## Что изменилось после 1.0.14-rc1

| | Главное |
| --- | --- |
| **Добавлено** | Светлая тема, боковая навигация и история доступности по каждому роутеру. |
| **Переделано** | Фоновые проверки и восстановление сессии, поиск, обновление KeeneticOS, работа с файлами SMB и переключение тем. Большие модули разделены по назначению. |
| **Убрано** | Старая неиспользуемая реализация панели клиентов, ложный «онлайн» по одному открытому порту, лишние чтения базы и повторные перерисовки. Вкладка клиентов осталась. |

[Подробно: добавлено, переделано и убрано](docs/CHANGES_1.1.0-rc1_RU.md) · [История этапов dev.1–dev.6](docs/DEVELOPMENT_HISTORY_RU.md) · [Все изменения по выпускам](docs/CHANGELOG.md)

## Документация

- [Руководство пользователя](docs/USER_GUIDE_RU.md): подключение, мониторинг, диагностика и данные.
- [История доступности](docs/AVAILABILITY_PREVIEW_RU.md): что означают статусы и когда ведётся журнал.
- [Примечания к выпуску](docs/release_notes/RELEASE_NOTES_1.1.0-rc1.md) и [все релизы](https://github.com/lordcom68-hue/KeeneticManager/releases), включая старые версии.
- [Сборка, устройство проекта и дорожная карта](docs/README.md).

Нашли ошибку? [Создайте Issue](https://github.com/lordcom68-hue/KeeneticManager/issues) и укажите версию программы, модель и версию KeeneticOS, способ подключения и шаги до сбоя. Не публикуйте диагностический архив без проверки: в снимках могут остаться локальные адреса и данные устройств.
