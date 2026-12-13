"""Offline regressions for route selection, session expiry and handoff status."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

from core.connection_worker import RouterMonitor
from core.keenetic_client import ConnectionResult, KeeneticClient
from core.services.operation_result import OperationResult


def response(status: int) -> requests.Response:
    value = requests.Response()
    value.status_code = status
    value._content = b'{"uptime": 1}'
    return value


def login_challenge() -> requests.Response:
    challenge = response(401)
    challenge.headers.update({"X-NDM-Realm": "test", "X-NDM-Challenge": "sample"})
    return challenge


class SessionRecoveryTests(unittest.TestCase):
    def test_interrupted_refresh_never_confirms_or_caches_partial_snapshot(self) -> None:
        for endpoint in ("system", "optional"):
            for status, kind in ((401, "authentication"), (503, "keendns_http_503")):
                with self.subTest(endpoint=endpoint, status=status):
                    client = KeeneticClient("demo", "unused")
                    client.transport.persist_history = False
                    client.base_url = "https://router.example"
                    client.connection_type = "KeenDNS"
                    client.connected = True
                    client.session = expired = Mock()
                    expired.request.side_effect = (
                        [response(200)] if endpoint == "optional" else []
                    ) + [response(401)]
                    replacement = Mock()
                    replacement.request.side_effect = [login_challenge(), response(status)]
                    with (
                        patch.object(client.transport, "create_session", return_value=replacement),
                        patch.object(client, "_cache_successful_snapshot") as cache,
                    ):
                        result = client.refresh(force_full=True)

                    self.assertFalse(result.success)
                    self.assertEqual(result.failure_kind, kind)
                    self.assertFalse(client.connected)
                    self.assertIsNone(client.session)
                    cache.assert_not_called()
                    expired.close.assert_called_once()
                    replacement.close.assert_called_once()

    def test_expired_version_read_does_not_try_another_route_when_login_was_rejected(self):
        client = KeeneticClient("demo", "unused")
        client.transport.persist_history = False
        first = Mock()
        first.request.side_effect = [login_challenge(), response(200), response(401)]
        rejected = Mock()
        rejected.request.side_effect = [login_challenge(), response(403)]
        with patch.object(
            client.transport,
            "create_session",
            side_effect=[first, rejected],
        ) as sessions:
            result = client.connect_to_router("192.0.2.1", "router.example")
        self.assertFalse(result.success)
        self.assertEqual(result.failure_kind, "authentication")
        self.assertEqual(sessions.call_count, 2)
        self.assertIsNone(client.session)

    def test_optional_unsupported_endpoint_still_allows_a_snapshot(self):
        client = KeeneticClient("demo", "unused")
        client.transport.persist_history = False
        client.base_url = "https://router.example"
        client.connection_type = "KeenDNS"
        client.connected = True
        client.session = Mock()
        client.session.request.side_effect = [response(200)] + [response(404) for _ in range(12)]
        with patch.object(client, "_cache_successful_snapshot") as cache:
            result = client.refresh(force_full=True)
        self.assertTrue(result.success)
        self.assertTrue(client.connected)
        cache.assert_called_once()

    def test_successful_session_renewal_preserves_snapshot_and_optional_read_contract(self):
        client = KeeneticClient("demo", "unused")
        client.transport.persist_history = False
        client.base_url = "https://router.example"
        client.connection_type = "KeenDNS"
        client.connected = True
        client.session = expired = Mock()
        expired.request.side_effect = [response(200), response(401)]
        renewed = Mock()
        renewed.request.side_effect = [login_challenge()] + [response(200) for _ in range(24)]
        with (
            patch.object(client.transport, "create_session", return_value=renewed),
            patch.object(client.transport, "_retry_backoff"),
            patch.object(client, "_cache_successful_snapshot") as cache,
        ):
            result = client.refresh(force_full=True)
        self.assertTrue(result.success)
        self.assertIs(client.session, renewed)
        cache.assert_called_once()
        expired.close.assert_called_once()
        renewed.request.side_effect = [response(401)]
        with patch.object(client.transport, "reauthenticate", return_value=False):
            self.assertEqual(client.get_rci_data("show/optional", required=False), {})

    def test_firmware_reboot_respects_both_strict_profile_modes(self) -> None:
        for policy in ("local", "keendns", "auto"):
            with self.subTest(policy=policy):
                monitor = RouterMonitor(
                    {
                        "id": 7,
                        "connection_mode": policy,
                        "local_ip": "192.0.2.1",
                        "keendns": "router.example",
                    }
                )
                client = SimpleNamespace(
                    router_update_service=SimpleNamespace(
                        install_update=Mock(
                            return_value=OperationResult.unknown_result(
                                "Ожидается перезагрузка.",
                                reboot_expected=True,
                            )
                        ),
                    ),
                    close=Mock(),
                )
                monitor.process_action(
                    client=client,
                    action_type="router_update_install",
                    payload="stable",
                )
                self.assertEqual(monitor.expected_handoff_mode(), policy)
                client.close.assert_called_once()
                client.router_update_service.install_update.assert_called_once_with("stable")

    def test_login_rejection_ends_handoff_without_waiting_or_retrying(self) -> None:
        monitor = RouterMonitor({"id": 7, "connection_mode": "keendns"})
        client = SimpleNamespace(
            connected=False,
            base_url=None,
            close=Mock(),
            abort_pending_io=Mock(),
            transport=SimpleNamespace(record_monitor_state=Mock()),
            connect_to_router=Mock(
                return_value=ConnectionResult(
                    False,
                    "Вход отклонён.",
                    failure_kind="authentication",
                )
            ),
        )
        monitor.begin_expected_handoff(client, "keendns")
        updates = []
        monitor.updated.connect(lambda _id, result: updates.append(result))
        with (
            patch("core.connection_worker.KeeneticClient", return_value=client),
            patch.object(monitor._wake_event, "wait", side_effect=lambda _delay: monitor.stop()),
        ):
            monitor.run()

        self.assertEqual(client.connect_to_router.call_count, 1)
        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0].connection_state, "authentication_required")
        self.assertFalse(updates[0].transient_failure_suppressed)
        self.assertEqual(updates[0].last_result_message, "Вход отклонён.")
        self.assertFalse(monitor.expected_handoff_mode())
        self.assertTrue(monitor._authentication_blocked)

    def test_handoff_does_not_claim_success_before_confirmation(self) -> None:
        monitor = RouterMonitor({"id": 7})
        client = SimpleNamespace(
            base_url=None,
            close=Mock(),
            transport=SimpleNamespace(record_monitor_state=Mock()),
        )
        monitor.begin_expected_handoff(client, "keendns")
        result = monitor.apply_reachability_state(ConnectionResult(False, "Нет ответа."), client)
        self.assertEqual(result.connection_state, "handoff")
        self.assertTrue(result.transient_failure_suppressed)
        self.assertNotIn("выполнено", result.last_result_message)
        self.assertIn("KeenDNS", result.last_result_message)

    def test_immediate_post_action_refresh_also_pauses_on_rejected_login(self) -> None:
        monitor = RouterMonitor({"id": 8})
        client = SimpleNamespace(
            connected=True,
            base_url=None,
            close=Mock(),
            transport=SimpleNamespace(record_monitor_state=Mock()),
            refresh=Mock(
                return_value=ConnectionResult(
                    False,
                    "Вход отклонён.",
                    failure_kind="authentication",
                )
            ),
        )
        monitor.emit_immediate_refresh(client)
        self.assertTrue(monitor._authentication_blocked)
        client.refresh.return_value = ConnectionResult(True, "Подключено.")
        monitor.emit_immediate_refresh(client)
        self.assertFalse(monitor._authentication_blocked)
