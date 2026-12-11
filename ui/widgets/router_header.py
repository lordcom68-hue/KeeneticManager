from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ui.widgets.port_overview import PortOverview
from ui.widgets.rescue_mode_switch import RescueModeSwitch
from ui.widgets.router_address_links import RouterAddressLinks


class RouterHeader(QFrame):
    """Selected-router identity, access hints and physical link overview."""

    def __init__(self) -> None:
        super().__init__()
        header_card = self
        header_card.setObjectName("headerCard")
        header_card.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )

        # Высота остаётся неизменной до и после подключения.
        header_card.setFixedHeight(148)

        header_layout = QHBoxLayout(header_card)
        header_layout.setContentsMargins(
            14,
            8,
            14,
            8,
        )
        header_layout.setSpacing(12)
        header_layout.setSizeConstraint(QLayout.SizeConstraint.SetDefaultConstraint)

        header_text = QWidget()
        header_text.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )

        header_text_layout = QVBoxLayout(header_text)
        header_text_layout.setContentsMargins(
            0,
            0,
            0,
            0,
        )
        header_text_layout.setSpacing(2)
        header_text_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)

        self.router_title = QLabel("Выберите роутер")
        self.router_title.setTextFormat(Qt.TextFormat.PlainText)
        self.router_title.setObjectName("routerTitle")
        # A long user-defined router name must not enlarge the header's
        # minimum width and squeeze the rescue-mode controls out of reach.
        # QLabel keeps the complete text; the layout may clip it and the
        # tooltip below exposes the full value.
        self.router_title.setMinimumWidth(0)
        self.router_title.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Preferred,
        )

        self.status_label = QLabel("● Не подключён")
        self.status_label.setObjectName("statusLabel")

        self.router_address_links = RouterAddressLinks(header_text)

        self.connected_address_label = QLabel("Фактический адрес: —\nПодключение: —")
        self.connected_address_label.setWordWrap(False)

        # Постоянно резервируем место ровно под две строки.
        # Благодаря этому способ подключения не обрезается,
        # а высота панели не меняется после соединения.
        address_metrics = self.connected_address_label.fontMetrics()
        self.connected_address_label.setFixedHeight(address_metrics.lineSpacing() * 2 + 4)
        self.connected_address_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )

        header_text_layout.addWidget(self.router_title)
        header_text_layout.addWidget(self.status_label)
        header_text_layout.addWidget(self.router_address_links)
        header_text_layout.addWidget(self.connected_address_label)

        self.port_overview = PortOverview(header_card)

        self.rescue_mode_switch = RescueModeSwitch(header_card)

        header_layout.addWidget(
            header_text,
            1,
            Qt.AlignmentFlag.AlignVCenter,
        )
        header_layout.addWidget(
            self.rescue_mode_switch,
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        header_layout.addWidget(
            self.port_overview,
            0,
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
        )
