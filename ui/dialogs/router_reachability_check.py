from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QLabel, QVBoxLayout

from core.router_status_worker import ManualRouterCheck
from core.services.router_probe import RouterProbeResult
from ui.widgets.router_availability_panel import ROUTE_LABELS


SKIPPED_TEXT = {
    "disabled": "Пропущено: маршрут запрещён выбранным режимом.",
    "not_configured": "Пропущено: адрес не задан.",
    "invalid_address": "Пропущено: адрес некорректен.",
}

OUTCOME_TEXT = {
    "confirmed": "Получен ответ Keenetic",
    "unconfirmed": "Ответ получен, но Keenetic не подтверждён",
    "timeout": "Истекло время ожидания",
    "dns_error": "Домен не разрешился через DNS",
    "tls_error": "Не удалось установить защищённое соединение TLS",
    "connection_refused": "Соединение отклонено",
    "network_error": "Сетевая ошибка при запросе",
    "redirect": "Сервер перенаправляет запрос. Проверьте сохранённый адрес",
    "http_error": "Сервер вернул ошибку",
    "internal_error": "Не удалось завершить проверку",
}


def result_text(result: RouterProbeResult) -> str:
    value = OUTCOME_TEXT[result.outcome]
    if result.outcome == "http_error" and result.http_status is not None:
        value += f" HTTP {result.http_status}"
    if result.elapsed_ms is not None:
        value += f" · {result.elapsed_ms} мс"
    return value


class RouterReachabilityCheckDialog(QDialog):
    """Transient report; it neither signs in nor updates background status."""

    def __init__(self, router_name: str, plan: ManualRouterCheck, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Проверка доступности")
        self.resize(470, 200)
        self.setMinimumWidth(380)
        self.results: dict[str, QLabel] = {}
        self.pending = {item.route for item in plan.routes if item.endpoint is not None}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)
        title = self._label(f"Профиль: {router_name}")
        title.setObjectName("dialogTitle")
        layout.addWidget(title)
        note = self._label(
            "Проверка с этого компьютера, без входа в роутер и записи в историю. "
            "Ответ не означает, что у роутера есть доступ в Интернет."
        )
        note.setObjectName("mutedLabel")
        layout.addWidget(note)
        routes = QFormLayout()
        routes.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        for item in plan.routes:
            label = self._label(SKIPPED_TEXT.get(item.skipped, "Проверяется…"))
            self.results[item.route] = label
            routes.addRow(f"{ROUTE_LABELS[item.route]}:", label)
        layout.addLayout(routes)
        layout.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("Закрыть")
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @staticmethod
    def _label(text: str) -> QLabel:
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setWordWrap(True)
        return label

    def set_result(self, route: str, result: RouterProbeResult) -> None:
        if route in self.pending:
            self.pending.remove(route)
            self.results[route].setText(result_text(result))
