from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from core.app_profile import (
    APP_STORAGE_NAMESPACE,
    LEGACY_STORAGE_NAMESPACES,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _resolve_app_data_dir() -> Path:
    override = os.environ.get("KEENETIC_MANAGER_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()

    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA", "").strip()
        if base:
            return Path(base) / APP_STORAGE_NAMESPACE
        return (
            Path.home()
            / "AppData"
            / "Local"
            / APP_STORAGE_NAMESPACE
        )

    xdg_data_home = os.environ.get("XDG_DATA_HOME", "").strip()
    if xdg_data_home:
        return Path(xdg_data_home) / APP_STORAGE_NAMESPACE
    return Path.home() / ".local" / "share" / APP_STORAGE_NAMESPACE


APP_DATA_DIR = _resolve_app_data_dir()
DATABASE_DIR = APP_DATA_DIR / "database"
DIAGNOSTICS_HISTORY_DIR = APP_DATA_DIR / "diagnostics_history"
DIAGNOSTICS_EXPORT_DIR = APP_DATA_DIR / "diagnostics"
LOGS_DIR = APP_DATA_DIR / "logs"
CACHE_DIR = APP_DATA_DIR / "cache"
CRASH_LOG_PATH = LOGS_DIR / "crash_report.jsonl"
FATAL_LOG_PATH = LOGS_DIR / "fatal_python.log"
LEGACY_DATABASE_DIR = PROJECT_ROOT / "database"


def _last_database_write(path: Path) -> int:
    latest = path.stat().st_mtime_ns
    try:
        # WAL can contain all recent committed changes, even before a
        # checkpoint touches the main database.
        latest = max(latest, path.with_name(f"{path.name}-wal").stat().st_mtime_ns)
    except FileNotFoundError:
        pass
    return latest


def _snapshot_sqlite(source: Path, destination: Path) -> None:
    deadline = monotonic() + 5.0

    def progress(status: int, _remaining: int, _total: int) -> None:
        if status != sqlite3.SQLITE_DONE and monotonic() >= deadline:
            raise sqlite3.OperationalError("Не удалось получить согласованную копию SQLite.")

    with (
        closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25)) as reader,
        closing(sqlite3.connect(destination, timeout=0.25)) as writer,
    ):
        reader.backup(writer, pages=128, progress=progress, sleep=0.05)
        # The staged file must be self-contained before it is renamed.
        writer.execute("PRAGMA journal_mode = DELETE").fetchone()


def migrate_legacy_database(
    *,
    target: Path | None = None,
    legacy: Path | None = None,
    legacy_candidates: tuple[Path, ...] | None = None,
) -> bool:
    """Copy the freshest legacy database once, preserving the prior target."""
    target_path = (
        Path(target)
        if target is not None
        else DATABASE_DIR / "routers.db"
    )
    if legacy is not None:
        candidates = (Path(legacy),)
    elif legacy_candidates is not None:
        candidates = tuple(Path(path) for path in legacy_candidates)
    else:
        candidates = (
            LEGACY_DATABASE_DIR / "routers.db",
            *(
                APP_DATA_DIR.parent
                / namespace
                / "database"
                / "routers.db"
                for namespace in LEGACY_STORAGE_NAMESPACES
                if namespace != APP_STORAGE_NAMESPACE
            ),
        )

    marker_path = target_path.parent / ".legacy_migration_complete"
    if marker_path.is_file():
        return False

    existing_candidates = tuple(
        path for path in candidates if path.is_file() and path.resolve() != target_path.resolve()
    )
    if not existing_candidates:
        return False
    legacy_path = max(existing_candidates, key=_last_database_write)

    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_exists = target_path.is_file()
    if target_exists and _last_database_write(target_path) >= _last_database_write(legacy_path):
        marker_path.write_text(
            "Existing user database is newer than the legacy copy.\n", encoding="utf-8",
        )
        return False

    def target_has_sidecars() -> bool:
        return any(
            target_path.with_name(f"{target_path.name}{suffix}").exists()
            for suffix in ("-wal", "-shm", "-journal")
        )

    # Replacing the main file of an active destination could attach unrelated
    # journaling data to it. Leave the existing instance untouched.
    if target_has_sidecars():
        return False
    with TemporaryDirectory(prefix=".sqlite-migration-", dir=target_path.parent) as stage:
        temporary = Path(stage) / "replacement.db"
        _snapshot_sqlite(legacy_path, temporary)
        if target_has_sidecars():
            return False
        if target_path.is_file():
            # Recheck after staging: another app may have written the target
            # during the copy.
            if not target_exists or _last_database_write(target_path) >= _last_database_write(legacy_path):
                return False
            backup_path = target_path.with_name(
                f"{target_path.stem}.pre_legacy_migration{target_path.suffix}"
            )
            if not backup_path.exists():
                prior = Path(stage) / "previous.db"
                _snapshot_sqlite(target_path, prior)
                if target_has_sidecars():
                    return False
                prior.replace(backup_path)
        temporary.replace(target_path)
    marker_path.write_text(
        (
            "Legacy database migration completed at "
            f"{datetime.now().astimezone().isoformat()}.\n"
        ),
        encoding="utf-8",
    )
    return True


def router_history_path(
    router_id: int | None,
    *,
    root: Path | None = None,
) -> Path:
    suffix = str(router_id) if router_id is not None else "unknown"
    directory = Path(root) if root is not None else DIAGNOSTICS_HISTORY_DIR
    return directory / f"connection_attempts_router_{suffix}.jsonl"


def router_snapshot_cache_path(
    router_id: int | None,
    *,
    root: Path | None = None,
) -> Path:
    suffix = str(router_id) if router_id is not None else "unknown"
    directory = Path(root) if root is not None else DIAGNOSTICS_HISTORY_DIR
    return directory / f"last_snapshot_router_{suffix}.json"


def router_operation_history_path(
    router_id: int | None,
    *,
    root: Path | None = None,
) -> Path:
    suffix = str(router_id) if router_id is not None else "unknown"
    directory = Path(root) if root is not None else LOGS_DIR
    return directory / f"operation_history_router_{suffix}.jsonl"


def router_compatibility_cache_path(
    router_id: int | None,
    *,
    root: Path | None = None,
) -> Path:
    suffix = str(router_id) if router_id is not None else "unknown"
    directory = Path(root) if root is not None else CACHE_DIR
    return directory / f"compatibility_router_{suffix}.json"


def router_self_check_path(
    router_id: int | None,
    *,
    root: Path | None = None,
) -> Path:
    suffix = str(router_id) if router_id is not None else "unknown"
    directory = Path(root) if root is not None else DIAGNOSTICS_HISTORY_DIR
    return directory / f"self_check_router_{suffix}.json"


def router_self_check_history_path(
    router_id: int | None,
    *,
    root: Path | None = None,
) -> Path:
    suffix = str(router_id) if router_id is not None else "unknown"
    directory = Path(root) if root is not None else DIAGNOSTICS_HISTORY_DIR
    return directory / f"self_check_history_router_{suffix}.json"


def firmware_catalog_path(
    *,
    root: Path | None = None,
) -> Path:
    directory = Path(root) if root is not None else CACHE_DIR
    return directory / "firmware_catalog.json"


def legacy_router_history_path(router_id: int | None) -> Path:
    """Return the pre-0.35.11 history path inside the source tree."""
    suffix = str(router_id) if router_id is not None else "unknown"
    return (
        PROJECT_ROOT
        / "diagnostics_history"
        / f"connection_attempts_router_{suffix}.jsonl"
    )


def legacy_router_snapshot_cache_path(router_id: int | None) -> Path:
    suffix = str(router_id) if router_id is not None else "unknown"
    return (
        PROJECT_ROOT
        / "diagnostics_history"
        / f"last_snapshot_router_{suffix}.json"
    )
