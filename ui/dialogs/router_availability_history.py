from __future__ import annotations

from datetime import datetime, timezone

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from core.services.router_availability import AvailabilityObservation
from core.services.router_availability_store import HISTORY_LIMIT
from ui.widgets.router_availability_panel import ROUTE_LABELS


def _local_time(utc_epoch_ms: int) -> str:
    try:
        return (
            datetime.fromtimestamp(utc_epoch_ms / 1000, timezone.utc)
            .astimezone()
            .strftime("%d.%m.%Y %H:%M:%S")
        )
    except (ValueError, OverflowError, OSError):
        return "—"


def _event_text(event: AvailabilityObservation) -> str:
    if event.kind == "route":
        return "Сменился маршрут ответа"
    state = "получен ответ" if event.online else "ответа нет"
    if event.kind == "initial":
        return f"Первая проверка: {state}"
    return "Роутер снова доступен" if event.online else "Роутер недоступен с этого ПК"


class RouterAvailabilityHistoryDialog(QDialog):
    def __init__(self, router_name: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("История доступности")
        self.resize(650, 390)
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        title = QLabel()
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setText(f"Профиль: {router_name}")
        title.setWordWrap(True)
        layout.addWidget(title)
        note = QLabel(
            "Результаты фоновых проверок с этого компьютера, без входа в роутер. "
            f"Хранятся до {HISTORY_LIMIT} записей. Время местное. "
            "На паузе и при закрытой программе проверок нет."
        )
        note.setWordWrap(True)
        layout.addWidget(note)

        self.empty_label = QLabel()
        self.empty_label.setWordWrap(True)
        layout.addWidget(self.empty_label)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(
            ["Когда проверили", "Наблюдение", "Последний маршрут ответа"]
        )
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.table, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("Закрыть")
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def set_events(
        self, events: list[AvailabilityObservation], *, unavailable: bool = False
    ) -> None:
        self.table.clearContents()
        self.table.setRowCount(len(events))
        for row, event in enumerate(events):
            for column, text in enumerate(
                (
                    _local_time(event.observed_at_ms),
                    _event_text(event),
                    ROUTE_LABELS.get(event.route, "—"),
                )
            ):
                self.table.setItem(row, column, QTableWidgetItem(text))
        self.empty_label.setText(
            "Историю не удалось прочитать. Закройте окно и попробуйте снова."
            if unavailable
            else "Пока нет сохранённых проверок для этого профиля."
        )
        self.empty_label.setVisible(not events or unavailable)
