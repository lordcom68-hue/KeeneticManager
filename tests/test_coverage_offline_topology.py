from __future__ import annotations

import copy
import unittest

from core.topology_engine import TopologyEngine


def online(address: str = "192.0.2.10", **fields: object) -> dict:
    return {"link": "up", "connected": "yes", "state": "up", "address": address, **fields}


class OfflineTopologyTests(unittest.TestCase):
    def test_gateway_alias_and_physical_role_resolve_to_the_logical_provider(self) -> None:
        interfaces = {
            "legacy-port-row": {
                "id": "GigabitEthernet0/2",
                "type": "Ethernet",
                "public": "yes",
                "label": "3",
                "role": [
                    None,
                    {"role": "lan", "for": "Bridge0"},
                    {"role": "inet"},
                    {"role": " INET ", "for": " ProviderTag "},
                ],
            },
            "legacy-provider-row": online(
                "192.0.2.2",
                id="ProviderTag",
                description="Provider name from settings",
                type="Vlan",
                **{"interface-name": "active-alias"},
            ),
            "Bridge0": online("198.51.100.1", type="Bridge"),
            "incomplete-row": ["not an interface"],
        }
        before = copy.deepcopy(interfaces)
        result = TopologyEngine(
            {"gateway": {"address": "192.0.2.1", "interface": "active-alias"}},
            interfaces,
        ).build()

        self.assertEqual(interfaces, before)
        self.assertEqual(result.gateway_interface, "active-alias")
        self.assertEqual(result.gateway_address, "192.0.2.1")
        self.assertEqual(set(result.nodes), {"GigabitEthernet0/2", "ProviderTag", "Bridge0"})
        self.assertEqual(result.nodes["GigabitEthernet0/2"].children, ["ProviderTag"])
        self.assertEqual(result.nodes["Bridge0"].children, [])
        self.assertEqual(result.nodes["Bridge0"].role, "other")
        provider = result.nodes["ProviderTag"]
        self.assertTrue(provider.default_gateway)
        self.assertEqual(provider.parent_id, "GigabitEthernet0/2")
        self.assertEqual(
            result.connections,
            [
                {
                    "interface_id": "ProviderTag",
                    "name": "Provider name from settings",
                    "display_name": "Provider name from settings",
                    "interface_name": "active-alias",
                    "description": "Provider name from settings",
                    "status": "Online",
                    "address": "192.0.2.2",
                    "gateway": "192.0.2.1",
                    "role": "primary",
                    "type": "Ethernet (WAN)",
                    "port": "WAN, порт 3",
                    "physical_interface": "GigabitEthernet0/2",
                    "parent_interface": "GigabitEthernet0/2",
                    "enabled": True,
                    "topology_path": ["GigabitEthernet0/2", "ProviderTag"],
                }
            ],
        )

    def test_no_default_route_promotes_ethernet_before_wireless_mobile_and_pppoe(self) -> None:
        interfaces = {
            "Pppoe0": online(type="PPPoE", via="GigabitEthernet0/Vlan20", peer="198.51.100.11"),
            "Modem0": online(type="LTE", **{"remote-address": "198.51.100.12"}),
            "WifiMaster1/WifiStation0": online("", type="WifiStation"),
            "GigabitEthernet0/Vlan20": online(
                type="Vlan",
                **{"global": True, "gateway": "192.0.2.1"},
            ),
            "GigabitEthernet0": {"type": "Ethernet"},
            "WifiMaster1": {"type": "WifiMaster"},
            "WorkTunnel0": online(
                "",
                type="WireGuard",
                via="GigabitEthernet0/Vlan20",
                description="Ignored as a tunnel display name",
                **{"interface-name": "Work tunnel"},
            ),
            "DormantVpn": {"type": "OpenVPN", "state": "down"},
        }
        result = TopologyEngine({}, interfaces).build()
        connections = result.connections
        self.assertEqual(
            [c["interface_id"] for c in connections],
            [
                "GigabitEthernet0/Vlan20",
                "WifiMaster1/WifiStation0",
                "Modem0",
                "Pppoe0",
                "WorkTunnel0",
            ],
        )
        self.assertEqual(
            [c["role"] for c in connections],
            [
                "primary",
                "backup",
                "backup",
                "backup",
                "vpn",
            ],
        )
        self.assertEqual(
            [c["type"] for c in connections],
            [
                "Ethernet",
                "Wireless ISP 5 ГГц",
                "Mobile",
                "PPPoE",
                "WireGuard",
            ],
        )
        self.assertEqual(
            connections[0]["topology_path"], ["GigabitEthernet0", "GigabitEthernet0/Vlan20"]
        )
        self.assertEqual(connections[0]["gateway"], "192.0.2.1")
        self.assertEqual(
            connections[1]["topology_path"], ["WifiMaster1", "WifiMaster1/WifiStation0"]
        )
        self.assertEqual(connections[1]["address"], "—")
        self.assertEqual(connections[2]["display_name"], "Мобильный интернет")
        self.assertEqual(connections[2]["gateway"], "198.51.100.12")
        self.assertEqual(connections[3]["display_name"], "PPPoE-подключение")
        self.assertEqual(connections[3]["gateway"], "198.51.100.11")
        self.assertEqual(connections[4]["display_name"], "Work tunnel")
        self.assertEqual(connections[4]["status"], "Online")
        self.assertEqual(
            result.nodes["GigabitEthernet0/Vlan20"].children, ["Pppoe0", "WorkTunnel0"]
        )
        self.assertEqual(result.nodes["DormantVpn"].role, "vpn")

    def test_dedicated_wan_and_expected_offline_cards_remain_actionable(self) -> None:
        interfaces = {
            "Dedicated": {
                "type": "GigabitEthernet",
                "port": {"id": "GigabitEthernet1/0"},
                "link": "down",
                "state": "down",
                "defaultgw": "yes",
                "summary": {"layer": {"conf": "disabled"}},
            },
            "LinkNegotiating": online(
                type="Ethernet",
                summary={"layer": {"link": "negotiating"}},
                **{"global": "true"},
            ),
            "GlobalButAddressless": online("", type="Ethernet", **{"global": "yes"}),
            "WifiMaster0/WifiStation": {"type": "WifiStation", "state": "down"},
            "Fallback/WifiStation": online("", type="WifiStation"),
            "DisabledTunnel": {
                "type": "OpenVPN",
                "state": "down",
                "summary": {"layer": {"conf": "disabled"}},
            },
            "OtherTunnel": {"type": "OpenVPN", "state": "down"},
        }
        result = TopologyEngine({}, interfaces, manually_disabled={"DisabledTunnel"}).build()
        self.assertEqual(
            [c["interface_id"] for c in result.connections],
            [
                "Dedicated",
                "LinkNegotiating",
                "Fallback/WifiStation",
                "DisabledTunnel",
            ],
        )
        dedicated, negotiating, wireless, vpn = result.connections
        self.assertEqual(dedicated["role"], "primary")
        self.assertEqual(dedicated["port"], "WAN-порт")
        self.assertEqual(dedicated["physical_interface"], "GigabitEthernet1/0")
        self.assertEqual(dedicated["status"], "Offline")
        self.assertFalse(dedicated["enabled"])
        self.assertEqual(negotiating["status"], "Offline")
        self.assertTrue(negotiating["enabled"])
        self.assertEqual(wireless["type"], "Wireless ISP")
        self.assertEqual(vpn["status"], "Offline")
        self.assertFalse(vpn["enabled"])
        self.assertEqual(result.nodes["WifiMaster0/WifiStation"].transport, "Wireless ISP 2.4 ГГц")
        self.assertTrue(result.nodes["GlobalButAddressless"].online)

    def test_offline_assigned_internet_port_uses_one_based_number_when_label_is_missing(
        self,
    ) -> None:
        engine = TopologyEngine(
            {"gateway": "not a gateway record"},
            {
                "Ethernet0/0": {
                    "id": "Ethernet0/0",
                    "role": [{"role": "inet", "for": "LanUplink"}],
                },
                "LanUplink": {"type": "Vlan", "state": "down", "connected": False},
            },
        )
        (connection,) = engine.build_connections()
        self.assertEqual(connection["display_name"], "Интернет-порт 1")
        self.assertEqual(connection["status"], "Offline")
        self.assertEqual(connection["role"], "backup")
        self.assertEqual(connection["topology_path"], ["Ethernet0/0", "LanUplink"])
        self.assertEqual(connection["address"], "—")
        self.assertTrue(connection["enabled"])

    def test_incomplete_top_level_snapshot_is_empty_not_a_phantom_uplink(self) -> None:
        self.assertEqual(TopologyEngine({}, {"row": None}).build_connections(), [])
        result = TopologyEngine(None, []).build()
        self.assertEqual(result.nodes, {})
        self.assertEqual(result.connections, [])
        self.assertEqual(result.gateway_interface, "")
        self.assertEqual(result.gateway_address, "—")


if __name__ == "__main__":
    unittest.main()
