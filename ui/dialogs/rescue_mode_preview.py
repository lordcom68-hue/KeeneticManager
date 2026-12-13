from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.services.rescue_mode_service import MODE_TITLES, RescueModeOperation, RescueModeService
from core.services.router_endpoint import parse_endpoint


def _label(text: str) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


def _single_line(value: str) -> str:
    # Names come from the local profile and router and must not add fake lines.
    return " ".join("".join(c if c.isprintable() else " " for c in str(value)).split())


def _connection_route(connection_type: str) -> tuple[str, str]:
    route = connection_type.strip().lower()
    if route == "keendns":
        return "keendns", "KeenDNS"
    if route in {"локальная сеть", "local", "ip", "local ip", "direct", "direct ip"}:
        return "local", "локальная сеть"
    return "", "не определено"


def _risk_text(
    operations: tuple[RescueModeOperation, ...],
    *,
    connection_type: str,
    profile: dict[str, str],
) -> str:
    route, _title = _connection_route(connection_type)
    disabled_kinds = {step.kind for step in operations if not step.desired_enabled}
    if route == "local" and "wifi" in disabled_kinds:
        risk = "Связь может пропасть, если этот компьютер подключён к выключаемой сети Wi-Fi."
    elif route == "keendns" and "wisp" in disabled_kinds:
        risk = "Связь может пропасть, если доступ к KeenDNS идёт через отключаемый Wireless ISP."
    elif not route:
        risk = "Маршрут управления не определён. При смене режима связь может прерваться."
    else:
        risk = "При смене режима связь может кратковременно прерваться."

    if route:
        handoff = RescueModeService.planned_handoff(
            operations, connection_type=connection_type, router_profile=profile,
        )
        if handoff:
            target = {
                "local": "через локальный адрес",
                "keendns": "через KeenDNS",
                "auto": "по сохранённым адресам",
            }[handoff]
            risk += f" При переподключении приложение попробует войти {target}."

        alternate = "keendns" if route == "local" else "local"
        alternate_field = "keendns" if alternate == "keendns" else "local_ip"
        profile_mode = str(profile.get("connection_mode") or "auto").strip().lower()
        if disabled_kinds and (
            profile_mode not in {"auto", alternate}
            or not parse_endpoint(profile.get(alternate_field), remote=alternate == "keendns")
        ):
            risk += " Другой разрешённый адрес в профиле не настроен."

    return risk + " Восстановление доступа не гарантировано."


def _operation_line(index: int, step: RescueModeOperation) -> str:
    if step.kind == "wisp":
        kind = "Wireless ISP"
        identifiers = (step.reference_id,) if step.reference_id != step.title else ()
    else:
        kind = "Wi-Fi"
        identifiers = (
            *((step.ssid,) if step.ssid != step.title else ()),
            *step.bands,
            *((step.reference_id,) if step.reference_id else step.interfaces),
        )
    detail = ", ".join(filter(None, map(_single_line, identifiers)))
    label = _single_line(step.title) or kind
    before = {True: "включён", False: "выключен", None: "состояние неизвестно"}[
        step.original_enabled
    ]
    action = "включить" if step.desired_enabled else "выключить"
    return f"{index}. {kind}: {label}{f' ({detail})' if detail else ''} — {before} → {action}"


class RescueModePreviewDialog(QDialog):
    """Read-only preview with a default-safe confirmation."""

    def __init__(
        self,
        *,
        profile: dict[str, str],
        mode: str,
        connection_type: str,
        connected_url: str,
        operations: tuple[RescueModeOperation, ...],
        unknown_states: bool,
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Что изменится?")
        self.resize(620, 360)
        self.setMinimumSize(420, 300)
        layout = QVBoxLayout(self)

        route, route_title = _connection_route(connection_type)
        endpoint = parse_endpoint(connected_url, remote=(route == "keendns")) if route else None
        endpoint_text = f" ({endpoint.url})" if endpoint is not None else ""
        router = _single_line(profile["name"]) or "Без названия"
        layout.addWidget(_label(f"Роутер: {router}\nНовый режим: «{MODE_TITLES[mode]}»"))
        layout.addWidget(_label(f"Текущее подключение: {route_title}{endpoint_text}"))
        layout.addWidget(_label("Действия по последнему подтверждённому снимку:"))
        changes = QPlainTextEdit(self)
        changes.setObjectName("rescueModePreviewChanges")
        changes.setAccessibleName("Предстоящие изменения Wi-Fi и Wireless ISP")
        changes.setReadOnly(True)
        changes.setPlainText("\n".join(
            _operation_line(index, step) for index, step in enumerate(operations, 1)
        ))
        layout.addWidget(changes, 1)

        if unknown_states:
            layout.addWidget(_label(
                "В снимке неизвестно состояние некоторых сетей или подключений. "
                "Предпросмотр показывает только запланированные команды."
            ))
        warning = _label(_risk_text(operations, connection_type=connection_type, profile=profile))
        warning.setObjectName("rescueModePreviewRisk")
        layout.addWidget(warning)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Yes | QDialogButtonBox.StandardButton.No, parent=self,
        )
        yes = buttons.button(QDialogButtonBox.StandardButton.Yes)
        yes.setText("Да, переключить")
        yes.setAutoDefault(False)
        yes.clicked.connect(self.accept)
        no = buttons.button(QDialogButtonBox.StandardButton.No)
        no.setText("Нет")
        no.setDefault(True)
        no.clicked.connect(self.reject)
        layout.addWidget(buttons)
        no.setFocus(Qt.FocusReason.OtherFocusReason)
