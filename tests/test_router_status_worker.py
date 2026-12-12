from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import threading
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from core.router_status_worker import RouterStatusWorker

CHALLENGE = {"X-NDM-Realm": "Keenetic", "X-NDM-Challenge": "test"}
DIRECT = Qt.ConnectionType.DirectConnection


@contextmanager
def http_fixture(reply_for):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, dict(self.headers)))
            status, headers, body = reply_for(self.path)
            try:
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (ConnectionResetError, BrokenPipeError):
                pass  # The production worker cancels timed-out replies.

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join(2)


class RouterStatusWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def stop(self, worker):
        worker.stop()
        self.assertTrue(worker.wait(2_000))

    def check(self, address: str) -> bool:
        worker = RouterStatusWorker(paused=True)
        done = threading.Event()
        results = []
        worker.observation.connect(
            lambda rid, _generation, online, route: (results.append((rid, online, route)), done.set()), DIRECT
        )
        worker.set_routers([{"id": 1, "local_ip": address, "connection_mode": "local"}])
        worker.request_refresh()
        worker.start()
        try:
            self.assertTrue(done.wait(2))
            rid, online, route = results[-1]
            self.assertEqual(rid, 1)
            self.assertEqual(route, address if online else "")
            return online
        finally:
            self.stop(worker)

    def test_auth_challenge_is_read_only_and_cookies_are_never_reused(self):
        with http_fixture(lambda _: (401, CHALLENGE, b"")) as (addr, requests):
            self.assertTrue(self.check(addr))
            self.assertEqual([path for path, _ in requests], ["/auth"])
            self.assertNotIn("Authorization", requests[0][1])
            self.assertNotIn("Cookie", requests[0][1])

    def test_proxy_html_generic_401_and_redirect_are_not_router_proof(self):
        for response in (
            (200, {"Content-Type": "text/html"}, b"proxy"),
            (401, {}, b""),
            (302, {"Location": "/should-not-be-called"}, b""),
            (503, {}, b""),
        ):
            with (
                self.subTest(response=response),
                http_fixture(lambda _, response=response: response) as (addr, req),
            ):
                self.assertFalse(self.check(addr))
                self.assertEqual([path for path, _ in req], ["/auth"])

    def test_no_challenge_fallback_checks_version_without_cookie(self):
        for body, expected in (
            ({"release": "5.1", "ndw": {}}, True),
            ({"message": "not a router"}, False),
            ({"release": "5.1", "ndw": {"padding": "x" * 33000}}, False),
        ):

            def reply(path, body=body):
                if path == "/auth":
                    return 200, {"Set-Cookie": "test=test; Path=/"}, b""
                return 200, {"Content-Type": "application/json"}, json.dumps(body).encode()

            with self.subTest(expected=expected), http_fixture(reply) as (addr, req):
                self.assertEqual(self.check(addr), expected)
                self.assertEqual([path for path, _ in req], ["/auth", "/rci/show/version"])
                self.assertNotIn("Cookie", req[1][1])

    def test_fast_profile_repeats_during_stalled_response_and_shutdown_cancels(self):
        entered = threading.Event()
        release = threading.Event()
        fast_twice = threading.Event()
        counters = Counter()

        def slow_reply(_path):
            entered.set()
            release.wait(6)
            return 401, CHALLENGE, b""

        with (
            http_fixture(slow_reply) as (slow, _),
            http_fixture(lambda _: (401, CHALLENGE, b"")) as (fast, _),
        ):
            worker = RouterStatusWorker(interval_seconds=1.0, timeout_seconds=5.0)
            worker.set_routers([{"id": 1, "local_ip": slow}, {"id": 2, "local_ip": fast}])

            def capture(rid, _generation, online, _address):
                if online:
                    counters[rid] += 1
                    if rid == 2 and counters[rid] >= 2:
                        fast_twice.set()

            worker.observation.connect(capture, DIRECT)
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertTrue(fast_twice.wait(3))
                self.assertEqual(counters[1], 0)
                worker.stop()
                # The slow HTTP handler remains blocked; the Qt worker does not.
                self.assertTrue(worker.wait(750))
            finally:
                release.set()
                self.stop(worker)

    def test_concurrent_probes_stay_within_slot_budget(self):
        entered = threading.Event()
        overflow = threading.Event()
        release = threading.Event()
        all_done = threading.Event()
        lock = threading.Lock()
        counters = Counter()

        def hold(_):
            with lock:
                counters["active"] += 1
                if counters["active"] == RouterStatusWorker.MAX_PARALLEL:
                    entered.set()
                if counters["active"] > RouterStatusWorker.MAX_PARALLEL:
                    overflow.set()
            release.wait(4)
            with lock:
                counters["active"] -= 1
            return 401, CHALLENGE, b""

        with http_fixture(hold) as (addr, _):
            worker = RouterStatusWorker(timeout_seconds=3, paused=True)
            worker.set_routers([{"id": n, "local_ip": addr} for n in range(12)])
            reported = set()

            def report(rid, _generation, online, _route):
                if online:
                    reported.add(rid)
                    if len(reported) == 12:
                        all_done.set()

            worker.observation.connect(report, DIRECT)
            worker.request_refresh()
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertFalse(overflow.wait(0.15))
                release.set()
                self.assertTrue(all_done.wait(2))
                self.assertFalse(overflow.is_set())
            finally:
                release.set()
                self.stop(worker)

    def test_one_absolute_deadline_covers_auth_and_version(self):
        def reply(path):
            threading.Event().wait(0.35)  # Each alone fits 0.5 seconds.
            if path == "/auth":
                return 200, {}, b""
            return 200, {}, b'{"release":"5.1","ndw":{}}'

        with http_fixture(reply) as (addr, req):
            worker = RouterStatusWorker(timeout_seconds=0.5, paused=True)
            done = threading.Event()
            states = []
            worker.observation.connect(
                lambda _rid, _generation, online, _address: (states.append(online), done.set()), DIRECT
            )
            worker.set_routers([{"id": 1, "local_ip": addr}])
            worker.request_refresh()
            worker.start()
            try:
                self.assertTrue(done.wait(2))
                self.assertEqual(states, [False])
                self.assertEqual([path for path, _ in req], ["/auth", "/rci/show/version"])
            finally:
                self.stop(worker)

    def test_debounced_failure_marks_old_green_stale_before_eventual_red(self):
        accepting = threading.Event()
        accepting.set()
        first = threading.Event()
        first_red = threading.Event()
        transitions = []

        def reply(_):
            return (401, CHALLENGE, b"") if accepting.is_set() else (503, {}, b"")

        with http_fixture(reply) as (addr, _):
            worker = RouterStatusWorker(paused=True)
            worker.set_routers([{"id": 1, "local_ip": addr}])
            worker.freshness_changed.connect(
                lambda _rid, _generation, stale: transitions.append(("stale", stale)), DIRECT
            )

            def observation(_rid, _generation, online, _route):
                transitions.append(("online", online))
                if not accepting.is_set() and not online:
                    first_red.set()
                elif not first.is_set():
                    accepting.clear()
                    first.set()
                if online:
                    worker.request_refresh()

            worker.observation.connect(observation, DIRECT)
            worker.request_refresh()
            worker.start()
            try:
                self.assertTrue(first_red.wait(2))
                self.assertEqual(
                    transitions,
                    [
                        ("online", True),
                        ("stale", True),
                        ("online", True),
                        ("online", True),
                        ("stale", False),
                        ("online", False),
                    ],
                )
            finally:
                self.stop(worker)


if __name__ == "__main__":
    unittest.main()
