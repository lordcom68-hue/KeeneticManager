from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from core.keenetic_client import KeeneticClient
from core.services.runtime_paths import (
    APP_DATA_DIR,
    DIAGNOSTICS_EXPORT_DIR,
    DIAGNOSTICS_HISTORY_DIR,
    LOGS_DIR,
    PROJECT_ROOT,
    migrate_legacy_database,
)


def _set_router_name(path: Path, name: str) -> None:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("CREATE TABLE IF NOT EXISTS routers (name TEXT)")
        connection.execute("DELETE FROM routers")
        connection.execute("INSERT INTO routers VALUES (?)", (name,))


def _get_router_names(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as connection:
        return [row[0] for row in connection.execute("SELECT name FROM routers ORDER BY rowid")]


class RuntimeStorageTests(unittest.TestCase):
    def test_runtime_files_are_not_stored_in_source_tree(self) -> None:
        self.assertNotEqual(APP_DATA_DIR, PROJECT_ROOT)
        self.assertTrue(APP_DATA_DIR in DIAGNOSTICS_HISTORY_DIR.parents)
        self.assertTrue(APP_DATA_DIR in DIAGNOSTICS_EXPORT_DIR.parents)
        self.assertTrue(APP_DATA_DIR in LOGS_DIR.parents)

    def test_legacy_database_is_copied_once_without_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            legacy = root / "legacy" / "routers.db"
            target = root / "data" / "routers.db"
            legacy.parent.mkdir(parents=True)
            _set_router_name(legacy, "first database")

            self.assertTrue(
                migrate_legacy_database(target=target, legacy=legacy)
            )
            self.assertEqual(_get_router_names(target), ["first database"])

            _set_router_name(legacy, "changed legacy database")
            self.assertFalse(
                migrate_legacy_database(target=target, legacy=legacy)
            )
            self.assertEqual(_get_router_names(target), ["first database"])

    def test_newer_legacy_database_replaces_unmarked_initial_copy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            legacy = root / "legacy" / "routers.db"
            target = root / "data" / "routers.db"
            legacy.parent.mkdir(parents=True)
            target.parent.mkdir(parents=True)
            _set_router_name(target, "initial copy")
            _set_router_name(legacy, "latest legacy database")

            os.utime(target, ns=(1_000_000_000, 1_000_000_000))
            os.utime(legacy, ns=(2_000_000_000, 2_000_000_000))

            self.assertTrue(
                migrate_legacy_database(target=target, legacy=legacy)
            )
            self.assertEqual(
                _get_router_names(target),
                ["latest legacy database"],
            )
            self.assertEqual(
                _get_router_names(target.with_name("routers.pre_legacy_migration.db")),
                ["initial copy"],
            )
            self.assertFalse(
                migrate_legacy_database(target=target, legacy=legacy)
            )

    def test_freshest_versioned_database_is_selected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            older = root / "old" / "routers.db"
            newer = root / "new" / "routers.db"
            target = root / "stable" / "routers.db"
            older.parent.mkdir(parents=True)
            newer.parent.mkdir(parents=True)
            _set_router_name(older, "older")
            _set_router_name(newer, "newer")
            os.utime(older, ns=(1_000_000_000, 1_000_000_000))
            os.utime(newer, ns=(2_000_000_000, 2_000_000_000))

            self.assertTrue(
                migrate_legacy_database(
                    target=target,
                    legacy_candidates=(older, newer),
                )
            )
            self.assertEqual(_get_router_names(target), ["newer"])

    def test_committed_legacy_wal_is_migrated_even_before_checkpoint(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            legacy = root / "legacy.db"
            fallback = root / "fallback.db"
            target = root / "current" / "routers.db"
            _set_router_name(legacy, "before WAL")
            _set_router_name(fallback, "less recent")
            with closing(sqlite3.connect(legacy)) as writer:
                writer.execute("PRAGMA journal_mode = WAL")
                writer.execute("PRAGMA wal_autocheckpoint = 0")
                writer.execute("INSERT INTO routers VALUES ('committed only in WAL')")
                writer.commit()
                os.utime(legacy, ns=(1_000_000_000, 1_000_000_000))
                os.utime(fallback, ns=(2_000_000_000, 2_000_000_000))
                self.assertTrue(
                    migrate_legacy_database(target=target, legacy_candidates=(legacy, fallback))
                )
                self.assertEqual(_get_router_names(target), ["before WAL", "committed only in WAL"])
                self.assertTrue(legacy.with_name("legacy.db-wal").is_file())
                self.assertFalse(target.with_name("routers.db-wal").exists())

    def test_active_target_is_not_replaced_under_a_wal(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "stable.db"
            legacy = root / "legacy.db"
            _set_router_name(target, "keep me")
            _set_router_name(legacy, "newer metadata")
            with closing(sqlite3.connect(target)) as writer:
                writer.execute("PRAGMA journal_mode = WAL")
                writer.execute("PRAGMA wal_autocheckpoint = 0")
                writer.execute("INSERT INTO routers VALUES ('target live')")
                writer.commit()
                case_time = target.with_name("stable.db-wal").stat().st_mtime_ns + 10_000_000_000
                os.utime(legacy, ns=(case_time, case_time))
                self.assertFalse(migrate_legacy_database(target=target, legacy=legacy))
                self.assertEqual(_get_router_names(target), ["keep me", "target live"])
                self.assertFalse((root / ".legacy_migration_complete").exists())

    def test_corrupt_legacy_does_not_replace_existing_profile(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "stable.db"
            legacy = root / "legacy.db"
            _set_router_name(target, "keep me")
            legacy.write_bytes(b"not SQLite")
            os.utime(target, ns=(1_000_000_000, 1_000_000_000))
            os.utime(legacy, ns=(2_000_000_000, 2_000_000_000))
            with self.assertRaises(sqlite3.DatabaseError):
                migrate_legacy_database(target=target, legacy=legacy)
            self.assertEqual(_get_router_names(target), ["keep me"])
            self.assertFalse((root / ".legacy_migration_complete").exists())

    def test_hardware_guard_log_redacts_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = {
                "show": {"hardware": {}},
                "password": "router-secret",
                "nested": {
                    "access_token": "session-secret",
                    "url": "https://admin:uri-secret@example.invalid/rci/",
                },
            }

            with patch("core.keenetic_client.LOGS_DIR", root):
                KeeneticClient.log_hardware_guard_event(
                    "POST",
                    "https://router.invalid/rci/",
                    payload,
                )

            text = (root / "hardware_guard.log").read_text(
                encoding="utf-8"
            )
            self.assertNotIn("router-secret", text)
            self.assertNotIn("session-secret", text)
            self.assertNotIn("uri-secret", text)
            self.assertIn("[REDACTED]", text)


if __name__ == "__main__":
    unittest.main()
