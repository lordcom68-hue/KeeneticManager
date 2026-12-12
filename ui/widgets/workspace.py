"""KeeneticOS-inspired navigation and offline inventory, backed only by real profiles."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)


SECTIONS = (
    "Системный монитор",
    "Интернет",
    "Мои сети и Wi-Fi",
    "Список клиентов",
    "Управление",
    "Системный журнал",
)


def _icon(index: int) -> QIcon:
    pix = QPixmap(48, 48)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(2, 2)
    pen = QPen(QColor("#008dcb"), 1.7)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    if index == 0:
        for x, y in ((3, 3), (13, 3), (3, 13), (13, 13)):
            p.drawRoundedRect(QRectF(x, y, 7, 7), 1, 1)
    elif index == 1:
        p.drawEllipse(QRectF(3, 3, 18, 18))
        p.drawEllipse(QRectF(8, 3, 8, 18))
        p.drawLine(4, 12, 20, 12)
    elif index == 2:
        for offset in (0, 4, 8):
            p.drawArc(
                QRectF(offset, 5 + offset, 24 - 2 * offset, 25 - 2 * offset), 40 * 16, 100 * 16
            )
        p.drawPoint(QPointF(12, 18))
    elif index == 3:
        p.drawRoundedRect(QRectF(2, 4, 15, 12), 1, 1)
        p.drawLine(9, 17, 9, 20)
        p.drawLine(4, 20, 14, 20)
        p.drawRoundedRect(QRectF(17, 10, 5, 11), 1, 1)
    elif index == 4:
        for y, x in ((5, 8), (12, 16), (19, 10)):
            p.drawLine(3, y, x - 2, y)
            p.drawLine(x + 2, y, 21, y)
            p.drawEllipse(QPointF(x, y), 2.2, 2.2)
    else:
        p.drawRoundedRect(QRectF(4, 3, 16, 18), 2, 2)
        for y in (7, 12, 17):
            p.drawLine(8, y, 16, y)
    p.end()
    pix.setDevicePixelRatio(2)
    return QIcon(pix)


def label(text, role):
    obj = QLabel(text)
    obj.setTextFormat(Qt.TextFormat.PlainText)
    obj.setObjectName(role)
    obj.setWordWrap(True)
    return obj


class Workspace(QWidget):
    appearance_requested = Signal()
    section_requested = Signal(int)

    def __init__(self, content, current_mode):
        super().__init__()
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        rail = QFrame()
        rail.setObjectName("navRail")
        rail.setFixedWidth(52)
        rail_layout = QVBoxLayout(rail)
        rail_layout.setContentsMargins(4, 8, 4, 8)
        rail_layout.setSpacing(4)
        self.group = QButtonGroup(self)
        for i, name in enumerate(SECTIONS):
            button = QToolButton()
            button.setObjectName("navItem")
            button.setIcon(_icon(i))
            button.setIconSize(QSize(21, 21))
            button.setCheckable(True)
            button.setAccessibleName(name)
            button.setToolTip(name)
            button.setFixedSize(44, 40)
            self.group.addButton(button, i)
            rail_layout.addWidget(button)
        self.group.idClicked.connect(self.section_requested)
        rail_layout.addStretch()

        column = QVBoxLayout()
        column.setSpacing(0)
        top = QFrame()
        top.setObjectName("workspaceTopbar")
        bar = QHBoxLayout(top)
        bar.setContentsMargins(18, 7, 16, 7)
        bar.setSpacing(12)
        bar.addWidget(label("Keenetic Manager", "workspaceBrand"))
        bar.addWidget(label("/", "workspaceSection"))
        self.section = label(SECTIONS[0], "workspaceSection")
        bar.addWidget(self.section)
        bar.addStretch()
        self.appearance = QPushButton()
        self.appearance.clicked.connect(self.appearance_requested)
        self.appearance.setToolTip("Переключить светлую и тёмную тему")
        bar.addWidget(self.appearance)
        self.update_mode(current_mode)
        column.addWidget(top)
        column.addWidget(content, 1)
        root.addWidget(rail)
        root.addLayout(column, 1)
        self.set_section(0)

    def set_section(self, index):
        if 0 <= index < len(SECTIONS):
            self.group.button(index).setChecked(True)
            self.section.setText(SECTIONS[index])

    def update_mode(self, mode):
        self.appearance.setText("Тёмная тема" if mode == "web" else "Светлая тема")


class FleetOverview(QScrollArea):
    add_requested = Signal()
    connect_requested = Signal()

    def __init__(self):
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        layout.addWidget(label("СИСТЕМНЫЙ МОНИТОР", "workspaceKicker"))
        self.heading = label("", "fleetHeading")
        self.hint = label("", "fleetHint")
        layout.addWidget(self.heading)
        layout.addWidget(self.hint)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        self.values = []
        for col, (title, help_text) in enumerate(
            (
                ("СОХРАНЕНО", "Профили на этом компьютере"),
                ("В СЕТИ", "Доступны с этого компьютера"),
                ("НЕДОСТУПНО", "Нет подтверждённого ответа"),
            )
        ):
            card = QFrame()
            card.setObjectName("fleetCard")
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(13, 12, 13, 13)
            card_layout.addWidget(label(title, "fleetCardTitle"))
            value = label("0", "fleetCardNumber")
            self.values.append(value)
            card_layout.addWidget(value)
            card_layout.addWidget(label(help_text, "fleetCardText"))
            grid.addWidget(card, 0, col)
            grid.setColumnStretch(col, 1)
        layout.addLayout(grid)
        panel = QFrame()
        panel.setObjectName("fleetCard")
        box = QVBoxLayout(panel)
        box.setContentsMargins(16, 14, 16, 14)
        self.title = label("", "fleetCardTitle")
        self.description = label("", "fleetCardText")
        box.addWidget(self.title)
        box.addWidget(self.description)
        self.action = QPushButton()
        self.action.setObjectName("primaryButton")
        self.action.clicked.connect(self._activate)
        box.addWidget(self.action, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(panel)
        layout.addStretch()
        self.setWidget(content)
        self.update_state([], None, {}, True, "", False)

    def _activate(self):
        (self.connect_requested if self._selected else self.add_requested).emit()

    def update_state(self, routers, selected, states, checking, session_state, filtered):
        self._selected = selected is not None
        online = sum(states.get(int(r["id"])) is True for r in routers)
        offline = sum(states.get(int(r["id"])) is False for r in routers)
        for widget, n in zip(self.values, (len(routers), online, offline), strict=True):
            widget.setText(str(n) if widget is self.values[0] or checking else "—")
        self.heading.setText("Мои роутеры")
        self.hint.setText(
            "Доступность проверяется без входа в роутер."
            if checking
            else "Проверка доступности приостановлена."
        )
        if selected:
            mode = {"local": "Локальная сеть", "keendns": "KeenDNS"}.get(
                selected.get("connection_mode"), "Автоматически: локальная сеть, затем KeenDNS"
            )
            self.title.setText("ДАННЫЕ УСТРОЙСТВА")
            self.description.setText(f"Профиль: {selected['name']}\nСпособ входа: {mode}")
            self.action.setText("Подключиться")
            self.action.setEnabled(session_state in ("", "disconnected"))
        else:
            self.title.setText("ПЕРВОЕ ПОДКЛЮЧЕНИЕ" if not routers else "ВЫБОР УСТРОЙСТВА")
            self.description.setText(
                "Укажите локальный IP или адрес KeenDNS. "
                "Пароль хранится отдельно от списка роутеров."
                if not routers
                else (
                    "Нет совпадений. Измените запрос в списке слева."
                    if filtered
                    else "Выберите сохранённый роутер в списке слева."
                )
            )
            self.action.setText("Добавить роутер")
            self.action.setEnabled(True)


class DashboardGrid(QWidget):
    """At laptop widths stack cards; at desktop widths use a two-column dashboard."""

    def configure_cards(self, device, internet, wifi, ports):
        self.cards = device, internet, wifi, ports
        self.wide = None
        self.reflow(self.width())

    def reflow(self, width):
        wide = width >= 930
        if getattr(self, "wide", None) == wide or not hasattr(self, "cards"):
            return
        self.wide = wide
        for card in self.cards:
            self.layout().removeWidget(card)
        for card, (r, c, span) in zip(
            self.cards,
            ((0, 0, 2), (1, 0, 1), (1, 1, 1), (2, 0, 2))
            if wide
            else ((0, 0, 2), (1, 0, 2), (2, 0, 2), (3, 0, 2)),
            strict=True,
        ):
            self.layout().addWidget(card, r, c, 1, span)
        self.layout().setColumnStretch(0, 1)
        self.layout().setColumnStretch(1, 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.reflow(event.size().width())
