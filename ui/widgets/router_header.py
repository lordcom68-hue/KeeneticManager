from __future__ import annotations

from PySide6.QtCore import QEvent, QTimer, Qt
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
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

    _IDENTITY_COLUMN_WIDTH = 320
    _WIDE_HEIGHT = 148

    def __init__(self) -> None:
        super().__init__()
        header_card = self
        header_card.setObjectName("headerCard")
        header_card.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )

        self._layout = QGridLayout(header_card)
        self._layout.setContentsMargins(14, 8, 14, 8)
        self._layout.setHorizontalSpacing(10)
        self._layout.setVerticalSpacing(8)
        self._layout.setColumnStretch(0, 1)
        self._layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)

        header_text = self._identity = QWidget()
        header_text.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Fixed,
        )

        header_text_layout = QVBoxLayout(header_text)
        header_text_layout.setContentsMargins(0, 0, 0, 0)
        header_text_layout.setSpacing(2)
        header_text_layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)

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
        self.connected_address_label.setTextFormat(Qt.TextFormat.PlainText)
        self.connected_address_label.setWordWrap(False)
        self.connected_address_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )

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

        self._arrangement = None
        self._reflow_timer = QTimer(self)
        self._reflow_timer.setSingleShot(True)
        self._reflow_timer.timeout.connect(self._arrange)
        self._arrange()

    def _arrange(self) -> None:
        layout = self._layout
        margins = layout.contentsMargins()
        inner_width = self.contentsRect().width() - margins.left() - margins.right()
        h_gap = layout.horizontalSpacing()
        mode_min = max(
            self.rescue_mode_switch.minimumWidth(),
            self.rescue_mode_switch.minimumSizeHint().width(),
        )
        controls_width = mode_min + self.port_overview.minimumWidth() + h_gap
        if inner_width >= controls_width + h_gap + self._IDENTITY_COLUMN_WIDTH:
            arrangement = "wide"
        elif inner_width >= controls_width:
            arrangement = "two_rows"
        else:
            arrangement = "stacked"

        if self._arrangement != arrangement:
            self._arrangement = arrangement
            self._place_sections(arrangement)

        text_height = self._identity.sizeHint().height()
        mode_height = self.rescue_mode_switch.sizeHint().height()
        ports_height = self.port_overview.height()
        v_gap = layout.verticalSpacing()
        if arrangement == "wide":
            content_height = max(text_height, mode_height, ports_height)
        elif arrangement == "two_rows":
            content_height = text_height + v_gap + max(mode_height, ports_height)
        else:
            content_height = text_height + mode_height + ports_height + 2 * v_gap

        # Keep empty port space reserved; updates do not shift the dashboard.
        frame = self.height() - self.contentsRect().height()
        height = max(self._WIDE_HEIGHT, content_height + margins.top() + margins.bottom() + frame)
        if height != self.minimumHeight():
            self.setFixedHeight(height)

    def _place_sections(self, arrangement: str) -> None:
        layout = self._layout
        for widget in (self._identity, self.rescue_mode_switch, self.port_overview):
            layout.removeWidget(widget)

        v_center = Qt.AlignmentFlag.AlignVCenter
        align_right = Qt.AlignmentFlag.AlignRight | v_center
        align_left = Qt.AlignmentFlag.AlignLeft | v_center
        if arrangement == "wide":
            layout.addWidget(self._identity, 0, 0, v_center)
            layout.addWidget(self.rescue_mode_switch, 0, 1, v_center)
            layout.addWidget(self.port_overview, 0, 2, align_right)
        elif arrangement == "two_rows":
            layout.addWidget(self._identity, 0, 0, 1, 3, v_center)
            layout.addWidget(self.rescue_mode_switch, 1, 0, align_left)
            layout.addWidget(self.port_overview, 1, 1, 1, 2, align_right)
        else:
            layout.addWidget(self._identity, 0, 0, 1, 3, v_center)
            layout.addWidget(self.rescue_mode_switch, 1, 0, 1, 3, align_left)
            layout.addWidget(self.port_overview, 2, 0, 1, 3, align_left)

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.LayoutRequest and hasattr(self, "_reflow_timer"):
            self._reflow_timer.start(0)
        return super().event(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            # Change the fixed height after the parent's layout pass. Doing
            # that inside resizeEvent can leave tabs at the old y position.
            self._reflow_timer.start(0)
