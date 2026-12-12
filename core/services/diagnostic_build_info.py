"""Report the executing application build without recording its filesystem path."""

from __future__ import annotations

import hashlib
import platform
import sys
from functools import lru_cache
from pathlib import Path

from core.app_version import APP_NAME, APP_VERSION


@lru_cache(maxsize=1)
def diagnostic_build_id() -> str:
    digest = hashlib.sha256()
    root = Path(__file__).resolve().parents[2]
    frozen = bool(getattr(sys, "frozen", False))
    try:
        if frozen:
            with Path(sys.executable).open("rb") as stream:
                for chunk in iter(lambda: stream.read(128 * 1024), b""):
                    digest.update(chunk)
        else:
            paths = [root / "main.py"]
            for name in ("core", "ui"):
                paths.extend(path for path in (root / name).rglob("*.py") if not path.is_symlink())
            for path in sorted(paths):
                digest.update(path.relative_to(root).as_posix().encode("utf-8"))
                digest.update(b"\0")
                digest.update(path.read_bytes())
                digest.update(b"\0")
    except OSError:
        return "unavailable"
    mode = "native" if frozen else "source"
    return f"{mode}-sha256:{digest.hexdigest()[:20]}"


def _qt_version() -> str:
    try:
        from PySide6.QtCore import qVersion
    except (ImportError, OSError):
        return "unavailable"
    return qVersion()


def diagnostic_runtime_metadata() -> dict[str, str]:
    return {
        "application": APP_NAME,
        "application_version": APP_VERSION,
        "build_id": diagnostic_build_id(),
        "qt_version": _qt_version(),
        "python": platform.python_version(),
        "platform": platform.system(),
    }
