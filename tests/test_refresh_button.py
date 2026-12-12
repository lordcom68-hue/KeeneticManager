from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRectF  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ui.widgets.refresh_button import (  # noqa: E402
    AddToolButton,
    RefreshToolButton,
)


class RefreshToolButtonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_glyph_uses_logical_button_coordinates(self) -> None:
        button = RefreshToolButton(glyph_size=20)
        button.setFixedSize(34, 34)

        self.assertEqual(button.glyph_size, 20)
        self.assertEqual(button.glyph_rect(), QRectF(7, 7, 20, 20))
        self.assertEqual(button.text(), "")

    def test_repainting_same_color_reuses_parsed_svg(self) -> None:
        button = RefreshToolButton()
        button.setFixedSize(34, 34)
        color = button.glyph_color()
        self.assertFalse(button.grab().isNull())
        renderer = button._renderers[color]
        self.assertTrue(renderer.isValid())
        self.assertFalse(button.grab().isNull())
        self.assertIs(button._renderers[color], renderer)
        self.assertEqual(len(button._renderers), 1)
        button.close()

    def test_add_glyph_size_is_dpi_independent(self) -> None:
        button = AddToolButton(glyph_size=18)
        button.setFixedSize(34, 34)

        self.assertEqual(button.glyph_size, 18)
        self.assertEqual(button.text(), "")


if __name__ == "__main__":
    unittest.main()
