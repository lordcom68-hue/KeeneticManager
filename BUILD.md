# Сборка Keenetic Manager 1.1.0-rc1

Здесь описан стандартный вариант сборки под Windows с PyInstaller и Inno Setup.
Опубликованный в этом релиз-кандидате пакет использует автономный Windows x64
рантайм Python и установщик NSIS; Python отдельно пользователю не нужен.
Настройки и база установленной Preview-сборки отделены от рабочей версии.

Инструкция подходит для полного репозитория и чистой сборочной копии,
созданной скриптом `tools\build_release_source.ps1`. Чистая копия не содержит
тестов, пользовательских баз, паролей, журналов, диагностики и кэшей.

## Подготовка

На Windows установите Python 3.14: на нём CI проверяет закреплённые версии
зависимостей. В папке проекта выполните:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt -r requirements-build.txt -c constraints-release.txt
```

Если в проекте есть папка `tests` (полный репозиторий или архив исходников с
тестами), дополнительно установите инструменты проверки:

```powershell
python -m pip install -r requirements-dev.txt -c constraints-release.txt
```

## Сборка

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\tools\build_release.ps1
```

Из полного репозитория скрипт сначала запускает Ruff, тесты и проверку
покрытия. При сборке из чистой копии без тестов он пропускает этот шаг.

Готовое приложение появится в `dist\KeeneticManager`, переносимая версия — в
`dist\portable`, а установщик — в `dist\installer`. Ключ `-SkipInstaller`
пропускает только установщик, но сохраняет создание portable-архива.

## Как собран опубликованный пакет Windows x64

Архив portable и установщик NSIS для этого выпуска собраны из этих же исходников
в Linux. Такой пакет не требует отдельной установки Python и сохраняет данные
Preview отдельно. Стандартная сборка PyInstaller выше остаётся альтернативой и
не обязана давать побайтово одинаковый результат.

Для повторения нужны Python 3.12+, `pefile`, MinGW-w64 для x86-64
(`x86_64-w64-mingw32-gcc` и `x86_64-w64-mingw32-windres`) и `makensis`.
Скачайте [официальный Windows x64 embeddable ZIP Python 3.14.11](https://www.python.org/downloads/release/python-31411/).
Сборочный сценарий сверяет его SHA-256.

```bash
python3 -m pip install pefile==2024.8.26
python3 tools/build_windows_cross.py --runtime-requirements > /tmp/km-runtime.txt
python3 -m pip install --platform win_amd64 --python-version 3.14 \
  --only-binary=:all: --no-deps --target ./windows-wheels -r /tmp/km-runtime.txt
python3 tools/build_windows_cross.py \
  --python-embed ./python-3.14.11-embed-amd64.zip \
  --wheel-tree ./windows-wheels --output ./dist-cross-1.1.0-rc1
```

Сценарий собирает нативный Windows-лаунчер, проверяет архитектуру и зависимости
библиотек, создаёт ZIP и установщик, затем записывает контрольные суммы.
Уже существующую папку вывода не использует. Проверка структуры пакета не
заменяет установку и запуск на Windows.

## Цифровая подпись

При наличии code-signing сертификата в хранилище Windows можно подписать EXE и
установщик во время сборки:

```powershell
$env:KEENETIC_MANAGER_SIGNING_THUMBPRINT = "THUMBPRINT_СЕРТИФИКАТА"
$env:KEENETIC_MANAGER_TIMESTAMP_URL = "URL_СЕРВЕРА_ВРЕМЕНИ"
.\tools\build_release.ps1 -SignArtifacts
```

Скрипт использует SHA-256, подписывает приложение до создания portable и
установщика, затем проверяет обе подписи через `signtool verify`. Без ключа
`-SignArtifacts` сборка остаётся неподписанной и не требует сертификата.

Стандартная бета-сборка использует
`%LOCALAPPDATA%\KeeneticManager-Beta`, настройки `KeeneticManager-Beta` и
стабильные пространства паролей Windows. При первом запуске 1.0.2-beta данные
и настройки прежних версионных бета-профилей переносятся без перезаписи уже
существующей базы; старые записи паролей копируются при первом обращении.

Portable-версия хранит базу, журналы и диагностику в собственной папке
`data` после распаковки. Начальный архив не содержит пользовательских данных.
