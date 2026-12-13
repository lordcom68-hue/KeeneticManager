from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout

from core.services.router_availability import AvailabilityRoute, AvailabilityView

ROUTE_LABELS = {"local": "Локально", "keendns": "KeenDNS"}


def _duration(seconds: int) -> str:
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days} д {hours} ч"
    if hours:
        return f"{hours} ч {minutes} мин"
    if minutes:
        return f"{minutes} мин {seconds} с"
    return f"{seconds} с"


class RouterAvailabilityPanel(QFrame):
    """A small, always-visible entry point for the selected saved router."""

    history_requested = Signal()
    check_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("fleetCard")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(4)
        self.status_label = QLabel()
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        self.route_label = QLabel()
        self.route_label.setTextFormat(Qt.TextFormat.PlainText)
        self.route_label.setWordWrap(True)
        self.route_label.setObjectName("mutedLabel")
        self.history_button = QPushButton("История доступности")
        self.history_button.setToolTip("Открыть историю ответов выбранного роутера")
        self.history_button.clicked.connect(self.history_requested.emit)
        self.check_button = QPushButton("Проверить доступность")
        self.check_button.setToolTip("Разовая проверка этого роутера без входа, даже на паузе")
        self.check_button.clicked.connect(self.check_requested.emit)
        layout.addWidget(self.status_label)
        layout.addWidget(self.route_label)
        layout.addWidget(self.check_button)
        layout.addWidget(self.history_button)
        self.render(None, None, has_target=False)

    def render(
        self,
        view: AvailabilityView | None,
        last_route: AvailabilityRoute | None,
        *,
        has_target: bool,
    ) -> None:
        if view is None:
            status = "Выберите роутер для просмотра истории"
        elif view.state == "paused":
            status = "Проверка приостановлена"
        elif not has_target:
            status = "Нет адреса для проверки доступности"
        elif view.state == "unknown":
            status = "Ожидаем первую проверку"
        elif view.state == "stale":
            status = "Данные устарели, ждём проверку"
        elif view.state == "online":
            status = "Роутер доступен с этого ПК"
        else:
            status = f"Нет ответа с этого ПК · {_duration(view.unavailable_seconds or 0)}"
        route = f"Последний ответ: {ROUTE_LABELS.get(last_route, '—')}"
        if self.status_label.text() != status:
            self.status_label.setText(status)
        if self.route_label.text() != route:
            self.route_label.setText(route)
        self.check_button.setEnabled(view is not None)
        self.history_button.setEnabled(view is not None)
