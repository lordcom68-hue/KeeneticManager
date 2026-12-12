from __future__ import annotations

import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, QSettings, Qt, QTimer, Signal  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.database import Database  # noqa: E402
from core.router_status_worker import RouterStatusWorker  # noqa: E402
from core.services.router_availability import (  # noqa: E402
    AvailabilityObservation,
    RouterAvailabilityTracker,
    probe_target,
)
from core.services.router_availability_store import HISTORY_LIMIT  # noqa: E402
from ui.dialogs.router_availability_history import RouterAvailabilityHistoryDialog  # noqa: E402
from ui.main_window import MainWindow  # noqa: E402

LOCAL_IP = "192.0.2.43"
LOCAL_URL = f"http://{LOCAL_IP}"
KEENDNS = "office.example.invalid"
KEENDNS_URL = f"https://{KEENDNS}"
EPOCH_MS = 1_760_000_000_000


def add_router(db, *, name="Test", local_ip=LOCAL_IP, keendns=KEENDNS, mode="auto"):
    return db.add_router(name, local_ip, keendns, mode, "admin", None)


class AvailabilityTrackerTests(unittest.TestCase):
    def setUp(self):
        self.tracker = RouterAvailabilityTracker(enabled=True, freshness_seconds=6.0)

    def observe(self, at, online, route=None):
        return self.tracker.observe(
            1,
            online,
            route,
            monotonic_now=at,
            observed_at_ms=EPOCH_MS + int(at * 1000),
        )

    def test_only_baseline_availability_and_route_changes_emit_events(self):
        self.assertEqual(self.tracker.snapshot(1, monotonic_now=0).state, "unknown")
        self.assertEqual(self.observe(0.0, True, "local").kind, "initial")
        self.assertIsNone(self.observe(1.0, True, "local"))
        event = self.observe(2.0, True, "keendns")
        self.assertEqual((event.kind, event.route), ("route", "keendns"))
        self.assertEqual(self.observe(3.0, False).kind, "state")
        self.assertIsNone(self.observe(6.0, False))
        self.assertEqual(self.tracker.snapshot(1, monotonic_now=7.0).unavailable_seconds, 4)
        self.assertEqual(self.observe(8.0, True, "keendns").kind, "state")
        self.assertIsNone(self.tracker.snapshot(1, monotonic_now=8).unavailable_seconds)

    def test_expiry_and_explicit_stale_interrupt_current_unavailable_duration(self):
        self.observe(0, False)
        self.tracker.mark_stale(1)
        self.assertEqual(self.tracker.snapshot(1, monotonic_now=4).state, "stale")
        self.assertIsNone(self.observe(5, False))
        self.assertEqual(self.tracker.snapshot(1, monotonic_now=6).unavailable_seconds, 1)
        self.assertEqual(self.tracker.snapshot(1, monotonic_now=11).state, "stale")
        self.assertIsNone(self.observe(20, False))
        self.assertEqual(self.tracker.snapshot(1, monotonic_now=20).unavailable_seconds, 0)

    def test_disabled_does_not_record_and_resumed_starts_a_new_baseline(self):
        self.observe(0, False)
        self.tracker.set_enabled(False)
        self.assertEqual(self.tracker.snapshot(1, monotonic_now=1).state, "paused")
        self.assertIsNone(self.observe(20, False))
        self.tracker.set_enabled(True)
        self.assertEqual(self.tracker.snapshot(1, monotonic_now=21).state, "unknown")
        self.assertEqual(self.observe(24, False).kind, "initial")
        self.assertEqual(self.tracker.snapshot(1, monotonic_now=25).unavailable_seconds, 1)

    def test_removing_or_rebinding_a_profile_clears_live_state(self):
        self.observe(0, True, "local")
        self.tracker.retain(set())
        self.assertEqual(self.tracker.snapshot(1, monotonic_now=1).state, "unknown")
        self.assertEqual(self.observe(2, True, "local").kind, "initial")


class AvailabilityStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.sqlite"
        self.db = Database(database_path=self.path)
        self.router_id = add_router(self.db)
        self.target = probe_target(self.db.get_router(self.router_id))
        self.store = self.db.availability_history

    def event(self, *, when=EPOCH_MS, online=True, route="local", kind="initial", rid=None):
        return AvailabilityObservation(rid or self.router_id, when, kind, online, route)

    def append(self, event):
        return self.store.append([(event, self.target)])

    def edit(self, *, name="Renamed", ip=LOCAL_IP, dns=KEENDNS, mode="auto"):
        self.db.update_router(self.router_id, name, ip, dns, mode, "admin", None)

    def test_reopen_retains_transitions_in_observation_order_but_no_live_state(self):
        self.append(self.event())
        self.append(self.event(when=EPOCH_MS - 1000, kind="route", route="keendns"))
        self.append(self.event(when=EPOCH_MS + 1000, kind="state", online=False, route=None))
        reopened = Database(database_path=self.path)
        rows = reopened.availability_history.recent(self.router_id)
        self.assertEqual(
            [row.observed_at_ms for row in rows], [EPOCH_MS + 1000, EPOCH_MS - 1000, EPOCH_MS]
        )
        self.assertEqual([row.kind for row in rows], ["state", "route", "initial"])
        self.assertEqual(reopened.availability_history.last_route(self.router_id), "keendns")
        self.assertEqual(rows[0].route, "keendns")
        tracker = RouterAvailabilityTracker(enabled=True, freshness_seconds=6)
        self.assertEqual(tracker.snapshot(self.router_id, monotonic_now=900).state, "unknown")

    def test_retention_is_per_router_and_carries_last_reply_route(self):
        other = add_router(self.db, name="Other", keendns="other.example.invalid")
        other_target = probe_target(self.db.get_router(other))
        self.store.append([(self.event(rid=other, route="keendns"), other_target)])
        self.append(self.event())
        self.store.append(
            [
                (self.event(when=EPOCH_MS + i, online=False, route=None), self.target)
                for i in range(1, HISTORY_LIMIT + 12)
            ]
        )
        recent = self.store.recent(self.router_id)
        self.assertEqual(len(recent), HISTORY_LIMIT)
        self.assertEqual(recent[0].observed_at_ms, EPOCH_MS + HISTORY_LIMIT + 11)
        self.assertTrue(all(not row.online and row.route == "local" for row in recent))
        self.assertEqual(self.store.last_route(other), "keendns")
        self.assertEqual(len(self.store.recent(other)), 1)

    def test_rename_retains_history_target_edit_resets_and_rejects_queued_data(self):
        self.append(self.event())
        self.edit()
        self.assertEqual(len(self.store.recent(self.router_id)), 1)
        self.edit(ip="192.0.2.99")
        self.assertEqual(self.store.recent(self.router_id), [])
        self.assertIsNone(self.store.last_route(self.router_id))
        self.assertEqual(self.append(self.event()), set())
        new_target = probe_target(self.db.get_router(self.router_id))
        self.store.append([(self.event(), new_target)])
        self.edit(ip="192.0.2.99", mode="local")
        self.assertEqual(self.store.recent(self.router_id), [])

    def test_failed_target_edit_rolls_back_history_deletion_with_profile(self):
        self.append(self.event())
        with self.assertRaises(RuntimeError):
            with self.db.connection() as connection:
                connection.execute(
                    "UPDATE routers SET local_ip = '192.0.2.99' WHERE id = ?",
                    (self.router_id,),
                )
                raise RuntimeError("synthetic transaction failure")
        self.assertEqual(len(self.store.recent(self.router_id)), 1)
        self.assertEqual(probe_target(self.db.get_router(self.router_id)), self.target)

    def test_delete_cascades_and_stale_queued_event_cannot_recreate_a_profile(self):
        self.append(self.event())
        self.db.delete_router(self.router_id)
        self.assertEqual(self.store.recent(self.router_id), [])
        self.assertEqual(self.append(self.event()), set())

    def test_new_history_rows_contain_only_id_utc_state_and_safe_route(self):
        self.append(self.event())
        with self.db.connection() as connection:
            columns = [
                column["name"]
                for column in connection.execute("PRAGMA table_info(router_availability_history)")
            ]
            row = tuple(connection.execute("SELECT * FROM router_availability_history").fetchone())
        self.assertEqual(
            columns, ["id", "router_id", "observed_at_ms", "kind", "online", "last_route"]
        )
        self.assertEqual(row[1:], (self.router_id, EPOCH_MS, "initial", 1, "local"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.append(self.event(route=KEENDNS_URL))
        self.assertEqual(len(self.store.recent(self.router_id)), 1)

    def test_migration_from_280_keeps_old_status_and_does_not_invent_history(self):
        old_path = self.path.with_name("schema-280.sqlite")
        with closing(sqlite3.connect(old_path)) as connection, connection:
            connection.execute("""
                CREATE TABLE routers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
                    local_ip TEXT, keendns TEXT, connection_mode TEXT NOT NULL DEFAULT 'auto',
                    username TEXT NOT NULL DEFAULT 'admin', credential_ref TEXT,
                    group_name TEXT DEFAULT '', sort_order INTEGER NOT NULL DEFAULT 0,
                    status INTEGER NOT NULL DEFAULT 0, last_seen TEXT
                )
            """)
            connection.execute("""
                INSERT INTO routers (name, local_ip, status, last_seen, sort_order)
                VALUES ('Z', '192.0.2.66', 1, '2026-01-02 01:00:00', 0),
                       ('A', '192.0.2.77', 0, NULL, 1)
            """)
            connection.execute("PRAGMA user_version = 280")
        with patch.object(Database, "vacuum_database") as vacuum:
            migrated = Database(database_path=old_path)
        vacuum.assert_not_called()
        self.assertEqual(migrated.get_schema_snapshot()["user_version"], 281)
        self.assertEqual([row["name"] for row in migrated.get_routers()], ["Z", "A"])
        self.assertEqual(migrated.get_router(1)["last_seen"], "2026-01-02 01:00:00")
        self.assertEqual(migrated.get_router(1)["status"], 1)
        self.assertEqual(migrated.availability_history.recent(1), [])


class AvailabilityQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.db = Database(database_path=root / "test.sqlite")
        self.router_id = add_router(self.db)
        self.second = add_router(
            self.db, name="Other", local_ip="192.0.2.55", keendns="", mode="local"
        )
        self.settings = QSettings(str(root / "test.ini"), QSettings.Format.IniFormat)
        self._open_window()
        self.seconds = 0.0
        self.controller._monotonic = lambda: self.seconds

    def _open_window(self):
        with (
            patch("ui.main_window.Database", return_value=self.db),
            patch("ui.main_window.create_application_settings", return_value=self.settings),
            patch.object(RouterStatusWorker, "start"),
        ):
            self.window = MainWindow()
        self.addCleanup(self._close_window, self.window)
        self.controller = self.window.availability_controller
        self.panel = self.window.router_sidebar.availability_panel
        self.worker = self.window.router_status_worker
        self.window.show()
        self.app.processEvents()
        self.window.select_router_by_id(self.router_id)

    def _close_window(self, window):
        if not window.isVisible():
            return
        window.availability_controller.stop()
        window._shutdown_ready = True
        window.close()
        self.app.processEvents()

    def generation(self, rid=None):
        rid = rid if rid is not None else self.router_id
        profiles, _paused, _forced = self.worker._snapshot()
        return next(generation for key, generation in profiles if key == rid)

    def observe(self, online, address="", *, rid=None, generation=None):
        rid = rid if rid is not None else self.router_id
        generation = generation if generation is not None else self.generation(rid)
        self.worker.observation.emit(rid, generation, online, address)

    def history(self):
        self.controller.flush_pending()
        return self.db.availability_history.recent(self.router_id)

    def test_actual_history_button_opens_scoped_qt_table_without_raw_addresses(self):
        self.observe(True, LOCAL_URL)
        self.observe(True, KEENDNS_URL)
        self.observe(False)
        self.observe(True, "http://192.0.2.55", rid=self.second)
        captured = {}

        def inspect():
            dialog = self.app.activeModalWidget()
            if isinstance(dialog, RouterAvailabilityHistoryDialog):
                captured["rows"] = [
                    tuple(dialog.table.item(row, column).text() for column in range(3))
                    for row in range(dialog.table.rowCount())
                ]
                dialog.reject()
            else:
                for widget in self.app.topLevelWidgets():
                    if isinstance(widget, RouterAvailabilityHistoryDialog):
                        widget.reject()

        QTimer.singleShot(10, inspect)
        self.panel.history_button.click()
        rows = captured["rows"]
        self.assertEqual(len(rows), 3)
        self.assertEqual([row[2] for row in rows], ["KeenDNS", "KeenDNS", "Локально"])
        self.assertIn("недоступен", rows[0][1])
        self.assertIn("маршрут", rows[1][1])
        self.assertNotIn(LOCAL_IP, str(rows))
        self.assertNotIn(KEENDNS, str(rows))
        self.window.select_router_by_id(self.second)
        self.assertEqual(self.panel.route_label.text(), "Последний ответ: Локально")

    def test_no_io_for_thousand_unchanged_probes_and_ui_duration_renews(self):
        self.observe(True, LOCAL_URL)
        self.assertEqual(len(self.history()), 1)
        with (
            patch.object(self.db, "connect", wraps=self.db.connect) as connects,
            patch.object(
                self.db.availability_history, "append", wraps=self.db.availability_history.append
            ) as writes,
        ):
            for _ in range(1_000):
                self.observe(True, LOCAL_URL)
            self.controller.flush_pending()
            connects.assert_not_called()
            writes.assert_not_called()
        self.observe(False)
        self.seconds = 3.0
        self.observe(False)
        self.seconds = 6.0
        self.controller.render()
        self.assertIn("6 с", self.panel.status_label.text())
        self.assertEqual(len(self.history()), 2)

    def test_stale_errors_dont_log_old_route_or_count_downtime(self):
        self.observe(True, LOCAL_URL)
        generation = self.generation()
        self.worker.freshness_changed.emit(self.router_id, generation, True)
        self.observe(True, LOCAL_URL)  # Debounce carries the previous result.
        self.assertIn("устарели", self.panel.status_label.text())
        self.assertEqual(len(self.history()), 1)
        self.worker.freshness_changed.emit(self.router_id, generation, False)
        self.observe(False)
        self.seconds = 2.0
        self.controller.render()
        self.assertIn("2 с", self.panel.status_label.text())
        self.worker.freshness_changed.emit(self.router_id, generation, True)
        self.assertIn("устарели", self.panel.status_label.text())
        self.assertEqual(
            self.window.router_items_by_id[self.router_id].data(self.window.ROUTER_STATUS_ROLE),
            "stale",
        )
        self.assertEqual(len(self.history()), 2)

    def test_reopen_and_pause_show_no_accumulated_unavailable_time(self):
        self.observe(True, LOCAL_URL)
        self.observe(False)
        self.assertEqual(len(self.history()), 2)
        self.window.reachability_checkbox.setChecked(False)
        self.seconds = 3_600
        self.observe(False)
        self.assertIn("приостановлена", self.panel.status_label.text())
        self.assertEqual(len(self.history()), 2)
        self._close_window(self.window)
        self._open_window()
        self.assertIn("приостановлена", self.panel.status_label.text())
        self.window.reachability_checkbox.setChecked(True)
        self.assertIn("первую проверку", self.panel.status_label.text())
        self.assertEqual(self.panel.route_label.text(), "Последний ответ: Локально")
        self.observe(False)
        self.assertIn("0 с", self.panel.status_label.text())
        self.assertEqual(self.history()[0].kind, "initial")

    def test_target_change_and_deletion_discard_old_queued_observations(self):
        generation = self.generation()
        self.observe(True, LOCAL_URL)
        self.db.update_router(
            self.router_id,
            "Edited",
            "192.0.2.99",
            "",
            "local",
            "admin",
            None,
        )
        self.window.load_routers()
        self.observe(False, generation=generation)
        self.assertEqual(self.panel.route_label.text(), "Последний ответ: —")
        self.assertEqual(self.history(), [])
        self.observe(True, "http://192.0.2.99")
        self.db.delete_router(self.router_id)
        self.window.load_routers()
        self.assertEqual(self.history(), [])
        self.window.search_input.setText("not a visible router")
        self.assertFalse(self.panel.history_button.isEnabled())

    def test_sqlite_busy_retries_batch_without_duplicate_rows(self):
        self.observe(True, LOCAL_URL)
        append = self.db.availability_history.append

        def temporarily_busy(batch):
            if write.call_count == 1:
                raise sqlite3.OperationalError("busy")
            return append(batch)

        with patch.object(
            self.db.availability_history,
            "append",
            side_effect=temporarily_busy,
        ) as write:
            self.controller.flush_pending()
            self.assertEqual(write.call_count, 1)
            self.assertGreaterEqual(self.controller._write_timer.remainingTime(), 0)
            batch = write.call_args.args[0]
            self.controller.flush_pending()
            self.assertEqual(write.call_args.args[0], batch)
        self.assertEqual(len(self.history()), 1)

    def test_online_panel_expires_without_a_worker_signal(self):
        self.observe(True, LOCAL_URL)
        self.assertIn("доступен", self.panel.status_label.text())
        self.assertTrue(self.controller._display_timer.isActive())
        # No new observation or worker stale signal is sent. The selected
        # view must still render its own expired lease.
        self.seconds += self.worker.freshness_seconds + 0.1
        for _ in range(60):
            if "устарели" in self.panel.status_label.text():
                break
            QTest.qWait(25)
        self.assertIn("устарели", self.panel.status_label.text())
        self.assertFalse(self.controller._display_timer.isActive())

    def test_window_close_does_not_drop_transitions_beyond_the_normal_batch(self):
        for index in range(150):
            if index % 2 == 0:
                self.observe(True, LOCAL_URL)
            else:
                self.observe(False)
        with patch.object(
            self.db.availability_history, "append", wraps=self.db.availability_history.append
        ) as writes:
            self._close_window(self.window)
        writes.assert_called_once()
        self.assertEqual(len(writes.call_args.args[0]), 150)
        events = self.db.availability_history.recent(self.router_id)
        self.assertEqual(len(events), 150)
        self.assertFalse(events[0].online)
        self.assertEqual(len(self.controller._pending), 0)

    def test_transition_burst_is_persisted_by_one_timer_batch(self):
        with patch.object(
            self.db.availability_history,
            "append",
            wraps=self.db.availability_history.append,
        ) as writes:
            self.observe(True, LOCAL_URL)
            self.observe(True, KEENDNS_URL)
            self.observe(False)
            writes.assert_not_called()
            for _ in range(30):
                if writes.called:
                    break
                QTest.qWait(25)
            self.assertEqual(writes.call_count, 1)
            self.assertEqual(len(writes.call_args.args[0]), 3)
        self.assertEqual(len(self.db.availability_history.recent(self.router_id)), 3)


class AvailabilityWorkerFreshnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_confirmed_offline_expires_if_next_read_only_probe_never_completes(self):
        class StubWorker(RouterStatusWorker):
            attempted = 0

            def _new_probe(self, _manager, _profile, _tls, parent):
                self.attempted += 1
                first = self.attempted == 1

                class StubProbe(QObject):
                    finished = Signal(bool, str)

                    def start(self):
                        if first:
                            self.finished.emit(False, "")

                    def cancel(self):
                        pass

                return StubProbe(parent)

        worker = StubWorker(interval_seconds=1.0, timeout_seconds=0.5)
        worker.set_routers([{"id": 1, "local_ip": LOCAL_IP}])
        seen = []
        stale = threading.Event()
        worker.observation.connect(
            lambda _rid, _gen, online, _address: seen.append(online),
            Qt.ConnectionType.DirectConnection,
        )
        worker.freshness_changed.connect(
            lambda _rid, _gen, outdated: stale.set() if outdated else None,
            Qt.ConnectionType.DirectConnection,
        )
        worker.start()
        try:
            self.assertTrue(stale.wait(4))
            self.assertEqual(seen, [False])
            self.assertGreaterEqual(worker.attempted, 2)
        finally:
            worker.stop()
            self.assertTrue(worker.wait(2_000))


if __name__ == "__main__":
    unittest.main()
