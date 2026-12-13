from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QMessageBox  # noqa: E402

from ui.dialogs.wired_ipoe_dialog import CableInternetCreationDialog, CableProtocolChangeDialog  # noqa: E402
from ui.dialogs.wireless_isp_dialog import WirelessIspCreationDialog  # noqa: E402


def choose(combo, value):
    index = combo.findData(value)
    if index < 0:
        raise AssertionError(f"Missing option {value!r}")
    combo.setCurrentIndex(index)


def port(number=2, *, link="up", mode="lan"):
    return {
        "port_id": f"GigabitEthernet0/{number}",
        "port_label": str(number),
        "port_number": number,
        "mode": mode,
        "link": link,
    }


def band(frequency="2.4", *, available=True, configured=False):
    return {
        "id": frequency,
        "available": available,
        "configured": configured,
        "interface_id": "WifiMaster0/WifiStation0" if frequency == "2.4" else "WifiMaster1/WifiStation0",
    }


class ConnectionDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def manage(self, dialog):
        self.addCleanup(dialog.close)
        return dialog

    def test_cable_ports_refresh_preserves_target_and_blocks_when_none_remain(self):
        dialog = self.manage(CableInternetCreationDialog([port(), port(3, link="down")], 2))
        dialog.port_combo.setCurrentIndex(1)
        choose(dialog.priority_combo, 1)
        dialog.description_edit.setText("Standby uplink")

        dialog.update_available_ports([port(3), port(2, link="unknown")], existing_priority_count=4)

        self.assertEqual(dialog.port_combo.currentData()["port_id"], "GigabitEthernet0/3")
        self.assertEqual(dialog.priority_combo.currentData(), 1)
        self.assertEqual(dialog.description_edit.text(), "Standby uplink")
        self.assertIn("потеряют доступ", dialog.port_warning.text())
        dialog.update_available_ports([])
        self.assertFalse(dialog.port_combo.isEnabled())
        self.assertFalse(dialog.save_button.isEnabled())
        self.assertIsNone(dialog.creation_settings())
        dialog.buttons.button(QDialogButtonBox.StandardButton.Cancel).click()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)

    def test_cable_port_that_disappears_requires_a_new_explicit_selection(self):
        dialog = self.manage(CableInternetCreationDialog([port(2), port(3)], 0))
        dialog.port_combo.setCurrentIndex(1)
        dialog.description_edit.setText("Keep user input")
        dialog.dhcp_hostname_edit.setText("fixture-client")
        accepted = []
        dialog.accepted.connect(lambda: accepted.append(True))

        dialog.update_available_ports([port(2)])

        self.assertIsNone(dialog.port_combo.currentData())
        self.assertIn("LAN3", dialog.port_warning.text())
        self.assertIn("выберите", dialog.port_warning.text().lower())
        self.assertTrue(dialog.port_combo.isEnabled())
        self.assertFalse(dialog.save_button.isEnabled())
        dialog.save_button.click()
        self.assertEqual(accepted, [])
        self.assertIsNone(dialog.creation_settings())

        # Background refreshes (including return of old port) do not count
        # as a user choosing where to move the Internet connection.
        for ports in ([], [port(2)], [port(3), port(2)], [port(2), port(3)]):
            dialog.update_available_ports(ports)
            self.assertIsNone(dialog.port_combo.currentData())
            self.assertFalse(dialog.save_button.isEnabled())
            self.assertIn("LAN3", dialog.port_warning.text())
            self.assertEqual(dialog.description_edit.text(), "Keep user input")

        dialog.port_combo.setCurrentIndex(0)
        self.assertEqual(dialog.port_combo.currentData()["port_id"], "GigabitEthernet0/2")
        self.assertTrue(dialog.save_button.isEnabled())
        dialog.save_button.click()
        self.assertEqual(accepted, [True])
        self.assertEqual(dialog.creation_settings()["port"]["port_id"], "GigabitEthernet0/2")
        self.assertEqual(dialog.creation_settings()["dhcp_client"]["hostname"], "fixture-client")

    def test_cable_port_role_change_is_not_an_unchanged_selection(self):
        original = port(2, mode="switch_vlan")
        dialog = self.manage(CableInternetCreationDialog([original], 0))
        self.assertTrue(dialog.save_button.isEnabled())
        dialog.update_available_ports([{**original, "mode": "dedicated_wan", "bridge_id": "Bridge0"}])
        self.assertIsNone(dialog.port_combo.currentData())
        self.assertFalse(dialog.save_button.isEnabled())
        self.assertIn("LAN2", dialog.port_warning.text())

    def test_cable_manual_settings_validate_before_accepting(self):
        dialog = self.manage(CableInternetCreationDialog([port(0, mode="dedicated_wan")], 2))
        self.assertIn("LAN0", dialog.port_warning.text())
        dialog.description_edit.setText("")
        dialog.save_button.click()
        self.assertIn("название", dialog.error_label.text())
        dialog.description_edit.setText("Fiber lab")
        choose(dialog.ipv4_mode_combo, "manual")
        self.assertTrue(dialog.ipv4_address_edit.isEnabled())
        self.assertFalse(dialog.dhcp_hostname_edit.isEnabled())
        dialog.ipv4_address_edit.setText("not-an-address")
        dialog.save_button.click()
        self.assertIn("IPv4-адрес", dialog.error_label.text())
        dialog.ipv4_address_edit.setText("2001:db8::20")
        dialog.ipv4_gateway_edit.setText("192.0.2.1")
        dialog.save_button.click()
        self.assertIn("нужны адреса IPv4", dialog.error_label.text())
        dialog.ipv4_address_edit.setText("192.0.2.20")
        dialog.ipv4_prefix_spin.setValue(27)
        dialog.dns_primary_edit.setText("invalid DNS")
        dialog.save_button.click()
        self.assertIn("Некорректный DNS", dialog.error_label.text())
        dialog.dns_primary_edit.setText("2001:db8::53")
        dialog.dns_secondary_edit.setText("2001:0db8:0:0::53")
        choose(dialog.mac_mode_combo, "manual")
        dialog.mac_address_edit.setText("wrong")
        dialog.save_button.click()
        self.assertIn("Укажите MAC", dialog.error_label.text())
        dialog.mac_address_edit.setText("01:00:00:00:00:01")
        dialog.save_button.click()
        self.assertIn("multicast", dialog.error_label.text())
        dialog.mac_address_edit.setText("02:00:00:00:00:01")
        choose(dialog.ping_mode_combo, "tls")
        self.assertEqual(dialog.ping_port_spin.value(), 443)
        dialog.ping_host_edit.setText("https://ping.example.test")
        dialog.save_button.click()
        self.assertIn("узел Ping Check", dialog.error_label.text())
        self.assertIsNone(dialog.creation_settings())
        dialog.ping_host_edit.setText("CHECK.example.test")
        dialog.ping_port_spin.setValue(8443)
        choose(dialog.priority_combo, 1)
        dialog.save_button.click()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        settings = dialog.creation_settings()
        self.assertEqual(
            settings["ipv4"],
            {"dhcp": False, "address": "192.0.2.20", "prefix": 27, "gateway": "192.0.2.1"},
        )
        self.assertEqual(settings["manual_dns"], ["2001:db8::53"])
        self.assertEqual(settings["mac"], {"mode": "manual", "address": "02:00:00:00:00:01"})
        self.assertEqual(settings["ping_check"]["host"], "check.example.test")
        self.assertEqual(settings["ping_check"]["port"], 8443)
        self.assertEqual(settings["priority_order"], 1)
        self.assertEqual(settings["protocol"], {"type": "none"})

    def test_cable_pppoe_and_l2tp_preserve_correct_transport_parameters(self):
        for protocol, mtu in (("pppoe", 1492), ("l2tp", 1500)):
            with self.subTest(protocol=protocol):
                dialog = self.manage(CableInternetCreationDialog([port(1, link="unknown")], 0))
                self.assertIn("определить не удалось", dialog.port_warning.text())
                choose(dialog.protocol_combo, protocol)
                self.assertEqual(dialog.ppp_mtu_spin.value(), mtu)
                self.assertEqual(dialog.pppoe_service_edit.isHidden(), protocol != "pppoe")
                self.assertEqual(dialog.provider_server_edit.isHidden(), protocol != "l2tp")
                dialog.save_button.click()
                self.assertIn("имя пользователя", dialog.error_label.text())
                dialog.provider_username_edit.setText(" fixture-user ")
                dialog.save_button.click()
                self.assertIn("пароль", dialog.error_label.text())
                dialog.provider_password_edit.setText("fixture-not-a-secret")
                dialog.dhcp_hostname_edit.setText("-invalid")
                dialog.pppoe_service_edit.setText("fiber-lab")
                if protocol == "l2tp":
                    dialog.provider_server_edit.setText("https://bad.example.test")
                    dialog.save_button.click()
                    self.assertIn("L2TP-сервера", dialog.error_label.text())
                    dialog.provider_server_edit.setText("TUNNEL.example.test")
                dialog.save_button.click()
                self.assertIn("DHCP-клиента", dialog.error_label.text())
                self.assertIsNone(dialog.creation_settings())
                dialog.dhcp_hostname_edit.setText("fixture-host")
                dialog.save_button.click()
                self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
                settings = dialog.creation_settings()
                self.assertEqual(settings["ipv4"], {"dhcp": True})
                self.assertEqual(settings["dhcp_client"]["hostname"], "fixture-host")
                self.assertEqual(settings["protocol"]["type"], protocol)
                self.assertEqual(settings["protocol"]["username"], "fixture-user")
                self.assertEqual(settings["protocol"]["mtu"], mtu)
                key = "service" if protocol == "pppoe" else "server"
                expected = "fiber-lab" if protocol == "pppoe" else "tunnel.example.test"
                self.assertEqual(settings["protocol"][key], expected)

    def test_protocol_change_dialog_never_submits_current_protocol(self):
        dialog = self.manage(CableProtocolChangeDialog({
            "provider_protocol": "IPoE",
            "interface_id": "GigabitEthernet0/2",
            "name": "Existing connection",
        }))
        self.assertEqual(dialog.current_protocol, "none")
        self.assertFalse(dialog.save_button.isEnabled())
        self.assertIsNone(dialog.change_settings())
        choose(dialog.target_combo, "pptp")
        self.assertTrue(dialog.save_button.isEnabled())
        self.assertEqual(dialog.mtu_spin.value(), 1400)
        dialog.save_button.click()
        self.assertIn("имя пользователя", dialog.error_label.text())
        dialog.username_edit.setText("fixture-user")
        dialog.save_button.click()
        self.assertIn("пароль", dialog.error_label.text())
        dialog.password_edit.setText("fixture-not-a-secret")
        dialog.server_edit.setText("bad host")
        dialog.save_button.click()
        self.assertIn("PPTP-сервера", dialog.error_label.text())
        self.assertIsNone(dialog.change_settings())
        dialog.server_edit.setText("203.0.113.8")
        dialog.save_button.click()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(dialog.change_settings()["target_protocol"], "pptp")
        self.assertEqual(dialog.change_settings()["server"], "203.0.113.8")

    def test_wisp_scan_does_not_overwrite_manual_ssid_or_bind_wrong_bssid(self):
        dialog = self.manage(WirelessIspCreationDialog(
            bands=[band(), band("5")], existing_priority_count=2,
        ))
        requests = []
        dialog.scan_requested.connect(requests.append)
        dialog.scan_button.click()
        self.assertEqual(requests, ["2.4"])
        self.assertFalse(dialog.scan_button.isEnabled())
        dialog.update_scan_results(
            band="5", success=True, message="", networks=[{"ssid": "Other band"}],
        )
        self.assertFalse(dialog.scan_button.isEnabled())
        first = {"ssid": "Lab AP", "bssid": "02:00:00:00:00:01", "signal": "-52.2", "open": True}
        second = {"ssid": "Second AP", "channel": 11, "signal": "weak", "open": False}
        dialog.update_scan_results(band="2.4", success=True, message="", networks=[{}, first, second])
        self.assertIn("Найдено сетей", dialog.scan_status_label.text())
        self.assertTrue(dialog.scan_button.isEnabled())
        self.assertIn("-52 dBm", dialog.network_combo.currentText())
        self.assertEqual(dialog.manual_ssid_edit.text(), "Lab AP")
        self.assertFalse(dialog.password_edit.isEnabled())
        dialog.bind_bssid_check.setChecked(True)
        dialog.manual_ssid_edit.setText("Hidden lab AP")
        dialog.manual_ssid_edit.textEdited.emit("Hidden lab AP")
        self.assertFalse(dialog.bind_bssid_check.isEnabled())
        dialog.update_scan_results(
            band="2.4", success=False, message="Fixture scan timed out", networks=[{"ssid": "Discard"}],
        )
        self.assertEqual(dialog.scan_status_label.text(), "Fixture scan timed out")
        self.assertEqual(dialog.manual_ssid_edit.text(), "Hidden lab AP")
        dialog.network_combo.setCurrentIndex(1)
        dialog.network_combo.activated.emit(1)
        self.assertEqual(dialog.manual_ssid_edit.text(), "Second AP")
        self.assertIn("канал 11", dialog.network_combo.currentText())
        self.assertTrue(dialog.password_edit.isEnabled())
        dialog.update_available_bands(
            [band(available=False, configured=True), band("5")], existing_priority_count=1,
        )
        self.assertEqual(dialog.band_combo.currentData(), "5")
        self.assertFalse(dialog.band_combo.model().item(0).isEnabled())
        self.assertEqual(dialog.network_combo.currentData()["ssid"], "Other band")
        self.assertEqual(dialog.manual_ssid_edit.text(), "Second AP")

    def test_wisp_manual_wan_errors_are_not_committed(self):
        dialog = self.manage(WirelessIspCreationDialog(bands=[band()], existing_priority_count=2))
        with patch.object(QMessageBox, "warning") as show_warning:
            dialog.manual_ssid_edit.setText("я" * 17)  # 34 UTF-8 bytes, above the 32-byte limit.
            dialog.create_button.click()
            self.assertIn("32 байт", show_warning.call_args.args[-1])
            dialog.manual_ssid_edit.setText("Fixture SSID")
            dialog.description_edit.setText("")
            dialog.create_button.click()
            self.assertIn("не может быть пустым", show_warning.call_args.args[-1])
            dialog.description_edit.setText("Standby Wi-Fi WAN")
            dialog.password_edit.setText("short")
            dialog.create_button.click()
            self.assertIn("8–63", show_warning.call_args.args[-1])
            dialog.password_edit.setText("fixture-password")
            dialog.dhcp_hostname_edit.setText("test.")
            dialog.create_button.click()
            self.assertIn("DHCP-клиента", show_warning.call_args.args[-1])
            dialog.ipv4_dhcp_check.setChecked(False)
            dialog.ipv4_address_edit.setText("2001:db8::2")
            dialog.ipv4_gateway_edit.setText("192.0.2.1")
            dialog.create_button.click()
            self.assertIn("IPv4", show_warning.call_args.args[-1])
            dialog.ipv4_address_edit.setText("192.0.2.9")
            dialog.primary_dns_edit.setText("not an IP")
            dialog.create_button.click()
            self.assertIn("Некорректный DNS", show_warning.call_args.args[-1])
            dialog.primary_dns_edit.setText("2001:db8::53")
            dialog.secondary_dns_edit.setText("2001:0db8::53")
            dialog.create_button.click()
            self.assertIn("не должны совпадать", show_warning.call_args.args[-1])
            dialog.secondary_dns_edit.setText("")
            choose(dialog.ping_mode_combo, "tls")
            self.assertEqual(dialog.ping_port_spin.value(), 443)
            dialog.ping_host_edit.setText("https://ping.example.test")
            dialog.create_button.click()
            self.assertIn("узел Ping Check", show_warning.call_args.args[-1])
            self.assertIsNone(dialog.creation_settings())
            dialog.ping_host_edit.setText("ping.example.test")
            dialog.create_button.click()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        settings = dialog.creation_settings()
        self.assertEqual(settings["ssid"], "Fixture SSID")
        self.assertEqual(settings["bssid"], "")
        self.assertEqual(settings["manual_dns"], ["2001:db8::53"])
        self.assertEqual(settings["ipv4"]["address"], "192.0.2.9")
        self.assertFalse(settings["ipv4"]["dhcp"])
        self.assertNotIn("dhcp_client", settings)
        self.assertEqual(settings["ping_check"]["port"], 443)

    def test_wisp_valid_dhcp_open_network_keeps_selected_bssid_without_a_password(self):
        dialog = self.manage(WirelessIspCreationDialog(bands=[band("5")], existing_priority_count=1))
        dialog.update_scan_results(band="5", success=True, message="", networks=[{
            "ssid": "Open Lab", "bssid": "02:00:00:00:00:aa", "open": True,
        }])
        self.assertTrue(dialog.bind_bssid_check.isEnabled())
        dialog.bind_bssid_check.setChecked(True)
        dialog.password_edit.setText("stale-sensitive-field")
        dialog.dhcp_hostname_edit.setText("wisp-lab")
        dialog.create_button.click()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        settings = dialog.creation_settings()
        self.assertEqual(settings["band"], "5")
        self.assertEqual(settings["interface_id"], "WifiMaster1/WifiStation0")
        self.assertEqual(settings["bssid"], "02:00:00:00:00:AA")
        self.assertEqual(settings["password"], "")
        self.assertTrue(settings["open_network"])
        self.assertEqual(settings["dhcp_client"]["hostname"], "wisp-lab")
        self.assertEqual(settings["ping_check"], {"mode": "disabled"})


if __name__ == "__main__":
    unittest.main()
