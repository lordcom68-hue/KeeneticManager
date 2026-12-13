"""Read-only one-off checks using temporary data and synthetic router replies."""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, QSettings, Qt, QTimer, Signal  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.database import Database  # noqa: E402
from core.router_status_worker import RouterStatusWorker  # noqa: E402
from core.services.router_endpoint import router_probe_routes  # noqa: E402
from core.services.router_probe import RouterProbeResult  # noqa: E402
from tests.test_router_status_worker import CHALLENGE, http_fixture  # noqa: E402
from ui.main_window import MainWindow  # noqa: E402

DIRECT = Qt.ConnectionType.DirectConnection


class RoutePlanTests(unittest.TestCase):
    def test_strict_unconfigured_route_does_not_fall_back_to_other_saved_address(self):
        routes = router_probe_routes(
            {
                "connection_mode": "keendns",
                "local_ip": "192.0.2.1",
                "keendns": "",
            }
        )
        self.assertEqual(
            [(r.route, r.skipped) for r in routes],
            [
                ("local", "disabled"),
                ("keendns", "not_configured"),
            ],
        )
        self.assertTrue(all(r.endpoint is None for r in routes))

    def test_auto_uses_explicit_local_https_and_validates_remote_target(self):
        local, remote = router_probe_routes(
            {
                "local_ip": "https://[fd00::1]:8443",
                "keendns": "not-a-domain",
            }
        )
        self.assertEqual(local.endpoint.url, "https://[fd00::1]:8443")
        self.assertIsNone(remote.endpoint)
        self.assertEqual(remote.skipped, "invalid_address")


class ManualWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def worker(self, address=None):
        worker = RouterStatusWorker(paused=True)
        worker.set_routers([{"id": 1, "local_ip": address, "connection_mode": "local"}])
        self.addCleanup(self.stop_worker, worker)
        return worker

    def stop_worker(self, worker):
        worker.stop()
        self.assertTrue(worker.wait(1500))

    def capture_result(self, worker):
        done = threading.Event()
        results = []
        worker.manual_result.connect(lambda *args: (results.append(args), done.set()), DIRECT)
        observations = []
        worker.observation.connect(lambda *args: observations.append(args), DIRECT)
        return done, results, observations

    def test_read_only_wire_results_are_not_background_observations(self):
        cases = (
            ((401, CHALLENGE, b""), "confirmed"),
            ((401, {}, b""), "unconfirmed"),
            ((200, {"Content-Type": "text/html"}, b"<html>"), "unconfirmed"),
            ((302, {"Location": "/do-not-follow"}, b""), "redirect"),
            ((503, {}, b""), "http_error"),
        )
        for reply, expected in cases:
            with (
                self.subTest(expected=expected),
                http_fixture(lambda _path, reply=reply: reply) as (url, req),
            ):
                worker = self.worker(url)
                done, results, observations = self.capture_result(worker)
                worker.start()
                plan = worker.request_manual_check(1)
                try:
                    self.assertTrue(done.wait(2))
                    token, route, result = results[0]
                    self.assertEqual(
                        (token, route, result.outcome), (plan.token, "local", expected)
                    )
                    self.assertEqual(result.http_status, reply[0])
                    self.assertGreaterEqual(result.elapsed_ms, 0)
                    self.assertEqual(observations, [])
                    self.assertTrue(worker.is_paused())
                    self.assertEqual([path for path, _headers in req], ["/auth"])
                    self.assertNotIn("Cookie", req[0][1])
                    self.assertNotIn("Authorization", req[0][1])
                finally:
                    self.stop_worker(worker)

    def test_version_lookup_does_not_reuse_cookie_and_rejects_arbitrary_json(self):
        for payload, expected in (
            (b'{"release":"5.1","ndw":{}}', "confirmed"),
            (b'{"message":"not a router"}', "unconfirmed"),
        ):

            def reply(path, payload=payload):
                if path == "/auth":
                    return 200, {"Set-Cookie": "login=synthetic; Path=/"}, b""
                return 200, {"Content-Type": "application/json"}, payload

            with self.subTest(expected=expected), http_fixture(reply) as (url, req):
                worker = self.worker(url)
                done, results, observations = self.capture_result(worker)
                worker.start()
                worker.request_manual_check(1)
                try:
                    self.assertTrue(done.wait(2))
                    self.assertEqual(results[0][2].outcome, expected)
                    self.assertEqual([path for path, _ in req], ["/auth", "/rci/show/version"])
                    for _path, headers in req:
                        self.assertNotIn("Cookie", headers)
                        self.assertNotIn("Authorization", headers)
                    self.assertEqual(observations, [])
                finally:
                    self.stop_worker(worker)

    def test_timeout_applies_to_total_route_check_and_reports_once(self):
        entered = threading.Event()
        release = threading.Event()

        def reply(_path):
            entered.set()
            release.wait(3)
            return 401, CHALLENGE, b""

        with http_fixture(reply) as (url, _):
            worker = self.worker(url)
            worker.MANUAL_TIMEOUT_SECONDS = 0.2
            done, results, observations = self.capture_result(worker)
            worker.start()
            worker.request_manual_check(1)
            try:
                self.assertTrue(entered.wait(1))
                self.assertTrue(done.wait(1))
                self.assertEqual([result[2].outcome for result in results], ["timeout"])
                self.assertEqual(observations, [])
            finally:
                self.stop_worker(worker)
                release.set()

    def test_cancellation_drops_a_reply_in_flight_and_does_not_stop_worker(self):
        entered = threading.Event()
        release = threading.Event()

        def reply(_path):
            entered.set()
            release.wait(3)
            return 401, CHALLENGE, b""

        with http_fixture(reply) as (url, _):
            worker = self.worker(url)
            done, results, _observations = self.capture_result(worker)
            worker.start()
            plan = worker.request_manual_check(1)
            try:
                self.assertTrue(entered.wait(1))
                worker.cancel_manual_check(plan.token)
                release.set()
                self.assertFalse(done.wait(0.15))
                self.assertEqual(results, [])
                self.assertTrue(worker.isRunning())
            finally:
                self.stop_worker(worker)
                release.set()

    def test_worker_shutdown_does_not_wait_for_the_in_flight_manual_reply(self):
        entered = threading.Event()
        release = threading.Event()

        def reply(_path):
            entered.set()
            release.wait(3)
            return 401, CHALLENGE, b""

        with http_fixture(reply) as (url, _):
            worker = self.worker(url)
            worker.MANUAL_TIMEOUT_SECONDS = 5.0
            _done, results, _observations = self.capture_result(worker)
            worker.start()
            worker.request_manual_check(1)
            try:
                self.assertTrue(entered.wait(1))
                worker.stop()
                self.assertTrue(worker.wait(750))
                self.assertEqual(results, [])
            finally:
                release.set()


class ScriptedProbe(QObject):
    """Fake only the external HTTP responder, not the worker or the Qt UI."""

    endpoint_checked = Signal(object)
    finished = Signal(bool, str)
    started_urls: list[str] = []
    cancelled_urls: list[str] = []
    delay_ms = 10

    def __init__(self, _manager, endpoints, _timeout, _tls, parent):
        super().__init__(parent)
        (self.endpoint,) = endpoints
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._finish)

    def start(self):
        self.started_urls.append(self.endpoint.url)
        self._timer.start(self.delay_ms)

    def _finish(self):
        confirmed = self.endpoint.host == "192.0.2.1"
        if confirmed:
            result = RouterProbeResult("confirmed", 12, 401)
        else:
            result = RouterProbeResult("http_error", 34, 503)
        self.endpoint_checked.emit(result)
        self.finished.emit(confirmed, self.endpoint.url if confirmed else "")

    def cancel(self):
        self._timer.stop()
        self.cancelled_urls.append(self.endpoint.url)


class ManualCheckWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.database = Database(database_path=root / "profiles.sqlite")
        self.first = self.database.add_router(
            "Первый",
            "192.0.2.1",
            "router.example.invalid",
            "auto",
            "fixture",
            None,
        )
        self.second = self.database.add_router(
            "Второй",
            "192.0.2.2",
            "spare.example.invalid",
            "local",
            "fixture",
            None,
        )
        self.settings = QSettings(str(root / "fixture.ini"), QSettings.Format.IniFormat)
        self.settings.setValue("monitor/reachability_enabled", False)
        ScriptedProbe.started_urls = []
        ScriptedProbe.cancelled_urls = []
        ScriptedProbe.delay_ms = 10
        fake = patch("core.router_status_worker.RouterProbe", ScriptedProbe)
        fake.start()
        self.addCleanup(fake.stop)
        with (
            patch("ui.main_window.Database", return_value=self.database),
            patch("ui.main_window.create_application_settings", return_value=self.settings),
        ):
            self.window = MainWindow()
        self.addCleanup(self.close_window)
        self.controller = self.window.availability_controller
        self.worker = self.window.router_status_worker
        self.panel = self.window.router_sidebar.availability_panel
        self.window.resize(900, 600)
        self.window.show()
        self.window.select_router_by_id(self.first)
        self.app.processEvents()

    def close_window(self):
        self.window.availability_controller.stop()
        self.worker.stop()
        self.assertTrue(self.worker.wait(1500))
        self.window._shutdown_ready = True
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def eventually(self, predicate):
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            if predicate():
                return
            self.app.processEvents()
            time.sleep(0.002)
        self.assertTrue(predicate(), "Qt event did not arrive before deadline")

    def test_actual_ui_checks_both_allowed_routes_without_login_state_or_history(self):
        self.assertTrue(self.worker.is_paused())
        self.assertTrue(self.panel.check_button.isEnabled())
        self.assertEqual(
            self.panel.check_button.visibleRegion().boundingRect(), self.panel.check_button.rect()
        )
        initial_status = self.window.router_items_by_id[self.first].data(
            self.window.ROUTER_STATUS_ROLE
        )
        with patch.object(
            self.database.credential_store, "get_password", side_effect=AssertionError
        ):
            QTest.mouseClick(self.panel.check_button, Qt.MouseButton.LeftButton)
            dialog = self.controller._check_dialog
            self.assertIsNotNone(dialog)
            QTest.mouseClick(self.panel.check_button, Qt.MouseButton.LeftButton)
            self.assertIs(self.controller._check_dialog, dialog)
            self.eventually(lambda: not dialog.pending)
        self.assertEqual(
            ScriptedProbe.started_urls,
            [
                "http://192.0.2.1",
                "https://router.example.invalid",
            ],
        )
        self.assertIn("Получен ответ Keenetic · 12 мс", dialog.results["local"].text())
        self.assertIn("HTTP 503 · 34 мс", dialog.results["keendns"].text())
        self.assertEqual(self.window.router_monitors, {})
        self.assertEqual(self.window.connection_results, {})
        self.assertEqual(
            self.window.router_items_by_id[self.first].data(self.window.ROUTER_STATUS_ROLE),
            initial_status,
        )
        self.assertEqual(self.database.availability_history.recent(self.first), [])
        self.assertEqual(self.database.availability_history.recent(self.second), [])
        self.assertTrue(self.worker.is_paused())
        self.assertFalse(self.window.reachability_checkbox.isChecked())

    def test_selection_change_late_reply_and_address_edit_cannot_change_new_dialog(self):
        ScriptedProbe.delay_ms = 1000
        self.panel.check_button.click()
        old_plan = self.controller._check_plan
        self.eventually(lambda: len(ScriptedProbe.started_urls) == 2)
        self.window.select_router_by_id(self.second)
        self.assertIsNone(self.controller._check_dialog)
        self.eventually(lambda: len(ScriptedProbe.cancelled_urls) == 2)

        self.panel.check_button.click()
        new_dialog = self.controller._check_dialog
        self.assertNotEqual(self.controller._check_plan.token, old_plan.token)
        self.assertIn("Пропущено", new_dialog.results["keendns"].text())
        self.worker.manual_result.emit(old_plan.token, "local", RouterProbeResult("confirmed", 1))
        self.app.processEvents()
        self.assertIn("Проверяется", new_dialog.results["local"].text())
        self.eventually(lambda: len(ScriptedProbe.started_urls) == 3)
        self.assertEqual(ScriptedProbe.started_urls[-1], "http://192.0.2.2")
        self.database.update_router(
            self.second,
            "Второй",
            "192.0.2.7",
            "spare.example.invalid",
            "local",
            "fixture",
            None,
        )
        self.window.load_routers()
        self.assertIsNone(self.controller._check_dialog)
        self.eventually(lambda: len(ScriptedProbe.cancelled_urls) == 3)

    def test_closing_result_dialog_cancels_and_leaves_background_off(self):
        ScriptedProbe.delay_ms = 1000
        self.panel.check_button.click()
        self.eventually(lambda: len(ScriptedProbe.started_urls) == 2)
        self.controller._check_dialog.reject()
        self.eventually(lambda: len(ScriptedProbe.cancelled_urls) == 2)
        self.assertIsNone(self.controller._check_dialog)
        self.assertTrue(self.worker.is_paused())
        self.assertEqual(self.window.router_reachability.get(self.first), None)

    def test_manual_keendns_only_does_not_send_to_the_saved_local_address(self):
        self.database.update_router(
            self.first,
            "Первый",
            "192.0.2.1",
            "router.example.invalid",
            "keendns",
            "fixture",
            None,
        )
        self.window.load_routers()
        self.panel.check_button.click()
        dialog = self.controller._check_dialog
        self.eventually(lambda: not dialog.pending)
        self.assertEqual(ScriptedProbe.started_urls, ["https://router.example.invalid"])
        self.assertIn("запрещён", dialog.results["local"].text())
        self.assertIn("HTTP 503", dialog.results["keendns"].text())
