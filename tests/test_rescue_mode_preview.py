from __future__ import annotations

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings, Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialogButtonBox,
    QLabel,
    QPlainTextEdit,
)

from core.connection_worker import RouterMonitor  # noqa: E402
from core.database import Database  # noqa: E402
from core.router_connection_result import ConnectionResult  # noqa: E402
from core.services.rescue_mode_service import (  # noqa: E402
    RESCUED_MODE,
    RescueModeService,
)
from ui.dialogs.rescue_mode_preview import RescueModePreviewDialog  # noqa: E402
from ui.main_window import MainWindow  # noqa: E402


def wisp(enabled: object) -> dict:
    return {
        "interface_id": "WifiMaster0/WifiStation0",
        "name": "Резервный Интернет",
        "enabled": enabled,
        "wireless_isp_settings_supported": True,
    }


def wifi(enabled: object, name: str = "Дом") -> dict:
    return {
        "network_type": "wifi",
        "name": name,
        "ssid": name,
        "enabled": enabled,
        "bands": ["2,4 ГГц", "5 ГГц"],
        "interfaces": ["WifiMaster0/AccessPoint0"],
        "mws_profile_id": "wlan0",
    }


class RescueModePreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        directory = Path(folder.name)
        db = Database(database_path=directory / "profile.db")
        settings = QSettings(str(directory / "app.ini"), QSettings.Format.IniFormat)
        self.router = db.add_router("Домашний роутер", "192.0.2.1", "", "local", "admin", None)
        self.other = db.add_router("Второй роутер", "192.0.2.2", "", "local", "admin", None)
        for target, value in (
            ("ui.main_window.Database", db),
            ("ui.main_window.create_application_settings", settings),
            (
                "ui.controllers.router_connection_controller."
                "RouterConnectionController.start_status_worker", None,
            ),
        ):
            binding = patch(target, return_value=value)
            binding.start()
            self.addCleanup(binding.stop)
        self.window = MainWindow()
        self.addCleanup(self.close_window)
        self.window.show()
        self.app.processEvents()
        self.window.select_router_by_id(self.router)
        self.monitor = RouterMonitor(dict(self.window.router_profiles_by_id[self.router]))
        self.monitor.request_router_update_check = lambda: None
        self.client = SimpleNamespace(
            connected=True,
            transport=SimpleNamespace(session=object()),
            abort_pending_io=lambda: None,
        )
        self.monitor._active_client = self.client
        self.snapshot = ConnectionResult(
            success=True,
            message="Искусственный снимок",
            connection_type="Локальная сеть",
            connected_url="http://192.0.2.1",
            action_session_generation=self.monitor._observe_action_session(self.client, confirmed=True),
            internet_connections=[wisp(False)],
            wifi_networks=[wifi(True)],
        )
        self.window.router_monitors[self.router] = self.monitor
        self.show_snapshot(self.snapshot)

    def close_window(self) -> None:
        self.window.close()
        self.app.processEvents()

    def show_snapshot(self, snapshot: ConnectionResult) -> None:
        self.window.connection_completed(self.router, snapshot)

    def open_preview(self, respond, *, button="rescued_button") -> list[dict]:
        seen = []
        failures = []

        def respond_in_event_loop() -> None:
            dialog = self.app.activeModalWidget()
            if not isinstance(dialog, RescueModePreviewDialog):
                if dialog is not None:
                    dialog.close()
                return
            try:
                buttons = dialog.findChild(QDialogButtonBox)
                yes = buttons.button(QDialogButtonBox.StandardButton.Yes)
                no = buttons.button(QDialogButtonBox.StandardButton.No)
                seen.append({
                    "window": dialog.windowTitle(),
                    "labels": " ".join(label.text() for label in dialog.findChildren(QLabel)),
                    "steps": dialog.findChild(QPlainTextEdit).toPlainText(),
                    "default_is_no": no.isDefault() and not yes.isDefault(),
                    "queue_empty": self.monitor._actions.empty(),
                })
                respond(dialog, yes, no)
                if dialog.isVisible():
                    failures.append(AssertionError("The confirmation did not close"))
                    dialog.reject()
            except Exception as error:
                failures.append(error)
                dialog.reject()

        QTimer.singleShot(0, respond_in_event_loop)
        getattr(self.window.rescue_mode_switch, button).click()
        if failures:
            raise failures[0]
        self.assertEqual(len(seen), 1)
        return seen

    def test_preview_shows_steps_and_risk_and_defaults_to_no(self) -> None:
        for response in (
            lambda dialog, _yes, _no: QTest.keyClick(dialog, Qt.Key.Key_Return),
            lambda dialog, _yes, _no: QTest.keyClick(dialog, Qt.Key.Key_Escape),
            lambda dialog, _yes, _no: dialog.close(),
            lambda _dialog, _yes, no: no.click(),
        ):
            with self.subTest(response=response):
                [seen] = self.open_preview(response)
                self.assertTrue(seen["default_is_no"])
                self.assertTrue(seen["queue_empty"])
                self.assertEqual(seen["window"], "Что изменится?")
                self.assertIn("локальная сеть (http://192.0.2.1)", seen["labels"])
                self.assertIn("Связь может пропасть", seen["labels"])
                self.assertIn("Другой разрешённый адрес", seen["labels"])
                self.assertEqual(
                    seen["steps"].splitlines(),
                    [
                        "1. Wireless ISP: Резервный Интернет (WifiMaster0/WifiStation0) — "
                        "выключен → включить",
                        "2. Wi-Fi: Дом (2,4 ГГц, 5 ГГц, wlan0) — включён → выключить",
                    ],
                )
                self.assertTrue(self.monitor._actions.empty())
                self.assertEqual(self.window.pending_rescue_modes, {})

    def test_approved_preview_queues_once_after_equivalent_refresh(self) -> None:
        def respond(_dialog, yes, _no):
            updated = replace(
                self.snapshot,
                cpu_load="34%",
                wifi_networks=[{**wifi(True), "clients": [{"name": "fixture"}]}],
            )
            self.show_snapshot(updated)
            yes.click()

        self.open_preview(respond)
        action = self.monitor._actions.get_nowait()
        self.assertEqual(action.action_type, "rescue_mode")
        self.assertEqual(action.session_generation, self.snapshot.action_session_generation)
        self.assertEqual(action.payload[0], RESCUED_MODE)
        self.assertEqual(self.window.pending_rescue_modes, {self.router: RESCUED_MODE})
        self.assertTrue(self.monitor._actions.empty())

    def test_confirmation_rejects_a_changed_plan_route_profile_or_session(self) -> None:
        for changed in ("plan", "mapping", "route", "profile", "selection", "session", "failure", "shutdown"):
            with self.subTest(changed=changed):
                profile = self.window.router_profiles_by_id[self.router]

                def respond(_dialog, yes, _no, changed=changed, profile=profile):
                    if changed == "plan":
                        self.show_snapshot(replace(self.snapshot, wifi_networks=[wifi(True, "Новая сеть")]))
                    elif changed == "mapping":
                        self.show_snapshot(replace(
                            self.snapshot,
                            wifi_networks=[{**wifi(True), "interfaces": ["WifiMaster1/AccessPoint0"]}],
                        ))
                    elif changed == "route":
                        self.show_snapshot(replace(self.snapshot, connection_type="KeenDNS"))
                    elif changed == "profile":
                        profile["keendns"] = "other.example.test"
                    elif changed == "selection":
                        self.window.select_router_by_id(self.other)
                    elif changed == "session":
                        self.client.transport.session = object()
                        new_generation = self.monitor._observe_action_session(self.client, confirmed=True)
                        self.show_snapshot(replace(self.snapshot, action_session_generation=new_generation))
                    elif changed == "failure":
                        self.show_snapshot(replace(
                            self.snapshot, success=False, connection_state="retrying",
                            transient_failure_suppressed=True,
                        ))
                    else:
                        self.window._shutdown_in_progress = True
                    yes.click()

                self.open_preview(respond)
                self.assertTrue(self.monitor._actions.empty())
                self.assertNotIn(self.router, self.window.pending_rescue_modes)
                self.assertIn("Откройте предпросмотр снова", self.window.statusBar().currentMessage())
                profile["keendns"] = ""
                self.window._shutdown_in_progress = False
                self.window.select_router_by_id(self.router)
                self.snapshot.action_session_generation = self.monitor._observe_action_session(
                    self.client, confirmed=True,
                )
                self.show_snapshot(self.snapshot)

    def test_session_is_still_checked_at_the_atomic_enqueue(self) -> None:
        request = self.monitor.request_rescue_mode

        def replace_session_then_request(*args, **kwargs):
            self.client.transport.session = object()
            self.monitor._observe_action_session(self.client, confirmed=True)
            return request(*args, **kwargs)

        with patch.object(self.monitor, "request_rescue_mode", side_effect=replace_session_then_request):
            self.open_preview(lambda _dialog, yes, _no: yes.click())
        self.assertTrue(self.monitor._actions.empty())
        self.assertEqual(self.window.pending_rescue_modes, {})
        self.assertIn("Откройте предпросмотр снова", self.window.statusBar().currentMessage())

    def test_unknown_route_and_state_are_not_reported_as_known(self) -> None:
        self.show_snapshot(replace(self.snapshot, connection_type=None, internet_connections=[wisp(None)]))
        [seen] = self.open_preview(lambda _dialog, _yes, no: no.click())
        self.assertIn("Текущее подключение: не определено", seen["labels"])
        self.assertIn("состояние неизвестно → включить", seen["steps"])
        self.assertIn("неизвестно состояние", seen["labels"])

    def test_keendns_warns_that_wisp_may_carry_the_connection(self) -> None:
        profile = self.window.router_profiles_by_id[self.router]
        profile.update(connection_mode="auto", keendns="demo.example.test")
        self.show_snapshot(replace(
            self.snapshot, connection_type="KeenDNS", connected_url="https://demo.example.test",
            internet_connections=[wisp(True)], wifi_networks=[wifi(False)],
        ))
        [seen] = self.open_preview(lambda _dialog, _yes, no: no.click(), button="rescuer_button")
        self.assertIn("KeenDNS (https://demo.example.test)", seen["labels"])
        self.assertIn("доступ к KeenDNS идёт через отключаемый Wireless ISP", seen["labels"])
        self.assertIn("попробует войти через локальный адрес", seen["labels"])
        self.assertIn("не гарантировано", seen["labels"])
        self.assertNotIn("Другой разрешённый адрес", seen["labels"])
        self.assertTrue(self.monitor._actions.empty())

    def test_same_named_mode_does_not_turn_on_partially_disabled_group(self) -> None:
        self.show_snapshot(replace(
            self.snapshot,
            wifi_networks=[wifi(True), {**wifi(False, "Гости"), "mws_profile_id": "wlan1"}],
        ))
        with patch("ui.controllers.router_rescue_mode_controller.RescueModePreviewDialog") as dialog:
            self.window.rescue_mode_switch.rescuer_button.click()
        dialog.assert_not_called()
        self.assertTrue(self.monitor._actions.empty())

    def test_shared_plan_matches_actual_operations_and_omits_other_devices(self) -> None:
        context = RescueModeService.inspect(
            [wisp(False), {"interface_id": "Eth", "enabled": True}],
            [
                wifi(True),
                {"network_type": "wired", "name": "Ethernet", "enabled": True},
                {"network_type": "wifi", "name": "No band", "mws_profile_id": "wlan1", "enabled": True},
            ],
        )
        plan = RescueModeService.plan(RESCUED_MODE, context)
        calls = []
        def set_enabled(**kw):
            calls.append(("wisp", kw["interface_id"], kw["enabled"]))
            return True, ""

        def set_wifi(target, enabled):
            calls.append(("wifi", target["mws_profile_id"], enabled))
            return True, "", {}

        client = SimpleNamespace(
            connection_type="Локальная сеть",
            interface_service=SimpleNamespace(set_enabled=set_enabled),
            wifi_network_service=SimpleNamespace(set_network_enabled=set_wifi),
        )
        success, _message, _details = RescueModeService(client).apply(RESCUED_MODE, context.payload())
        self.assertTrue(success)
        self.assertEqual(calls, [(step.kind, step.reference_id, step.desired_enabled) for step in plan])
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
