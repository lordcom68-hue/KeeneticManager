from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtWidgets import (
    QMessageBox,
)

from core.services.rescue_mode_service import (
    MIXED_MODE,
    RESCUED_MODE,
    RESCUER_MODE,
    RescueModeService,
)

if TYPE_CHECKING:
    from ui.main_window import MainWindow


def rescue_mode_action_completed(
    window: MainWindow,
    router_id: int,
    mode: str,
    success: bool,
    message: str,
    details: object,
) -> None:
    requested_mode = str(mode or "").strip().lower()
    pending_mode = window.pending_rescue_modes.get(int(router_id))
    if requested_mode not in {
        RESCUER_MODE,
        RESCUED_MODE,
        MIXED_MODE,
    }:
        requested_mode = str(pending_mode or "")

    handoff_pending = bool(success and isinstance(details, dict) and details.get("handoff_pending"))
    if router_id != window.get_selected_router_id():
        if handoff_pending:
            window.pending_rescue_handoffs.add(int(router_id))
        else:
            window.pending_rescue_handoffs.discard(int(router_id))
            window.pending_rescue_modes.pop(int(router_id), None)
        return

    if handoff_pending:
        window.pending_rescue_handoffs.add(int(router_id))
        window.rescue_mode_switch.set_busy(requested_mode, confirming=True)
        window.set_router_monitor_ui_state("handoff")
        window.status_label.setText("● Переподключение")
        window.statusBar().showMessage(message)
        return

    window.pending_rescue_handoffs.discard(int(router_id))
    window.pending_rescue_modes.pop(int(router_id), None)

    result = window.connection_results.get(router_id)
    context = (
        RescueModeService.inspect(
            getattr(result, "internet_connections", None),
            getattr(result, "wifi_networks", None),
        )
        if result is not None
        else None
    )

    if success:
        if context is not None:
            window.rescue_mode_switch.set_context(
                RescueModeService.with_confirmed_mode(
                    context,
                    requested_mode,
                )
            )
        else:
            window.rescue_mode_switch.clear()
        window.statusBar().showMessage(
            message,
            5000,
        )
        return

    # До поступления немедленного свежего снимка возвращаем
    # переключатель к последнему подтверждённому состоянию.
    if context is not None:
        window.rescue_mode_switch.set_context(context)
    else:
        window.rescue_mode_switch.clear()

    QMessageBox.warning(
        window,
        "Переключение режима",
        message,
    )


class RouterRescueModeController:
    """Present rescue-mode transitions and the resulting management handoff."""

    def __init__(self, window: MainWindow) -> None:
        self.window = window

    def change_rescue_mode(
        self,
        mode: str,
    ) -> None:
        window = self.window
        router_id = window.get_selected_router_id()
        if router_id is None:
            return

        result = window.connection_results.get(router_id)
        monitor = window.router_monitors.get(router_id)
        if result is None or not getattr(result, "success", False) or monitor is None:
            QMessageBox.warning(
                window,
                "Режим работы",
                "Сначала подключитесь к роутеру.",
            )
            return

        context = RescueModeService.inspect(
            getattr(result, "internet_connections", None),
            getattr(result, "wifi_networks", None),
        )
        if not context.available:
            window.rescue_mode_switch.set_context(context)
            QMessageBox.warning(
                window,
                "Режим работы",
                context.message,
            )
            return

        requested_mode = str(mode or "").strip().lower()
        if requested_mode not in {
            RESCUER_MODE,
            RESCUED_MODE,
            MIXED_MODE,
        }:
            return

        if router_id in window.pending_rescue_modes:
            window.statusBar().showMessage(
                "Переключение режима уже выполняется.",
                3000,
            )
            return

        if context.mode == requested_mode:
            window.rescue_mode_switch.set_context(context)
            window.statusBar().showMessage(
                context.message,
                3000,
            )
            return

        window.pending_rescue_modes[router_id] = requested_mode
        window.rescue_mode_switch.set_busy(requested_mode)
        try:
            monitor.request_rescue_mode(
                requested_mode,
                context.payload(),
            )
        except Exception as error:
            window.pending_rescue_modes.pop(router_id, None)
            window.rescue_mode_switch.set_context(context)
            QMessageBox.warning(
                window,
                "Переключение режима",
                f"Не удалось поставить команду в очередь: {error}",
            )
            return
        title = {
            RESCUER_MODE: "Спасатель",
            RESCUED_MODE: "Спасаемый",
            MIXED_MODE: "Смешанный",
        }[requested_mode]
        window.statusBar().showMessage(f"Включение режима «{title}»...")

    def resolve_pending_rescue_mode(
        self,
        router_id: int,
        result: object,
    ) -> None:
        window = self.window
        normalized_router_id = int(router_id)
        if normalized_router_id not in window.pending_rescue_handoffs:
            return
        window.pending_rescue_handoffs.discard(normalized_router_id)
        requested_mode = window.pending_rescue_modes.pop(
            normalized_router_id,
            None,
        )
        if requested_mode is None or router_id != window.get_selected_router_id():
            return
        context = RescueModeService.inspect(
            getattr(result, "internet_connections", None),
            getattr(result, "wifi_networks", None),
        )
        window.rescue_mode_switch.set_context(context)
        if context.mode == requested_mode:
            window.statusBar().showMessage(
                "Переподключение выполнено, выбранный режим подтверждён.",
                5000,
            )
        else:
            window.statusBar().showMessage(
                "Связь восстановлена, но состояние режима требует проверки.",
                8000,
            )

    def cancel_pending_rescue_mode(self, router_id: int) -> None:
        window = self.window
        window.pending_rescue_handoffs.discard(int(router_id))
        pending = window.pending_rescue_modes.pop(int(router_id), None)
        if pending is not None and router_id == window.get_selected_router_id():
            window.statusBar().showMessage(
                "Не удалось подтвердить режим после переподключения.",
                8000,
            )
