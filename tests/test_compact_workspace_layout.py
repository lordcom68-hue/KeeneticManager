"""Exercise the desktop workspace under height/width constraints."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect, QSettings, Qt  # noqa: E402
from PySide6.QtTest import QSignalSpy, QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.database import Database  # noqa: E402
from core.router_connection_result import ConnectionResult  # noqa: E402
from core.router_status_worker import RouterStatusWorker  # noqa: E402
from ui.main_window import MainWindow  # noqa: E402
from ui.theme import apply_application_theme  # noqa: E402


class CompactWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        previous = self.app.property("kmAppearance") or "night"
        self.addCleanup(apply_application_theme, self.app, previous)
        apply_application_theme(self.app, "web")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        database = Database(database_path=root / "fixture.sqlite")
        self.router_id = database.add_router(
            "Тестовый роутер",
            "192.0.2.7",
            "long-demo-router-address.example.invalid",
            "auto",
            "demo",
            None,
        )
        settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
        with (
            patch("ui.main_window.Database", return_value=database),
            patch("ui.main_window.create_application_settings", return_value=settings),
            patch.object(RouterStatusWorker, "start"),
            patch.object(MainWindow, "change_rescue_mode"),
        ):
            self.window = MainWindow()
        self.addCleanup(self._close)
        self.window.resize(900, 600)
        self.window.select_router_by_id(self.router_id)
        self.window.show()
        QTest.qWait(35)

    def _close(self):
        self.window._shutdown_ready = True
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def _assert_no_overlap(self):
        header = self.window.rescue_mode_switch.parentWidget()
        details = self.window.router_address_links.parentWidget()
        groupings = (details, self.window.rescue_mode_switch, self.window.port_overview)
        rects = tuple(QRect(w.mapTo(header, QPoint()), w.size()) for w in groupings)
        for i, first in enumerate(rects):
            self.assertTrue(header.rect().contains(first), first)
            for second in rects[i + 1 :]:
                self.assertFalse(first.intersects(second), (first, second))
        header_bottom = header.mapTo(self.window, QPoint(0, header.height())).y()
        tabs_top = self.window.tabs.mapTo(self.window, QPoint()).y()
        self.assertLessEqual(header_bottom, tabs_top)
        return tuple(rect.top() for rect in rects)

    def test_connected_controls_fit_as_the_window_resizes(self):
        self.window.show_connection_result(
            ConnectionResult(
                True,
                "fixture",
                connected_url="https://long-demo-router-address.example.invalid",
                connection_type="keendns",
                model="Demo",
                clients=[],
                ports=[
                    dict(
                        physical_name="WAN" if i == 0 else f"LAN {i}",
                        role="WAN" if i == 0 else "LAN",
                        label=str(i),
                        interface_id=f"Port{i}",
                        enabled=True,
                        kind="ethernet",
                        connected=True,
                        speed_mbps=1000,
                    )
                    for i in range(5)
                ],
                internet_connections=[
                    dict(
                        name="WISP",
                        interface_id="WifiMaster0/WifiStation0",
                        enabled=False,
                        wireless_isp_settings_supported=True,
                    ),
                ],
                wifi_networks=[
                    dict(
                        name="Wi-Fi",
                        network_type="wifi",
                        enabled=True,
                        bands=["2.4 ГГц"],
                        interfaces=["WifiMaster0/AccessPoint0"],
                        mws_profile_id="wlan0",
                    ),
                ],
            )
        )
        for width, height in ((900, 600), (1093, 640), (1680, 900), (900, 600)):
            with self.subTest(width=width, height=height):
                self.window.resize(width, height)
                QTest.qWait(35)
                identity_y, mode_y, ports_y = self._assert_no_overlap()
                if width == 900:
                    self.assertLess(identity_y, mode_y)
                    self.assertLess(mode_y, ports_y)
                if width == 1680:
                    self.assertLess(abs(mode_y - ports_y), 20)
                for glyph in self.window.port_overview._glyphs.values():
                    self.assertEqual(glyph.visibleRegion().boundingRect(), glyph.rect())

        watch = QSignalSpy(self.window.rescue_mode_switch.mode_requested)
        mixed = self.window.rescue_mode_switch.mixed_button
        self.assertTrue(mixed.isEnabled())
        self.assertIs(self.window.childAt(mixed.mapTo(self.window, mixed.rect().center())), mixed)
        QTest.mouseClick(mixed, Qt.MouseButton.LeftButton)
        self.assertEqual(watch.count(), 1)
        self.assertEqual(watch.at(0), ["mixed"])

    def test_offline_overview_can_scroll_to_its_action_at_minimum_size(self):
        self._assert_no_overlap()
        overview = self.window.fleet_overview
        scrollbar = overview.verticalScrollBar()
        self.assertGreater(scrollbar.maximum(), 0)
        scrollbar.setValue(scrollbar.maximum())
        QTest.qWait(25)
        self.assertEqual(overview.action.visibleRegion().boundingRect(), overview.action.rect())
