"""Exercise rendered router links, which can cache an obsolete QTextDocument color."""

from __future__ import annotations

import os
import unittest
from collections import Counter

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ui.theme import apply_application_theme  # noqa: E402
from ui.widgets.router_header import RouterHeader  # noqa: E402


def contrast(a: QColor, b: QColor) -> float:
    def luminance(c):
        linear = (
            v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
            for v in (c.redF(), c.greenF(), c.blueF())
        )
        return sum(w * v for w, v in zip((0.2126, 0.7152, 0.0722), linear, strict=True))

    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


class RouterAddressRenderedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        previous = self.app.property("kmAppearance") or "night"
        self.addCleanup(apply_application_theme, self.app, previous)

    def header(self, mode):
        apply_application_theme(self.app, mode)
        header = RouterHeader()
        header.resize(1300, header.height())
        header.router_address_links.set_addresses(
            local_ip="192.0.2.77:8080",
            keendns="demo.example.invalid",
        )
        header.show()
        self.addCleanup(header.close)
        return header

    def assert_readable_address(self, header, link, text):
        self.app.processEvents()
        image = header.grab().toImage()
        scale = image.devicePixelRatio()
        at = link.mapTo(header, QPoint())
        font = link.fontMetrics()
        start = at.x() + font.horizontalAdvance(link.caption + ": ") + 3
        end = min(
            at.x() + link.width() - 3,
            at.x() + font.horizontalAdvance(f"{link.caption}: {text}") - 1,
        )
        pixels = Counter(
            image.pixelColor(x, y).name()
            for x in range(round(start * scale), round(end * scale))
            for y in range(round(at.y() * scale), round((at.y() + link.height()) * scale))
        )
        surface = QColor(pixels.most_common(1)[0][0])
        readable = sum(n for color, n in pixels.items() if contrast(QColor(color), surface) >= 4.5)
        self.assertGreater(readable, 5, f"{link.caption} on {surface.name()} has faint text")

    def test_both_links_are_readable_when_opened_in_each_theme_and_after_switching(self):
        for first, other in (("web", "night"), ("night", "web")):
            header = self.header(first)
            for mode in (first, other, first):
                apply_application_theme(self.app, mode)
                links = header.router_address_links
                for link in (links.local_ip_link, links.keendns_link):
                    with self.subTest(started=first, current=mode, link=link.caption):
                        self.assert_readable_address(header, link, link.address)
            header.close()

    def test_unopenable_address_keeps_readable_plain_text(self):
        header = self.header("web")
        link = header.router_address_links.keendns_link
        raw = "demo.example.invalid/non-admin-path"
        link.set_address(raw)
        self.assertFalse(link.can_open)
        for mode in ("web", "night", "web"):
            with self.subTest(mode=mode):
                apply_application_theme(self.app, mode)
                self.assert_readable_address(header, link, raw)

    def test_selection_clipboard_and_click_still_work_after_switching(self):
        header = self.header("web")
        link = header.router_address_links.local_ip_link
        opened = []
        link._url_opener = lambda url: opened.append(url.toString()) or True
        link.setFocus()
        link.setSelection(len(link.caption + ": "), len(link.address))
        self.assertEqual(link.selectedText(), link.address)

        for mode in ("night", "web"):
            with self.subTest(mode=mode):
                apply_application_theme(self.app, mode)
                self.app.processEvents()
                self.assertEqual(link.selectedText(), link.address)
                QTest.keyClick(link, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
                self.assertEqual(self.app.clipboard().text(), link.address)

        link.setSelection(0, 0)
        x = link.fontMetrics().horizontalAdvance(link.caption + ": ") + 11
        QTest.mouseClick(link, Qt.MouseButton.LeftButton, pos=QPoint(x, link.height() // 2))
        self.assertEqual(opened, ["http://192.0.2.77:8080"])
