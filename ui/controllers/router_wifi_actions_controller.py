from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtWidgets import (
    QDialog,
    QMessageBox,
)

from ui.dialogs.wifi_network_dialog import (
    WiFiNetworkDialog,
)
from ui.message_boxes import ask_yes_no

if TYPE_CHECKING:
    from ui.main_window import MainWindow


class RouterWifiActionsController:
    """Confirm Wi-Fi and client changes and present their asynchronous results."""

    def __init__(self, window: MainWindow) -> None:
        self.window = window

    def open_wifi_network_creation(self) -> None:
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

        capabilities = dict(
            getattr(
                window.wifi_tab,
                "capabilities",
                {},
            )
        )
        if not bool(capabilities.get("mws_supported", True)) and not bool(
            capabilities.get("legacy_supported", False)
        ):
            QMessageBox.warning(
                window,
                "Создание сети недоступно",
                ("Роутер не предоставляет поддерживаемый способ создания Wi-Fi сетей."),
            )
            return
        dialog = WiFiNetworkDialog(
            capabilities=capabilities,
            parent=window,
        )

        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        settings = dialog.settings()
        answer = ask_yes_no(
            window,
            "Создать Wi-Fi сеть",
            (
                f"Создать сеть «{settings['ssid']}»?\n\n"
                "Диапазоны: " + (", ".join(settings.get("bands") or []) or "не назначены")
            ),
        )

        if answer != QMessageBox.StandardButton.Yes:
            return

        monitor.request_create_wifi_network(settings)
        window.statusBar().showMessage(f"Создание Wi-Fi сети «{settings['ssid']}»...")

    def open_wifi_network_edit(
        self,
        network: object,
    ) -> None:
        window = self.window
        if not isinstance(network, dict):
            return

        router_id = window.get_selected_router_id()
        monitor = window.router_monitors.get(router_id) if router_id is not None else None

        if monitor is None:
            QMessageBox.warning(
                window,
                "Роутер не подключён",
                "Сначала подключитесь к роутеру.",
            )
            return

        interfaces = window._wifi_network_interfaces(network)
        profile_id = str(network.get("mws_profile_id") or "").strip()

        if not interfaces and not profile_id:
            QMessageBox.warning(
                window,
                "Интерфейс не определён",
                "Роутер не передал интерфейсы этой сети.",
            )
            return

        dialog = WiFiNetworkDialog(
            network=network,
            capabilities=dict(
                getattr(
                    window.wifi_tab,
                    "capabilities",
                    {},
                )
            ),
            parent=window,
        )

        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        settings = dialog.settings()
        old_ssid = str(network.get("ssid") or network.get("name") or "Wi-Fi сеть")
        selected_bands = ", ".join(settings.get("bands") or []) or "не назначены"
        answer = ask_yes_no(
            window,
            "Сохранить Wi-Fi сеть",
            (
                f"Сохранить изменения сети «{old_ssid}»?\n\n"
                f"Новое имя: {settings['ssid']}\n"
                f"Диапазоны: {selected_bands}"
            ),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        monitor.request_update_wifi_network(
            interfaces,
            settings,
        )
        window.statusBar().showMessage(f"Изменение Wi-Fi сети «{settings['ssid']}»...")

    def delete_wifi_network(
        self,
        network: object,
    ) -> None:
        window = self.window
        if not isinstance(network, dict):
            return

        if not bool(network.get("deletable", False)):
            QMessageBox.information(
                window,
                "Удаление недоступно",
                (
                    "Основную и гостевую системные сети "
                    "можно выключить или изменить, но нельзя удалить."
                ),
            )
            return

        router_id = window.get_selected_router_id()
        monitor = window.router_monitors.get(router_id) if router_id is not None else None

        if monitor is None:
            QMessageBox.warning(
                window,
                "Роутер не подключён",
                "Сначала подключитесь к роутеру.",
            )
            return

        interfaces = window._wifi_network_interfaces(network)
        profile_id = str(network.get("mws_profile_id") or "").strip()
        if not interfaces and not profile_id:
            QMessageBox.warning(
                window,
                "Удаление недоступно",
                "Не удалось определить профиль или интерфейсы Wi-Fi сети.",
            )
            return

        ssid = str(network.get("ssid") or network.get("name") or "Wi-Fi сеть")
        clients = int(network.get("client_count") or len(network.get("clients") or []))
        target_text = (
            f"Интерфейсы: {', '.join(interfaces)}"
            if interfaces
            else f"Профиль MWS: {profile_id} (диапазоны не назначены)"
        )
        system_warning = (
            "\n\nЭто основная системная Wi-Fi сеть роутера. "
            "После её удаления Wi-Fi-доступ может быть потерян."
            if profile_id == "DEFAULT__"
            else ""
        )

        answer = ask_yes_no(
            window,
            "Удалить Wi-Fi сеть",
            (
                f"Удалить сеть «{ssid}»?\n\n"
                f"{target_text}\n"
                f"Подключённых клиентов: {clients}\n\n"
                "Устройства потеряют соединение. "
                "Отменить операцию после подтверждения нельзя." + system_warning
            ),
            icon=QMessageBox.Icon.Warning,
        )

        if answer != QMessageBox.StandardButton.Yes:
            return

        monitor.request_delete_wifi_network(dict(network))
        window.statusBar().showMessage(f"Удаление Wi-Fi сети «{ssid}»...")

    def change_wifi_client_access(
        self,
        client: object,
        allowed: bool,
    ) -> None:
        window = self.window
        router_id = window.get_selected_router_id()
        reference = dict(client) if isinstance(client, dict) else {}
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

        if str(reference.get("connection_kind") or "").lower() != "wifi":
            QMessageBox.warning(
                window,
                "Не Wi-Fi клиент",
                "Это действие доступно только для Wi-Fi клиентов.",
            )
            return

        if bool(reference.get("management_client")) and not allowed:
            QMessageBox.warning(
                window,
                "Отключение заблокировано",
                (
                    "Этот компьютер используется для управления роутером. "
                    "Его отключение может прервать доступ к устройству."
                ),
            )
            return

        name = str(
            reference.get("name")
            or reference.get("hostname")
            or reference.get("mac")
            or "Wi-Fi клиент"
        ).strip()
        mac = str(reference.get("mac") or "—").strip()
        if allowed:
            title = "Разрешить Wi-Fi доступ"
            question = f"Снова разрешить «{name}» подключаться к Wi-Fi?\n\nMAC: {mac}"
            status = f"Разрешение Wi-Fi доступа: {name}"
        else:
            title = "Отключить Wi-Fi клиента"
            question = (
                f"Отключить «{name}» от Wi-Fi?\n\n"
                f"MAC: {mac}\n\n"
                "Клиент потеряет соединение и не сможет подключиться "
                "повторно, пока вы не нажмёте «Разрешить Wi-Fi»."
            )
            status = f"Отключение Wi-Fi клиента: {name}"

        answer = ask_yes_no(window, title, question)
        if answer != QMessageBox.StandardButton.Yes:
            return

        window.clients_tab.set_wifi_action_pending(True)
        monitor.request_wifi_client_access(
            reference,
            allowed=bool(allowed),
        )
        window.statusBar().showMessage(status)

    def wifi_network_action_completed(
        self,
        router_id: int,
        operation: str,
        success: bool,
        message: str,
        details: object,
    ) -> None:
        window = self.window
        if router_id != window.get_selected_router_id():
            return

        # Request an immediate fresh snapshot after every Wi-Fi action.
        # The normal two-second poll can otherwise leave the card in the
        # pre-action state while the modal result message is open.
        monitor = window.router_monitors.get(router_id)
        if monitor is not None:
            monitor.request_refresh()

        title = {
            "create": "Создание Wi-Fi сети",
            "update": "Изменение Wi-Fi сети",
            "state": "Состояние Wi-Fi сети",
            "delete": "Удаление Wi-Fi сети",
        }.get(operation, "Wi-Fi")

        if success:
            QMessageBox.information(
                window,
                "Готово",
                message,
            )
        else:
            QMessageBox.warning(
                window,
                title,
                message,
            )

    def wifi_client_access_completed(
        self,
        router_id: int,
        mac: str,
        success: bool,
        message: str,
        details: object,
    ) -> None:
        window = self.window
        del mac, details
        if router_id != window.get_selected_router_id():
            return

        window.clients_tab.set_wifi_action_pending(False)
        monitor = window.router_monitors.get(router_id)
        if monitor is not None:
            monitor.request_refresh()

        if success:
            QMessageBox.information(
                window,
                "Готово",
                message,
            )
        else:
            QMessageBox.warning(
                window,
                "Доступ Wi-Fi клиента",
                message,
            )
