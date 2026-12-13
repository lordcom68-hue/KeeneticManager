"""Public client flows over scripted, read-only router responses."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.keenetic_client import KeeneticClient
from core.services.diagnostics_service import DiagnosticsService
from tests.test_coverage_connectivity_rci import CHALLENGE, RecordingSession
from tests.test_rci_transport import FakeResponse

LOCAL = "http://192.0.2.4"
REMOTE = "https://router.example.invalid"
VERSION = {"release": "5.1.2", "ndw": {}, "model": "Synthetic Keenetic"}


class KeeneticConnectionCoverageTests(unittest.TestCase):
    def client(self, router_id=None):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        folder = Path(root.name)
        with patch(
            "core.services.router_compatibility_service.router_compatibility_cache_path",
            return_value=folder / "compatibility.json",
        ):
            client = KeeneticClient("demo", "test-only", router_id=router_id)
        client.transport.persist_history = False
        self.addCleanup(client.close)
        return client, folder

    def session_for(self, base, *, version=VERSION, requested_system_status=200):
        def reply(**request):
            self.assertTrue(request["url"].startswith(base + "/"))
            self.assertFalse(request["allow_redirects"])
            self.assertTrue(request["verify"])
            path = request["url"].removeprefix(base)
            method = request["method"]
            if path == "/auth":
                if method == "GET":
                    return FakeResponse(401, headers=CHALLENGE)
                self.assertEqual(method, "POST")
                self.assertEqual(request["json"]["login"], "demo")
                return FakeResponse(200)
            self.assertEqual(method, "GET", "A read-only snapshot must not send a command")
            if path == "/rci/show/version":
                return FakeResponse(200, version)
            if path == "/rci/show/system":
                return FakeResponse(requested_system_status, {"uptime": 123})
            return FakeResponse(200, {})

        return SimpleNamespace(request=Mock(side_effect=reply), close=Mock())

    def test_strict_profile_without_enabled_address_stops_before_creating_http_session(self):
        client, _ = self.client()
        with patch.object(client.transport, "create_session") as create:
            result = client.connect_to_router(None, "router.example.invalid", "local")
        self.assertFalse(result.success)
        self.assertTrue(result.confirmed_offline)
        self.assertEqual(result.connection_state, "offline")
        self.assertFalse(client.refresh().success)
        self.assertIsNone(client.session)
        create.assert_not_called()
        self.assertEqual(
            [
                r.get("candidate_count")
                for r in client.diagnostics.connection_attempts
                if "candidate_count" in r
            ],
            [0],
        )

    def test_auto_mode_aggregates_failures_in_order_and_closes_each_session(self):
        client, _ = self.client()
        local = RecordingSession(
            [FakeResponse(200, headers={"Content-Type": "text/html"}, text="<html>")]
        )
        remote = RecordingSession([FakeResponse(503)])
        with patch.object(
            client.transport, "create_session", side_effect=[local, remote]
        ) as create:
            result = client.connect_to_router(LOCAL, REMOTE)
        self.assertFalse(result.success)
        self.assertEqual(create.call_count, 2)
        self.assertEqual(result.failure_kind, "")
        self.assertLess(result.message.index(LOCAL), result.message.index(REMOTE))
        self.assertIn("HTTP 503", result.message)
        self.assertTrue(local.closed)
        self.assertTrue(remote.closed)
        self.assertIsNone(client.session)

    def test_valid_login_without_available_first_snapshot_falls_back_to_saved_keendns(self):
        client, _ = self.client()
        local = self.session_for(
            LOCAL,
            version={"release": "4.2", "model": "Local synthetic fixture"},
            requested_system_status=503,
        )
        remote = self.session_for(REMOTE)
        with (
            patch.object(client.transport, "create_session", side_effect=[local, remote]) as create,
            patch("core.services.rci_transport.time.sleep") as delay,
        ):
            result = client.connect_to_router(LOCAL, REMOTE)
        self.assertTrue(result.success)
        self.assertEqual(result.connected_url, REMOTE)
        self.assertEqual(result.connection_type, "KeenDNS")
        self.assertEqual(result.version, VERSION["release"])
        self.assertEqual(result.model, VERSION["model"])
        self.assertEqual(result.system_data, {"uptime": 123})
        self.assertEqual(create.call_count, 2)
        delay.assert_called_once()
        local.close.assert_called_once()
        self.assertIs(client.session, remote)
        self.assertEqual(
            sum(
                call.kwargs["url"].endswith("/show/system") for call in local.request.call_args_list
            ),
            2,
        )
        self.assertEqual(
            sum(
                call.kwargs["url"].endswith("/show/system")
                for call in remote.request.call_args_list
            ),
            1,
        )

    def test_rejected_password_does_not_try_the_second_route_or_get_system_data(self):
        client, _ = self.client()
        local = RecordingSession([FakeResponse(401, headers=CHALLENGE), FakeResponse(403)])
        with patch.object(client.transport, "create_session", return_value=local) as create:
            result = client.connect_to_router(LOCAL, REMOTE)
        self.assertFalse(result.success)
        self.assertEqual(result.connected_url, LOCAL)
        self.assertEqual(result.failure_kind, "authentication")
        self.assertEqual([c["url"] for c in local.calls], [LOCAL + "/auth", LOCAL + "/auth"])
        self.assertTrue(local.closed)
        create.assert_called_once()

    def test_authenticated_refresh_cache_cadence_and_close_do_not_keep_live_session(self):
        client, root = self.client(router_id=73)
        session = self.session_for(LOCAL)
        diagnostics = DiagnosticsService(history_root=root / "diag")
        clock = SimpleNamespace(monotonic=Mock(return_value=100.0))
        with (
            patch.object(client.transport, "create_session", return_value=session),
            patch("core.keenetic_client.DiagnosticsService", return_value=diagnostics),
            patch("core.keenetic_client.time", clock),
            patch.object(
                diagnostics, "save_snapshot_cache", wraps=diagnostics.save_snapshot_cache
            ) as save,
        ):
            result = client.connect_to_router(LOCAL, None, "local")
            self.assertTrue(result.success)
            self.assertTrue(client.refresh().success)
            self.assertEqual(save.call_count, 1)
            clock.monotonic.return_value = 131.0
            self.assertTrue(client.refresh().success)
            self.assertEqual(save.call_count, 2)
            clock.monotonic.return_value = 162.0
            save.side_effect = OSError("synthetic write failure")
            self.assertTrue(
                client.refresh().success, "Optional diagnostics cannot interrupt monitoring"
            )
        saved = diagnostics.load_snapshot_cache(73)
        self.assertEqual(saved["metadata"]["connected_url"], LOCAL)
        self.assertEqual(saved["snapshots"]["show/system"], {"uptime": 123})
        client.abort_pending_io()
        self.assertIsNone(client.session)
        self.assertFalse(client.refresh().success)
        self.assertEqual(client.base_url, LOCAL)  # Available for diagnostics.
        client.close()
        self.assertIsNone(client.base_url)
        self.assertEqual(client.version_data, {})

    def test_version_compatibility_read_falls_back_to_component_metadata(self):
        client, _ = self.client()
        session = RecordingSession(
            [
                FakeResponse(200, {"model": "Legacy synthetic fixture"}),
                FakeResponse(200, {"component": {"name": "keeneticos", "version": "4.3.1"}}),
            ]
        )
        client.session = session
        client.base_url = LOCAL
        client.connected = True
        result = client.get_version_data()
        self.assertEqual(client.extract_version(result), "4.3.1")
        self.assertEqual(
            [c["url"] for c in session.calls],
            [LOCAL + "/rci/show/version", LOCAL + "/rci/show/components"],
        )
        self.assertEqual(
            client.diagnostics.snapshots["show/version"]["model"], "Legacy synthetic fixture"
        )
