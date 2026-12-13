from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QMainWindow, QMessageBox, QPushButton  # noqa: E402

from ui.controllers.internet_actions_controller import InternetActionsController  # noqa: E402
from ui.controllers.router_interface_actions_controller import RouterInterfaceActionsController  # noqa: E402
from ui.controllers.router_wifi_actions_controller import RouterWifiActionsController  # noqa: E402
from ui.dialogs.wifi_network_dialog import WiFiNetworkDialog  # noqa: E402
from ui.dialogs.wired_ipoe_dialog import CableInternetCreationDialog  # noqa: E402
from ui.dialogs.wireless_isp_dialog import WirelessIspCreationDialog  # noqa: E402
from ui.widgets.internet_connection_settings_dialog import InternetConnectionSettingsDialog  # noqa: E402
from ui.widgets.internet_tab import InternetTab  # noqa: E402

YES = QMessageBox.StandardButton.Yes
NO = QMessageBox.StandardButton.No


class RouterActionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = QMainWindow()
        self.addCleanup(self.window.close)
        self.monitor = Mock()
        self.other_monitor = Mock()
        self.router_id = 3
        self.window.get_selected_router_id = lambda: self.router_id
        self.window.router_monitors = {3: self.monitor, 8: self.other_monitor}
        self.window.connection_results = {3: SimpleNamespace(internet_connections=[{}])}
        self.window.last_monitor_results = dict(self.window.connection_results)
        self.window.internet_tab = SimpleNamespace(
            create_connection_button=QPushButton(self.window),
            finish_connection_delete=Mock(),
            finish_protocol_change=Mock(),
            finish_interface_reconnect=Mock(),
        )
        self.window.active_cable_dialogs = {}
        self.window.active_wireless_isp_dialogs = {}
        self.window.pending_interface_batches = {}
        self.window.wifi_tab = SimpleNamespace(capabilities={"mws_supported": True})
        self.window.clients_tab = Mock()
        self.window._wifi_network_interfaces = lambda network: network.get("interfaces", [])
        self.internet = InternetActionsController(self.window)
        self.interfaces = RouterInterfaceActionsController(self.window)
        self.wifi = RouterWifiActionsController(self.window)

    @staticmethod
    def dialogs(answer, summaries):
        def exec_(dialog):
            summaries.append((dialog.windowTitle(), dialog.text(), dialog.informativeText()))
            assert dialog.defaultButton() is dialog.button(NO)
            return answer
        return patch.object(QMessageBox, "exec", exec_)

    def test_cable_wizard_releases_temporary_registration_and_never_sends_on_cancel(self):
        self.window.cable_creation_options_from_result = Mock(return_value={
            "ports": [{"port_id": "GigabitEthernet0/2", "port_label": "2", "link": "up"}],
            "existing_priority_count": 2,
        })

        def reject_wizard(dialog):
            self.assertIs(self.window.active_cable_dialogs[3], dialog)
            self.assertTrue(dialog.save_button.isEnabled())
            self.assertTrue(dialog._ports_refresh_timer.isActive())
            dialog.reject()
            self.assertFalse(dialog._ports_refresh_timer.isActive())
            return dialog.result()

        with patch.object(CableInternetCreationDialog, "exec", reject_wizard):
            self.internet.open_connection_creation("ethernet.cable", "Кабельный Интернет")
        self.assertEqual(self.window.active_cable_dialogs, {})
        self.monitor.request_refresh.assert_called_once()
        self.monitor.request_create_cable_internet.assert_not_called()
        self.assertTrue(self.window.internet_tab.create_connection_button.isEnabled())

        def submit_wizard(dialog):
            self.assertIs(self.window.active_cable_dialogs[3], dialog)
            dialog.protocol_combo.setCurrentIndex(dialog.protocol_combo.findData("pppoe"))
            dialog.provider_username_edit.setText("fixture-username")
            dialog.provider_password_edit.setText("fixture-credential")
            dialog.dhcp_hostname_edit.setText("fixture-lan")
            self.assertTrue(dialog._ports_refresh_timer.isActive())
            dialog.save_button.click()
            self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
            self.assertFalse(dialog._ports_refresh_timer.isActive())
            return dialog.result()

        for answer in (NO, YES):
            with self.subTest(answer=answer):
                self.monitor.reset_mock()
                summaries = []
                with patch.object(CableInternetCreationDialog, "exec", submit_wizard), self.dialogs(
                    answer, summaries,
                ):
                    self.internet.open_connection_creation("ethernet.cable", "Кабельный Интернет")
                self.assertEqual(self.window.active_cable_dialogs, {})
                [title, question, details] = summaries[0]
                self.assertIn("кабельный Интернет", title)
                self.assertIn("на порту 2", question)
                self.assertIn("подключён кабель", details)
                self.assertIn("Пользователь PPPoE: fixture-username", details)
                self.assertNotIn("fixture-credential", details)
                if answer == NO:
                    self.monitor.request_create_cable_internet.assert_not_called()
                    self.assertTrue(self.window.internet_tab.create_connection_button.isEnabled())
                else:
                    self.monitor.request_create_cable_internet.assert_called_once()
                    settings = self.monitor.request_create_cable_internet.call_args.args[0]
                    self.assertEqual(settings["port"]["port_id"], "GigabitEthernet0/2")
                    self.assertEqual(settings["protocol"]["type"], "pppoe")
                    self.assertFalse(self.window.internet_tab.create_connection_button.isEnabled())
                self.assertEqual(self.other_monitor.mock_calls, [])

    def test_cable_wizard_stops_refresh_even_if_the_dialog_fails(self):
        self.window.cable_creation_options_from_result = Mock(
            return_value={"ports": [{"port_id": "FixturePort"}]},
        )
        seen = []

        def fail_wizard(dialog):
            self.assertTrue(dialog._ports_refresh_timer.isActive())
            seen.append(dialog)
            raise RuntimeError("fixture dialog failed")

        with (
            patch.object(CableInternetCreationDialog, "exec", fail_wizard),
            self.assertRaisesRegex(RuntimeError, "fixture dialog failed"),
        ):
            self.internet.open_connection_creation("ethernet.cable", "Кабельный Интернет")
        self.assertEqual(self.window.active_cable_dialogs, {})
        self.assertEqual(len(seen), 1)
        self.assertFalse(seen[0]._ports_refresh_timer.isActive())
        self.monitor.request_refresh.assert_called_once()
        self.monitor.request_create_cable_internet.assert_not_called()

    def test_cable_port_is_revalidated_after_final_confirmation(self):
        first = {"port_id": "GigabitEthernet0/2", "port_label": "2", "link": "down"}
        other = {"port_id": "GigabitEthernet0/3", "port_label": "3", "link": "up"}
        self.window.cable_creation_options_from_result = lambda snapshot: {"ports": snapshot.ports}
        self.window.last_monitor_results = {}

        def accept_wizard(dialog):
            dialog.dhcp_hostname_edit.setText("fixture-client")
            dialog.save_button.click()
            return dialog.result()

        for changed in ("removed", "cable", "unchanged", "profile", "session-unconfirmed"):
            with self.subTest(changed=changed):
                self.router_id = 3
                self.monitor.reset_mock()
                self.window.internet_tab.create_connection_button.setEnabled(True)
                initial = SimpleNamespace(ports=[first, other])
                self.window.connection_results[3] = initial
                self.window.last_monitor_results[3] = initial

                def inspect_confirmation(dialog, changed=changed):
                    self.assertIn("на порту 2", dialog.text())
                    self.assertIs(dialog.defaultButton(), dialog.button(NO))
                    if changed == "removed":
                        updated = [other]
                    elif changed == "cable":
                        updated = [{**first, "link": "up"}, other]
                    else:
                        updated = [other, {**first, "speed": 1000}]
                    snapshot = SimpleNamespace(ports=updated)
                    self.window.connection_results[3] = snapshot
                    self.window.last_monitor_results[3] = (
                        SimpleNamespace(success=False) if changed == "session-unconfirmed" else snapshot
                    )
                    if changed == "profile":
                        self.router_id = 8
                    return YES

                with (
                    patch.object(CableInternetCreationDialog, "exec", accept_wizard),
                    patch.object(QMessageBox, "exec", inspect_confirmation),
                    patch.object(QMessageBox, "warning") as warning,
                ):
                    self.internet.open_connection_creation("ethernet.cable", "Кабельный Интернет")
                self.assertEqual(self.window.active_cable_dialogs, {})
                if changed == "unchanged":
                    self.monitor.request_create_cable_internet.assert_called_once()
                    self.assertEqual(
                        self.monitor.request_create_cable_internet.call_args.args[0]["port"]["port_id"],
                        first["port_id"],
                    )
                    warning.assert_not_called()
                else:
                    self.monitor.request_create_cable_internet.assert_not_called()
                    self.assertTrue(self.window.internet_tab.create_connection_button.isEnabled())
                    self.assertIn("Откройте мастер", warning.call_args.args[-1])
                self.assertEqual(self.other_monitor.mock_calls, [])

    def test_cable_wizard_does_not_open_confirmation_for_an_already_stale_port(self):
        initial = SimpleNamespace(ports=[{"port_id": "GigabitEthernet0/2", "port_label": "2"}])
        self.window.cable_creation_options_from_result = lambda snapshot: {"ports": snapshot.ports}
        self.window.connection_results[3] = initial
        self.window.last_monitor_results[3] = initial

        def accept_wizard_with_late_update(dialog):
            dialog.dhcp_hostname_edit.setText("fixture-client")
            dialog.save_button.click()
            updated = SimpleNamespace(ports=[])
            self.window.connection_results[3] = updated
            self.window.last_monitor_results[3] = updated
            return dialog.result()

        with (
            patch.object(CableInternetCreationDialog, "exec", accept_wizard_with_late_update),
            patch.object(QMessageBox, "exec") as confirm,
            patch.object(QMessageBox, "warning") as warning,
        ):
            self.internet.open_connection_creation("ethernet.cable", "Кабельный Интернет")
        confirm.assert_not_called()
        warning.assert_called_once()
        self.monitor.request_create_cable_internet.assert_not_called()

    def test_wisp_wizard_keeps_scan_and_submission_separate_and_filters_stale_results(self):
        self.window.wireless_isp_creation_options_from_result = Mock(return_value={
            "bands": [{"id": "2.4", "available": True, "interface_id": "WifiMaster0/WifiStation0"}],
            "existing_priority_count": "invalid",
        })

        def submit_wizard(dialog):
            self.assertIs(self.window.active_wireless_isp_dialogs[3], dialog)
            dialog.scan_button.click()
            self.interfaces.wireless_scan_completed(8, "2.4", True, "", [{"ssid": "Other router"}])
            self.assertEqual(dialog.manual_ssid_edit.text(), "")
            self.interfaces.wireless_scan_completed(
                3, "2.4", True, "", [None, {"ssid": "Lab", "bssid": "02:00:00:00:00:01"}],
            )
            self.assertEqual(dialog.manual_ssid_edit.text(), "Lab")
            dialog.bind_bssid_check.setChecked(True)
            dialog.password_edit.setText("fixture-credential")
            dialog.dhcp_hostname_edit.setText("fixture-wlan")
            dialog.create_button.click()
            self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
            return dialog.result()

        for answer in (NO, YES):
            with self.subTest(answer=answer):
                self.monitor.reset_mock()
                summaries = []
                with patch.object(WirelessIspCreationDialog, "exec", submit_wizard), self.dialogs(
                    answer, summaries,
                ):
                    self.internet.open_connection_creation("wireless.isp", "Wireless ISP")
                self.monitor.request_scan_wireless_isp.assert_called_once_with("2.4")
                self.monitor.request_refresh.assert_called_once()
                self.assertEqual(self.window.active_wireless_isp_dialogs, {})
                title, _question, details = summaries[0]
                self.assertEqual(title, "Создать Wireless ISP")
                self.assertIn("Привязка к BSSID: 02:00:00:00:00:01", details)
                self.assertIn("WPA/WPA2", details)
                self.assertNotIn("fixture-credential", details)
                if answer == NO:
                    self.monitor.request_create_wireless_isp.assert_not_called()
                else:
                    self.monitor.request_create_wireless_isp.assert_called_once()
                    self.assertEqual(
                        self.monitor.request_create_wireless_isp.call_args.args[0]["interface_id"],
                        "WifiMaster0/WifiStation0",
                    )
                self.assertEqual(self.other_monitor.mock_calls, [])

    def test_unknown_mobile_wizard_and_no_session_cannot_write(self):
        summaries = []
        # The information box is not a confirmation dialog.
        with patch.object(QMessageBox, "exec", lambda box: summaries.append(box.informativeText()) or 0):
            self.internet.open_connection_creation("mobile", "Мобильная сеть")
        self.assertIn("Внутренний тип: mobile", summaries[0])
        del self.window.connection_results[3]
        with patch.object(QMessageBox, "warning") as warning:
            self.internet.open_connection_creation("ethernet.cable", "Кабельный Интернет")
        self.assertIn("не подключён", warning.call_args.args[1])
        self.assertEqual(self.monitor.mock_calls, [])

    def test_delete_dispatch_is_exact_per_protocol_and_decline_releases_card(self):
        protocols = {
            "ethernet.dedicated": "request_delete_dedicated_wan",
            "ethernet.ipoe": "request_delete_wired_ipoe",
            "ethernet.pppoe": "request_delete_wired_pppoe",
            "ethernet.pptp": "request_delete_wired_pptp",
            "ethernet.l2tp": "request_delete_wired_l2tp",
            "wireless.isp": "request_delete_wireless_isp",
        }
        for kind, method in protocols.items():
            for answer in (NO, YES):
                with self.subTest(kind=kind, answer=answer):
                    self.monitor.reset_mock()
                    finish = self.window.internet_tab.finish_connection_delete
                    finish.reset_mock()
                    summaries = []
                    details = {
                        "delete_supported": True,
                        "delete_kind": kind,
                        "delete_port_label": "2",
                        "delete_port_link_active": True,
                        "delete_transport_id": "FixtureTransport",
                        "delete_restore_vlan": 12,
                        "global_order": 0,
                    }
                    with self.dialogs(answer, summaries):
                        self.internet.delete_internet_connection("Link0", "Lab", details)
                    self.assertIn("основной интернет-канал", summaries[0][2])
                    if kind == "wireless.isp":
                        self.assertIn("не удаляются", summaries[0][2])
                    elif kind == "ethernet.dedicated":
                        self.assertIn("локальным LAN0", summaries[0][2])
                    else:
                        self.assertIn("VLAN 12", summaries[0][2])
                        self.assertIn("чужой DHCP", summaries[0][2])
                    if answer == NO:
                        self.assertEqual(self.monitor.mock_calls, [])
                        finish.assert_called_once_with("Link0")
                    else:
                        self.assertEqual(self.monitor.mock_calls, [getattr(call, method)("Link0")])
                        finish.assert_not_called()
        self.assertEqual(self.other_monitor.mock_calls, [])

    def test_unsupported_delete_and_protocol_change_release_in_progress_state(self):
        with patch.object(QMessageBox, "warning") as warning:
            self.internet.delete_internet_connection("Link0", "Lab", {"delete_reason": "No safe plan"})
            self.assertEqual(warning.call_args.args[-1], "No safe plan")
            self.internet.delete_internet_connection(
                "Link0", "Lab", {"delete_supported": True, "delete_kind": "unknown"},
            )
            self.assertIn("безопасный сценарий", warning.call_args.args[-1])
            self.internet.change_cable_connection_protocol(
                "Link0", "Lab", {"protocol_change_reason": "Unsupported transport"},
            )
            self.assertEqual(warning.call_args.args[-1], "Unsupported transport")
        self.window.internet_tab.finish_connection_delete.assert_has_calls([call("Link0"), call("Link0")])
        self.window.internet_tab.finish_protocol_change.assert_called_once_with("Link0")
        self.assertEqual(self.monitor.mock_calls, [])

    def test_protocol_change_and_settings_show_risk_without_credentials(self):
        settings = {"target_protocol": "l2tp", "password": "fixture-password"}
        change = {
            "protocol_change_supported": True,
            "protocol_change_current": "none",
            "protocol_change_transport_id": "FixturePort",
            "protocol_change_link_active": True,
            "global_order": 0,
            "_requested_protocol_settings": settings,
        }
        summaries = []
        with self.dialogs(NO, summaries):
            self.internet.change_cable_connection_protocol("Link0", "Lab", change)
        self.window.internet_tab.finish_protocol_change.assert_called_once_with("Link0")
        self.monitor.request_change_cable_protocol.assert_not_called()
        self.assertIn("Текущий тип: IPoE", summaries[0][2])
        self.assertIn("основной интернет-канал", summaries[0][2])
        self.assertNotIn("fixture-password", repr(summaries))
        with self.dialogs(YES, []):
            self.internet.change_cable_connection_protocol("Link0", "Lab", change)
        self.monitor.request_change_cable_protocol.assert_called_once_with("Link0", settings)

        params = {
            "description": "Standby",
            "mtu": 1460,
            "use_provider_dns": False,
            "manual_dns": ["192.0.2.53"],
            "ipv4": {"dhcp": False, "address": "192.0.2.9", "prefix": 24, "gateway": "192.0.2.1"},
            "mac": {"mode": "factory"},
            "ping_check": {"mode": "tls", "port": 443, "host": "probe.example.test"},
            "wireless_isp": {"ssid": "Lab", "password": "fixture-password", "bssid": "", "open_network": False},
        }
        summaries = []
        with self.dialogs(NO, summaries):
            self.internet.change_connection_interface_settings("Link0", "Lab", params)
        self.monitor.request_interface_settings.assert_not_called()
        prompt = summaries[0][1]
        self.assertIn("IPv4: 192.0.2.9/24", prompt)
        self.assertIn("TCP-порт: 443", prompt)
        self.assertIn("Пароль Wi-Fi: заменить (значение скрыто)", prompt)
        self.assertIn("Wireless ISP", summaries[0][2])
        self.assertNotIn("fixture-password", repr(summaries))
        with self.dialogs(YES, []):
            self.internet.change_connection_interface_settings("Link0", "Lab", params)
        self.monitor.request_interface_settings.assert_called_once_with(interface_id="Link0", settings=params)

    def test_port_batch_deduplicates_and_reports_only_after_all_results(self):
        self.window.journal_tab = Mock()
        self.window.tabs = SimpleNamespace(currentIndex=lambda: 5)
        self.window.journal_tab_index = 5
        self.window.refresh_system_log = Mock()
        self.window.journal_tab.requested_limit.return_value = 100
        with patch("ui.controllers.router_interface_actions_controller.ask_yes_no", return_value=NO):
            self.interfaces.change_network_interfaces_state(["port-a", "port-b", "port-a"], "Lab", False)
        self.assertEqual(self.window.pending_interface_batches, {})
        self.assertEqual(self.monitor.mock_calls, [])
        with patch("ui.controllers.router_interface_actions_controller.ask_yes_no", return_value=YES) as ask:
            self.interfaces.change_network_interfaces_state(["port-a", "port-b", "port-a"], "Lab", False)
            self.assertIn("выключить нельзя", ask.call_args.args[2])
        self.assertEqual(self.monitor.request_interface_state.call_args_list, [
            call(interface_id="port-a", enabled=False),
            call(interface_id="port-b", enabled=False),
        ])
        self.window.clients_tab.set_port_action_pending.assert_called_once_with(["port-a", "port-b"], True)
        with patch.object(QMessageBox, "warning") as warning, patch.object(QMessageBox, "information") as info:
            self.interfaces.interface_action_completed(3, "port-a", True, "confirmed")
            warning.assert_not_called()
            info.assert_not_called()
            self.interfaces.interface_action_completed(3, "port-b", False, "not confirmed")
        warning.assert_called_once()
        self.assertIn("port-b: not confirmed", warning.call_args.args[-1])
        self.assertEqual(self.window.pending_interface_batches, {})
        self.window.clients_tab.set_port_action_pending.assert_called_with(["port-a", "port-b"], False)
        self.window.journal_tab.mark_stale.assert_called_once()
        self.window.refresh_system_log.assert_called_once_with(100)

    def test_creation_and_protocol_completions_do_not_affect_a_different_selected_router(self):
        self.router_id = 8
        self.window.internet_tab.create_connection_button.setEnabled(False)
        with patch.object(QMessageBox, "warning") as warning, patch.object(QMessageBox, "information") as info:
            self.interfaces.connection_creation_completed(3, "ethernet", True, "From router 3", {})
            self.interfaces.connection_protocol_change_completed(3, "Link0", False, "From router 3", {})
            self.interfaces.connection_delete_completed(3, "Link0", True, "From router 3", None)
        warning.assert_not_called()
        info.assert_not_called()
        self.assertFalse(self.window.internet_tab.create_connection_button.isEnabled())
        self.window.internet_tab.finish_protocol_change.assert_not_called()
        self.window.internet_tab.finish_connection_delete.assert_not_called()

        with patch.object(QMessageBox, "warning") as warning:
            self.interfaces.connection_creation_completed(8, "ethernet", False, "Permission rejected", {
                "rollback_success": True, "preflight_rejected": True,
            })
            self.assertNotIn("восстановлена", warning.call_args.args[-1])
            self.interfaces.connection_creation_completed(8, "ethernet", False, "Write failed", {
                "rollback_success": True,
            })
            self.assertIn("Исходная конфигурация порта восстановлена", warning.call_args.args[-1])
            self.interfaces.connection_creation_completed(8, "ethernet", False, "Write failed", {
                "rollback_success": False,
            })
            self.assertIn("Не отключайте питание", warning.call_args.args[-1])
            self.interfaces.connection_protocol_change_completed(8, "Link0", False, "Partial", {
                "partial_success": True,
            })
            self.assertEqual(warning.call_args.args[1], "Тип изменён частично")
        self.assertTrue(self.window.internet_tab.create_connection_button.isEnabled())
        self.window.internet_tab.finish_protocol_change.assert_called_once_with("Link0")

    def test_wan_reconnect_decline_refreshes_but_does_not_reconnect(self):
        summaries = []
        with self.dialogs(NO, summaries):
            self.interfaces.reconnect_connection_interface("Link0", "Lab")
        self.assertIn("Соединение кратковременно прервётся", summaries[0][1])
        self.monitor.request_refresh.assert_called_once()
        self.monitor.request_interface_reconnect.assert_not_called()
        self.window.internet_tab.finish_interface_reconnect.assert_called_once_with("Link0")
        with self.dialogs(YES, []):
            self.interfaces.reconnect_connection_interface("Link0", "Lab")
        self.monitor.request_interface_reconnect.assert_called_once_with("Link0")

    def test_mws_and_legacy_unsupported_fields_never_queue(self):
        with patch.object(QMessageBox, "warning") as warning:
            self.interfaces.change_network_interfaces_state({"interfaces": ["ap"]}, "Lab", True)
            self.assertEqual(warning.call_args.args[1], "Профиль MWS не найден")
            self.interfaces.change_network_interfaces_state({"legacy_managed": True}, "Lab", False)
            self.assertEqual(warning.call_args.args[1], "Диапазон не назначен")
        self.assertEqual(self.monitor.mock_calls, [])
        network = {"mws_profile_id": "wlan2", "interfaces": ["ap"]}
        with patch("ui.controllers.router_interface_actions_controller.ask_yes_no", return_value=NO):
            self.interfaces.change_network_interfaces_state(network, "Lab", False)
        self.monitor.request_set_wifi_network_enabled.assert_not_called()
        with patch("ui.controllers.router_interface_actions_controller.ask_yes_no", return_value=YES):
            self.interfaces.change_network_interfaces_state(network, "Lab", False)
        self.monitor.request_set_wifi_network_enabled.assert_called_once_with(network, False)
        self.monitor.request_interface_state.assert_not_called()

    def test_wifi_client_safety_and_async_completion(self):
        with patch.object(QMessageBox, "warning") as warning:
            self.wifi.change_wifi_client_access({"connection_kind": "wired"}, False)
            self.assertEqual(warning.call_args.args[1], "Не Wi-Fi клиент")
            self.wifi.change_wifi_client_access({"connection_kind": "wifi", "management_client": True}, False)
            self.assertEqual(warning.call_args.args[1], "Отключение заблокировано")
        self.assertEqual(self.monitor.mock_calls, [])
        client = {"connection_kind": "wifi", "hostname": "Test tablet", "mac": "02:00:00:00:00:01"}
        with patch("ui.controllers.router_wifi_actions_controller.ask_yes_no", return_value=NO) as ask:
            self.wifi.change_wifi_client_access(client, False)
            self.assertIn("потеряет соединение", ask.call_args.args[2])
        self.monitor.request_wifi_client_access.assert_not_called()
        self.window.clients_tab.set_wifi_action_pending.assert_not_called()
        with patch("ui.controllers.router_wifi_actions_controller.ask_yes_no", return_value=YES):
            self.wifi.change_wifi_client_access(client, True)
        self.monitor.request_wifi_client_access.assert_called_once_with(client, allowed=True)
        self.window.clients_tab.set_wifi_action_pending.assert_called_once_with(True)
        with patch.object(QMessageBox, "warning") as warning:
            self.wifi.wifi_client_access_completed(8, client["mac"], False, "Other router", {})
            warning.assert_not_called()
            self.wifi.wifi_client_access_completed(3, client["mac"], False, "Fixture failure", {})
        warning.assert_called_once_with(self.window, "Доступ Wi-Fi клиента", "Fixture failure")
        self.window.clients_tab.set_wifi_action_pending.assert_called_with(False)
        self.monitor.request_refresh.assert_called_once()
        self.other_monitor.request_refresh.assert_not_called()


    def test_wifi_create_edit_and_delete_keep_confirmation_and_target_distinct(self):
        caps = self.window.wifi_tab.capabilities
        caps.update(mws_supported=False, legacy_supported=False)
        with patch.object(QMessageBox, "warning") as warning:
            self.wifi.open_wifi_network_creation()
            self.assertEqual(warning.call_args.args[1], "Создание сети недоступно")
        self.monitor.request_create_wifi_network.assert_not_called()
        caps.update(mws_supported=True, supported_bands=["2.4", "5"])

        def complete_wizard(dialog):
            dialog.ssid_edit.setText("New fixture SSID")
            if not dialog.edit_mode:
                dialog.password_edit.setText("fixture-password")
            dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).click()
            self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
            return dialog.result()

        network = {
            "ssid": "Old fixture SSID",
            "mws_profile_id": "wlan2",
            "interfaces": ["FixtureAP"],
            "bands": ["2.4"],
            "deletable": True,
        }
        for answer in (NO, YES):
            self.monitor.reset_mock()
            with (
                patch.object(WiFiNetworkDialog, "exec", complete_wizard),
                patch("ui.controllers.router_wifi_actions_controller.ask_yes_no", return_value=answer) as ask,
            ):
                self.wifi.open_wifi_network_creation()
                self.wifi.open_wifi_network_edit(network)
                self.wifi.delete_wifi_network(network)
            self.assertEqual(len(ask.call_args_list), 3)
            self.assertNotIn("fixture-password", repr(ask.call_args_list))
            self.assertIn("Old fixture SSID", ask.call_args_list[1].args[2])
            self.assertIn("FixtureAP", ask.call_args_list[2].args[2])
            if answer == NO:
                self.assertEqual(self.monitor.mock_calls, [])
            else:
                created = self.monitor.request_create_wifi_network.call_args.args[0]
                self.assertEqual(created["ssid"], "New fixture SSID")
                self.assertTrue(created["change_password"])
                self.assertEqual(created["bands"], ["2.4", "5"])
                interfaces, edited = self.monitor.request_update_wifi_network.call_args.args
                self.assertEqual(interfaces, ["FixtureAP"])
                self.assertEqual(edited["mws_profile_id"], "wlan2")
                self.assertFalse(edited["change_password"])
                self.monitor.request_delete_wifi_network.assert_called_once_with(network)
        with patch.object(QMessageBox, "information") as info:
            self.wifi.delete_wifi_network({**network, "deletable": False})
        self.assertIn("системные сети", info.call_args.args[-1])

    def test_wifi_action_only_refreshes_and_reports_for_selected_router(self):
        with patch.object(QMessageBox, "warning") as warning, patch.object(QMessageBox, "information") as info:
            self.wifi.wifi_network_action_completed(8, "state", True, "Other router", {})
            info.assert_not_called()
            self.wifi.wifi_network_action_completed(3, "state", False, "Not applied", {})
            warning.assert_called_once_with(self.window, "Состояние Wi-Fi сети", "Not applied")
            self.wifi.wifi_network_action_completed(3, "create", True, "Applied", {})
            info.assert_called_once_with(self.window, "Готово", "Applied")
        self.assertEqual(self.monitor.request_refresh.call_count, 2)
        self.other_monitor.request_refresh.assert_not_called()

    def test_wan_disable_warns_and_queues_only_after_confirmation(self):
        summaries = []
        with self.dialogs(NO, summaries):
            self.interfaces.change_connection_interface_state("Link0", "Lab", False)
        self.monitor.request_interface_state.assert_not_called()
        self.assertIn("Интернет или VPN", summaries[0][1])
        with self.dialogs(YES, []):
            self.interfaces.change_connection_interface_state("Link0", "Lab", False)
        self.monitor.request_interface_state.assert_called_once_with(interface_id="Link0", enabled=False)

    def test_live_dialog_update_does_not_replace_options_for_other_routers(self):
        port_dialog, band_dialog = Mock(), Mock()
        self.window.active_cable_dialogs[3] = port_dialog
        self.window.active_wireless_isp_dialogs[3] = band_dialog
        self.window.cable_creation_options_from_result = Mock(
            return_value={"ports": [{"port_id": "FixturePort"}], "existing_priority_count": "invalid"},
        )
        self.window.wireless_isp_creation_options_from_result = Mock(
            return_value={"bands": [{"id": "2.4", "available": False}], "existing_priority_count": 2},
        )
        snapshot = SimpleNamespace(internet_connections=[{}, {}])
        self.interfaces.update_active_cable_dialog(8, snapshot)
        self.interfaces.update_active_wireless_isp_dialog(8, snapshot)
        self.window.cable_creation_options_from_result.assert_not_called()
        self.window.wireless_isp_creation_options_from_result.assert_not_called()

        self.interfaces.update_active_cable_dialog(3, snapshot)
        self.interfaces.update_active_wireless_isp_dialog(3, snapshot)
        port_dialog.update_available_ports.assert_called_once_with([{"port_id": "FixturePort"}],
                                                                  existing_priority_count=0)
        band_dialog.update_available_bands.assert_called_once_with([{"id": "2.4", "available": False}],
                                                                  existing_priority_count=2)


class InternetTabWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tab = InternetTab()
        self.addCleanup(self.tab.close)
        self.tab.set_router(3)
        self.primary = {
            "interface_id": "Primary",
            "name": "Fiber",
            "type": "IPoE",
            "enabled": True,
            "global_order": 0,
            "connected": True,
            "delete_supported": True,
            "delete_kind": "ethernet.ipoe",
            "protocol_change_supported": True,
        }
        self.standby1 = {
            "interface_id": "Standby1", "name": "Standby first", "global_order": 1,
            "connected": False, "address": "invalid",
        }
        self.standby2 = {
            "interface_id": "Standby2", "name": "Standby second", "global_order": 2,
            "connected": True, "address": "198.51.100.5", "ip": "8.8.8.8/32",
        }

    def test_failover_keeps_configured_ranks_and_shows_active_public_address(self):
        self.tab.set_connections([
            self.standby2, {**self.primary, "connected": False}, self.standby1,
        ])
        values = self.tab.summary_metric_values
        self.assertEqual(values["Состояние"].text(), "Работа через резервный канал")
        self.assertEqual(values["Основной"].text(), "Fiber")
        self.assertEqual(values["Резервный"].text(), "Standby first")
        self.assertEqual(values["Активных"].text(), "1")
        self.assertEqual(values["Публичный IP"].text(), "8.8.8.8")
        self.assertEqual(self.tab.priorities, {"Standby2": 2, "Primary": 0, "Standby1": 1})

        self.tab.set_connections([
            self.primary, self.standby1, {**self.standby2, "connected": False},
        ])
        self.assertEqual(values["Состояние"].text(), "Интернет доступен")
        self.assertEqual(values["Публичный IP"].text(), "Не определён")
        self.tab.set_connections([])
        self.assertEqual(values["Состояние"].text(), "Интернет недоступен")
        self.assertEqual(values["Основной"].text(), "—")

    def test_ping_badges_update_in_place_and_remove_stale_check_state(self):
        card = None
        for raw, expected in (("pass", "ПРОВЕРКА: OK"), ("fail", "ПРОВЕРКА: СБОЙ"),
                              ("pending", "ПРОВЕРКА: ОЖИДАНИЕ"), ("unknown", "ПРОВЕРКА: НЕТ ДАННЫХ")):
            self.tab.set_connections([{
                **self.primary, "ping_check_enabled": True, "ping_check_runtime_status": raw,
            }])
            current = self.tab.cards["Primary"]
            if card is not None:
                self.assertIs(current, card)
            card = current
            self.assertEqual(card.ping_check_badge.text(), expected)
            self.assertFalse(card.ping_check_badge.isHidden())
        card.toggle_button.click()
        self.assertTrue(card.expanded)
        self.assertFalse(card.details_widget.isHidden())
        self.tab.set_connections([self.primary])
        self.assertIs(self.tab.cards["Primary"], card)
        self.assertTrue(card.ping_check_badge.isHidden())
        self.assertTrue(card.expanded)
        card.toggle_button.click()
        self.assertTrue(card.details_widget.isHidden())

    def test_management_buttons_restore_for_the_correct_interface_only(self):
        self.tab.set_connections([self.primary, self.standby1])
        item = self.tab.management_items["Primary"]
        reconnect, delete = Mock(), Mock()
        self.tab.interface_reconnect_requested.connect(reconnect)
        self.tab.connection_delete_requested.connect(delete)
        item.reconnect_button.click()
        item.reconnect_button.click()
        reconnect.assert_called_once_with("Primary", "Fiber")
        self.assertFalse(item.reconnect_button.isEnabled())
        self.tab.finish_interface_reconnect("Standby1")
        self.assertFalse(item.reconnect_button.isEnabled())
        self.tab.finish_interface_reconnect("Primary")
        self.assertTrue(item.reconnect_button.isEnabled())
        item.delete_button.click()
        self.assertFalse(item.settings_button.isEnabled())
        delete.assert_called_once_with("Primary", "Fiber", self.primary)
        self.tab.finish_connection_delete("Primary")
        self.assertTrue(item.settings_button.isEnabled())

    def test_settings_widget_cancel_or_no_changes_never_dispatches(self):
        self.tab.set_connections([self.primary])
        item = self.tab.management_items["Primary"]
        settings, protocol = Mock(), Mock()
        self.tab.interface_settings_change_requested.connect(settings)
        self.tab.connection_protocol_change_requested.connect(protocol)
        with patch.object(InternetConnectionSettingsDialog, "exec", return_value=QDialog.DialogCode.Rejected):
            item.settings_button.click()
        with patch.object(InternetConnectionSettingsDialog, "exec", return_value=QDialog.DialogCode.Accepted):
            item.settings_button.click()
        settings.assert_not_called()
        protocol.assert_not_called()
        self.assertTrue(item.settings_button.isEnabled())

        change = {"target_protocol": "pppoe", "username": "fixture"}
        with (
            patch.object(InternetConnectionSettingsDialog, "exec", return_value=QDialog.DialogCode.Accepted),
            patch.object(InternetConnectionSettingsDialog, "protocol_change_settings", return_value=change),
        ):
            item.settings_button.click()
        protocol.assert_called_once_with(
            "Primary", "Fiber", {**self.primary, "_requested_protocol_settings": change},
        )
        self.assertFalse(item.settings_button.isEnabled())
        settings.assert_not_called()
        self.tab.finish_protocol_change("Primary")
        self.assertTrue(item.settings_button.isEnabled())


if __name__ == "__main__":
    unittest.main()
