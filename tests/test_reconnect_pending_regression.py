"""The WAN reconnect button must not enqueue a second in-flight operation."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox

from core.connection_worker import RouterMonitor
from ui.controllers.router_connection_controller import RouterConnectionController
from ui.controllers.router_interface_actions_controller import RouterInterfaceActionsController
from ui.main_window import MainWindow
from ui.widgets.internet_tab import InternetTab

PROFILE_A = 5
PROFILE_B = 8
LINK = "Primary0"
OTHER_LINK = "Standby0"
ACTIVE = {
    "interface_id": LINK,
    "name": "Fixture primary",
    "type": "IPoE",
    "is_enabled": True,
    "connected": True,
    "global_order": 0,
}
STANDBY = {**ACTIVE, "interface_id": OTHER_LINK, "name": "Fixture standby", "global_order": 1}


class FakeMonitor(QObject):
    interface_reconnect_completed = Signal(int, str, bool, str)

    def __init__(self, window):
        super().__init__(window)
        self.request_interface_reconnect = Mock()
        self.request_refresh = Mock()
        self.interface_reconnect_completed.connect(window.interface_reconnect_completed)


class ReconnectWindow(QMainWindow):
    interface_reconnect_completed = MainWindow.interface_reconnect_completed

    def __init__(self):
        super().__init__()
        self.internet_tab = InternetTab()
        self.setCentralWidget(self.internet_tab)
        self.interface_actions_controller = RouterInterfaceActionsController(self)
        self.internet_tab.interface_reconnect_requested.connect(
            self.interface_actions_controller.reconnect_connection_interface
        )
        self.router_monitors = {PROFILE_A: FakeMonitor(self), PROFILE_B: FakeMonitor(self)}
        self.select(PROFILE_A)

    def select(self, router_id):
        self.internet_tab.set_router(router_id)
        self.internet_tab.set_connections([ACTIVE, STANDBY])

    def get_selected_router_id(self):
        return self.internet_tab.router_id


class PendingReconnectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = ReconnectWindow()
        self.addCleanup(self.window.close)
        self.tab = self.window.internet_tab
        self.monitor = self.window.router_monitors[PROFILE_A]
        for method in ("information", "warning"):
            mock = patch.object(QMessageBox, method)
            mock.start()
            self.addCleanup(mock.stop)

    def button(self, interface_id=LINK):
        return self.tab.management_items[interface_id].reconnect_button

    def click_reconnect(self, interface_id=LINK, answer=QMessageBox.StandardButton.Yes):
        with patch.object(QMessageBox, "exec", return_value=answer):
            self.button(interface_id).click()

    def complete(self, monitor=None, router_id=PROFILE_A, interface_id=LINK, success=True):
        (monitor or self.monitor).interface_reconnect_completed.emit(
            router_id,
            interface_id,
            success,
            "Synthetic completion",
        )

    def test_repeated_snapshot_cannot_enqueue_the_same_inflight_operation_twice(self):
        self.click_reconnect()
        first = self.button()
        self.assertFalse(first.isEnabled())
        self.tab.set_connections([dict(ACTIVE), dict(STANDBY)])
        self.assertIs(self.button(), first)
        self.click_reconnect()
        self.monitor.request_interface_reconnect.assert_called_once_with(LINK)
        self.assertFalse(first.isEnabled())
        self.assertIn("Выполняется", first.text())

    def test_wrong_router_wrong_interface_and_replaced_monitor_cannot_unlock_current_operation(
        self,
    ):
        self.click_reconnect()
        self.complete(router_id=PROFILE_B)
        self.complete(interface_id=OTHER_LINK)
        stale = FakeMonitor(self.window)
        self.complete(monitor=stale)
        self.assertFalse(self.button().isEnabled())
        self.monitor.request_interface_reconnect.assert_called_once_with(LINK)
        self.complete(success=False)
        self.assertTrue(self.button().isEnabled())
        self.click_reconnect()
        self.assertEqual(self.monitor.request_interface_reconnect.call_count, 2)
        self.complete()
        self.assertTrue(self.button().isEnabled())

    def test_pending_reconnect_survives_row_replacement_and_switching_profiles_only_for_its_router(
        self,
    ):
        self.click_reconnect()
        self.tab.set_connections([STANDBY])
        self.tab.set_connections([ACTIVE, STANDBY])
        self.assertFalse(self.button().isEnabled())
        self.window.select(PROFILE_B)
        self.assertTrue(self.button().isEnabled())
        self.click_reconnect()
        self.window.select(PROFILE_A)
        self.assertFalse(self.button().isEnabled())
        self.complete()
        self.assertTrue(self.button().isEnabled())
        self.window.select(PROFILE_B)
        self.assertFalse(self.button().isEnabled())
        self.complete(monitor=self.window.router_monitors[PROFILE_B], router_id=PROFILE_B)
        self.assertTrue(self.button().isEnabled())

    def test_modal_decline_does_not_queue_and_unavailable_monitor_does_not_leave_button_busy(self):
        self.click_reconnect(answer=QMessageBox.StandardButton.No)
        self.monitor.request_interface_reconnect.assert_not_called()
        self.assertTrue(self.button().isEnabled())
        self.window.router_monitors.pop(PROFILE_A)
        self.click_reconnect()
        self.assertTrue(self.button().isEnabled())
        self.monitor.request_interface_reconnect.assert_not_called()

    def test_profile_change_while_confirming_and_stale_row_signal_do_not_queue(self):
        first_item = self.tab.management_items[LINK]

        def switch_before_confirmation(_dialog):
            self.window.select(PROFILE_B)
            return QMessageBox.StandardButton.Yes

        with patch.object(QMessageBox, "exec", switch_before_confirmation):
            self.button().click()

        # The previously removed row is awaiting deleteLater; a stale signal
        # from it must not be redirected to a same-named row on router B.
        with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes) as ask:
            first_item.reconnect_requested.emit(LINK, "Former router interface")
        ask.assert_not_called()
        self.monitor.request_interface_reconnect.assert_not_called()
        self.window.router_monitors[PROFILE_B].request_interface_reconnect.assert_not_called()
        self.window.select(PROFILE_A)
        self.assertTrue(self.button().isEnabled())

    def assert_session_change_is_rejected(self, *, snapshot_has_generation):
        monitor = RouterMonitor({"id": PROFILE_A}, parent=self.window)
        self.window.router_monitors[PROFILE_A] = monitor
        monitor.interface_reconnect_completed.connect(self.window.interface_reconnect_completed)
        client = SimpleNamespace(connected=True, transport=SimpleNamespace(session=object()))
        monitor._active_client = client
        generation = monitor._observe_action_session(client, confirmed=True)
        result = SimpleNamespace(
            action_session_generation=generation if snapshot_has_generation else None,
        )
        self.window.connection_results = {PROFILE_A: result}

        def replace_session(_dialog):
            client.transport.session = object()
            monitor._observe_action_session(client, confirmed=True)
            return QMessageBox.StandardButton.Yes

        with patch.object(QMessageBox, "exec", replace_session):
            self.button().click()
        self.assertTrue(monitor._actions.empty())
        self.assertTrue(self.button().isEnabled())
        self.assertIn("не отправлена", self.window.statusBar().currentMessage())

        result.action_session_generation = monitor._observe_action_session(client, confirmed=True)
        self.click_reconnect()
        request = monitor._actions.get_nowait()
        self.assertEqual((request.action_type, request.payload), ("interface_reconnect", LINK))
        self.assertEqual(request.session_generation, result.action_session_generation)
        self.assertFalse(self.button().isEnabled())
        self.complete(monitor=monitor)
        self.assertTrue(self.button().isEnabled())

    def test_session_changed_during_confirmation_is_rejected_by_the_actual_action_queue(self):
        self.assert_session_change_is_rejected(snapshot_has_generation=True)

    def test_same_session_safety_applies_after_snapshot_without_generation_marker(self):
        self.assert_session_change_is_rejected(snapshot_has_generation=False)

    def test_only_end_of_current_monitor_cancels_pending_for_its_profile(self):
        self.click_reconnect()
        self.window._update_router_management_actions = Mock()
        self.window._update_global_router_actions = Mock()
        self.window.set_router_monitor_ui_state = Mock()
        controller = SimpleNamespace(
            window=self.window,
            monitors=self.window.router_monitors,
            stopping_monitors={},
            pending_reconnects=set(),
        )
        RouterConnectionController.monitor_finished(controller, PROFILE_A, FakeMonitor(self.window))
        self.assertFalse(self.button().isEnabled())
        RouterConnectionController.monitor_finished(controller, PROFILE_A, self.monitor)
        self.assertTrue(self.button().isEnabled())
