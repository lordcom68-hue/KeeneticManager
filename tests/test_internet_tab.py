from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from ui.widgets.internet_tab import (  # noqa: E402
    InternetManagementItem,
    InternetTab,
)


class InternetTabTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_other_connections_is_direct_action_without_vpn_submenu(
        self,
    ) -> None:
        tab = InternetTab()
        emitted: list[tuple[str, str]] = []
        tab.connection_creation_requested.connect(
            lambda type_id, title: emitted.append((type_id, title))
        )

        try:
            actions = {
                action.text(): action
                for action in tab.create_connection_menu.actions()
            }
            self.assertEqual(
                list(actions),
                [
                    "Кабельный Интернет",
                    "Wireless ISP",
                    "Мобильное подключение",
                    "Другие подключения",
                ],
            )

            other = actions["Другие подключения"]
            self.assertIsNone(other.menu())
            self.assertEqual(other.data(), "other.connections")
            other.trigger()
            self.assertEqual(
                emitted,
                [("other.connections", "Другие подключения")],
            )
        finally:
            tab.close()

    def test_pending_priorities_do_not_follow_another_router(self) -> None:
        tab = InternetTab()
        self.addCleanup(tab.close)
        tab.set_router(1)
        links = [
            {"interface_id": "ISP", "global_order": 0},
            {"interface_id": "ISP2", "global_order": 1},
        ]
        tab.set_connections(links)
        sent = []
        tab.priorities_changed.connect(sent.append)
        tab.cards["ISP"].priority_menu.actions()[1].trigger()

        tab.set_router(2)
        second = [
            {"interface_id": "Office", "global_order": 1},
            {"interface_id": "Modem", "global_order": 0},
        ]
        tab.set_connections(second)
        self.assertEqual(tab.priorities, {"Office": 1, "Modem": 0})
        self.assertEqual(tab.cards["Office"].priority_button.text(), "Резервный 1")
        tab.set_router(1)
        tab.set_connections(links)
        self.assertEqual(tab.priorities, {"ISP": 0, "ISP2": 1})
        self.assertEqual(sent, [{"ISP": 1, "ISP2": 0}])

    def test_unranked_cards_do_not_break_priority_display_or_rollback(self) -> None:
        tab = InternetTab()
        self.addCleanup(tab.close)
        tab.set_router(1)
        links = [
            {"interface_id": "ISP", "global_order": 0},
            {"interface_id": "ISP2", "global_order": 1},
            {"interface_id": "VPN"},
        ]
        tab.set_connections(links)
        sent = []
        tab.priorities_changed.connect(sent.append)
        tab.change_priority("ISP", 1)
        self.assertEqual(sent, [{"ISP": 1, "ISP2": 0}])
        self.assertEqual(len(tab.cards["ISP"].priority_menu.actions()), 2)
        tab.set_connections(links)
        self.assertFalse(tab.cards["ISP"].priority_button.isEnabled())
        tab.rollback_priorities()
        self.assertTrue(tab.cards["ISP"].priority_button.isEnabled())
        self.assertEqual(tab.cards["ISP"].priority_button.text(), "Основной канал")
        self.assertFalse(tab.cards["VPN"].priority_button.isEnabled())
        self.assertTrue(tab.cards["VPN"].priority_button.isHidden())

    def test_inactive_vpn_delete_button_is_hidden(self) -> None:
        item = InternetManagementItem(
            {
                "interface_id": "OpenVPN0",
                "name": "Рабочий VPN",
                "type": "OpenVPN",
                "enabled": True,
                "delete_supported": False,
            }
        )
        try:
            self.assertTrue(item.delete_button.isHidden())
        finally:
            item.close()

    def test_supported_vpn_delete_button_remains_available(self) -> None:
        item = InternetManagementItem(
            {
                "interface_id": "WireGuard0",
                "name": "WireGuard",
                "type": "WireGuard",
                "enabled": True,
                "delete_supported": True,
            }
        )
        try:
            self.assertFalse(item.delete_button.isHidden())
            self.assertTrue(item.delete_button.isEnabled())
        finally:
            item.close()

    def test_inactive_non_vpn_delete_button_stays_visible(self) -> None:
        item = InternetManagementItem(
            {
                "interface_id": "GigabitEthernet0/Vlan2",
                "name": "Кабельный Интернет",
                "type": "IPoE",
                "enabled": True,
                "delete_supported": False,
            }
        )
        try:
            self.assertFalse(item.delete_button.isHidden())
            self.assertFalse(item.delete_button.isEnabled())
        finally:
            item.close()


if __name__ == "__main__":
    unittest.main()
