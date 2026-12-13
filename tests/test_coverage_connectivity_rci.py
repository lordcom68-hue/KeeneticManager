"""Defensive contract tests for RCI session ownership and request outcomes."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from core.services.errors import KeeneticAuthenticationError, KeeneticConnectionError
from core.services.rci_transport import RciTransport
from tests.test_rci_transport import FakeResponse, FakeSession

BASE = "https://router.example.invalid"
CHALLENGE = {"X-NDM-Realm": "Keenetic", "X-NDM-Challenge": "fixture"}


class RecordingSession(FakeSession):
    def __init__(self, responses):
        super().__init__(responses)
        self.calls = []

    def request(self, **kwargs):
        self.calls.append(kwargs)
        return super().request(**kwargs)


class TransportRecoveryCoverageTests(unittest.TestCase):
    def transport(self, **kwargs):
        return RciTransport(
            username="synthetic",
            password="not-a-real-password",
            persist_history=kwargs.pop("persist_history", False),
            **kwargs,
        )

    def connected_transport(self, session, **kwargs):
        transport = self.transport(**kwargs)
        transport.session = session
        transport.base_url = BASE
        transport.connection_type = "KeenDNS"
        transport.connected = True
        return transport

    def read(self, transport, *, required=True, **kwargs):
        return transport.request(
            method="GET",
            path="/rci/show/system",
            endpoint="show/system",
            required=required,
            timeout=1,
            **kwargs,
        )

    def test_login_rejects_generic_pages_missing_challenge_and_non_json_version(self):
        cases = (
            ([FakeResponse(200, headers={"Content-Type": "text/html"}, text="<html>")], 1),
            ([FakeResponse(401, headers={"X-NDM-Realm": "Keenetic"})], 1),
            ([FakeResponse(502)], 1),
            ([FakeResponse(200), FakeResponse(200, text="invalid")], 2),
            ([FakeResponse(200), FakeResponse(200, {"message": "not a router"})], 2),
            ([FakeResponse(200), FakeResponse(404)], 2),
        )
        for script, expected in cases:
            with self.subTest(script=[item.status_code for item in script]):
                session = RecordingSession(script)
                transport = self.transport()
                with (
                    patch.object(transport, "create_session", return_value=session),
                    self.assertRaises(KeeneticConnectionError),
                ):
                    transport.connect_candidate(base_url=BASE, connection_type="KeenDNS")
                self.assertEqual(len(session.calls), expected)
                self.assertTrue(all(c["method"] == "GET" for c in session.calls))
                self.assertTrue(
                    all(c["verify"] and not c["allow_redirects"] for c in session.calls)
                )
                self.assertTrue(session.closed)
                self.assertFalse(transport.connected)
                self.assertIsNone(transport.session)

    def test_open_already_authorized_session_has_to_match_version_signature(self):
        session = RecordingSession(
            [FakeResponse(200), FakeResponse(200, {"release": "5.1", "ndw": {}})]
        )
        transport = self.transport()
        with patch.object(transport, "create_session", return_value=session):
            transport.connect_candidate(base_url=BASE, connection_type="KeenDNS")
        self.assertEqual(
            [(c["method"], c["url"]) for c in session.calls],
            [("GET", BASE + "/auth"), ("GET", BASE + "/rci/show/version")],
        )
        self.assertTrue(transport.connected)
        self.assertIs(transport.session, session)
        transport.close()
        self.assertTrue(session.closed)
        self.assertIsNone(transport.base_url)

    def test_network_failure_at_login_retains_typed_cause_and_closes_candidate(self):
        for error, expected in (
            (requests.Timeout("synthetic timeout"), "timeout"),
            (requests.ConnectionError("synthetic unreachable"), "connection_error"),
            (requests.RequestException("synthetic request failure"), "request_error"),
        ):
            with self.subTest(expected=expected):
                session = RecordingSession([error])
                transport = self.transport()
                with (
                    patch.object(transport, "create_session", return_value=session),
                    self.assertRaises(KeeneticConnectionError) as raised,
                ):
                    transport.connect_candidate(base_url=BASE, connection_type="KeenDNS")
                self.assertIs(raised.exception.__cause__, error)
                self.assertTrue(session.closed)
                self.assertIsNone(transport.session)
                attempts = transport.diagnostics.connection_attempts
                self.assertIn(expected, [entry.get("failure_kind") for entry in attempts])
                self.assertEqual([c["method"] for c in session.calls], ["GET"])

    def test_required_read_retry_creates_new_session_and_retries_only_the_read(self):
        for error in (requests.Timeout("brief dropout"), requests.ConnectionError("brief dropout")):
            with self.subTest(error=type(error).__name__):
                first = RecordingSession([error])
                replacement = RecordingSession(
                    [
                        FakeResponse(401, headers=CHALLENGE),
                        FakeResponse(200),
                        FakeResponse(200, {"uptime": 123}),
                    ]
                )
                transport = self.connected_transport(first)
                with (
                    patch.object(transport, "create_session", return_value=replacement) as factory,
                    patch("core.services.rci_transport.time.sleep") as sleep,
                ):
                    result = self.read(transport)
                self.assertEqual(result.json(), {"uptime": 123})
                factory.assert_called_once()
                sleep.assert_called_once()
                self.assertTrue(first.closed)
                self.assertIs(transport.session, replacement)
                self.assertTrue(transport.connected)
                self.assertEqual([call["method"] for call in first.calls], ["GET"])
                self.assertEqual(
                    [call["method"] for call in replacement.calls], ["GET", "POST", "GET"]
                )
                self.assertEqual(
                    [call["url"].removeprefix(BASE) for call in replacement.calls],
                    ["/auth", "/auth", "/rci/show/system"],
                )

    def test_required_read_reauth_failure_preserves_original_error_in_snapshot(self):
        expired = RecordingSession([FakeResponse(401)])
        refused = RecordingSession([FakeResponse(401, headers=CHALLENGE), FakeResponse(403)])
        transport = self.connected_transport(expired)
        with (
            transport.snapshot_reads(),
            patch.object(transport, "create_session", return_value=refused),
            self.assertRaises(KeeneticAuthenticationError),
        ):
            self.read(transport)
        self.assertTrue(expired.closed)
        self.assertTrue(refused.closed)
        self.assertFalse(transport.connected)
        self.assertEqual(transport.base_url, BASE)
        self.assertIsNone(transport.session)
        self.assertEqual([call["method"] for call in expired.calls], ["GET"])

    def test_permanent_get_errors_have_bounded_retry_and_distinct_failure_kinds(self):
        cases = (
            (requests.Timeout("timeout"), "время ожидания"),
            (requests.ConnectionError("connection"), "недоступно"),
            (requests.RequestException("synthetic request failure"), "synthetic request failure"),
            (FakeResponse(503), "KeenDNS"),
            (FakeResponse(403), "авторизации"),
        )
        for reply, message in cases:
            with self.subTest(message=message):
                session = RecordingSession([reply])
                transport = self.connected_transport(session)
                with self.assertRaisesRegex(Exception, message) as raised:
                    self.read(transport, retry_transient=False, allow_reauthentication=False)
                self.assertIsInstance(
                    raised.exception, (KeeneticConnectionError, KeeneticAuthenticationError)
                )
                self.assertEqual(len(session.calls), 1)

    def test_optional_read_error_can_return_status_and_no_fabricated_snapshot(self):
        for response in (FakeResponse(500), FakeResponse(403, text="permission denied")):
            with self.subTest(status=response.status_code):
                session = RecordingSession([response])
                transport = self.connected_transport(session)
                result = self.read(
                    transport,
                    required=False,
                    allow_reauthentication=False,
                    return_error_response=True,
                )
                self.assertIs(result, response)
                self.assertEqual(transport.diagnostics.snapshots, {})
                self.assertEqual(len(session.calls), 1)
        session = RecordingSession([requests.RequestException("bad response framing")])
        transport = self.connected_transport(session)
        self.assertIsNone(self.read(transport, required=False))
        self.assertEqual(transport.diagnostics.snapshots, {})

    def test_uncertain_mutation_response_is_not_replayed_and_invalidates_session(self):
        cases = (
            (FakeResponse(504), "неизвестен"),
            (FakeResponse(307, headers={"location": BASE + "/alternative"}), "перенаправление"),
            (requests.ConnectionError("local connection interrupted"), "неизвестен"),
            (requests.RequestException("local framing failure"), "неизвестен"),
        )
        for reply, message in cases:
            with self.subTest(message=message, reply_type=type(reply).__name__):
                session = RecordingSession([reply, FakeResponse(200, {"unexpected": True})])
                transport = self.connected_transport(session)
                with (
                    transport.without_automatic_write_replay(),
                    patch.object(transport, "reauthenticate") as reauth,
                    self.assertRaisesRegex(KeeneticConnectionError, message),
                ):
                    transport.request(
                        method="POST",
                        path="/rci/",
                        endpoint="fixture operation",
                        required=True,
                        timeout=1,
                        json_payload={"example": "fixture"},
                        retry_transient=True,
                    )
                reauth.assert_not_called()
                self.assertEqual(len(session.calls), 1)
                self.assertFalse(session.calls[0]["allow_redirects"])
                self.assertTrue(session.closed)
                self.assertFalse(transport.connected)
                self.assertIsNone(transport.session)

    def test_blocked_endpoint_is_not_requested_and_missing_session_is_explicit(self):
        policy = Mock(return_value=False)
        session = RecordingSession([])
        transport = self.connected_transport(session, endpoint_policy=policy)
        self.assertEqual(transport.get_json(endpoint="/Show/Fixture/", required=True), {})
        policy.assert_called_once_with("show/fixture")
        self.assertEqual(session.calls, [])
        transport.close()
        policy.return_value = True
        self.assertEqual(transport.get_json(endpoint="show/system", required=False), {})
        with self.assertRaises(KeeneticConnectionError):
            transport.get_json(endpoint="show/system", required=True)
        with self.assertRaises(KeeneticConnectionError):
            self.read(transport)
        self.assertIsNone(self.read(transport, required=False))
        self.assertFalse(transport.reauthenticate())

    def test_optional_malformed_data_does_not_enter_router_snapshot(self):
        for response in (FakeResponse(200, text="not JSON"), FakeResponse(200, [])):
            for required in (False, True):
                with self.subTest(response=response.text, required=required):
                    session = RecordingSession([response])
                    transport = self.connected_transport(session)
                    if required:
                        with self.assertRaises(KeeneticConnectionError):
                            transport.get_json(endpoint="show/version", required=True)
                    else:
                        self.assertEqual(
                            transport.get_json(endpoint="show/version", required=False), {}
                        )
                    self.assertEqual(transport.diagnostics.snapshots, {})
                    self.assertEqual(len(session.calls), 1)

    def test_rotating_connection_history_keeps_old_entries_without_blocking_current_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            transport = self.transport(router_id=42, history_root=root, persist_history=True)
            transport.MAX_PERSISTED_HISTORY_BYTES = 80
            transport.history_path.write_text('{"phase":"older-fixture"}\n' * 20, encoding="utf-8")
            transport.mark_offline("fixture offline")
            backup = transport.history_path.with_suffix(".jsonl.1")
            self.assertEqual(len(backup.read_text(encoding="utf-8").splitlines()), 20)
            entry = json.loads(transport.history_path.read_text(encoding="utf-8"))
            self.assertEqual(entry["new_state"], "offline")
            self.assertEqual(transport.connection_state(), "offline")

            blocked = self.transport(router_id=43, history_root=backup, persist_history=True)
            blocked.mark_offline("fixture with unavailable history")
            self.assertEqual(blocked.connection_state(), "offline")
            self.assertTrue(blocked.diagnostics.connection_attempts)
