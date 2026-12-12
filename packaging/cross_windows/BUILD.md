# Сборка Windows x64 RC на Linux

Этим способом собираются portable ZIP и NSIS Setup для предварительной версии.
Системный Python у пользователя не нужен: приложение использует приложенный
CPython 3.14.11 x64 и динамические библиотеки Qt. Установщик использует меню
«Пуск» и профиль **Keenetic Manager Preview**, отдельные от обычной версии.
ZIP распаковывается целиком и хранит свои данные в папке `data`.
При чистой установке в Setup можно выбрать отдельную новую или пустую папку
на локальном диске. Перед обновлением закройте Preview. Установщик
предлагает предыдущий путь и обновляет программу там же. Для переноса в
другую папку удалите Preview через «Установленные приложения», затем
установите снова. Удаление не стирает профиль, базу роутеров, журналы и
файлы, которые не поставлялись в составе программы.
Версии зависимостей закреплены в `constraints-release.txt`.

Нужны MinGW-w64 для x86_64 (проверялся GCC 14), NSIS 3 с Unicode (3.11),
Python ≥ 3.11 и по желанию 7-Zip для проверки содержимого Setup.
На Debian/Ubuntu доступны пакеты `gcc-mingw-w64-x86-64`,
`binutils-mingw-w64-x86-64`, `nsis` и `python3-venv`.

Выполните из корня репозитория:

```sh
python3 -m venv .venv-cross
. .venv-cross/bin/activate
export BUILD_DIR="$PWD/dist/cross-inputs"
mkdir -p "$BUILD_DIR"
python -m pip install -c constraints-release.txt pefile
python tools/build_windows_cross.py --runtime-requirements > "$BUILD_DIR/windows-requirements.txt"
python -m pip install --target "$BUILD_DIR/win-wheels" --only-binary=:all: --no-deps \
  --platform win_amd64 --implementation cp --python-version 3.14 \
  -r "$BUILD_DIR/windows-requirements.txt"
curl -fL https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip \
  -o "$BUILD_DIR/python-3.14.11-embed-amd64.zip"
python tools/build_windows_cross.py \
  --python-embed "$BUILD_DIR/python-3.14.11-embed-amd64.zip" \
  --wheel-tree "$BUILD_DIR/win-wheels" --output dist/windows-rc
```

Для повторной сборки укажите новую выходную папку. Используйте
`--gcc`, `--windres`, `--makensis`, если ваши инструменты находятся
в другом каталоге. Скрипт проверяет хеш встроенного Python, точные версии
пакетов, разрядность PE и наличие импортируемых DLL в пакете или в Windows,
а также CRC portable-архива. Проверка импортов не заменяет запуск на Windows.
Версия приложения берётся из `core/app_version.py`. Результат:
`KeeneticManager-<версия>-portable.zip`, `KeeneticManager-<версия>-Setup.exe`
и `SHA256SUMS.txt`. Подпись подлинности не создаётся. Для повторяемости
используйте те же версии инструментов; контрольные суммы подтверждают
содержимое конкретной сборки.

## Проверка тех же файлов на Windows

Ручной запуск workflow **Windows release artifacts** собирает ZIP и Setup один
раз, передаёт те же файлы на отдельную Windows x64, проверяет SHA-256 и
запускает их. Workflow не создаёт релиз. Для публикации берите пакет
`windows-tested-…`, а не промежуточный `windows-candidate-…` или заново
собранный файл. CI проверяет запуск приложения через его Windows EXE,
выбор пути через `/D=`, SHA-256 каждого установленного файла, отказ при
занятых файлах и сохранение тестовой записи в SQLite при обновлении и
удалении. Окно выбора папки и галочку «Создать ярлык на рабочем столе»
нужно дополнительно проверить вручную.

Уже собранную пару можно прогнать отдельно на чистой одноразовой Windows x64
с PowerShell 7, из исходников **той же версии**:

```powershell
pwsh -File .\tools\verify_windows_cross.ps1 -ArtifactsRoot 'D:\Test Assets' -DisposableVm
```

В каталоге должны лежать ZIP, Setup и их `SHA256SUMS.txt`. Не запускайте этот
тест в своём рабочем профиле Windows: он выполняет настоящий цикл установки.
Для проверки обновления с опубликованной 1.1.0-rc1 добавьте
`-PreviousSetup 'D:\Test Assets\KeeneticManager-1.1.0-rc1-Setup.exe'`.
Скрипт сравнит предыдущий Setup с сохранённой SHA-256 перед запуском.
На hosted Windows этот сценарий включён по умолчанию в параметрах workflow.
Эта проверка не заменяет работу с реальным Keenetic и ручную проверку тем.

Лицензии и ссылки на исходники сторонних компонентов добавляются в каждую
сборку в папку `THIRD-PARTY`. Настройки, базы, журналы и пароли в пакеты
не включаются.
