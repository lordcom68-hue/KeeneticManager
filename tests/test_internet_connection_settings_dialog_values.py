from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog

from ui.widgets.internet_connection_settings_dialog import InternetConnectionSettingsDialog


class InternetConnectionSettingsValuesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self, **fields):
        result = InternetConnectionSettingsDialog(
            {"interface_id": "ISP", "description": "WAN", "mtu": 1500, **fields}
        )
        self.addCleanup(result.close)
        return result

    def test_unchanged_form_is_rejected_without_payload(self):
        dialog = self.dialog()
        dialog.save_button.click()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)
        self.assertEqual(dialog.changes(), {})
        self.assertIsNone(dialog.protocol_change_settings())

    def test_form_emits_only_changed_fields_and_keeps_integers(self):
        dialog = self.dialog(ipv4_settings_supported=True, mac_settings_supported=True)
        dialog.description_edit.setText("  Main line  ")
        dialog.mtu_edit.setText("1496")
        dialog.provider_dns_check.setChecked(False)
        dialog.primary_dns_edit.setText("2001:0db8:0000::0001")
        dialog.secondary_dns_edit.setText("192.0.2.53")
        dialog.ipv4_dhcp_check.setChecked(False)
        dialog.ipv4_address_edit.setText("192.0.2.30")
        dialog.ipv4_prefix_edit.setText("24")
        dialog.ipv4_gateway_edit.setText("192.0.2.1")
        dialog.mac_mode_combo.setCurrentIndex(dialog.mac_mode_combo.findData("manual"))
        dialog.mac_address_edit.setText("02-11-22-33-44-55")

        dialog.save_button.click()

        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(
            dialog.changes(),
            {
                "description": "Main line",
                "mtu": 1496,
                "use_provider_dns": False,
                "manual_dns": ["2001:db8::1", "192.0.2.53"],
                "ipv4": {
                    "dhcp": False,
                    "address": "192.0.2.30",
                    "prefix": 24,
                    "gateway": "192.0.2.1",
                },
                "mac": {"mode": "manual", "address": "02:11:22:33:44:55"},
            },
        )

    def test_dns_rejects_equal_addresses_in_distinct_spellings(self):
        dialog = self.dialog()
        dialog.provider_dns_check.setChecked(False)
        dialog.primary_dns_edit.setText("2001:db8::1")
        dialog.secondary_dns_edit.setText("2001:0db8::01")

        with patch.object(dialog, "_show_error") as show_error:
            dialog.save_button.click()

        self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)
        show_error.assert_called_once()
        self.assertIn("не должны совпадать", show_error.call_args.args[0])

    def test_pppoe_protocol_payload_is_separate_and_keeps_mtu_bound(self):
        dialog = self.dialog(protocol_change_supported=True)
        dialog.protocol_combo.setCurrentIndex(dialog.protocol_combo.findData("pppoe"))
        dialog.protocol_username_edit.setText(" test-user ")
        dialog.protocol_password_edit.setText("test-secret")
        dialog.protocol_service_edit.setText(" test-service ")
        dialog.mtu_edit.setText("1493")

        with patch.object(dialog, "_show_error") as show_error:
            dialog.save_button.click()
            self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)
            self.assertIn("1492", show_error.call_args.args[0])

        dialog.mtu_edit.setText("1492")
        dialog.save_button.click()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(dialog.changes(), {})
        self.assertEqual(
            dialog.protocol_change_settings(),
            {
                "target_protocol": "pppoe",
                "description": "WAN",
                "mtu": 1492,
                "username": "test-user",
                "password": "test-secret",
                "service": "test-service",
            },
        )

    def test_ping_check_payload_normalizes_hostname_and_keeps_numeric_options(self):
        dialog = self.dialog(ping_check_supported=True)
        dialog.ping_check_mode_combo.setCurrentIndex(dialog.ping_check_mode_combo.findData("tls"))
        dialog.ping_check_host_edit.setText("  Пример.РФ.  ")
        dialog.ping_check_port_spin.setValue(8443)
        dialog.ping_check_interval_spin.setValue(20)
        dialog.ping_check_max_fails_spin.setValue(4)

        dialog.save_button.click()

        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(
            dialog.changes(),
            {
                "ping_check": {
                    "mode": "tls",
                    "host": "xn--e1afmkfd.xn--p1ai",
                    "port": 8443,
                    "interval": 20,
                    "max_fails": 4,
                }
            },
        )

    def test_wireless_ssid_uses_utf8_byte_limit(self):
        dialog = self.dialog(
            wireless_isp_settings_supported=True,
            wireless_isp_open_network=True,
            wireless_isp_ssid="Test Wi-Fi",
        )
        dialog.wireless_ssid_edit.setText("я" * 17)
        with patch.object(dialog, "_show_error") as show_error:
            dialog.save_button.click()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)
        self.assertIn("32 байт", show_error.call_args.args[0])

        dialog.wireless_ssid_edit.setText("я" * 16)
        dialog.save_button.click()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(dialog.changes(), {"wireless_isp": {"ssid": "я" * 16}})


if __name__ == "__main__":
    unittest.main()
