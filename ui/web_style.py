"""Colour adapter shared by the native dark skin and the KeeneticOS-style light skin."""

from __future__ import annotations

import re

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor, QPalette
from PySide6.QtWidgets import QApplication, QStyledItemDelegate

# Paired design tokens. The source styles keep their historical night values;
# deriving the day stylesheet here also covers dynamically created device cards.
DAY = {
    "#0b1220": "#f0f2f4",
    "#0f172a": "#f0f2f4",
    "#101827": "#ffffff",
    "#111a29": "#ffffff",
    "#131d2b": "#ffffff",
    "#131e2f": "#f9fcfe",
    "#141d2a": "#edf1f4",
    "#151e2d": "#ffffff",
    "#1b2638": "#f4f7f9",
    "#1b2a3f": "#eef6fb",
    "#1d4ed8": "#006eab",
    "#1e293b": "#ffffff",
    "#223149": "#e6f2f8",
    "#25364e": "#d9effc",
    "#2563eb": "#007ab8",
    "#263b59": "#d9effc",
    "#283548": "#dce2e6",
    "#334155": "#cbd4da",
    "#475569": "#93a5b0",
    "#64748b": "#586975",
    "#94a3b8": "#556671",
    "#cbd5e1": "#364b59",
    "#dbeafe": "#124c69",
    "#e2e8f0": "#233d4c",
    "#f1f5f9": "#23323b",
    "#f8fafc": "#192d39",
    "#60a5fa": "#006b9d",
    "#3b82f6": "#007ab8",
    "#34d399": "#006d49",
    "#fbbf24": "#926000",
    "#fb7185": "#bd3945",
    "#a78bfa": "#7656ae",
    "#bfdbfe": "#006a9f",
    # Pale night text on the active mode and client badges needs dark ink by day.
    "#d1fae5": "#07583d",
    "#fef3c7": "#714900",
    "#6ee7b7": "#075e40",
    "#93c5fd": "#0b557b",
    "#c4b5fd": "#55418a",
    "#f9a8d4": "#852c61",
    "#fda4af": "#a72b39",
    "#fecdd3": "#95242f",
    "#050914": "#c5d0d8",
}
TOKEN = re.compile(r"#[a-fA-F0-9]{6}\b|rgba\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*([.\d]+)\s*\)")


def daytime(css: str) -> str:
    def remap(match):
        if match.group(1) is None:
            raw = match.group().lower()
            return DAY.get(raw, raw)
        value = "#" + "".join(f"{int(v):02x}" for v in match.groups()[:3])
        value = DAY.get(value, value)
        red, green, blue = (int(value[n : n + 2], 16) for n in (1, 3, 5))
        return f"rgba({red}, {green}, {blue}, {match.group(4)})"

    return TOKEN.sub(remap, css)


def web_mode() -> bool:
    app = QApplication.instance()
    return app is not None and app.property("kmAppearance") == "web"


def surface_color(night: str, *, light: str | None = None) -> QColor:
    """Resolve ink at paint time; custom painters bypass Qt stylesheets."""
    return QColor((light or DAY.get(night, night)) if web_mode() else night)


class SemanticItemDelegate(QStyledItemDelegate):
    """Keep cached model colors intact when a previously populated view changes theme."""

    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        if web_mode():
            brush = index.data(Qt.ItemDataRole.ForegroundRole)
            if isinstance(brush, QBrush) and brush.style() == Qt.BrushStyle.SolidPattern:
                night = brush.color().name()
                if night in DAY:
                    option.palette.setColor(QPalette.ColorRole.Text, QColor(DAY[night]))


def set_adaptive_style(widget, css: str) -> None:
    widget.setProperty("kmBaseStyle", css)
    stylesheet = daytime(css) if web_mode() else css
    if stylesheet != widget.styleSheet():
        widget.setStyleSheet(stylesheet)


WEB_OVERRIDES = """
QTabBar::tab:selected, QPushButton#journalCornerTab:checked {
    color: #006c9f; border-bottom: 3px solid #009cdd; background: #e8f5fc;
}
QListView::item:selected, QTreeView::item:selected, QTableView::item:selected,
QMenu::item:selected { color: #13394f; }
QComboBox QAbstractItemView { color: #23323b; selection-color: #13394f; }
QPushButton:hover:enabled, QToolButton:hover:enabled, QCheckBox:hover:enabled,
QRadioButton:hover:enabled { color: #005d89; }
QPushButton:default, QPushButton#primaryButton, QPushButton#primaryButton:hover,
QPushButton:pressed:enabled, QPushButton:checked { color: white; }
QWidget#fleetSidebar { background-color: white; border-right: 1px solid #d9e1e6; }
QFrame#workspaceTopbar { background: white; border-bottom: 1px solid #dce3e8; }
QToolButton#routerHeaderAction { color: #006eac; }
"""
