from __future__ import annotations

import unittest

from core.network_values import (
    capability_tokens,
    find_first_value,
    first_ipv6_address,
    mac_address,
    switch_is_on,
    wifi_interfaces,
)


class NetworkValuesTests(unittest.TestCase):
    def test_first_value_keeps_parent_precedence_and_falsey_values(self):
        self.assertEqual(find_first_value({"nested": {"FLAG": 7}, "flag": 0}, ("FLAG",)), 0)
        self.assertFalse(find_first_value([{"FLAG": None}, {"flag": False}, {"flag": 1}], ("flag",)))
        self.assertIsNone(find_first_value(({"FLAG": 1},), ("flag",)))

    def test_lookup_survives_deep_and_cyclic_mock_values(self):
        nested = leaf = {}
        for _ in range(1600):
            leaf["child"] = leaf = {}
        leaf["child"] = nested
        leaf["target"] = {"payload": 123}
        self.assertEqual(find_first_value(nested, ("TARGET",)), {"payload": 123})
        self.assertIsNone(find_first_value(nested, ("missing",)))
        self.assertIsNone(first_ipv6_address(nested))

    def test_ipv6_prioritizes_address_keys_and_falls_back_to_link_local(self):
        data = {"diagnostics": "2001:db8::9",
                "address": [False, "fe80::1%eth0/64", "[2001:db8::7/64]"]}
        self.assertEqual(first_ipv6_address(data), "2001:db8::7")
        self.assertEqual(first_ipv6_address([True, "192.0.2.2", "fe80::1%eth0", "fe80::2"]), "fe80::1")
        self.assertIsNone(first_ipv6_address({"ipv6": False, "address": "192.0.2.2"}))

    def test_common_value_rules(self):
        self.assertEqual(mac_address("02-AA.bb:cc-dd-ee"), "02:AA:BB:CC:DD:EE")
        self.assertEqual(mac_address("01:zz:03:04:05:06"), "")
        self.assertEqual(capability_tokens("USB, Storage, usb"), {"usb", "storage"})
        self.assertEqual(capability_tokens(["WiFi", "  ", "MWS"]), {"wifi", "mws"})
        self.assertEqual(wifi_interfaces({"interfaces": ["a", "a ", None, "b"]}), ["a", "b"])
        self.assertEqual(wifi_interfaces({"interface_id": " a,a,b "}), ["a", "b"])
        self.assertTrue(switch_is_on(" Enabled "))
        self.assertFalse(switch_is_on("false"))
        self.assertFalse(switch_is_on([]))


if __name__ == "__main__":
    unittest.main()
