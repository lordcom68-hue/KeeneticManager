"""Start Keenetic Manager with its adjacent Windows runtime."""
import ctypes
import os
from pathlib import Path

APP = Path(__file__).resolve().parent
ROOT = APP.parent
PACKAGES = ROOT / "runtime" / "Lib" / "site-packages"
QT = PACKAGES / "PySide6"
_dll_dirs = []

def launch():
    for directory in (ROOT / "runtime", QT, PACKAGES / "shiboken6"):
        _dll_dirs.append(os.add_dll_directory(str(directory)))
    os.environ["QT_PLUGIN_PATH"] = str(QT / "plugins")
    # User's other Qt installs must not supply an incompatible Windows plugin.
    os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = str(QT / "plugins" / "platforms")
    from core.portable_runtime import configure_portable_environment
    # Source-mode Python: call explicitly so the public app code stays unchanged.
    configure_portable_environment(executable_path=ROOT / "KeeneticManager.exe", frozen=True)
    from main import main
    return main()

if __name__ == "__main__":
    try:
        result = launch()
    except Exception as exc:
        detail = type(exc).__name__
        if isinstance(exc, ModuleNotFoundError) and exc.name:
            detail += ": " + exc.name
        if getattr(exc, "winerror", None):
            detail += " (Windows error " + str(exc.winerror) + ")"
        if not os.environ.get("KEENETIC_MANAGER_RELEASE_SMOKE_TEST_MS"):
            ctypes.windll.user32.MessageBoxW(None, "Не удалось запустить приложение. Распакуйте весь архив в отдельную папку.\n\n" + detail, "Keenetic Manager Preview", 0x10)
        result = 1
    raise SystemExit(result)
