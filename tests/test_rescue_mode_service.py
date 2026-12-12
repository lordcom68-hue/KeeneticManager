from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.connection_worker import RouterMonitor
from core.keenetic_client import ConnectionResult
from core.rci import DiagnosticCollector
from core.services.rescue_mode_service import (
    MIXED_MODE,
    RESCUED_MODE,
    RESCUER_MODE,
    RescueModeService,
)


def wisp(enabled: bool = True) -> dict:
    return {
        "interface_id": "WifiMaster0/WifiStation0",
        "name": "Wireless ISP 2.4 ГГц",
        "wireless_isp_settings_supported": True,
        "enabled": enabled,
    }


def wifi(enabled: bool = True) -> dict:
    return {
        "network_type": "wifi",
        "name": "1234",
        "enabled": enabled,
        "bands": ["2.4 ГГц", "5 ГГц"],
        "interfaces": [
            "WifiMaster0/AccessPoint0",
            "WifiMaster1/AccessPoint1",
        ],
        "mws_profile_id": "wlan0",
    }


class FakeInterfaceService:
    def __init__(
        self,
        log: list[tuple],
        *,
        fail_when_enabled: bool | None = None,
        confirm_after_failure: bool = False,
    ) -> None:
        self.log = log
        self.fail_when_enabled = fail_when_enabled
        self.confirm_after_failure = confirm_after_failure

    def set_enabled(
        self,
        *,
        interface_id: str,
        enabled: bool,
    ) -> tuple[bool, str]:
        self.log.append(("wisp", interface_id, enabled))
        if self.fail_when_enabled is enabled:
            return False, "Ответ на команду WISP не получен."
        return True, "Интерфейс изменён."

    def verify_admin_state(
        self,
        *,
        interface_id: str,
        expected_enabled: bool,
    ) -> tuple[bool, str]:
        del interface_id, expected_enabled
        return self.confirm_after_failure, "проверено"


class FakeWifiService:
    def __init__(
        self,
        log: list[tuple],
        *,
        fail_when_enabled: bool | None = None,
        confirm_after_failure: bool = False,
    ) -> None:
        self.log = log
        self.fail_when_enabled = fail_when_enabled
        self.confirm_after_failure = confirm_after_failure

    def set_network_enabled(
        self,
        reference: object,
        enabled: bool,
    ) -> tuple[bool, str, dict]:
        name = (
            str(reference.get("name") or "")
            if isinstance(reference, dict)
            else str(reference)
        )
        self.log.append(("wifi", name, enabled))
        if self.fail_when_enabled is enabled:
            return False, "Состояние не подтверждено.", {}
        return True, "Wi-Fi изменён.", {}

    def verify_logical_enabled(
        self,
        profile_id: str,
        expected_enabled: bool,
        *,
        interfaces: list[str] | None = None,
    ) -> tuple[bool, str]:
        del profile_id, expected_enabled, interfaces
        return self.confirm_after_failure, "проверено"


class FakeClient:
    def __init__(
        self,
        *,
        fail_wifi_when: bool | None = None,
        fail_wisp_when: bool | None = None,
        confirm_wifi_after_failure: bool = False,
        confirm_wisp_after_failure: bool = False,
        connection_type: str = "Локальная сеть",
    ) -> None:
        self.log: list[tuple] = []
        self.connection_type = connection_type
        self.diagnostics = DiagnosticCollector()
        self.interface_service = FakeInterfaceService(
            self.log,
            fail_when_enabled=fail_wisp_when,
            confirm_after_failure=confirm_wisp_after_failure,
        )
        self.wifi_network_service = FakeWifiService(
            self.log,
            fail_when_enabled=fail_wifi_when,
            confirm_after_failure=confirm_wifi_after_failure,
        )
        self.rescue_mode_service = RescueModeService(self)


class RescueModeInspectionTests(unittest.TestCase):
    def test_mixed_state_is_reported_as_active_mode(self) -> None:
        context = RescueModeService.inspect(
            [wisp(True)],
            [wifi(True)],
        )

        self.assertTrue(context.available)
        self.assertEqual(context.mode, MIXED_MODE)
        self.assertIn("одновременно", context.message)

    def test_detects_both_active_modes(self) -> None:
        rescuer = RescueModeService.inspect(
            [wisp(False)],
            [wifi(True)],
        )
        rescued = RescueModeService.inspect(
            [wisp(True)],
            [wifi(False)],
        )

        self.assertEqual(rescuer.mode, RESCUER_MODE)
        self.assertEqual(rescued.mode, RESCUED_MODE)

    def test_bandless_network_is_not_selected_for_distribution(self) -> None:
        bandless = wifi(False)
        bandless["bands"] = []
        bandless["interfaces"] = []

        context = RescueModeService.inspect(
            [wisp(True)],
            [bandless],
        )

        self.assertFalse(context.available)
        self.assertIn("назначенным диапазоном", context.message)

    def test_wired_pseudo_network_is_ignored(self) -> None:
        wired = {
            "network_type": "wired",
            "name": "Проводные подключения",
            "enabled": True,
        }
        context = RescueModeService.inspect(
            [wisp(True)],
            [wired, wifi(False)],
        )

        self.assertEqual(len(context.wifi_networks), 1)
        self.assertEqual(context.wifi_names, ("1234",))


class RescueModeOperationTests(unittest.TestCase):
    def test_rescuer_enables_wifi_before_disabling_wisp(self) -> None:
        client = FakeClient()
        context = RescueModeService.inspect(
            [wisp(True)],
            [wifi(False)],
        )

        success, message, details = (
            client.rescue_mode_service.apply(
                RESCUER_MODE,
                context.payload(),
            )
        )

        self.assertTrue(success, message)
        self.assertEqual(
            client.log,
            [
                ("wifi", "1234", True),
                (
                    "wisp",
                    "WifiMaster0/WifiStation0",
                    False,
                ),
            ],
        )
        self.assertEqual(details["mode"], RESCUER_MODE)
        event = client.diagnostics.events[-1]
        self.assertEqual(event["type"], "rescue_mode_switch")
        self.assertEqual(event["endpoint"], "rescue/mode")
        self.assertTrue(event["details"]["success"])
        self.assertEqual(
            event["details"]["initial_mode"],
            RESCUED_MODE,
        )
        self.assertEqual(
            [
                step["kind"]
                for step in event["details"]["completed_steps"]
            ],
            ["wifi", "wisp"],
        )

    def test_rescued_enables_wisp_before_disabling_wifi(self) -> None:
        client = FakeClient()
        context = RescueModeService.inspect(
            [wisp(False)],
            [wifi(True)],
        )

        success, message, details = (
            client.rescue_mode_service.apply(
                RESCUED_MODE,
                context.payload(),
            )
        )

        self.assertTrue(success, message)
        self.assertEqual(
            client.log,
            [
                (
                    "wisp",
                    "WifiMaster0/WifiStation0",
                    True,
                ),
                ("wifi", "1234", False),
            ],
        )
        self.assertTrue(details["handoff_pending"])
        self.assertEqual(details["handoff_connection_mode"], "keendns")
        self.assertEqual(details["state"], "unknown")

    def test_lost_management_response_starts_handoff_without_rollback(self) -> None:
        client = FakeClient(fail_wifi_when=False)
        original_set_enabled = (
            client.wifi_network_service.set_network_enabled
        )

        def fail_after_connection_loss(reference, enabled):
            client.diagnostics.connection_attempts.append(
                {"failure_kind": "connection_error"}
            )
            return original_set_enabled(reference, enabled)

        client.wifi_network_service.set_network_enabled = (
            fail_after_connection_loss
        )
        context = RescueModeService.inspect([wisp(True)], [wifi(True)])

        success, message, details = client.rescue_mode_service.apply(
            RESCUED_MODE,
            context.payload(),
        )

        self.assertTrue(success, message)
        self.assertEqual(client.log, [("wifi", "1234", False)])
        self.assertTrue(details["handoff_pending"])
        self.assertEqual(details["handoff_connection_mode"], "keendns")
        self.assertNotIn("восстановлено", message.lower())

    def test_keen_dns_wisp_shutdown_hands_off_to_local_address(self) -> None:
        client = FakeClient(connection_type="KeenDNS")
        context = RescueModeService.inspect([wisp(True)], [wifi(True)])

        success, message, details = client.rescue_mode_service.apply(
            RESCUER_MODE,
            context.payload(),
        )

        self.assertTrue(success, message)
        self.assertEqual(details["handoff_connection_mode"], "local")
        self.assertTrue(details["handoff_pending"])

    def test_mixed_enables_wisp_and_wifi_without_disabling_either(self) -> None:
        client = FakeClient()
        context = RescueModeService.inspect(
            [wisp(False)],
            [wifi(False)],
        )

        success, message, details = client.rescue_mode_service.apply(
            MIXED_MODE,
            context.payload(),
        )

        self.assertTrue(success, message)
        self.assertEqual(
            client.log,
            [
                (
                    "wisp",
                    "WifiMaster0/WifiStation0",
                    True,
                ),
                ("wifi", "1234", True),
            ],
        )
        self.assertEqual(details["mode"], MIXED_MODE)
        self.assertIn("одновременно", message)
        event = client.diagnostics.events[-1]
        self.assertEqual(event["details"]["requested_mode"], MIXED_MODE)
        self.assertEqual(
            [
                step["requested_enabled"]
                for step in event["details"]["completed_steps"]
            ],
            [True, True],
        )

    def test_confirmed_mixed_mode_marks_both_sides_enabled(self) -> None:
        context = RescueModeService.inspect(
            [wisp(False)],
            [wifi(True)],
        )

        confirmed = RescueModeService.with_confirmed_mode(
            context,
            MIXED_MODE,
        )

        self.assertEqual(confirmed.mode, MIXED_MODE)
        self.assertTrue(confirmed.wisp_connections[0]["enabled"])
        self.assertTrue(confirmed.wifi_networks[0]["enabled"])

    def test_second_step_failure_rolls_back_first_step(self) -> None:
        client = FakeClient(fail_wisp_when=False)
        context = RescueModeService.inspect(
            [wisp(True)],
            [wifi(False)],
        )

        success, message, details = (
            client.rescue_mode_service.apply(
                RESCUER_MODE,
                context.payload(),
            )
        )

        self.assertFalse(success)
        self.assertTrue(details["rolled_back"])
        self.assertIn("восстановлено", message)
        self.assertEqual(
            client.log,
            [
                ("wifi", "1234", True),
                (
                    "wisp",
                    "WifiMaster0/WifiStation0",
                    False,
                ),
                (
                    "wisp",
                    "WifiMaster0/WifiStation0",
                    True,
                ),
                ("wifi", "1234", False),
            ],
        )
        event = client.diagnostics.events[-1]
        self.assertEqual(event["type"], "rescue_mode_switch")
        self.assertFalse(event["details"]["success"])
        self.assertTrue(event["details"]["rollback_attempted"])
        self.assertTrue(event["details"]["rolled_back"])
        self.assertEqual(
            len(event["details"]["planned_steps"]),
            2,
        )
        self.assertEqual(
            len(event["details"]["completed_steps"]),
            1,
        )

    def test_lost_wifi_response_is_resolved_by_state_readback(self) -> None:
        client = FakeClient(
            fail_wifi_when=True,
            confirm_wifi_after_failure=True,
        )
        context = RescueModeService.inspect(
            [wisp(True)],
            [wifi(False)],
        )

        success, message, details = client.rescue_mode_service.apply(
            RESCUER_MODE,
            context.payload(),
        )

        self.assertTrue(success, message)
        self.assertEqual(
            client.log,
            [
                ("wifi", "1234", True),
                (
                    "wisp",
                    "WifiMaster0/WifiStation0",
                    False,
                ),
            ],
        )
        self.assertEqual(
            [
                item["kind"]
                for item in details["confirmed_after_error"]
            ],
            ["wifi"],
        )

    def test_preflight_rejection_is_recorded(self) -> None:
        client = FakeClient()
        bandless = wifi(False)
        bandless["bands"] = []
        bandless["interfaces"] = []

        success, message, details = (
            client.rescue_mode_service.apply(
                RESCUER_MODE,
                {
                    "wisp_connections": [wisp(True)],
                    "wifi_networks": [bandless],
                },
            )
        )

        self.assertFalse(success, message)
        self.assertTrue(details["preflight_rejected"])
        event = client.diagnostics.events[-1]
        self.assertEqual(event["type"], "rescue_mode_switch")
        self.assertFalse(event["details"]["success"])
        self.assertTrue(event["details"]["preflight_rejected"])
        self.assertEqual(
            event["details"]["initial_mode"],
            "unavailable",
        )

    def test_monitor_processes_mode_as_one_queued_action(self) -> None:
        client = FakeClient()
        monitor = RouterMonitor(
            {"id": 44, "status": True},
            paused=True,
        )
        events: list[tuple] = []
        monitor.rescue_mode_action_completed.connect(
            lambda *args: events.append(args)
        )
        context = RescueModeService.inspect(
            [wisp(True)],
            [wifi(False)],
        )

        refresh_required = monitor.process_action(
            client=client,
            action_type="rescue_mode",
            payload=(RESCUER_MODE, context.payload()),
        )

        self.assertTrue(refresh_required)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][0:3], (44, RESCUER_MODE, True))

    def test_monitor_reconnects_immediately_using_an_allowed_saved_route(self) -> None:
        cases = (
            ("keendns only, no LAN", "keendns", "", "keendns"),
            ("keendns only, LAN saved", "keendns", "192.0.2.1", "keendns"),
            ("auto, no LAN", "auto", "", "auto"),
            ("auto, malformed LAN", "auto", "not-an-ip", "auto"),
            ("auto, LAN available", "auto", "192.0.2.1", "local"),
        )
        for label, policy, local_ip, recovery in cases:
            with self.subTest(label=label):
                self._check_monitor_rescue_handoff(policy, local_ip, recovery)

    def _check_monitor_rescue_handoff(self, policy: str, local_ip: str, recovery: str) -> None:
        client = FakeClient(connection_type="KeenDNS")
        client.connected = False
        client.base_url = ""
        client.transport = SimpleNamespace(session=None, record_monitor_state=Mock())
        client.abort_pending_io = Mock()

        def close() -> None:
            client.connected = False
            client.transport.session = None

        def connect_to_router(**_kwargs: object) -> ConnectionResult:
            client.connected = True
            client.transport.session = object()
            return ConnectionResult(success=True, message="Fresh snapshot")

        client.close = close
        client.connect_to_router = Mock(side_effect=connect_to_router)
        router = {
            "id": 44,
            "status": True,
            "local_ip": local_ip,
            "keendns": "router.example.test",
            "connection_mode": policy,
        }
        monitor = RouterMonitor(router)
        results = []
        events = []
        monitor.rescue_mode_action_completed.connect(lambda *args: events.append(args))

        def on_update(_router_id: int, result: ConnectionResult) -> None:
            results.append(result)
            if len(results) == 1:
                context = RescueModeService.inspect([wisp(True)], [wifi(False)])
                monitor.request_rescue_mode(RESCUER_MODE, context.payload())
            else:
                monitor.stop()

        monitor.updated.connect(on_update)
        with patch("core.connection_worker.KeeneticClient", return_value=client):
            monitor.run()

        modes = [
            call.kwargs["connection_mode"]
            for call in client.connect_to_router.call_args_list
        ]
        self.assertEqual(modes, [policy, recovery])
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0][4]["handoff_pending"])
        self.assertIn("Подтверждаю режим", events[0][3])
        self.assertTrue(results[-1].success)
        self.assertFalse(monitor.expected_handoff_mode())
        self.assertEqual([item[0] for item in client.log], ["wifi", "wisp"])

    def test_monitor_cancels_mode_requested_without_a_confirmed_session(self) -> None:
        client = FakeClient()
        client.connected = False
        monitor = RouterMonitor(
            {"id": 45, "status": True},
            paused=True,
        )
        monitor.emit_immediate_refresh = lambda _client: None
        events: list[tuple] = []
        monitor.rescue_mode_action_completed.connect(
            lambda *args: events.append(args)
        )
        context = RescueModeService.inspect(
            [wisp(False)],
            [wifi(False)],
        )
        monitor.request_rescue_mode(MIXED_MODE, context.payload())

        processed_offline = monitor.process_actions(client)

        self.assertFalse(processed_offline)
        self.assertEqual(client.log, [])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][0:3], (45, MIXED_MODE, False))
        self.assertIn("Команда не отправлена", events[0][3])

        client.connected = True
        monitor._active_client = client
        monitor._observe_action_session(client, confirmed=True)
        self.assertFalse(monitor.process_actions(client))
        self.assertEqual(client.log, [])
        self.assertEqual(len(events), 1)

        monitor.request_rescue_mode(MIXED_MODE, context.payload())
        self.assertTrue(monitor.process_actions(client))
        self.assertEqual(events[-1][0:3], (45, MIXED_MODE, True))


if __name__ == "__main__":
    unittest.main()
