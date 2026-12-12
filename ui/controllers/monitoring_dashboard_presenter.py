from __future__ import annotations

import math
from collections import deque
from time import monotonic
from typing import TYPE_CHECKING, TypedDict

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QLabel,
    QVBoxLayout,
    QWidget,
)

from core.services.rescue_mode_service import (
    RescueModeService,
)
from core.services.traffic_service import TrafficService
from ui.widgets.connection_card import ConnectionCard
from ui.widgets.port_card import PortCard
from ui.widgets.wifi_network_card import WifiNetworkCard

if TYPE_CHECKING:
    from ui.main_window import MainWindow


class TrafficHistory(TypedDict):
    rx: deque[float]
    tx: deque[float]
    time: deque[float]
    last_sample_time: float | None


def percentage_value(
    value: str | None,
) -> int:
    if not value:
        return 0

    try:
        number = float(str(value).replace("%", "").strip())
    except ValueError:
        return 0
    if not math.isfinite(number):
        return 0

    return max(
        0,
        min(100, round(number)),
    )


def _position_card(layout: QVBoxLayout, index: int, card: QWidget) -> None:
    """Don't detach/reinsert cards that already occupy their intended position."""
    item = layout.itemAt(index)
    if item is None or item.widget() is not card:
        layout.insertWidget(index, card)


def normalized_traffic_speed(value: object) -> float:
    return TrafficService.normalize_rate(value)


def compatibility_feature_state(
    result: object,
    feature_key: str,
) -> str:
    profile = getattr(result, "compatibility_profile", None)
    if not isinstance(profile, dict):
        return "unknown"
    for feature in profile.get("features") or []:
        if not isinstance(feature, dict):
            continue
        if str(feature.get("key") or "") == str(feature_key):
            return str(feature.get("state") or "unknown")
    return "unknown"


def _format_connection_method(
    value: object,
) -> str:
    text = str(value or "неизвестно").strip()

    lowered = text.lower()

    if "keen" in lowered:
        return "KeenDNS"

    if lowered in {
        "ip",
        "local",
        "local ip",
        "direct",
        "direct ip",
    }:
        return "по IP-адресу"

    return text


def show_router_information(
    window: MainWindow,
    router: dict,
    *,
    preserve_live_content: bool = False,
) -> None:
    router_id = int(router.get("id") or 0)
    if hasattr(window, "journal_tab"):
        window.journal_tab.set_router(router_id if router_id > 0 else None)
    status_text = "● Сессия открыта" if preserve_live_content else "Сессия не открыта"

    router_title = str(router.get("name") or "Без названия")
    window.router_title.setText(router_title)
    window.router_title.setToolTip(router_title)
    window.status_label.setText(status_text)
    window.router_address_links.set_addresses(
        local_ip=router.get("local_ip"),
        keendns=router.get("keendns"),
    )
    window.connected_address_label.setText("Фактический адрес: —\nПодключение: —")

    # При переходе между двумя подключёнными роутерами
    # сохранённый снимок следующего роутера будет применён ниже
    # в том же событии Qt. Не подменяем рабочие вкладки
    # офлайн-страницами между этими двумя обновлениями: это
    # устраняет видимое мерцание и позволяет обновить карточки
    # на месте. Для офлайн-роутера полная очистка сохраняется.
    if not preserve_live_content:
        window.clear_router_state()


class MonitoringDashboardPresenter:
    """Project an already-collected snapshot onto the monitoring cards and related tabs."""

    def __init__(self, window: MainWindow) -> None:
        self.window = window

    def clear_router_state(self) -> None:
        """
        Полностью очищает динамические данные выбранного роутера.

        Метод вызывается при запуске, переключении роутера,
        ручном отключении и потере соединения.
        """
        window = self.window
        window.set_router_content_connected(False)
        self.clear_live_information()
        window.sync_developer_mode_for_selected_router()

    def clear_live_information(self) -> None:
        # Основная информация.
        window = self.window
        window.model_label.clear()
        window.version_label.clear()
        window.uptime_label.clear()
        self.clear_port_cards()
        window.port_overview.clear()
        window.rescue_mode_switch.clear()

        # CPU и RAM.
        window.cpu_metric.clear_metric()
        window.ram_metric.clear_metric()

        # Подключения: без надписи-заглушки.
        self.clear_internet_connection_cards()

        if hasattr(window, "internet_tab"):
            window.internet_tab.clear()

        # Wi-Fi и клиенты: без надписи-заглушки.
        self.clear_wifi_network_cards()

        if hasattr(window, "wifi_tab"):
            window.wifi_tab.clear()

        if hasattr(window, "clients_tab"):
            window.clients_tab.clear(reset_controls=False)

        if hasattr(window, "journal_tab"):
            window.journal_tab.clear(reset_controls=False)

    def clear_router_information(self) -> None:
        window = self.window
        window.router_title.setText("Информация о роутере")
        window.router_title.setToolTip("")
        window.status_label.clear()
        window.router_address_links.clear_addresses()
        window.connected_address_label.setText("Фактический адрес: —\nПодключение: —")

        self.clear_router_state()
        window.set_router_monitor_ui_state("none")

    def clear_internet_connection_cards(
        self,
    ) -> None:
        window = self.window
        for card in window.internet_connection_cards.values():
            window.internet_connections_layout.removeWidget(card)
            card.hide()
            card.deleteLater()

        window.internet_connection_cards = {}

        if window.internet_connection_empty_label is not None:
            window.internet_connections_layout.removeWidget(window.internet_connection_empty_label)
            window.internet_connection_empty_label.hide()
            window.internet_connection_empty_label.deleteLater()
            window.internet_connection_empty_label = None

        window.internet_connections_container.updateGeometry()

    def show_empty_internet_state(
        self,
        message: str,
    ) -> None:
        window = self.window
        if window.internet_connection_empty_label is None:
            window.internet_connection_empty_label = QLabel()
            window.internet_connection_empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            window.internet_connection_empty_label.setObjectName("emptyInternetState")
            window.internet_connections_layout.addWidget(window.internet_connection_empty_label)

        if window.internet_connection_empty_label.text() != message:
            window.internet_connection_empty_label.setText(message)
        window.internet_connection_empty_label.show()

    def connection_history(
        self,
        router_id: int,
        interface_id: str,
    ) -> TrafficHistory:
        window = self.window
        key = (
            router_id,
            interface_id,
        )

        if key not in window.traffic_history:
            window.traffic_history[key] = {
                "rx": deque(maxlen=90),
                "tx": deque(maxlen=90),
                "time": deque(maxlen=90),
                "last_sample_time": None,
            }

        return window.traffic_history[key]

    def clear_wifi_network_cards(self) -> None:
        window = self.window
        cards = getattr(
            window,
            "wifi_network_cards",
            {},
        )

        for card in cards.values():
            window.wifi_networks_layout.removeWidget(card)
            card.hide()
            card.deleteLater()

        window.wifi_network_cards = {}

        wrapper = getattr(
            window,
            "wifi_network_empty_wrapper",
            None,
        )

        if wrapper is not None:
            window.wifi_networks_layout.removeWidget(wrapper)
            wrapper.deleteLater()
            window.wifi_network_empty_wrapper = None
            window.wifi_network_empty_label = None
        else:
            empty_label = getattr(window, "wifi_network_empty_label", None)
            if empty_label is not None and empty_label.parent() is not None:
                window.wifi_networks_layout.removeWidget(empty_label)
                empty_label.deleteLater()
                window.wifi_network_empty_label = None

    def clear_port_cards(self) -> None:
        window = self.window
        cards = getattr(
            window,
            "port_cards",
            {},
        )

        for card in cards.values():
            window.ports_layout.removeWidget(card)
            card.hide()
            card.deleteLater()

        window.port_cards = {}

    def show_ports(
        self,
        ports: list[dict] | None,
    ) -> None:
        """
        Отображает уже подготовленный PortEngine список портов.

        Повторная дедупликация в UI намеренно не выполняется:
        PortEngine является единственным источником нормализации.
        """
        window = self.window
        if not hasattr(window, "port_cards"):
            window.port_cards = {}

        window.port_overview.set_ports(ports)

        incoming: dict[str, dict] = {}

        for index, port in enumerate(ports or []):
            interface_id = str(port.get("interface_id") or "").strip()
            port_id = str(port.get("id") or "").strip()
            kind = str(port.get("kind") or "ethernet").strip().lower()

            # PortEngine уже возвращает стабильный физический ID.
            key = (f"{kind}:{interface_id or port_id or index}").lower()

            # Дополнительная страховка от точного повторения ключа.
            # Никакие методы PortEngine здесь не вызываются.
            if key in incoming:
                current = incoming[key]
                merged = dict(current)

                merged["connected"] = bool(current.get("connected") or port.get("connected"))
                merged["enabled"] = bool(current.get("enabled", True) and port.get("enabled", True))

                for field, value in port.items():
                    existing = merged.get(field)

                    if existing in (None, "", "-", "—") and value not in (None, "", "-", "—"):
                        merged[field] = value

                incoming[key] = merged
            else:
                incoming[key] = dict(port)

        for key in list(window.port_cards):
            if key in incoming:
                continue

            card = window.port_cards.pop(key)
            window.ports_layout.removeWidget(card)
            card.hide()
            card.deleteLater()

        for index, (key, port) in enumerate(incoming.items()):
            card = window.port_cards.get(key)

            if card is None:
                card = PortCard(
                    port,
                    window.ports_container,
                )
                card.usb_open_requested.connect(window.open_usb_smb_manager)
                window.port_cards[key] = card
            else:
                card.update_port(port)

            _position_card(window.ports_layout, index, card)

        window.ports_layout.activate()
        window.ports_container.updateGeometry()

    def show_wifi_networks(
        self,
        networks: list[dict] | None,
    ) -> None:
        """
        Обновляет существующие карточки без удаления и
        повторного создания при каждом цикле мониторинга.
        """
        window = self.window
        temporary_wrapper = getattr(
            window,
            "wifi_network_empty_wrapper",
            None,
        )

        if temporary_wrapper is not None:
            window.wifi_networks_layout.removeWidget(temporary_wrapper)
            temporary_wrapper.deleteLater()
            window.wifi_network_empty_wrapper = None
            window.wifi_network_empty_label = None

        if not hasattr(
            window,
            "wifi_network_cards",
        ):
            window.wifi_network_cards = {}

        incoming = {
            WifiNetworkCard.make_network_key(network): network for network in networks or ()
        }

        # Удаляем только сети, реально исчезнувшие из данных.
        for key in list(window.wifi_network_cards):
            if key in incoming:
                continue

            card = window.wifi_network_cards.pop(key)
            window.wifi_networks_layout.removeWidget(card)
            card.hide()
            card.deleteLater()

        for index, (key, network) in enumerate(incoming.items()):
            card = window.wifi_network_cards.get(key)

            if card is None:
                card = WifiNetworkCard(
                    network,
                    window.wifi_networks_container,
                )
                card.state_change_requested.connect(window.change_network_interfaces_state)
                card.delete_requested.connect(window.delete_wifi_network)
                window.wifi_network_cards[key] = card
            else:
                card.update_network(network)
            _position_card(window.wifi_networks_layout, index, card)

        empty = getattr(
            window,
            "wifi_network_empty_label",
            None,
        )

        if empty is not None:
            empty.hide()

    def show_internet_connections(
        self,
        connections: list[dict] | None,
    ) -> None:
        """Обновляет карточки без уничтожения на каждом цикле."""
        window = self.window
        router_id = window.get_selected_router_id()
        incoming: dict[str, dict] = {}

        if router_id is not None:
            for index, connection in enumerate(connections or ()):
                interface_id = str(
                    connection.get("interface_id")
                    or connection.get("name")
                    or f"connection-{index}"
                ).strip()
                incoming[interface_id] = {**connection, "_router_id": router_id}

        for interface_id in list(window.internet_connection_cards):
            if interface_id in incoming:
                continue
            card = window.internet_connection_cards.pop(interface_id)
            old_router_id = card.connection.get("_router_id")
            if old_router_id is not None:
                window.traffic_history.pop(
                    (int(old_router_id), interface_id),
                    None,
                )
            window.internet_connections_layout.removeWidget(card)
            card.hide()
            card.deleteLater()

        if router_id is None or not incoming:
            self.show_empty_internet_state("Нет подключений")
            window.internet_connections_container.updateGeometry()
            return

        if window.internet_connection_empty_label is not None:
            window.internet_connection_empty_label.hide()

        for index, (interface_id, connection) in enumerate(incoming.items()):
            history = self.connection_history(
                router_id=int(router_id),
                interface_id=interface_id,
            )
            try:
                sample_time = float(connection.get("traffic_sample_time"))
            except (TypeError, ValueError):
                sample_time = monotonic()
            if not math.isfinite(sample_time):
                sample_time = monotonic()

            # Один и тот же кэшированный результат может повторно
            # отобразиться при смене вкладки или роутера. Такая
            # перерисовка не является новым измерением.
            if history["last_sample_time"] != sample_time:
                history["rx"].append(window.normalized_traffic_speed(connection.get("rxspeed")))
                history["tx"].append(window.normalized_traffic_speed(connection.get("txspeed")))
                history["time"].append(sample_time)
                history["last_sample_time"] = sample_time

            card = window.internet_connection_cards.get(interface_id)

            if card is None:
                card = ConnectionCard(
                    connection=connection,
                    rx_history=history["rx"],
                    tx_history=history["tx"],
                    sample_times=history["time"],
                    parent=window.internet_connections_container,
                )
                card.state_change_requested.connect(window.change_connection_interface_state)
                window.internet_connection_cards[interface_id] = card
            else:
                card.update_connection(
                    connection=connection,
                    rx_history=history["rx"],
                    tx_history=history["tx"],
                    sample_times=history["time"],
                )

            _position_card(window.internet_connections_layout, index, card)

        window.internet_connections_layout.activate()
        window.internet_connections_container.updateGeometry()

    def clear_router_traffic_history(self, router_id: int) -> None:
        window = self.window
        for key in tuple(window.traffic_history):
            if key[0] == router_id:
                window.traffic_history.pop(key, None)

    def show_connection_result(
        self,
        result,
    ) -> None:
        window = self.window
        window.set_router_content_connected(True)

        window.status_label.setText("● Сессия открыта")
        window.set_router_monitor_ui_state("connected")

        connected_url = result.connected_url or "неизвестно"
        connection_type = result.connection_type or "неизвестно"

        connection_method = window._format_connection_method(connection_type)

        window.connected_address_label.setText(
            f"Фактический адрес: {connected_url}\nПодключение: {connection_method}"
        )
        window.model_label.setText(f"{result.model or 'Не определено'}")
        window.version_label.setText(f"KeeneticOS: {result.version or 'Не определена'}")
        window.update_settings_router_profile(result)
        window.uptime_label.setText(f"Время работы: {result.uptime or 'Не определено'}")
        cpu_text = result.cpu_load or "Не определено"
        cpu_value = window.percentage_value(result.cpu_load)

        window.cpu_metric.set_metric(
            cpu_text,
            cpu_value,
        )

        ram_text = result.ram_usage or "Не определено"
        ram_value = window.percentage_value(result.ram_usage)

        window.ram_metric.set_metric(
            ram_text,
            ram_value,
        )

        self.show_internet_connections(result.internet_connections)

        if hasattr(window, "internet_tab"):
            window.internet_tab.set_router(window.get_selected_router_id())
            window.internet_tab.set_connections(result.internet_connections)

        self.show_wifi_networks(result.wifi_networks)

        rescue_context = RescueModeService.inspect(
            result.internet_connections,
            result.wifi_networks,
        )
        rescue_feature_state = window.compatibility_feature_state(
            result,
            "rescue_mode",
        )
        rescue_visible = rescue_feature_state != "unavailable"
        window.rescue_mode_switch.setVisible(rescue_visible)
        if not rescue_visible:
            window.rescue_mode_switch.clear()
        selected_router_id = int(window.get_selected_router_id() or 0)
        pending_rescue_mode = window.pending_rescue_modes.get(selected_router_id)
        if rescue_visible:
            if pending_rescue_mode:
                window.rescue_mode_switch.set_busy(
                    pending_rescue_mode,
                    confirming=selected_router_id in window.pending_rescue_handoffs,
                )
            else:
                window.rescue_mode_switch.set_context(rescue_context)

        if hasattr(window, "wifi_tab"):
            window.wifi_tab.set_router(window.get_selected_router_id())
            window.wifi_tab.set_capabilities(
                getattr(
                    result,
                    "wifi_capabilities",
                    None,
                )
            )
            window.wifi_tab.set_networks(result.wifi_networks)

        if hasattr(window, "clients_tab"):
            window.clients_tab.set_router(window.get_selected_router_id())
            client_inventory = getattr(result, "clients", None)
            if client_inventory is None:
                window.clients_tab.set_networks(result.wifi_networks)
            else:
                window.clients_tab.set_clients(client_inventory)
            window.clients_tab.set_ports(result.ports)

        if hasattr(window, "journal_tab"):
            window.journal_tab.set_router(window.get_selected_router_id())
            current_index = window.tabs.currentIndex()
            if (
                0 <= current_index < len(window.tab_titles)
                and window.tab_titles[current_index] == "Журнал"
            ):
                window.load_current_journal_if_needed()

        self.show_ports(result.ports)
