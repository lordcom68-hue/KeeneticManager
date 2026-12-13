from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from PySide6.QtWidgets import (
    QDialog,
    QMessageBox,
)

from core.services.rescue_mode_service import (
    MIXED_MODE,
    MODE_TITLES,
    RESCUED_MODE,
    RESCUER_MODE,
    RescueModeContext,
    RescueModeOperation,
    RescueModeService,
)

from ui.controllers.monitoring_dashboard_presenter import compatibility_feature_state
from ui.dialogs.rescue_mode_preview import RescueModePreviewDialog

if TYPE_CHECKING:
    from core.connection_worker import RouterMonitor
    from ui.main_window import MainWindow


@dataclass(frozen=True, slots=True)
class _PreviewState:
    monitor: RouterMonitor = field(compare=False)
    context: RescueModeContext = field(compare=False)
    profile: dict[str, str]
    generation: int
    connection_type: str
    connected_url: str
    operations: tuple[RescueModeOperation, ...]
    unknown_states: bool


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
        self._preview_open = False

    def _preview_state(self, router_id: int, mode: str) -> _PreviewState | None:
        window = self.window
        if window._shutdown_in_progress or window.get_selected_router_id() != router_id:
            return None
        result = window.connection_results.get(router_id)
        monitor = window.router_monitors.get(router_id)
        profile = window.router_profiles_by_id.get(router_id)
        if (
            result is None
            or not result.success
            or window.last_monitor_results.get(router_id) is not result
            or monitor is None
            or profile is None
        ):
            return None
        generation = result.action_session_generation
        if generation is None or not monitor.has_action_session(generation):
            return None
        context = RescueModeService.inspect(result.internet_connections, result.wifi_networks)
        if compatibility_feature_state(result, "rescue_mode") == "unavailable":
            return None
        return _PreviewState(
            monitor=monitor,
            context=context,
            profile={
                key: str(profile.get(key) or "")
                for key in ("name", "local_ip", "keendns", "connection_mode", "username")
            },
            generation=generation,
            connection_type=str(result.connection_type or ""),
            connected_url=str(result.connected_url or ""),
            operations=RescueModeService.plan(mode, context),
            unknown_states=RescueModeService.has_unknown_state(context),
        )

    def _changed_preview(self) -> None:
        self.window.statusBar().showMessage(
            "Профиль, сессия или план изменились. Откройте предпросмотр снова.",
            8000,
        )

    def change_rescue_mode(self, mode: str) -> None:
        window = self.window
        router_id = window.get_selected_router_id()
        requested_mode = str(mode or "").strip().lower()
        if (
            window._shutdown_in_progress
            or router_id is None
            or requested_mode not in MODE_TITLES
            or self._preview_open
        ):
            return
        if router_id in window.pending_rescue_modes or router_id in window.pending_rescue_handoffs:
            window.statusBar().showMessage("Переключение режима уже выполняется.", 3000)
            return

        initial = self._preview_state(router_id, requested_mode)
        if initial is None:
            QMessageBox.warning(
                window,
                "Режим работы",
                "Нет подтверждённого состояния для смены режима. "
                "Проверьте подключение и обновите данные роутера.",
            )
            return

        if not initial.context.available:
            window.rescue_mode_switch.set_context(initial.context)
            QMessageBox.warning(window, "Режим работы", initial.context.message)
            return
        if initial.context.mode == requested_mode or not initial.operations:
            window.rescue_mode_switch.set_context(initial.context)
            window.statusBar().showMessage(initial.context.message, 3000)
            return

        dialog = RescueModePreviewDialog(
            parent=window,
            profile=initial.profile,
            mode=requested_mode,
            connection_type=initial.connection_type,
            connected_url=initial.connected_url,
            operations=initial.operations,
            unknown_states=initial.unknown_states,
        )
        self._preview_open = True
        try:
            answer = dialog.exec()
        finally:
            self._preview_open = False
            dialog.deleteLater()
        if answer != QDialog.DialogCode.Accepted:
            return

        # A modal dialog runs its own event loop. A monitor update, reconnect,
        # router switch or closing the window may have changed the scope.
        current = self._preview_state(router_id, requested_mode)
        if (
            current is None
            or current.monitor is not initial.monitor
            or current != initial
            or current.context.mode == requested_mode
            or router_id in window.pending_rescue_modes
            or router_id in window.pending_rescue_handoffs
        ):
            self._changed_preview()
            return

        window.pending_rescue_modes[router_id] = requested_mode
        window.rescue_mode_switch.set_busy(requested_mode)
        try:
            queued = current.monitor.request_rescue_mode(
                requested_mode,
                current.context.payload(),
                expected_session_generation=initial.generation,
            )
        except Exception as error:
            window.pending_rescue_modes.pop(router_id, None)
            window.rescue_mode_switch.set_context(current.context)
            QMessageBox.warning(
                window,
                "Переключение режима",
                f"Не удалось поставить команду в очередь: {error}",
            )
            return
        if not queued:
            window.pending_rescue_modes.pop(router_id, None)
            window.rescue_mode_switch.set_context(current.context)
            self._changed_preview()
            return

        window.statusBar().showMessage(f"Включение режима «{MODE_TITLES[requested_mode]}»...")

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
