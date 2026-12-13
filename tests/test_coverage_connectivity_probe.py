"""Exercise the ordinary probe and scheduler stack in a traced Qt event loop."""

from __future__ import annotations

import json
import os
import socketserver
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import certifi
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QTimer
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkProxy, QSslConfiguration
from PySide6.QtWidgets import QApplication

from core.router_status_worker import RouterStatusWorker
from core.services.router_endpoint import parse_endpoint
from core.services.router_probe import RouterProbe, router_probe_tls
from tests.test_router_status_worker import CHALLENGE, http_fixture


class QtProbeCoverageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def wait_for(self, predicate, deadline=2.5):
        end = time.monotonic() + deadline
        while not predicate() and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.002)
        self.assertTrue(predicate(), "Probe did not complete before the test deadline")

    def new_probe(self, addresses, timeout=0.6):
        root = QObject()
        manager = QNetworkAccessManager(root)
        manager.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
        targets = tuple(parse_endpoint(url, remote=False) for url in addresses)
        self.assertTrue(all(target is not None for target in targets))
        probe = RouterProbe(manager, targets, timeout, router_probe_tls(), root)

        def release_probe():
            probe.cancel()
            root.deleteLater()
            QCoreApplication.sendPostedEvents(root, QEvent.Type.DeferredDelete)

        self.addCleanup(release_probe)
        details, finished = [], []
        probe.endpoint_checked.connect(details.append)
        probe.finished.connect(lambda *result: finished.append(result))
        return probe, details, finished

    def test_managed_route_after_redirect_is_confirmed_without_following_location(self):
        with (
            http_fixture(lambda _: (302, {"Location": "/other"}, b"")) as (first, first_log),
            http_fixture(lambda _: (401, CHALLENGE, b"")) as (second, second_log),
        ):
            probe, details, finished = self.new_probe((first, second))
            probe.start()
            self.wait_for(lambda finished=finished: bool(finished))
            self.assertEqual(finished, [(True, second)])
            self.assertEqual(
                [(d.outcome, d.http_status) for d in details],
                [("redirect", 302), ("confirmed", 401)],
            )
            for log in (first_log, second_log):
                self.assertEqual([path for path, _ in log], ["/auth"])
                self.assertNotIn("Cookie", log[0][1])
                self.assertNotIn("Authorization", log[0][1])

    def test_service_without_challenge_must_supply_bounded_version_json(self):
        cases = (
            (200, json.dumps({"release": "5.1", "device": "Keenetic"}).encode(), "confirmed"),
            (200, b"not-json", "unconfirmed"),
            (200, b"x" * (RouterProbe.MAX_VERSION_BYTES + 40), "unconfirmed"),
            (404, b"missing", "http_error"),
        )
        for status, body, outcome in cases:

            def reply(path, status=status, body=body):
                if path == "/auth":
                    return 200, {"Set-Cookie": "demo=fake; Path=/"}, b""
                return status, {"Content-Type": "application/json"}, body

            with (
                self.subTest(outcome=outcome, body_size=len(body)),
                http_fixture(reply) as (url, log),
            ):
                probe, details, finished = self.new_probe((url,))
                probe.start()
                self.wait_for(lambda finished=finished: bool(finished))
                self.assertEqual(len(details), 1)
                self.assertEqual(details[0].outcome, outcome)
                self.assertEqual(
                    finished, [(outcome == "confirmed", url if outcome == "confirmed" else "")]
                )
                self.assertEqual([path for path, _ in log], ["/auth", "/rci/show/version"])
                self.assertTrue(all("Cookie" not in headers for _, headers in log))

    def test_generic_auth_pages_are_not_accepted(self):
        for reply in ((401, {}, b""), (200, {"Content-Type": "text/html"}, b"<html>")):
            with (
                self.subTest(status=reply[0]),
                http_fixture(lambda _path, r=reply: r) as (url, log),
            ):
                probe, details, finished = self.new_probe((url,))
                probe.start()
                self.wait_for(lambda finished=finished: bool(finished))
                self.assertEqual([d.outcome for d in details], ["unconfirmed"])
                self.assertEqual(finished, [(False, "")])
                self.assertEqual([path for path, _ in log], ["/auth"])

    def test_timeout_and_user_cancellation_discard_late_read_replies(self):
        for cancel in (False, True):
            entered, release = threading.Event(), threading.Event()

            def reply(_path, entered=entered, release=release):
                entered.set()
                release.wait(2)
                return 401, CHALLENGE, b""

            with self.subTest(cancel=cancel), http_fixture(reply) as (url, log):
                probe, details, finished = self.new_probe(
                    (url,), timeout=0.2 if not cancel else 1.5
                )
                try:
                    probe.start()
                    self.wait_for(entered.is_set)
                    if cancel:
                        probe.cancel()
                        release.set()
                        self.wait_for(lambda: bool(log))
                        self.app.processEvents()
                        self.assertEqual(details, [])
                        self.assertEqual(finished, [])
                    else:
                        self.wait_for(lambda finished=finished: bool(finished))
                        self.assertEqual([d.outcome for d in details], ["timeout"])
                        self.assertEqual(finished, [(False, "")])
                finally:
                    release.set()

    def test_explicit_https_never_falls_back_to_plain_http(self):
        exchanges = []

        class PlainEndpoint(socketserver.BaseRequestHandler):
            def handle(self):
                # Answer immediately: an HTTP request-line reader could wait
                # forever because a TLS ClientHello is binary.
                self.request.settimeout(1)
                try:
                    data = self.request.recv(4096)
                    exchanges.append(data)
                    self.request.sendall(
                        b"HTTP/1.0 401 Unauthorized\r\nX-NDM-Realm: Keenetic\r\n"
                        b"X-NDM-Challenge: fixture\r\nContent-Length: 0\r\n\r\n"
                    )
                except OSError:
                    pass

        with socketserver.ThreadingTCPServer(("127.0.0.1", 0), PlainEndpoint) as server:
            server.daemon_threads = True
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
            thread.start()
            try:
                host, port = server.server_address
                probe, details, finished = self.new_probe((f"https://{host}:{port}",))
                probe.start()
                self.wait_for(lambda: bool(finished))
                self.assertEqual(finished, [(False, "")])
                # TLS backends may report a handshake error or socket close.
                self.assertIn(details[0].outcome, {"tls_error", "network_error"})
                self.assertTrue(all(not data.startswith(b"GET ") for data in exchanges))
            finally:
                server.shutdown()
                thread.join(1)

    def test_tls_uses_additional_roots_without_mutating_platform_default(self):
        original = {
            cert.toDer().data()
            for cert in QSslConfiguration.defaultConfiguration().caCertificates()
        }
        with TemporaryDirectory() as directory:
            roots = Path(directory)
            ca = Path(certifi.where())
            # A configured hash manifest can contain irrelevant files and
            # a vanished directory; neither removes platform trust.
            (roots / "a0bcdef0.0").write_bytes(ca.read_bytes())
            (roots / "a0bcdef1.0").write_text("missing certificate", encoding="utf-8")
            (roots / "README").touch()
            env = {
                "SSL_CERT_FILE": str(ca),
                "REQUESTS_CA_BUNDLE": str(roots / "invalid.pem"),
                "SSL_CERT_DIR": os.pathsep.join(("", str(roots), str(roots / "gone"))),
            }
            with patch.dict(os.environ, env):
                config = router_probe_tls()
            default_after = {
                cert.toDer().data()
                for cert in QSslConfiguration.defaultConfiguration().caCertificates()
            }
            augmented = {cert.toDer().data() for cert in config.caCertificates()}
            self.assertTrue(original <= augmented)
            self.assertEqual(default_after, original)
            self.assertTrue(augmented)


class StatusSchedulingCoverageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def run_loop(self, worker, timeout=2200):
        # Calling run directly does not mock the scheduler. It exercises the
        # production Qt loop on the Python thread traced by Coverage.py.
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(worker.stop)
        timer.start(timeout)
        worker.run()
        reached_deadline = not timer.isActive()
        timer.stop()
        self.assertFalse(
            reached_deadline, "RouterStatusWorker did not signal the expected completion"
        )

    def test_rebound_profile_ignores_the_old_inflight_probe(self):
        entered, release = threading.Event(), threading.Event()

        def hold(_path):
            entered.set()
            release.wait(3)
            return 401, CHALLENGE, b""

        with (
            http_fixture(hold) as (old, old_log),
            http_fixture(lambda _: (401, CHALLENGE, b"")) as (new, new_log),
        ):
            worker = RouterStatusWorker(timeout_seconds=1.5)
            worker.set_routers([{"id": 8, "local_ip": old, "connection_mode": "local"}])
            switching = QTimer()
            switching.setInterval(5)
            results = []

            def rebind_when_active():
                if not entered.is_set():
                    return
                switching.stop()
                worker.set_routers([{"id": 8, "local_ip": new, "connection_mode": "local"}])

            switching.timeout.connect(rebind_when_active)
            worker.observation.connect(lambda *args: (results.append(args), worker.stop()))
            switching.start()
            try:
                self.run_loop(worker)
                self.assertEqual(
                    [(rid, online, addr) for rid, _g, online, addr in results], [(8, True, new)]
                )
                self.assertEqual([path for path, _ in old_log], ["/auth"])
                self.assertEqual([path for path, _ in new_log], ["/auth"])
            finally:
                switching.stop()
                release.set()

    def test_background_failed_refresh_marks_old_green_stale_before_confirming_offline(self):
        healthy = threading.Event()
        healthy.set()

        def reply(_path):
            return (401, CHALLENGE, b"") if healthy.is_set() else (503, {}, b"")

        with http_fixture(reply) as (url, log):
            worker = RouterStatusWorker(paused=True)
            worker.set_routers([{"id": 3, "local_ip": url}])
            journal = []
            worker.freshness_changed.connect(
                lambda _rid, _gen, stale: journal.append(("stale", stale))
            )

            def capture(_rid, _gen, online, _address):
                journal.append(("observation", online))
                if online:
                    healthy.clear()
                    worker.request_refresh()
                else:
                    worker.stop()

            worker.observation.connect(capture)
            worker.request_refresh()
            worker.request_refresh()  # A duplicate wake must not add a separate attempt.
            self.run_loop(worker)
            self.assertEqual(
                journal,
                [
                    ("observation", True),
                    ("stale", True),
                    ("observation", True),
                    ("observation", True),
                    ("stale", False),
                    ("observation", False),
                ],
            )
            self.assertEqual(len(log), 4)

    def test_manual_result_with_paused_background_never_emits_availability(self):
        with http_fixture(lambda _: (401, CHALLENGE, b"")) as (url, log):
            worker = RouterStatusWorker(paused=True)
            worker.set_routers([{"id": 9, "local_ip": url, "connection_mode": "local"}])
            observations, manual = [], []
            worker.observation.connect(lambda *values: observations.append(values))
            worker.manual_result.connect(lambda *values: (manual.append(values), worker.stop()))
            check = worker.request_manual_check(9)
            self.assertIsNone(worker.request_manual_check(55))
            worker.cancel_manual_check(check.token + 1)  # Old or unrelated dialogs cannot cancel.
            self.run_loop(worker)
            self.assertEqual(observations, [])
            self.assertTrue(worker.is_paused())
            self.assertEqual(
                [(token, route, detail.outcome) for token, route, detail in manual],
                [(check.token, "local", "confirmed")],
            )
            self.assertEqual([path for path, _ in log], ["/auth"])
            self.assertIsNone(worker.request_manual_check(9))

    def test_monitoring_marks_expired_result_stale_after_an_event_loop_resume(self):
        with http_fixture(lambda _: (401, CHALLENGE, b"")) as (url, log):
            worker = RouterStatusWorker(paused=True)
            worker.set_routers([{"id": 18, "local_ip": url}])
            journal = []
            clock = SimpleNamespace(now=1.0, monotonic=lambda: clock.now)
            worker.freshness_changed.connect(
                lambda _rid, _generation, stale: journal.append(("stale", stale))
            )

            def capture(_rid, _generation, online, _addr):
                journal.append(("observation", online))
                if len(journal) == 1:
                    # The app resumed after enough time for the old lease to expire.
                    clock.now += worker.freshness_seconds + 1.0
                    worker.request_refresh()
                else:
                    worker.stop()

            worker.observation.connect(capture)
            worker.request_refresh()
            with patch("core.router_status_worker.time", clock):
                self.run_loop(worker)
            self.assertEqual(
                journal,
                [
                    ("observation", True),
                    ("stale", True),
                    ("stale", False),
                    ("observation", True),
                ],
            )
            self.assertEqual(len(log), 2)

    def test_background_probe_failure_after_success_never_manufactures_an_outage(self):
        with http_fixture(lambda _: (401, CHALLENGE, b"")) as (url, log):
            worker = RouterStatusWorker(paused=True)
            worker.set_routers([{"id": 27, "local_ip": url}])
            observations, freshness = [], []
            make_probe = worker._new_probe
            first = True

            def build(*args):
                nonlocal first
                if first:
                    first = False
                    return make_probe(*args)
                raise RuntimeError("synthetic scheduling error")

            def stale(_rid, _generation, value):
                freshness.append(value)
                worker.stop()

            worker.observation.connect(
                lambda _rid, _generation, online, _addr: (
                    observations.append(online),
                    worker.request_refresh(),
                )
            )
            worker.freshness_changed.connect(stale)
            worker.request_refresh()
            with (
                patch.object(worker, "_new_probe", side_effect=build),
                patch("core.router_status_worker.report_background_exception") as report,
            ):
                self.run_loop(worker)
            report.assert_called_once()
            self.assertEqual(observations, [True])
            self.assertEqual(freshness, [True])
            self.assertEqual(len(log), 1)

    def test_manual_start_failure_cleans_up_without_changing_background_status(self):
        worker = RouterStatusWorker(paused=True)
        worker.set_routers([{"id": 33, "local_ip": "192.0.2.9", "connection_mode": "local"}])
        probe = Mock()
        probe.start.side_effect = RuntimeError("synthetic scheduling error")
        observations, manual = [], []
        worker.observation.connect(lambda *values: observations.append(values))
        worker.manual_result.connect(lambda *values: (manual.append(values), worker.stop()))
        request = worker.request_manual_check(33)
        with (
            patch("core.router_status_worker.RouterProbe", return_value=probe) as factory,
            patch("core.router_status_worker.report_background_exception") as report,
        ):
            self.run_loop(worker)
        factory.assert_called_once()
        report.assert_called_once()
        probe.cancel.assert_called_once()
        probe.deleteLater.assert_called_once()
        self.assertEqual(observations, [])
        self.assertEqual(
            [(token, route, outcome.outcome) for token, route, outcome in manual],
            [(request.token, "local", "internal_error")],
        )
