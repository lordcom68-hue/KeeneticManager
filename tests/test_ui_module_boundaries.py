from __future__ import annotations

import ast
import unittest
from pathlib import Path


class UiModuleBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.root = Path(__file__).resolve().parents[1]

    @staticmethod
    def method_span(path: Path, class_name: str, method_name: str) -> int:
        module = ast.parse(path.read_text(encoding="utf-8"))
        class_node = next(
            node
            for node in module.body
            if isinstance(node, ast.ClassDef) and node.name == class_name
        )
        method = next(
            node
            for node in class_node.body
            if isinstance(node, ast.FunctionDef) and node.name == method_name
        )
        return int(method.end_lineno) - int(method.lineno) + 1

    def test_settings_tab_is_owned_by_controller(self) -> None:
        main_window = self.root / "ui" / "main_window.py"
        controller = self.root / "ui" / "controllers" / "settings_tab_controller.py"
        self.assertLess(
            self.method_span(main_window, "MainWindow", "create_settings_tab"),
            10,
        )
        self.assertGreater(
            self.method_span(
                controller,
                "SettingsTabController",
                "create_settings_tab",
            ),
            200,
        )

    def test_internet_settings_dialog_has_dedicated_module(self) -> None:
        internet_tab = self.root / "ui" / "widgets" / "internet_tab.py"
        dialog = self.root / "ui" / "widgets" / "internet_connection_settings_dialog.py"
        tab_source = internet_tab.read_text(encoding="utf-8")
        dialog_source = dialog.read_text(encoding="utf-8")
        self.assertIn(
            "from ui.widgets.internet_connection_settings_dialog import (",
            tab_source,
        )
        self.assertNotIn(
            "class InternetConnectionSettingsDialog",
            tab_source,
        )
        self.assertIn(
            "class InternetConnectionSettingsDialog",
            dialog_source,
        )
        self.assertLess(len(tab_source.splitlines()), 4000)

    def test_internet_actions_are_owned_by_controller(self) -> None:
        main_window = self.root / "ui" / "main_window.py"
        controller = self.root / "ui" / "controllers" / "internet_actions_controller.py"
        method_names = (
            "open_connection_creation",
            "change_cable_connection_protocol",
            "delete_internet_connection",
            "change_connection_interface_settings",
        )

        for method_name in method_names:
            self.assertLessEqual(
                self.method_span(main_window, "MainWindow", method_name),
                15,
            )
            self.assertGreater(
                self.method_span(
                    controller,
                    "InternetActionsController",
                    method_name,
                ),
                100,
            )

    def test_main_window_remains_a_shell_for_workspace_views_and_controllers(self) -> None:
        ui = self.root / "ui"
        main_window = ui / "main_window.py"
        shell_source = main_window.read_text(encoding="utf-8")
        self.assertLess(len(shell_source.splitlines()), 1600)
        self.assertLess(self.method_span(main_window, "MainWindow", "create_interface"), 60)

        boundaries = (
            ("widgets/router_roster_sidebar.py", "RouterRosterSidebar"),
            ("widgets/router_header.py", "RouterHeader"),
            ("widgets/monitoring_dashboard.py", "MonitoringDashboard"),
            ("controllers/router_roster_controller.py", "RouterRosterController"),
            ("controllers/monitoring_dashboard_presenter.py", "MonitoringDashboardPresenter"),
            ("controllers/router_diagnostics_controller.py", "RouterDiagnosticsController"),
            ("controllers/router_wifi_actions_controller.py", "RouterWifiActionsController"),
            (
                "controllers/router_interface_actions_controller.py",
                "RouterInterfaceActionsController",
            ),
            ("controllers/router_rescue_mode_controller.py", "RouterRescueModeController"),
        )
        for location, component in boundaries:
            with self.subTest(component=component):
                source = (ui / location).read_text(encoding="utf-8")
                module = ast.parse(source)
                class_node = next(
                    node
                    for node in module.body
                    if isinstance(node, ast.ClassDef) and node.name == component
                )
                self.assertNotIn("def __getattr__", source)
                self.assertLess(class_node.end_lineno - class_node.lineno, 1000)
                self.assertIn(component + "(", shell_source)

        for entry_point in (
            "display_routers",
            "show_connection_result",
            "inspect_firmware",
            "change_wifi_client_access",
            "change_network_interfaces_state",
            "change_rescue_mode",
        ):
            with self.subTest(entry_point=entry_point):
                self.assertLess(self.method_span(main_window, "MainWindow", entry_point), 12)


if __name__ == "__main__":
    unittest.main()
