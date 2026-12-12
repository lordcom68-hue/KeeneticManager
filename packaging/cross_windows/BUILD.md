# Сборка Windows x64 RC на Linux

Этим способом собираются portable ZIP и NSIS Setup для предварительной версии.
Системный Python у пользователя не нужен: приложение использует приложенный
CPython 3.14.11 x64 и динамические библиотеки Qt. Установщик использует меню
«Пуск» и профиль **Keenetic Manager Preview**, отдельные от обычной версии.
ZIP распаковывается целиком и хранит свои данные в папке `data`.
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
пакетов, разрядность и зависимости PE, а также CRC portable-архива.
Версия приложения берётся из `core/app_version.py`. Результат:
`KeeneticManager-<версия>-portable.zip`, `KeeneticManager-<версия>-Setup.exe`
и `SHA256SUMS.txt`. Подпись подлинности не создаётся. Для повторяемости
используйте те же версии инструментов; контрольные суммы подтверждают
содержимое конкретной сборки.

На Windows откройте отдельно извлечённую portable-версию, затем запустите
установщик и проверьте ярлык. Сравните открытие окна, переключение тем,
вход к своему роутеру и историю доступности. Проверка структуры на Linux
не заменяет этот запуск.

Лицензии и ссылки на исходники сторонних компонентов добавляются в каждую
сборку в папку `THIRD-PARTY`. Настройки, базы, журналы и пароли в пакеты
не включаются.
