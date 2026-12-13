from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtWidgets import (
    QMessageBox,
)

from core.connection_worker import RouterMonitor
from core.debug_log import write_priority_debug
from core.services.runtime_paths import (
    LOGS_DIR,
)
from ui.message_boxes import ask_yes_no

if TYPE_CHECKING:
    from ui.main_window import MainWindow


def _priority_trace(
    router_id: int | None,
    message: str,
) -> None:
    router_suffix = str(router_id) if router_id is not None else "unknown"
    write_priority_debug(
        LOGS_DIR / f"priority_debug_router_{router_suffix}.log",
        f"router_id={router_suffix} | {message}",
    )


class RouterInterfaceActionsController:
    """Coordinate interface and Internet actions, setup previews and operation results."""

    def __init__(self, window: MainWindow) -> None:
        self.window = window

    def change_network_interfaces_state(
        self,
        network_or_interfaces: object,
        display_name: str,
        enabled: bool,
    ) -> None:
        window = self.window
        router_id = window.get_selected_router_id()

        if router_id is None:
            return

        monitor = window.router_monitors.get(router_id)

        if monitor is None:
            QMessageBox.warning(
                window,
                "Роутер не подключён",
                "Сначала подключитесь к роутеру.",
            )
            return

        if isinstance(network_or_interfaces, dict):
            network = dict(network_or_interfaces)
            interfaces = window._wifi_network_interfaces(network)
            profile_id = str(network.get("mws_profile_id") or "").strip()
            legacy_managed = bool(network.get("legacy_managed", False))
            if not profile_id and not legacy_managed:
                QMessageBox.warning(
                    window,
                    "Профиль MWS не найден",
                    (
                        "Роутер не передал логический профиль этой "
                        "Wi-Fi сети. Управление остановлено, чтобы "
                        "ползунок Keenetic и точки доступа не разошлись."
                    ),
                )
                return

            if legacy_managed and not interfaces:
                QMessageBox.warning(
                    window,
                    "Диапазон не назначен",
                    "Сначала назначьте сети диапазон через кнопку «Изменить».",
                )
                return

            action = "включить" if enabled else "выключить"
            details = (
                f"Профиль Keenetic: {profile_id}" if profile_id else "Legacy-режим KeeneticOS 4"
            ) + (f"\nТочки доступа: {', '.join(interfaces)}" if interfaces else "")
            answer = ask_yes_no(
                window,
                "Включить сеть" if enabled else "Выключить сеть",
                (f"{action.capitalize()} «{display_name}»?\n\n" + details),
            )
            if answer != QMessageBox.StandardButton.Yes:
                return

            monitor.request_set_wifi_network_enabled(
                network,
                enabled,
            )
            window.statusBar().showMessage(f"Команда MWS отправлена: {action} «{display_name}»")
            return

        if isinstance(network_or_interfaces, str):
            interfaces = [network_or_interfaces]
        elif isinstance(network_or_interfaces, (list, tuple, set)):
            interfaces = [str(item).strip() for item in network_or_interfaces if str(item).strip()]
        else:
            interfaces = []

        if not interfaces:
            QMessageBox.warning(
                window,
                "Интерфейс не определён",
                "Роутер не передал интерфейс для управления.",
            )
            return

        if router_id in window.pending_interface_batches:
            window.statusBar().showMessage(
                "Предыдущее переключение интерфейса ещё выполняется.",
                3000,
            )
            return

        action = "включить" if enabled else "выключить"
        answer = ask_yes_no(
            window,
            "Включить интерфейс" if enabled else "Выключить интерфейс",
            (
                f"{action.capitalize()} «{display_name}»?\n\n"
                f"Интерфейсы: {', '.join(interfaces)}"
                + (
                    "\n\nПриложение проверит административное состояние "
                    "и отменит изменение при неподтверждённом результате. "
                    "Порт, через который открыто управление роутером, "
                    "выключить нельзя."
                    if not enabled
                    else ""
                )
            ),
        )

        if answer != QMessageBox.StandardButton.Yes:
            return

        unique_interfaces = list(dict.fromkeys(interfaces))
        window.pending_interface_batches[router_id] = {
            "remaining": set(unique_interfaces),
            "interfaces": list(unique_interfaces),
            "successes": [],
            "errors": [],
            "display_name": display_name,
            "enabled": enabled,
        }
        if hasattr(window, "clients_tab"):
            window.clients_tab.set_port_action_pending(
                unique_interfaces,
                True,
            )

        for interface_id in unique_interfaces:
            monitor.request_interface_state(
                interface_id=interface_id,
                enabled=enabled,
            )

        window.statusBar().showMessage(f"Команда отправлена: {action} «{display_name}»")

    def change_connection_interface_state(
        self,
        interface_id: str,
        interface_name: str,
        enabled: bool,
    ) -> None:
        window = self.window
        router_id = window.get_selected_router_id()

        if router_id is None:
            return

        monitor = window.router_monitors.get(router_id)

        if monitor is None:
            QMessageBox.warning(
                window,
                "Роутер не подключён",
                "Сначала подключитесь к роутеру.",
            )
            return

        action_text = "включить" if enabled else "выключить"
        title_text = "Включить подключение" if enabled else "Выключить подключение"

        warning_text = (
            f"Включить интерфейс «{interface_name}»?"
            if enabled
            else (
                f"Выключить интерфейс "
                f"«{interface_name}»?\n\n"
                "Интернет или VPN через него "
                "перестанет работать."
            )
        )

        message_box = QMessageBox(window)
        message_box.setWindowTitle(title_text)
        message_box.setText(warning_text)
        message_box.setIcon(QMessageBox.Icon.Question)
        message_box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        message_box.setDefaultButton(QMessageBox.StandardButton.No)

        yes_button = message_box.button(QMessageBox.StandardButton.Yes)
        no_button = message_box.button(QMessageBox.StandardButton.No)

        if yes_button is not None:
            yes_button.setText("Да")

        if no_button is not None:
            no_button.setText("Нет")

        answer = message_box.exec()

        if answer != QMessageBox.StandardButton.Yes:
            return

        monitor.request_interface_state(
            interface_id=interface_id,
            enabled=enabled,
        )

        window.statusBar().showMessage(f"Попытка {action_text} «{interface_name}»...")

    def update_active_cable_dialog(
        self,
        router_id: int,
        result: object,
    ) -> None:
        window = self.window
        dialog = window.active_cable_dialogs.get(int(router_id))

        if dialog is None:
            return

        cable_options = window.cable_creation_options_from_result(result)
        ports = cable_options.get("ports")

        if not isinstance(ports, list):
            ports = []

        try:
            priority_count = int(
                cable_options.get(
                    "existing_priority_count",
                    len(
                        getattr(
                            result,
                            "internet_connections",
                            None,
                        )
                        or []
                    ),
                )
            )
        except (TypeError, ValueError):
            priority_count = 0

        dialog.update_available_ports(
            ports,
            existing_priority_count=priority_count,
        )

    def update_active_wireless_isp_dialog(
        self,
        router_id: int,
        result: object,
    ) -> None:
        window = self.window
        dialog = window.active_wireless_isp_dialogs.get(int(router_id))

        if dialog is None:
            return

        options = window.wireless_isp_creation_options_from_result(result)
        bands = options.get("bands")

        if not isinstance(bands, list):
            bands = []

        try:
            priority_count = int(
                options.get(
                    "existing_priority_count",
                    len(
                        getattr(
                            result,
                            "internet_connections",
                            None,
                        )
                        or []
                    ),
                )
            )
        except (TypeError, ValueError):
            priority_count = 0

        dialog.update_available_bands(
            bands,
            existing_priority_count=priority_count,
        )

    def wireless_scan_completed(
        self,
        router_id: int,
        band: str,
        success: bool,
        message: str,
        networks: object,
    ) -> None:
        window = self.window
        dialog = window.active_wireless_isp_dialogs.get(int(router_id))

        if dialog is None:
            return

        normalized_networks = (
            [dict(item) for item in networks if isinstance(item, dict)]
            if isinstance(networks, list)
            else []
        )
        dialog.update_scan_results(
            band=str(band),
            success=bool(success),
            message=str(message or ""),
            networks=normalized_networks,
        )

    def connection_creation_completed(
        self,
        router_id: int,
        connection_type: str,
        success: bool,
        message: str,
        details: object,
    ) -> None:
        window = self.window
        del connection_type

        if router_id == window.get_selected_router_id():
            window.internet_tab.create_connection_button.setEnabled(True)

        if router_id != window.get_selected_router_id():
            return

        details_dict = dict(details) if isinstance(details, dict) else {}

        if success:
            interface_id = str(details_dict.get("interface_id") or "")
            extra = f"\n\nИнтерфейс: {interface_id}" if interface_id else ""
            QMessageBox.information(
                window,
                "Подключение создано",
                message + extra,
            )
            window.statusBar().showMessage(
                message,
                7000,
            )
            return

        rollback_success = details_dict.get("rollback_success")
        rollback_text = ""

        if (
            rollback_success is True
            and "исходная конфигурация" not in message.lower()
            and not details_dict.get("preflight_rejected")
        ):
            rollback_text = "\n\nИсходная конфигурация порта восстановлена."
        elif rollback_success is False:
            rollback_text = (
                "\n\nАвтоматический откат завершился "
                "с ошибкой. Не отключайте питание роутера "
                "и проверьте назначение порта в веб-интерфейсе."
            )

        QMessageBox.warning(
            window,
            "Подключение не создано",
            message + rollback_text,
        )
        window.statusBar().showMessage(
            "Создание подключения завершилось ошибкой",
            7000,
        )

    def connection_protocol_change_completed(
        self,
        router_id: int,
        interface_id: str,
        success: bool,
        message: str,
        details: object,
    ) -> None:
        window = self.window
        details_dict = dict(details) if isinstance(details, dict) else {}

        if router_id == window.get_selected_router_id():
            window.internet_tab.finish_protocol_change(interface_id)
        else:
            return

        if success:
            QMessageBox.information(
                window,
                "Тип подключения изменён",
                message,
            )
            window.statusBar().showMessage(
                "Тип проводного подключения изменён",
                7000,
            )
            return

        title = (
            "Тип изменён частично"
            if details_dict.get("partial_success")
            else "Тип подключения не изменён"
        )
        QMessageBox.warning(window, title, message)
        window.statusBar().showMessage(
            "Смена типа подключения завершилась ошибкой",
            7000,
        )

    def connection_delete_completed(
        self,
        router_id: int,
        interface_id: str,
        success: bool,
        message: str,
        details: object,
    ) -> None:
        window = self.window
        del details

        if router_id == window.get_selected_router_id() and hasattr(window, "internet_tab"):
            window.internet_tab.finish_connection_delete(interface_id)

        if router_id != window.get_selected_router_id():
            return

        if success:
            QMessageBox.information(
                window,
                "Подключение удалено",
                message,
            )
            window.statusBar().showMessage(
                "Интернет-подключение удалено",
                7000,
            )
        else:
            QMessageBox.warning(
                window,
                "Подключение не удалено",
                message,
            )
            window.statusBar().showMessage(
                "Удаление подключения завершилось ошибкой",
                7000,
            )

    def interface_settings_completed(
        self,
        router_id: int,
        interface_id: str,
        success: bool,
        message: str,
    ) -> None:
        window = self.window
        del interface_id

        if success:
            QMessageBox.information(
                window,
                "Параметры сохранены",
                message,
            )
        else:
            QMessageBox.warning(
                window,
                "Параметры не сохранены",
                message,
            )

    def reconnect_connection_interface(
        self,
        interface_id: str,
        interface_name: str,
    ) -> None:
        window = self.window
        router_id = window.get_selected_router_id()

        if router_id is None:
            self._finish_interface_reconnect(None, interface_id)
            return

        monitor = window.router_monitors.get(router_id)
        tab = getattr(window, "internet_tab", None)
        token_for = getattr(tab, "interface_reconnect_token", None)
        token = token_for(interface_id, router_id) if callable(token_for) else None

        if monitor is None:
            self._finish_interface_reconnect(router_id, interface_id, token=token)
            QMessageBox.warning(
                window,
                "Роутер не подключён",
                "Сначала подключитесь к роутеру.",
            )
            return

        result = getattr(window, "connection_results", {}).get(router_id)
        generation = getattr(result, "action_session_generation", None)
        if generation is None and isinstance(monitor, RouterMonitor):
            # Some read-only snapshots arrive without the generation marker.
            # Capture the confirmed session before showing the modal dialog.
            generation = monitor.current_action_session_generation()
            if generation is None:
                self._finish_interface_reconnect(router_id, interface_id, token=token)
                window.statusBar().showMessage(
                    "Нет подтверждённой сессии роутера. Обновите данные и попробуйте снова.",
                    5000,
                )
                return

        message_box = QMessageBox(window)
        message_box.setWindowTitle("Переподключить подключение")
        message_box.setText(
            (
                f"Переподключить интерфейс "
                f"«{interface_name}»?\n\n"
                "Соединение кратковременно прервётся."
            )
        )
        message_box.setIcon(QMessageBox.Icon.Question)
        message_box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        message_box.setDefaultButton(QMessageBox.StandardButton.No)

        yes_button = message_box.button(QMessageBox.StandardButton.Yes)
        no_button = message_box.button(QMessageBox.StandardButton.No)

        if yes_button is not None:
            yes_button.setText("Да")

        if no_button is not None:
            no_button.setText("Нет")

        answer = message_box.exec()

        if token is not None and token_for(interface_id, router_id) is not token:
            return  # The original operation was cancelled while the dialog was open.

        same_target = (
            window.get_selected_router_id() == router_id
            and window.router_monitors.get(router_id) is monitor
        )
        if answer != QMessageBox.StandardButton.Yes:
            self._finish_interface_reconnect(router_id, interface_id, token=token)
            if same_target:
                monitor.request_refresh()
            return

        if not same_target:
            self._finish_interface_reconnect(router_id, interface_id, token=token)
            return

        if generation is None:
            accepted = monitor.request_interface_reconnect(interface_id)
        else:
            accepted = monitor.request_interface_reconnect(
                interface_id, expected_session_generation=generation,
            )
        if accepted is False:
            self._finish_interface_reconnect(router_id, interface_id, token=token)
            window.statusBar().showMessage(
                "Команда не отправлена: сессия роутера завершилась или изменилась.", 5000,
            )
            return

        window.statusBar().showMessage(f"Переподключение «{interface_name}»...")

    def _finish_interface_reconnect(
        self, router_id: int | None, interface_id: str, *, token: object | None = None
    ) -> bool:
        window = self.window
        tab = getattr(window, "internet_tab", None)
        if tab is None:
            return False
        scope = {}
        if router_id is not None and router_id != window.get_selected_router_id():
            scope["router_id"] = router_id
        if token is not None:
            scope["token"] = token
        return tab.finish_interface_reconnect(interface_id, **scope)

    def interface_reconnect_completed(
        self,
        router_id: int,
        interface_id: str,
        success: bool,
        message: str,
    ) -> None:
        window = self.window
        if (
            not self._finish_interface_reconnect(router_id, interface_id)
            or router_id != window.get_selected_router_id()
        ):
            return

        if success:
            QMessageBox.information(
                window,
                "Готово",
                message,
            )
        else:
            QMessageBox.warning(
                window,
                "Переподключение не выполнено",
                message,
            )

    def interface_action_completed(
        self,
        router_id: int,
        interface_id: str,
        success: bool,
        message: str,
    ) -> None:
        window = self.window
        batch = window.pending_interface_batches.get(router_id)

        if batch is not None:
            remaining = batch.get("remaining")

            if isinstance(remaining, set) and interface_id in remaining:
                remaining.discard(interface_id)

                result_item = f"{interface_id}: {message}"

                target_list = batch.get("successes") if success else batch.get("errors")

                if isinstance(target_list, list):
                    target_list.append(result_item)

                if remaining:
                    return

                window.pending_interface_batches.pop(
                    router_id,
                    None,
                )
                if router_id == window.get_selected_router_id() and hasattr(window, "clients_tab"):
                    window.clients_tab.set_port_action_pending(
                        list(batch.get("interfaces") or [interface_id]),
                        False,
                    )

                if router_id != window.get_selected_router_id():
                    return

                errors = batch.get("errors")
                display_name = str(batch.get("display_name") or "интерфейс")
                enabled = bool(batch.get("enabled"))

                if isinstance(errors, list) and errors:
                    QMessageBox.warning(
                        window,
                        "Команда выполнена не полностью",
                        (
                            f"Не удалось полностью "
                            f"{'включить' if enabled else 'выключить'} "
                            f"«{display_name}».\n\n" + "\n".join(errors)
                        ),
                    )
                else:
                    QMessageBox.information(
                        window,
                        "Готово",
                        (
                            f"Операция завершена: «{display_name}» — "
                            f"интерфейс {'включён' if enabled else 'выключен'}."
                        ),
                    )

                if hasattr(window, "journal_tab"):
                    window.journal_tab.mark_stale()
                    if window.tabs.currentIndex() == window.journal_tab_index:
                        window.refresh_system_log(window.journal_tab.requested_limit())

                return

        # Обычная операция над одним WAN/VPN/портом.
        if success:
            QMessageBox.information(
                window,
                "Готово",
                message,
            )

        else:
            QMessageBox.warning(
                window,
                "Команда не выполнена",
                message,
            )

    def internet_priorities_changed(
        self,
        priorities: dict,
    ) -> None:
        window = self.window
        router_id = window.get_selected_router_id()

        _priority_trace(
            router_id,
            f"2. MainWindow received: {priorities}",
        )

        if router_id is None:
            window.internet_tab.rollback_priorities()
            return

        monitor = window.router_monitors.get(router_id)

        if monitor is None:
            window.internet_tab.rollback_priorities()
            QMessageBox.warning(
                window,
                "Роутер не подключён",
                "Сначала подключитесь к роутеру.",
            )
            return

        _priority_trace(
            router_id,
            (f"3. MainWindow queue router={router_id}: {priorities}"),
        )
        monitor.request_internet_priorities(priorities)

        window.statusBar().showMessage(
            f"Изменение приоритетов... Диагностика: priority_debug_router_{router_id}.log"
        )

    def internet_priorities_action_completed(
        self,
        router_id: int,
        success: bool,
        message: str,
        applied_priorities: object,
    ) -> None:
        window = self.window
        if router_id != window.get_selected_router_id():
            return

        if success:
            priorities = (
                dict(applied_priorities)
                if isinstance(
                    applied_priorities,
                    dict,
                )
                else {}
            )
            window.internet_tab.confirm_priorities(priorities)

            QMessageBox.information(
                window,
                "Приоритеты изменены",
                message,
            )
            window.statusBar().showMessage(
                message,
                5000,
            )
            return

        window.internet_tab.rollback_priorities(message)
        QMessageBox.warning(
            window,
            "Приоритеты не изменены",
            message,
        )
