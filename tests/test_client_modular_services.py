from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

import requests

from core.keenetic_client import ConnectionResult, KeeneticClient
from core.router_connection_result import ConnectionResult as SharedConnectionResult
from core.services.wired_topology import WiredTopology


class TraversalCountingConfig(dict):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.traversals = 0

    def values(self):
        self.traversals += 1
        return super().values()


class ClientModularServicesTests(unittest.TestCase):
    def test_connection_result_previous_import_is_the_shared_type(self) -> None:
        self.assertIs(ConnectionResult, SharedConnectionResult)
        self.assertEqual(ConnectionResult(False, "offline").message, "offline")

    def test_wired_group_indexes_transports_once_and_preserves_sharing_rules(self) -> None:
        config = TraversalCountingConfig({
            "PPPoE0": {"pppoe": True, "connect": {"via": "Ethernet0"}},
            "PPPoE1": {"pppoe": True, "connect": {"via": "Ethernet1"}},
            "PPPoE2": {"pppoe": True, "connect": {"via": "Ethernet2"}},
            "L2TP0": {"connect": {"via": "Ethernet2"}},
            "Ethernet0": {},
            "Ethernet1": {"ip": {"global": {}}},
            "Ethernet2": {},
        })
        connections = [
            {"interface_id": name} for name in config
        ]
        connections[4].update(name="Provider line", ipv4="192.0.2.11/24")
        grouped = KeeneticClient.group_authenticated_cable_connections(
            connections=connections, interface_config_data=config,
        )
        self.assertEqual(config.traversals, 1)
        self.assertNotIn("Ethernet0", {item["interface_id"] for item in grouped})
        self.assertIn("Ethernet1", {item["interface_id"] for item in grouped})
        self.assertIn("Ethernet2", {item["interface_id"] for item in grouped})
        self.assertEqual(grouped[0]["transport_name"], "Provider line")
        self.assertEqual(grouped[0]["transport_ipv4"], "192.0.2.11/24")

        quiet = TraversalCountingConfig({"Ethernet9": {}})
        WiredTopology.group_authenticated_cable_connections(
            connections=[{"interface_id": "Ethernet9"}], interface_config_data=quiet,
        )
        self.assertEqual(quiet.traversals, 0)

    def test_home_vlan_accepts_unique_winner_but_does_not_break_ties(self) -> None:
        def port(vid: int):
            return {"switchport": {"access": {"vid": vid}}}

        config = {"GigabitEthernet0/1": port(7), "GigabitEthernet0/2": port(8)}
        options = {
            "parent_id": "GigabitEthernet0",
            "provider_port_id": "GigabitEthernet0/0",
            "provider_vlan_id": 10,
            "interface_config": config,
        }
        self.assertIsNone(WiredTopology.find_home_vlan_id(**options))
        config["GigabitEthernet0/3"] = port(7)
        self.assertEqual(KeeneticClient.find_home_vlan_id(**options), 7)

    def test_include_flattening_keeps_first_occurrence_order(self) -> None:
        payload = [{"interface": "Vlan4", "nested": [{"interface": "Vlan5"}]},
                   " Vlan4 ", "Vlan6"]
        self.assertEqual(
            KeeneticClient.collect_included_interfaces(payload), ["Vlan4", "Vlan5", "Vlan6"]
        )

    def test_parse_and_batch_keep_client_callback_overrides(self) -> None:
        client = KeeneticClient("admin", "unused-test-secret")
        query = Mock(return_value=(True, {}, ""))
        client.post_rci_query = query
        self.assertEqual(client.execute_parse_command("show version"), (True, ""))
        query.assert_called_once_with({"parse": "show version"}, timeout=15)

        response = Mock()
        response.json.return_value = []
        client.transport.request = Mock(return_value=response)
        client.extract_batch_rci_errors = Mock(return_value=["mock failure"])
        self.assertEqual(
            client.execute_rci_batch([], operation_name="Test"), (False, "Test: mock failure")
        )
        client.extract_batch_rci_errors.assert_called_once_with([])

    def test_write_replay_protection_remains_active_through_facade(self) -> None:
        client = KeeneticClient("admin", "unused-test-secret")
        client.transport.persist_history = False
        denied = requests.Response()
        denied.status_code = 401
        denied._content = b""
        session = Mock()
        session.request.return_value = denied
        client.transport.session = session
        client.transport.connected = True
        client.transport.base_url = "https://example.invalid"

        with (
            patch.object(client.transport, "reauthenticate") as reauth,
            client.transport.without_automatic_write_replay(),
        ):
            accepted, _message = client.execute_rci_batch([], operation_name="Test")
        self.assertFalse(accepted)
        reauth.assert_not_called()
        session.request.assert_called_once()
        self.assertFalse(client.transport.connected)
