"""Regressions for the extracted workspace and its incremental rendering."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.database import Database  # noqa: E402
from core.router_status_worker import RouterStatusWorker  # noqa: E402
from ui.main_window import MainWindow  # noqa: E402


class ModularWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.database = Database(database_path=root / "workspace.sqlite3")
        self.first = self._add_router("Кабинет", "192.0.2.42")
        self.second = self._add_router("Мастерская", "192.0.2.43")
        preferences = QSettings(str(root / "workspace.ini"), QSettings.Format.IniFormat)
        with (
            patch("ui.main_window.Database", return_value=self.database),
            patch("ui.main_window.create_application_settings", return_value=preferences),
            patch.object(RouterStatusWorker, "start"),
        ):
            self.window = MainWindow()
        self.addCleanup(self._close)
        self.window.show()
        self.app.processEvents()

    def _add_router(self, name: str, address: str) -> int:
        return self.database.add_router(
            name=name,
            local_ip=address,
            keendns="",
            connection_mode="local",
            username="admin",
            password=None,
            group_name="",
        )

    def _close(self) -> None:
        self.window._shutdown_ready = True
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_workspace_composes_real_widgets_with_the_same_sidebar_backdrop(self) -> None:
        self.assertTrue(
            self.window.router_sidebar.testAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        )
        self.assertIs(self.window.router_list.parentWidget(), self.window.router_sidebar)
        self.window.workspace.section_requested.emit(1)
        self.assertEqual(self.window.tabs.currentIndex(), 1)
        self.window.select_router_by_id(self.second)
        self.assertEqual(self.window.router_title.text(), "Мастерская")
        self.assertEqual(self.window.router_address_links.local_ip_link.address, "192.0.2.43")

    def test_unchanged_card_order_reuses_rows_and_layout_positions(self) -> None:
        self.window.select_router_by_id(self.first)
        wifi = [
            {"ssid": "Главная", "mws_profile_id": "main"},
            {"ssid": "Гости", "mws_profile_id": "guest"},
        ]
        wan = [
            {"name": "ISP", "interface_id": "wan", "traffic_sample_time": 123.0},
            {"name": "VPN", "interface_id": "vpn", "traffic_sample_time": 123.0},
        ]
        self.window.show_wifi_networks(wifi)
        self.window.show_internet_connections(wan)
        initial_wifi = self.window.wifi_networks_layout.itemAt(0).widget()
        initial_wan = self.window.internet_connections_layout.itemAt(0).widget()

        with (
            patch.object(
                self.window.wifi_networks_layout,
                "insertWidget",
                wraps=self.window.wifi_networks_layout.insertWidget,
            ) as move_wifi,
            patch.object(
                self.window.internet_connections_layout,
                "insertWidget",
                wraps=self.window.internet_connections_layout.insertWidget,
            ) as move_wan,
        ):
            self.window.show_wifi_networks(wifi)
            self.window.show_internet_connections(wan)
            move_wifi.assert_not_called()
            move_wan.assert_not_called()
            self.assertIs(self.window.wifi_networks_layout.itemAt(0).widget(), initial_wifi)
            self.assertIs(self.window.internet_connections_layout.itemAt(0).widget(), initial_wan)
            self.assertEqual(
                list(self.window.connection_history(self.first, "wan")["time"]), [123.0]
            )

            self.window.show_wifi_networks(list(reversed(wifi)))
            self.window.show_internet_connections(list(reversed(wan)))
            self.assertEqual(move_wifi.call_count, 1)
            self.assertEqual(move_wan.call_count, 1)
            self.assertIs(self.window.wifi_networks_layout.itemAt(1).widget(), initial_wifi)
            self.assertIs(self.window.internet_connections_layout.itemAt(1).widget(), initial_wan)

    def test_search_normalizes_each_profile_only_when_roster_changes(self) -> None:
        controller = self.window.roster_controller
        with patch.object(controller, "_search_text", wraps=controller._search_text) as normalize:
            self.window.search_input.setText("МАСТЕР")
            self.assertEqual(self.window.router_list.count(), 1)
            self.assertEqual(self.window.router_list.item(0).text(), "Мастерская")
            self.window.search_input.setText("каБ")
            self.assertEqual(self.window.router_list.item(0).text(), "Кабинет")
            normalize.assert_not_called()

            new_router = self._add_router("Кабельный", "192.0.2.44")
            self.window.load_routers()
            self.assertEqual(normalize.call_count, 3)
            self.assertEqual(self.window.router_list.count(), 2)
            self.assertIn(new_router, self.window.router_items_by_id)

    def test_nonfinite_dashboard_metric_does_not_break_the_refresh(self) -> None:
        for sample in ("nan%", "inf", "-inf", "нет данных"):
            self.assertEqual(self.window.percentage_value(sample), 0)
        self.assertEqual(self.window.percentage_value("36.1%"), 36)
        self.assertEqual(self.window.percentage_value("110%"), 100)


if __name__ == "__main__":
    unittest.main()
