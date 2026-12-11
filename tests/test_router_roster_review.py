from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QApplication
from core.database import Database
from core.router_status_worker import RouterStatusWorker
from core.services.errors import KeeneticConnectionError
from core.services.rci_transport import RciTransport
from core.services.router_endpoint import parse_endpoint, router_endpoints
from ui.main_window import MainWindow
from ui.theme import apply_application_theme
from ui.widgets.workspace import SECTIONS


class EndpointsTests(unittest.TestCase):
    def test_local_ipv6_roundtrip_and_explicit_port(self):
        for raw, url in (
            ("fd00::1", "http://[fd00::1]"),
            ("https://[fd00::1]:8443/", "https://[fd00::1]:8443"),
            ("192.0.2.1:81", "http://192.0.2.1:81"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(parse_endpoint(raw, remote=False).url, url)

    def test_remote_always_uses_tls_and_keeps_explicit_port(self):
        self.assertEqual(
            parse_endpoint("http://Office.Example:8443/", remote=True).url,
            "https://office.example:8443",
        )

    def test_only_valid_authorities_no_credentials_or_extras(self):
        for raw in (
            "https://user@host.example",
            "a.example/path",
            "a.example:65536",
            "a.example:0",
            "a.example:",
            "a.example:x",
            "a.example#frag",
            "127.0.0.1",
            "127.1",
            "//a.example",
            "file://a.example",
            "a.example\\foo",
            "a..example",
            "a.example?x",
            "x.example\tbar",
        ):
            with self.subTest(raw=raw):
                self.assertIsNone(parse_endpoint(raw, remote=True))

    def test_broken_local_authorities_rejected_and_no_fallback_port(self):
        for raw in (
            "[fd00::1]x",
            "host.example",
            "192.0.2.3:90000",
            "http://192.0.2.1/test",
            "file://192.0.2.2",
            "x:admin@192.0.2.3",
        ):
            with self.subTest(raw=raw):
                self.assertIsNone(parse_endpoint(raw, remote=False))
        worker = RouterStatusWorker(paused=True)
        with patch.object(worker, "_check_keendns_http", return_value=False) as probe:
            self.assertEqual(worker._check_router(dict(local_ip="192.0.2.5:8188")), (False, ""))
            probe.assert_called_once_with("http", "192.0.2.5", 8188)

    def test_probe_uses_same_modes_and_order_as_login(self):
        profile = dict(local_ip="192.0.2.1", keendns="der.example")
        expected = {
            "auto": ["http://192.0.2.1", "https://der.example"],
            "local": ["http://192.0.2.1"],
            "keendns": ["https://der.example"],
        }
        for mode, urls in expected.items():
            with self.subTest(mode=mode):
                self.assertEqual(
                    [e.url for e in router_endpoints(dict(profile, connection_mode=mode))], urls
                )


class RosterWorkerTests(unittest.TestCase):
    def _probe(self, *answers):
        conn = Mock()
        conn.getresponse.side_effect = answers
        worker = RouterStatusWorker(paused=True)
        with patch("core.router_status_worker.http.client.HTTPConnection", return_value=conn):
            rv = worker._check_router({"local_ip": "192.0.2.44", "connection_mode": "local"})
        self.assertTrue(conn.close.called)
        for call in conn.request.call_args_list:
            self.assertEqual(call.args[0], "GET")
            self.assertNotIn("Authorization", call.kwargs["headers"])
            self.assertNotIn("Cookie", call.kwargs["headers"])
        return rv, conn

    @staticmethod
    def _response(status, headers=None, body=b""):
        response = Mock(status=status)
        response.getheader.side_effect = (headers or {}).get
        response.read.return_value = body
        return response

    def test_local_challenge_is_online_without_login(self):
        rv, conn = self._probe(self._response(401, {"X-NDM-Realm": "r", "X-NDM-Challenge": "c"}))
        self.assertEqual(rv, (True, "http://192.0.2.44"))
        self.assertEqual(len(conn.request.call_args_list), 1)

    def test_open_web_port_or_gateway_does_not_turn_green(self):
        for status in (200, 301, 401, 403, 404, 502, 503):
            with self.subTest(status=status):
                rv, conn = self._probe(self._response(status, {"Content-Type": "text/html"}))
                self.assertEqual(rv, (False, ""))
                self.assertEqual(len(conn.request.call_args_list), 1)

    def test_no_challenge_fallback_requires_keenetic_version(self):
        for data, ok in (
            ({"release": "5.1", "ndw": {"features": "core"}}, True),
            ({"message": "Welcome!"}, False),
            ([], False),
            ({"release": "5.1"}, False),
        ):
            with self.subTest(data=data):
                rv, conn = self._probe(
                    self._response(200), self._response(200, body=json.dumps(data).encode())
                )
                self.assertEqual(rv[0], ok)
                self.assertEqual(
                    conn.request.call_args_list[-1].args[:2], ("GET", "/rci/show/version")
                )

    def test_old_probe_cannot_update_edited_deleted_or_paused_profile(self):
        worker = RouterStatusWorker(paused=True)
        one = dict(id=7, local_ip="192.0.2.1", username="test", password="<synthetic>")
        worker.set_routers([one])
        a = worker._generations[7]
        self.assertNotIn("password", worker._routers[0])
        worker.set_routers([dict(one, name="Новое имя")])
        self.assertTrue(worker.is_current(7, a))
        worker.set_routers([dict(one, local_ip="192.0.2.2")])
        b = worker._generations[7]
        self.assertFalse(worker.is_current(7, a))
        worker.set_paused(False)
        self.assertFalse(worker.is_current(7, b))
        c = worker._generations[7]
        worker.set_routers([])
        self.assertFalse(worker.is_current(7, c))

    def test_parallelism_is_bounded_and_slow_router_does_not_block_faster_one(self):
        worker = RouterStatusWorker(paused=True)
        gate = threading.Event()
        faster = threading.Event()
        entered = threading.Event()
        lock = threading.Lock()
        counts = [0, 0]

        def check(profile):
            with lock:
                counts[0] += 1
                counts[1] = max(counts)
            if profile["id"] == 0:
                entered.set()
                gate.wait(2)
            with lock:
                counts[0] -= 1
            return True, "http://192.0.2.1"

        worker.set_routers([dict(id=n) for n in range(12)])
        worker.status_changed.connect(
            lambda r, *_: faster.set() if r > 0 else None, Qt.ConnectionType.DirectConnection
        )
        with patch.object(worker, "_check_router", check):
            worker.start()
            try:
                worker.request_refresh()
                self.assertTrue(entered.wait(1))
                self.assertTrue(faster.wait(1))
                self.assertLessEqual(counts[1], worker.MAX_PARALLEL)
            finally:
                gate.set()
                worker.stop()
                self.assertTrue(worker.wait(3000))


class TransportGuards(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        from core.rci import DiagnosticCollector

        self.t = RciTransport(
            username="demo",
            password="test",
            router_id=1,
            diagnostics=DiagnosticCollector(),
            history_root=Path(self.temp.name),
        )

    def test_tls_is_validated_for_numeric_https_as_well_as_dns(self):
        for url in ("https://192.0.2.1", "https://r.example"):
            self.assertTrue(self.t.should_verify_ssl(url))

    def test_auth_submit_does_not_follow_redirect_or_mark_login_success(self):
        session = Mock()
        session.request.side_effect = [
            Mock(status_code=401, headers={"X-NDM-Realm": "r", "X-NDM-Challenge": "c"}),
            Mock(status_code=307, headers={}),
        ]
        with self.assertRaises(KeeneticConnectionError):
            self.t.authenticate(session=session, base_url="https://r.example", verify_ssl=True)
        self.assertEqual(session.request.call_count, 2)
        self.assertFalse(any(c.kwargs["allow_redirects"] for c in session.request.call_args_list))

    def test_command_does_not_replay_after_redirect(self):
        self.t.session = Mock()
        self.t.base_url = "https://r.example"
        self.t.session.request.return_value = Mock(status_code=307)
        with self.assertRaises(KeeneticConnectionError):
            self.t.request(
                method="POST",
                path="/rci",
                endpoint="test",
                timeout=1,
                required=True,
                json_payload={"test": {}},
            )
        self.t.session.request.assert_called_once()
        self.assertFalse(self.t.session.request.call_args.kwargs["allow_redirects"])

    def test_raw_error_body_is_not_copied_into_diagnostics(self):
        response = Mock(status_code=400, text='{"arbitrary":"private fixture value"}')
        self.t.session = Mock()
        self.t.base_url = "https://r.example"
        self.t.session.request.return_value = response
        with patch.object(self.t.diagnostics, "record_event") as record:
            self.t.request(
                method="GET",
                path="/rci/show/system",
                endpoint="show/system",
                timeout=1,
                required=False,
            )
        self.assertNotIn("private fixture value", repr(record.call_args_list))

    def test_generic_html_cannot_become_an_authenticated_session(self):
        session = Mock()
        session.request.return_value = Mock(status_code=200, headers={"Content-Type": "text/html"})
        with self.assertRaises(KeeneticConnectionError):
            self.t.authenticate(session=session, base_url="https://r.example", verify_ssl=True)
        self.assertEqual(session.request.call_count, 1)


class CleanFirstLaunch(unittest.TestCase):
    def test_real_entrypoint_exits_with_a_new_empty_profile(self):
        with tempfile.TemporaryDirectory() as folder:
            env = dict(
                os.environ,
                QT_QPA_PLATFORM="offscreen",
                KEENETIC_MANAGER_RELEASE_SMOKE_TEST_MS="400",
                KEENETIC_MANAGER_DATA_DIR=folder,
                KEENETIC_MANAGER_SETTINGS_FILE=str(Path(folder) / "settings.ini"),
            )
            entry = Path(__file__).resolve().parents[1] / "main.py"
            result = subprocess.run(
                [sys.executable, str(entry)],
                cwd=entry.parent,
                env=env,
                timeout=25,
                capture_output=True,
                text=True,
                errors="replace",
            )
            self.assertEqual(result.returncode, 0, result.stderr[-2000:])


class RealWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(database_path=Path(self.tmp.name) / "routers.db")
        self.ini = QSettings(str(Path(self.tmp.name) / "app.ini"), QSettings.Format.IniFormat)
        self.home_id = self.db.add_router("Дом", "192.0.2.11", "", "local", "admin", None)
        self.office_id = self.db.add_router("Офис", "", "office.example", "keendns", "admin", None)
        for target, value in (
            ("ui.main_window.Database", self.db),
            ("ui.main_window.create_application_settings", self.ini),
        ):
            p = patch(target, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        p = patch(
            "ui.controllers.router_connection_controller.RouterConnectionController.start_status_worker"
        )
        p.start()
        self.addCleanup(p.stop)
        apply_application_theme(self.app, "web")
        self.addCleanup(lambda: apply_application_theme(self.app, "night"))
        self.win = MainWindow()
        self.addCleanup(self.win.close)

    def test_router_badge_counts_filter_and_accessible_text(self):
        self.win.router_reachability_changed(self.home_id, True, "http://192.0.2.11")
        self.win.search_input.setText("Дом")
        self.win.router_reachability_changed(self.office_id, False, "")
        self.assertEqual([w.text() for w in self.win.fleet_overview.values], ["2", "1", "1"])
        row = self.win.router_list.item(0)
        self.assertIn("В сети", row.data(Qt.ItemDataRole.AccessibleTextRole))
        self.assertIn("Локально", row.toolTip())
        self.win.reachability_checkbox.setChecked(False)
        self.assertEqual(self.win.router_list.item(0).data(self.win.ROUTER_STATUS_ROLE), "unknown")
        self.assertEqual([w.text() for w in self.win.fleet_overview.values], ["2", "—", "—"])

    def test_no_search_results_and_empty_inventory_render_safely(self):
        self.win.search_input.setText("unknown-router")
        self.assertIsNone(self.win.get_selected_router_id())
        self.assertIn("Нет совпадений", self.win.fleet_overview.description.text())
        self.assertEqual(self.win.router_monitor_ui_state(None), "none")
        self.win.search_input.clear()
        db = Database(database_path=Path(self.tmp.name) / "empty.db")
        with patch("ui.main_window.Database", return_value=db):
            other = MainWindow()
        try:
            self.assertEqual(other.fleet_overview.action.text(), "Добавить роутер")
            self.assertEqual(other.fleet_overview.values[0].text(), "0")
            self.assertIsNone(other.get_selected_router_id())
            self.assertFalse(other.refresh_button.isEnabled())
        finally:
            other.close()

    def test_select_restore_visual_theme_and_navigation(self):
        self.win.select_router_by_id(self.office_id)
        self.assertEqual(int(self.ini.value("workspace/last_router_id")), self.office_id)
        self.win.toggle_workspace_theme()
        self.assertEqual(self.ini.value("workspace/appearance"), "night")
        for section in range(len(SECTIONS)):
            self.win.workspace.group.button(section).click()
            self.assertEqual(self.win.tabs.currentIndex(), section)
            self.assertEqual(self.win.workspace.section.text(), SECTIONS[section])
        other = MainWindow()
        try:
            self.assertEqual(other.get_selected_router_id(), self.office_id)
            self.assertEqual(other.router_monitors, {})
        finally:
            other.close()
