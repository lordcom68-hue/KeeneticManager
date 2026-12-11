from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.database import Database  # noqa: E402
from ui.main_window import MainWindow  # noqa: E402


class RouterFilterSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Database(database_path=Path(tmp.name) / "routers.db")
        self.alpha = db.add_router("Alpha", "192.0.2.1", "", "local", "admin", None)
        self.beta = db.add_router("Beta", "192.0.2.2", "", "local", "admin", None)
        self.settings = QSettings(str(Path(tmp.name) / "app.ini"), QSettings.Format.IniFormat)
        for target, value in (
            ("ui.main_window.Database", db),
            ("ui.main_window.create_application_settings", self.settings),
            ("ui.controllers.router_connection_controller."
             "RouterConnectionController.start_status_worker", None),
        ):
            binding = patch(target, return_value=value)
            binding.start()
            self.addCleanup(binding.stop)
        self.window = MainWindow()
        self.addCleanup(self.window.close)

    def test_search_never_selects_a_different_router_for_the_user(self):
        self.window.select_router_by_id(self.beta)

        for search in ("no match", "Alpha"):
            with self.subTest(search=search):
                self.window.search_input.setText(search)
                self.assertIsNone(self.window.get_selected_router_id())
                self.assertEqual(self.settings.value("workspace/last_router_id", type=int), self.beta)
                self.window.search_input.clear()
                self.assertEqual(self.window.get_selected_router_id(), self.beta)

    def test_stale_observation_does_not_count_as_online(self):
        self.window.router_reachability_changed(self.alpha, True, "http://192.0.2.1")
        self.assertEqual(self.window.fleet_overview.values[1].text(), "1")
        def status():
            return self.window.router_list.item(0).data(self.window.ROUTER_STATUS_ROLE)
        with patch.object(self.window.router_status_worker, "is_current", side_effect=[
            False, True, True, True,
        ]):
            self.window.router_freshness_changed(self.alpha, 17, True)
            self.assertEqual(status(), "online")
            self.window.router_freshness_changed(self.alpha, 18, True)
            self.assertEqual(status(), "stale")
            self.app.processEvents()
            self.assertEqual(self.window.fleet_overview.values[1].text(), "0")
            self.window.router_freshness_changed(self.alpha, 18, False)
            self.assertEqual(status(), "online")
            self.window.router_freshness_changed(self.alpha, 18, True)
        self.window.reachability_checkbox.setChecked(False)
        self.assertEqual(status(), "unknown")
        self.assertFalse(self.window.stale_router_reachability)

    def test_probe_burst_does_not_read_sqlite_or_repaint_summary_per_row(self):
        self.app.processEvents()
        controller = self.window.router_connection_controller
        overview = self.window.fleet_overview
        with (
            patch.object(self.window.database, "get_router", side_effect=AssertionError("unexpected read")),
            patch.object(overview, "update_state", wraps=overview.update_state) as render,
        ):
            controller.reachability_changed(self.alpha, True, "http://192.0.2.1")
            controller.reachability_changed(self.beta, False, "")
            self.assertEqual(render.call_count, 0)
            self.app.processEvents()
            self.assertEqual(render.call_count, 1)
        self.assertEqual([w.text() for w in overview.values], ["2", "1", "1"])

    def test_explicit_selection_while_filtering_is_saved(self):
        self.window.select_router_by_id(self.beta)
        self.window.search_input.setText("Alpha")
        self.assertEqual(self.window.router_list.count(), 1)
        self.window.router_list.setCurrentRow(0)
        self.assertEqual(self.settings.value("workspace/last_router_id", type=int), self.alpha)
        self.window.search_input.clear()
        self.assertEqual(self.window.get_selected_router_id(), self.alpha)


if __name__ == "__main__":
    unittest.main()
