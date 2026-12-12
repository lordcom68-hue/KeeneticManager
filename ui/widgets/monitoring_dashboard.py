from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ui.widgets.system_metric_chip import SystemMetricChip
from ui.widgets.workspace import DashboardGrid


def create_dashboard_card(
    title: str,
) -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("dashboardCard")

    layout = QVBoxLayout(card)
    layout.setContentsMargins(
        18,
        16,
        18,
        16,
    )
    layout.setSpacing(9)

    title_label = QLabel(title)
    title_label.setObjectName("cardTitle")
    layout.addWidget(title_label)

    return card, layout


class MonitoringDashboard(QScrollArea):
    """Responsive monitoring grid, with stable card containers and scrolling."""

    def __init__(self) -> None:
        super().__init__()
        dashboard = DashboardGrid()
        dashboard_layout = QGridLayout(dashboard)
        dashboard_layout.setContentsMargins(0, 0, 0, 0)
        dashboard_layout.setHorizontalSpacing(14)
        dashboard_layout.setVerticalSpacing(14)

        device_card, device_layout = create_dashboard_card("Устройство")
        self.device_card = device_card
        self.model_label = QLabel("—")
        self.model_label.setObjectName("metricValue")
        self.version_label = QLabel("KeeneticOS: —")
        self.uptime_label = QLabel("Время работы: —")

        device_content = QWidget()
        device_content_layout = QHBoxLayout(device_content)
        device_content_layout.setContentsMargins(
            0,
            0,
            0,
            0,
        )
        device_content_layout.setSpacing(18)

        device_information = QWidget()
        device_information_layout = QVBoxLayout(device_information)
        device_information_layout.setContentsMargins(
            0,
            0,
            0,
            0,
        )
        device_information_layout.setSpacing(7)
        device_information_layout.addWidget(self.model_label)
        device_information_layout.addWidget(self.version_label)
        device_information_layout.addWidget(self.uptime_label)

        self.cpu_metric = SystemMetricChip(
            "CPU",
            "cpu",
            device_content,
        )
        self.ram_metric = SystemMetricChip(
            "Память",
            "memory",
            device_content,
        )

        # Совместимые ссылки сохраняют прежний контракт
        # обновления динамических показателей.
        self.cpu_label = self.cpu_metric.value_label
        self.cpu_progress = self.cpu_metric.progress
        self.ram_label = self.ram_metric.value_label
        self.ram_progress = self.ram_metric.progress

        system_metrics = QWidget()
        system_metrics_layout = QHBoxLayout(system_metrics)
        system_metrics_layout.setContentsMargins(
            0,
            0,
            0,
            0,
        )
        system_metrics_layout.setSpacing(10)
        system_metrics_layout.addWidget(self.cpu_metric)
        system_metrics_layout.addWidget(self.ram_metric)

        device_content_layout.addWidget(
            device_information,
            1,
            Qt.AlignmentFlag.AlignVCenter,
        )
        device_content_layout.addWidget(
            system_metrics,
            0,
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
        )

        device_layout.addWidget(device_content)

        internet_card, internet_layout = create_dashboard_card("Активные подключения к Интернету")

        self.internet_connections_container = QWidget()
        self.internet_connections_container.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )

        self.internet_connections_layout = QVBoxLayout(self.internet_connections_container)
        self.internet_connections_layout.setContentsMargins(
            4,
            4,
            4,
            4,
        )
        self.internet_connections_layout.setSpacing(12)

        internet_layout.addWidget(self.internet_connections_container)

        wifi_card, wifi_layout = create_dashboard_card("Мои сети и Wi-Fi")

        self.wifi_networks_container = QWidget()
        self.wifi_networks_container.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        self.wifi_networks_layout = QVBoxLayout(self.wifi_networks_container)
        self.wifi_networks_layout.setContentsMargins(
            4,
            4,
            4,
            4,
        )
        self.wifi_networks_layout.setSpacing(12)
        wifi_layout.addWidget(self.wifi_networks_container)

        ports_card, ports_layout = create_dashboard_card("Порты")

        self.ports_container = QWidget()
        self.ports_container.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        self.ports_layout = QVBoxLayout(self.ports_container)
        self.ports_layout.setContentsMargins(
            4,
            4,
            4,
            4,
        )
        self.ports_layout.setSpacing(8)

        ports_layout.addWidget(self.ports_container)

        dashboard.configure_cards(device_card, internet_card, wifi_card, ports_card)

        dashboard_scroll = self
        dashboard_scroll.setWidgetResizable(True)
        # Полоса прокрутки всегда зарезервирована.
        # Иначе после появления карточек портов вся область
        # мониторинга сдвигается на ширину scrollbar.
        dashboard_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        dashboard_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        dashboard_scroll.setWidget(dashboard)

        dashboard.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
