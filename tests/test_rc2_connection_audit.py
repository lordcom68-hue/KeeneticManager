from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

import requests

from core.keenetic_client import ConnectionResult, KeeneticClient
from core.services.errors import KeeneticAuthenticationError, KeeneticConnectionError
from core.services.rci_transport import RciTransport


def response(status: int) -> requests.Response:
    result = requests.Response()
    result.status_code = status
    result._content = b""
    return result


class ConnectionAuditTests(unittest.TestCase):
    def test_public_auto_connect_continues_after_first_snapshot_transport_failure(self):
        client = KeeneticClient("test", "unused")
        client.transport.persist_history = False
        local = "http://192.0.2.2"
        remote = "https://router.example"
        snapshots = [
            ConnectionResult(False, "Read timeout", failure_kind="timeout"),
            ConnectionResult(True, "OK", connected_url=remote, connection_type="KeenDNS"),
        ]
        with (
            patch.object(client.transport, "connect_candidate") as connect,
            patch.object(client, "get_version_data", return_value={}),
            patch.object(client, "refresh", side_effect=snapshots),
        ):
            result = client.connect_to_router(local, remote)
        self.assertIs(result, snapshots[1])
        self.assertEqual([entry.kwargs["base_url"] for entry in connect.call_args_list],
                         [local, remote])

    def test_public_connect_does_not_retry_another_route_on_known_auth_failure(self):
        client = KeeneticClient("test", "unused")
        client.transport.persist_history = False
        denied = ConnectionResult(False, "Access denied", failure_kind="authentication")
        with (
            patch.object(client.transport, "connect_candidate") as connect,
            patch.object(client, "get_version_data", return_value={}),
            patch.object(client, "refresh", return_value=denied),
        ):
            result = client.connect_to_router("192.0.2.2", "router.example")
        self.assertIs(result, denied)
        connect.assert_called_once()

    def test_gateway_failure_during_login_preserves_tls_and_is_not_bad_password(self):
        transport = RciTransport(username="test", password="unused", persist_history=False)
        session = Mock()
        challenge = response(401)
        challenge.headers.update({"X-NDM-Realm": "test", "X-NDM-Challenge": "sample"})
        session.request.side_effect = [challenge, response(503)]
        with (
            patch.object(transport, "create_session", return_value=session),
            self.assertRaisesRegex(KeeneticConnectionError, "HTTP 503"),
        ):
            transport.connect_candidate(base_url="https://router.example", connection_type="KeenDNS")
        self.assertTrue(all(call.kwargs["verify"] is True for call in session.request.call_args_list))
        self.assertTrue(all(call.kwargs["allow_redirects"] is False
                            for call in session.request.call_args_list))
        session.close.assert_called_once()

    def test_failed_read_reauth_clears_the_session_used_for_queued_write_identity(self):
        transport = RciTransport(username="test", password="unused", persist_history=False)
        old = Mock()
        old.request.return_value = response(401)
        transport.session = old
        transport.connected = True
        transport.base_url = "https://router.example"
        with (
            patch.object(transport, "reauthenticate", return_value=False),
            self.assertRaises(KeeneticAuthenticationError),
        ):
            transport.request(method="GET", path="/rci/show/version", endpoint="show/version",
                              required=True, timeout=1)
        self.assertIsNone(transport.session)
        self.assertFalse(transport.connected)
        self.assertEqual(transport.base_url, "https://router.example")
        old.close.assert_called_once()
