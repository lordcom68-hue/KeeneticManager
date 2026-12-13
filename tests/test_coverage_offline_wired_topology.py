from __future__ import annotations

import copy
import unittest

from core.services.wired_topology import WiredTopology


class OfflineWiredTopologyTests(unittest.TestCase):
    def test_saved_switch_roles_override_stale_runtime_but_never_relabel_dedicated_wan(
        self,
    ) -> None:
        profiles = {
            "Eth0/0": {"switchport": {"access": {"vid": "2"}}, "role": {"role": "inet"}},
            "Eth0/1": {"switchport": {"access": {"vid": "1"}}, "role": [{"role": ""}, 1]},
            "Eth0/2": {"switchport": {}, "role": ["unused", {"role": " INTERNET "}]},
            "Dedicated": {"role": {"role": "inet"}},
            "Radio": {"switchport": {}, "role": {"role": "wan"}},
        }
        ports = [
            {"interface_id": "Eth0/0", "name": "LAN", "role": "LAN"},
            {"interface_id": "Eth0/1", "physical_name": "LAN", "role": "WAN"},
            {"id": "Eth0/2", "physical_name": "3", "role": "LAN"},
            {"interface_id": "Dedicated", "role": "WAN", "description": "factory"},
            {"interface_id": "Radio", "kind": "wifi", "role": "custom"},
            {"name": "no interface identifier"},
            4,
        ]
        config_before = copy.deepcopy(profiles)
        unchanged = copy.deepcopy(ports[3:])

        WiredTopology.correct_switch_port_assignments_from_config(ports, profiles)

        self.assertEqual([p["role"] for p in ports[:3]], ["WAN", "LAN", "WAN"])
        self.assertEqual(
            [p["description"] for p in ports[:3]], ["Назначение: WAN", "", "Назначение: WAN"]
        )
        self.assertEqual(ports[3:], unchanged)
        self.assertEqual(profiles, config_before)

    def test_dedicated_port_uses_nested_single_runtime_descriptor_and_parent_fallback(self) -> None:
        controller = "GigabitEthernet1"
        parent = {
            "type": "GigabitEthernet",
            "traits": ["physical"],
            "port": {"0": {"id": "GigabitEthernet1/0", "interface-name": "4"}, "status": None},
            "link": " UP ",
            "speed": "1000",
            "duplex": "full",
        }
        self.assertEqual(
            WiredTopology.dedicated_wan_runtime_info(
                transport_id=controller, interface_data={controller: parent}
            ),
            {
                "transport_id": controller,
                "port_id": "GigabitEthernet1/0",
                "port_label": "WAN",
                "port_number": "4",
                "port_display_name": "WAN (порт 4)",
                "parent_id": controller,
                "link": "up",
                "speed": "1000",
                "duplex": "full",
            },
        )
        for not_dedicated in (
            None,
            dict(parent, traits=["SWITCH"]),
            dict(parent, type="WifiMaster"),
            dict(parent, port={"0": {"id": "a"}, "1": {"id": "b"}}),
        ):
            with self.subTest(runtime=not_dedicated):
                self.assertEqual(
                    WiredTopology.dedicated_wan_runtime_info(
                        transport_id=controller, interface_data={controller: not_dedicated}
                    ),
                    {},
                )

    def test_net_config_prefers_the_home_bridge_and_its_non_provider_vlan(self) -> None:
        config = {
            "NotABridge": {"include": "Ethernet1/Vlan40", "security-level": "private"},
            "BridgePublic": {"rename": "Guest", "include": "Ethernet0/Vlan23"},
            "BridgePrivate": {
                "rename": "Домашняя сеть",
                "security-level": {"private": "yes"},
                "include": [
                    {"interface": "Ethernet0/Vlan7"},
                    {"nested": ["Ethernet0/Vlan7", "Ethernet1/Vlan12", "Ethernet0/Vlan10"]},
                ],
            },
        }
        self.assertEqual(WiredTopology.find_home_bridge_id(config), "BridgePrivate")
        self.assertEqual(
            WiredTopology.find_home_vlan_id(
                parent_id="Ethernet0",
                provider_port_id="Ethernet0/0",
                provider_vlan_id=10,
                interface_config=config,
            ),
            7,
        )
        self.assertEqual(WiredTopology.find_home_bridge_id({}), "")
        self.assertEqual(WiredTopology.find_home_bridge_id({**config, "Bridge0": {}}), "Bridge0")
        self.assertEqual(
            WiredTopology.extract_vlan_interface_parts(" ethernet1/vLaN0012 "), ("ethernet1", 12)
        )

    def test_vlan_picker_respects_interface_names_port_access_and_profile_reservations(
        self,
    ) -> None:
        config = {
            "Ethernet0/Vlan2": None,
            "Ethernet0/0": {"switchport": {"access": {"vid": "3"}, "mode": {"mode": " trunk "}}},
            "Ethernet0/1": {
                "switchport": {"access": {"vid": "invalid"}, "mode": [None, {"mode": "access"}]}
            },
            "IPoE0": {"ipoe": {"busy-vlan": ["4, invalid", ["4", "5", ""]]}},
            "Bridge0": {"iseg": {"busy-vlan": "6,7"}},
        }
        self.assertEqual(WiredTopology.choose_internal_vlan_id(config), 8)
        self.assertEqual(WiredTopology.extract_port_switch_mode(config["Ethernet0/0"]), "trunk")
        self.assertEqual(WiredTopology.extract_port_switch_mode(config["Ethernet0/1"]), "access")
        self.assertIsNone(WiredTopology.extract_port_access_vid(config["Ethernet0/1"]))
        occupied = {f"Ethernet0/Vlan{vid}": {} for vid in range(2, 4095)}
        self.assertIsNone(WiredTopology.choose_internal_vlan_id(occupied))

    def test_runtime_port_selects_exact_id_and_reports_link_for_supported_shapes(self) -> None:
        for snapshot, port, expected in (
            (
                {"Ethernet0/0": {"link": "down", "state": "up", "speed": 100}},
                "Ethernet0/0",
                {"known": True, "active": False, "link": "down", "speed": 100},
            ),
            (
                {"Ethernet0": {"port": {"id": "Ethernet0/1", "connected": "true", "speed": 1000}}},
                "Ethernet0/1",
                {"known": True, "active": True, "link": "unknown", "speed": 1000},
            ),
            (
                {"Ethernet0": {"port": {"2": {"id": "Ethernet0/2", "state": " UP "}}}},
                "Ethernet0/2",
                {"known": True, "active": True, "link": "up", "speed": None},
            ),
            (
                {"other": {"port": [None, {"id": "Ethernet1/0", "link": "up", "speed": "2500"}]}},
                "Ethernet1/0",
                {"known": True, "active": True, "link": "up", "speed": "2500"},
            ),
            (
                {"other": {"port": [{"id": "Ethernet1/0", "link": "up"}]}},
                "Ethernet1/1",
                {"known": False, "active": False, "link": "unknown", "speed": None},
            ),
        ):
            with self.subTest(snapshot=snapshot, port=port):
                self.assertEqual(
                    WiredTopology.runtime_ethernet_port_state(
                        interface_runtime=snapshot,
                        port_id=port,
                        parent_id="Ethernet0",
                    ),
                    expected,
                )

    def test_ipv4_overlap_uses_enabled_public_uplinks_not_stale_or_private_interfaces(self) -> None:
        def address(value: str, *, mask: str = "255.255.255.0", **fields: object) -> dict:
            return {"address": value, "mask": mask, **fields}

        snapshot = {
            "invalid": [None],
            "Private": address("192.0.2.4", **{"security-level": "private"}),
            "SavedOff": address("192.0.2.5", **{"global": True}),
            "RuntimeOff": address(
                "192.0.2.6",
                state="down",
                summary={"layer": {"conf": "disabled"}},
                **{"global": True},
            ),
            "NoAddress": address("", **{"global": True}),
            "BadMask": address("192.0.2.7", mask="invalid", **{"global": True}),
            "Backup": address("198.51.100.11", **{"global": True}),
            "Public": address(
                "192.0.2.140", mask="255.255.255.128", **{"security-level": "public"}
            ),
        }
        config = {"SavedOff": {"up": False}}
        settings = {"address": "192.0.2.150/26", "prefix": 26, "dhcp": False}
        self.assertEqual(
            WiredTopology.find_static_ipv4_network_conflict(
                ipv4_settings=settings,
                interface_config=config,
                interface_runtime=snapshot,
            ),
            {
                "interface_id": "Public",
                "network": "192.0.2.128/25",
                "target_network": "192.0.2.128/26",
            },
        )
        for nonconflicting in (
            dict(settings, dhcp=True),
            dict(settings, prefix=33),
            dict(settings, address="203.0.113.5"),
            None,
        ):
            with self.subTest(settings=nonconflicting):
                self.assertEqual(
                    WiredTopology.find_static_ipv4_network_conflict(
                        ipv4_settings=nonconflicting,
                        interface_config=config,
                        interface_runtime=snapshot,
                    ),
                    {},
                )

    def test_tunnel_keeps_dhcp_pending_label_without_promoting_ipv6_to_ipv4(self) -> None:
        profiles = {
            "PPTP0": {"connect": {"via": "Ethernet0"}},
            "PPPoE0": {"connect": {"via": "Ethernet1"}},
            "L2TP0": {"connect": {"via": ""}},
            "Ethernet0": {"ip": {"global": {}}},
        }
        connection_rows = [
            {"interface_id": "PPTP0"},
            {"interface_id": "PPPoE0"},
            {"interface_id": "L2TP0"},
            {
                "interface_id": "Ethernet0",
                "description": "Dedicated transport",
                "ipv4": "2001:db8::1",
                "ipv4_dhcp": True,
            },
            {"interface_id": "Ethernet1", "ipv4": "unavailable"},
        ]
        result = WiredTopology.group_authenticated_cable_connections(
            connections=connection_rows,
            interface_config_data=profiles,
        )
        self.assertEqual(
            [item["interface_id"] for item in result],
            [
                "PPTP0",
                "PPPoE0",
                "L2TP0",
                "Ethernet0",
            ],
        )
        self.assertEqual(result[0]["transport_name"], "Dedicated transport")
        self.assertEqual(result[0]["transport_ipv4"], "DHCP (ожидание)")
        self.assertEqual(result[1]["transport_name"], "Ethernet1")
        self.assertNotIn("transport_ipv4", result[1])
        self.assertNotIn("transport_interface_id", result[2])


if __name__ == "__main__":
    unittest.main()
