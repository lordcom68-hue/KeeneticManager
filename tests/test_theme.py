import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QPalette  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QMainWindow  # noqa: E402

from ui.theme import (  # noqa: E402
    APPLICATION_STYLESHEET,
    COLORS,
    apply_application_theme,
)
from ui.widgets.status_badge import StatusBadge  # noqa: E402


class ApplicationThemeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        apply_application_theme(cls.app)

    def test_palette_uses_project_colors(self) -> None:
        palette = self.app.palette()

        self.assertEqual(
            palette.color(QPalette.ColorRole.Window).name(),
            COLORS["window"],
        )
        self.assertEqual(
            palette.color(QPalette.ColorRole.Text).name(),
            COLORS["text"],
        )
        self.assertEqual(
            palette.color(QPalette.ColorRole.Link).name(),
            COLORS["accent"],
        )

    def test_global_styles_cover_core_control_families(self) -> None:
        for selector in (
            "QPushButton",
            "QLineEdit",
            "QTabWidget::pane",
            "QScrollBar:vertical",
            "QTableWidget",
            "QMenu",
            "QStatusBar",
            "QPushButton#dangerButton",
        ):
            self.assertIn(selector, APPLICATION_STYLESHEET)

    def test_switching_does_not_replace_the_qt_style_or_reapply_the_same_mode(self) -> None:
        apply_application_theme(self.app, "night")
        self.addCleanup(apply_application_theme, self.app, "night")
        with (
            patch.object(self.app, "setStyle", wraps=self.app.setStyle) as set_style,
            patch.object(self.app, "setFont", wraps=self.app.setFont) as set_font,
            patch.object(self.app, "setStyleSheet", wraps=self.app.setStyleSheet) as set_stylesheet,
        ):
            for mode in ("web", "web", "night"):
                apply_application_theme(self.app, mode)

        set_style.assert_not_called()
        set_font.assert_not_called()
        self.assertEqual(set_stylesheet.call_count, 2)

    def test_workspace_specific_style_does_not_leak_to_independent_dialogs(self) -> None:
        workspace = QMainWindow()
        workspace.setObjectName("routerWorkspaceWindow")
        inside = QLabel("Router")
        inside.setObjectName("routerTitle")
        workspace.setCentralWidget(inside)
        dialog = QDialog()
        outside = QLabel("Dialog", dialog)
        outside.setObjectName("routerTitle")
        try:
            workspace.show()
            dialog.show()
            for mode in ("web", "night"):
                apply_application_theme(self.app, mode)
                self.assertEqual(inside.font().pixelSize(), 26)
                self.assertNotEqual(outside.font().pixelSize(), 26)
        finally:
            dialog.close()
            workspace.close()

    def test_status_badge_uses_semantic_flat_colors(self) -> None:
        badge = StatusBadge("Подключено", "connected")
        self.assertIn("#34d399", badge.dot.styleSheet())

        badge.set_state("warning")
        self.assertIn("#fbbf24", badge.dot.styleSheet())

        badge.set_state("disconnected")
        self.assertIn("#fb7185", badge.dot.styleSheet())

        badge.set_state("unknown")
        self.assertIn("#64748b", badge.dot.styleSheet())


if __name__ == "__main__":
    unittest.main()
