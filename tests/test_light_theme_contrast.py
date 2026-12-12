"""Check real Qt ink against its rendered surface, not just color-token spelling."""

from __future__ import annotations

import os
import unittest
from collections import Counter

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtGui import QColor, QPalette  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialog,
    QLabel,
    QStyleOptionViewItem,
    QVBoxLayout,
)

from core.services.rescue_mode_service import RescueModeContext  # noqa: E402
from ui.theme import apply_application_theme  # noqa: E402
from ui.web_style import set_adaptive_style  # noqa: E402
from ui.widgets.client_card import ClientCard  # noqa: E402
from ui.widgets.journal_tab import JournalTab  # noqa: E402
from ui.widgets.router_header import RouterHeader  # noqa: E402


def luminance(color: QColor) -> float:
    channels = (color.redF(), color.greenF(), color.blueF())
    linear = (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in channels)
    return sum(
        weight * value for weight, value in zip((0.2126, 0.7152, 0.0722), linear, strict=True)
    )


def contrast(a: QColor, b: QColor) -> float:
    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


class RenderedThemeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        previous = self.app.property("kmAppearance") or "night"
        self.addCleanup(apply_application_theme, self.app, previous)
        apply_application_theme(self.app, "web")

    def header(self):
        window = QDialog()
        layout = QVBoxLayout(window)
        header = RouterHeader()
        layout.addWidget(header)
        window.resize(1120, 210)
        window.show()
        self.addCleanup(window.close)
        return window, header

    def test_active_and_disabled_mode_text_on_its_actual_background(self):
        window, header = self.header()
        modes = header.rescue_mode_switch
        for mode, button in (
            ("rescuer", modes.rescuer_button),
            ("rescued", modes.rescued_button),
            ("mixed", modes.mixed_button),
            ("unavailable", modes.rescuer_button),
        ):
            with self.subTest(mode=mode):
                modes.set_context(RescueModeContext(mode, mode != "unavailable", "", [], []))
                self.app.processEvents()
                ink = button.palette().color(QPalette.ColorRole.ButtonText)
                point = button.mapTo(window, QPoint(13, button.height() // 2))
                surface = window.grab().toImage().pixelColor(point)
                self.assertGreaterEqual(contrast(ink, surface), 4.5)

    def test_painted_port_name_and_speed_survive_theme_round_trip(self):
        window, header = self.header()
        header.port_overview.set_ports(
            [
                {
                    "physical_name": "WAN",
                    "role": "WAN",
                    "interface_id": "test",
                    "kind": "ethernet",
                    "connected": True,
                    "enabled": True,
                    "speed_mbps": 1000,
                }
            ]
        )
        glyph = next(iter(header.port_overview._glyphs.values()))
        for mode in ("web", "night", "web"):
            apply_application_theme(self.app, mode)
            self.app.processEvents()
            source = window.grab().toImage()
            origin = glyph.mapTo(window, QPoint())
            for name, top, bottom in (("name", 39, 52), ("speed", 54, 67)):
                with self.subTest(mode=mode, item=name):
                    pixels = Counter(
                        source.pixelColor(origin.x() + x, origin.y() + y).name()
                        for y in range(top, bottom)
                        for x in range(3, 51)
                    )
                    surface = QColor(pixels.most_common(1)[0][0])
                    legible = sum(
                        n for ink, n in pixels.items() if contrast(QColor(ink), surface) >= 4.5
                    )
                    self.assertGreater(legible, 4, f"{name} appears blank")

    def test_client_badge_texts_stay_readable_on_their_tints(self):
        window = QDialog()
        layout = QVBoxLayout(window)
        badges = []
        for wired, band in ((True, ""), (False, "2.4"), (False, "5"), (False, "6")):
            text, css = ClientCard._badge_data(
                {"connection_kind": "wired" if wired else "wifi", "band": band}, wired
            )
            badge = QLabel(text)
            set_adaptive_style(badge, css)
            layout.addWidget(badge)
            badges.append(badge)
        window.show()
        self.addCleanup(window.close)
        self.app.processEvents()
        img = window.grab().toImage()
        for badge in badges:
            with self.subTest(text=badge.text()):
                point = badge.mapTo(window, QPoint(badge.width() - 5, badge.height() // 2))
                self.assertGreaterEqual(
                    contrast(
                        badge.palette().color(QPalette.ColorRole.WindowText), img.pixelColor(point)
                    ),
                    4.5,
                )

    def test_cached_journal_levels_and_selected_text_follow_the_current_palette(self):
        journal = JournalTab()
        self.addCleanup(journal.close)
        table = journal.table
        levels = ("info", "debug", "warning", "error")
        table.setRowCount(len(levels))
        for row, level in enumerate(levels):
            journal._populate_table_row(row, {"level": level})
        for mode in ("web", "night", "web"):
            apply_application_theme(self.app, mode)
            for row, level in enumerate(levels):
                with self.subTest(mode=mode, level=level):
                    option = QStyleOptionViewItem()
                    option.initFrom(table)
                    index = table.model().index(row, 1)
                    table.itemDelegate().initStyleOption(option, index)
                    foreground = option.palette.color(QPalette.ColorRole.Text)
                    if mode == "night":
                        self.assertEqual(foreground.name(), journal.LEVEL_COLORS[level])
                    else:
                        self.assertGreaterEqual(contrast(foreground, QColor("white")), 4.5)
            if mode == "web":
                palette = self.app.palette()
                self.assertGreaterEqual(
                    contrast(palette.highlight().color(), palette.highlightedText().color()), 4.5
                )
