from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ui.widgets.internet_connection_settings_values import InternetConnectionSettingsValues


class InternetConnectionSettingsDialog(QDialog, InternetConnectionSettingsValues):
    """
    Просмотр и безопасное редактирование параметров WAN.

    Для поддерживаемых проводных подключений этот же диалог
    позволяет сменить IPoE, PPPoE, PPTP или L2TP. Отдельная
    кнопка смены типа в списке подключений не требуется.
    """

    PROTOCOLS = (
        ("Не использовать (IPoE)", "none"),
        ("PPPoE", "pppoe"),
        ("PPTP", "pptp"),
        ("L2TP", "l2tp"),
    )

    def __init__(
        self,
        connection: dict[str, Any],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)

        self.connection = dict(connection)
        self._protocol_change_settings: dict[str, Any] | None = None
        self.interface_id = str(
            connection.get("interface_id")
            or connection.get("id")
            or ""
        ).strip()

        self.original_description = self._text(
            connection.get("description")
            or connection.get("interface_name")
            or connection.get("name")
        )

        self.wireless_isp_settings_supported = bool(
            connection.get("wireless_isp_settings_supported")
        )
        self.original_wireless_band = str(
            connection.get("wireless_isp_band") or ""
        ).strip()
        self.original_wireless_band_title = str(
            connection.get("wireless_isp_band_title")
            or (
                "2,4 ГГц"
                if self.original_wireless_band == "2.4"
                else "5 ГГц"
                if self.original_wireless_band == "5"
                else "не определён"
            )
        ).strip()
        self.original_wireless_ssid = str(
            connection.get("wireless_isp_ssid")
            or connection.get("ssid")
            or ""
        ).strip()
        self.original_wireless_bssid = str(
            connection.get("wireless_isp_bssid")
            or ""
        ).strip().upper()
        self.original_wireless_open_network = bool(
            connection.get("wireless_isp_open_network")
        )
        self.original_wireless_password_configured = bool(
            connection.get("wireless_isp_password_configured")
        )

        self.protocol_change_supported = bool(
            connection.get("protocol_change_supported")
        )
        self.protocol_change_reason = str(
            connection.get("protocol_change_reason")
            or ""
        ).strip()
        current_protocol = str(
            connection.get("protocol_change_current")
            or connection.get("provider_protocol")
            or "none"
        ).strip().lower()
        self.current_protocol = {
            "ipoe": "none",
            "ethernet": "none",
        }.get(current_protocol, current_protocol)

        if self.current_protocol not in {
            "none",
            "pppoe",
            "pptp",
            "l2tp",
        }:
            self.current_protocol = "none"

        self.original_mtu = self._parse_mtu(
            connection.get("mtu")
        )
        self.original_use_provider_dns = bool(
            connection.get(
                "use_provider_dns",
                True,
            )
        )
        configured_dns = connection.get(
            "configured_dns"
        )

        if isinstance(configured_dns, str):
            configured_dns = [
                configured_dns
            ]

        if not isinstance(configured_dns, list):
            configured_dns = []

        self.original_manual_dns = [
            str(value).strip()
            for value in configured_dns
            if str(value).strip()
        ]

        self.ipv4_settings_supported = bool(
            connection.get(
                "ipv4_settings_supported",
                False,
            )
        )
        self.original_ipv4_dhcp = bool(
            connection.get(
                "ipv4_dhcp",
                True,
            )
        )
        self.original_ipv4_address = str(
            connection.get(
                "configured_ipv4_address"
            )
            or ""
        ).strip()

        try:
            self.original_ipv4_prefix = int(
                connection.get(
                    "configured_ipv4_prefix"
                )
            )
        except (TypeError, ValueError):
            self.original_ipv4_prefix = None

        self.original_ipv4_gateway = str(
            connection.get(
                "configured_ipv4_gateway"
            )
            or ""
        ).strip()

        self.dhcp_client_supported = bool(
            connection.get(
                "dhcp_client_supported",
                self.ipv4_settings_supported,
            )
        )
        self.original_dhcp_hostname = str(
            connection.get(
                "dhcp_client_hostname"
            )
            or "Keenetic"
        ).strip()
        self.original_dhcp_routes = bool(
            connection.get(
                "dhcp_client_routes",
                True,
            )
        )
        self.original_dhcp_dns_routes = bool(
            connection.get(
                "dhcp_client_dns_routes",
                True,
            )
        )

        self.mac_settings_supported = bool(
            connection.get(
                "mac_settings_supported",
                False,
            )
        )
        self.original_mac_mode = str(
            connection.get("mac_mode")
            or "factory"
        ).strip().lower()

        if self.original_mac_mode not in {
            "factory",
            "manual",
        }:
            self.original_mac_mode = "factory"

        self.original_manual_mac = str(
            connection.get(
                "configured_mac"
            )
            or ""
        ).strip().upper()

        self.ping_check_supported = bool(
            connection.get(
                "ping_check_supported",
                True,
            )
        )
        self.original_ping_check_enabled = bool(
            connection.get(
                "ping_check_enabled",
                False,
            )
        )
        self.original_ping_check_mode = str(
            connection.get(
                "ping_check_mode"
            )
            or (
                "icmp"
                if self.original_ping_check_enabled
                else "disabled"
            )
        ).strip().lower()

        if self.original_ping_check_mode not in {
            "disabled",
            "automatic",
            "icmp",
            "tls",
            "connect",
            "custom",
        }:
            self.original_ping_check_mode = (
                "icmp"
                if self.original_ping_check_enabled
                else "disabled"
            )

        self.original_ping_check_profile = str(
            connection.get(
                "ping_check_profile"
            )
            or ""
        ).strip()

        self.original_ping_check_host = str(
            connection.get(
                "ping_check_host"
            )
            or (
                "8.8.8.8"
                if self.original_ping_check_mode == "icmp"
                else ""
            )
        ).strip()

        try:
            self.original_ping_check_interval = int(
                connection.get(
                    "ping_check_interval",
                    10,
                )
            )
        except (TypeError, ValueError):
            self.original_ping_check_interval = 10

        self.original_ping_check_interval = max(
            3,
            min(
                3600,
                self.original_ping_check_interval,
            ),
        )

        try:
            self.original_ping_check_max_fails = int(
                connection.get(
                    "ping_check_max_fails",
                    5,
                )
            )
        except (TypeError, ValueError):
            self.original_ping_check_max_fails = 5

        self.original_ping_check_max_fails = max(
            1,
            min(
                10,
                self.original_ping_check_max_fails,
            ),
        )

        default_ping_port = (
            53
            if self.original_ping_check_mode == "connect"
            else 443
        )

        try:
            self.original_ping_check_port = int(
                connection.get(
                    "ping_check_port",
                    default_ping_port,
                )
            )
        except (TypeError, ValueError):
            self.original_ping_check_port = (
                default_ping_port
            )

        self.original_ping_check_port = max(
            1,
            min(
                65535,
                self.original_ping_check_port,
            ),
        )

        display_name = (
            self.original_description
            or self.interface_id
            or "Интернет-подключение"
        )

        self.setWindowTitle(
            f"Настройка — {display_name}"
        )
        self.setModal(True)
        self.setMinimumSize(460, 360)

        host_window = (
            parent.window()
            if parent is not None
            else None
        )
        host_width = (
            host_window.width()
            if host_window is not None
            else 900
        )
        host_height = (
            host_window.height()
            if host_window is not None
            else 700
        )

        dialog_width = max(
            460,
            min(
                760,
                host_width - 70,
            ),
        )
        dialog_height = max(
            360,
            min(
                720,
                host_height - 70,
            ),
        )

        self.resize(
            dialog_width,
            dialog_height,
        )
        self.setMaximumSize(
            max(460, host_width - 30),
            max(360, host_height - 30),
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        scroll_area = QScrollArea(self)
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(
            QFrame.Shape.NoFrame
        )
        scroll_area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        scroll_area.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )

        scroll_content = QWidget(scroll_area)
        scroll_content.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )

        content_layout = QVBoxLayout(
            scroll_content
        )
        content_layout.setContentsMargins(
            4,
            2,
            8,
            6,
        )
        content_layout.setSpacing(14)

        title = QLabel(display_name)
        title.setObjectName(
            "internetSettingsTitle"
        )
        title.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        content_layout.addWidget(title)

        if self.wireless_isp_settings_supported:
            notice_text = (
                "Можно изменить Wi-Fi-сеть Wireless ISP, пароль, "
                "BSSID, пользовательское имя, MTU, IPv4, DHCP, "
                "DNS и проверку доступности. Диапазон 2,4/5 ГГц "
                "закреплён за текущим интерфейсом."
            )
        elif self.protocol_change_supported:
            notice_text = (
                "Можно изменить тип проводного WAN, пользовательское "
                "имя, MTU, WAN MAC, IPv4, DHCP, DNS и проверку "
                "доступности. Недоступные настройки не отображаются."
            )
        else:
            notice_text = (
                "Можно изменить пользовательское имя, MTU, "
                "WAN MAC, IPv4, DHCP, DNS и проверку доступности. "
                "Недоступные настройки не отображаются."
            )
        notice = QLabel(notice_text)
        notice.setWordWrap(True)
        notice.setObjectName(
            "internetSettingsNotice"
        )
        content_layout.addWidget(notice)

        edit_form = QFormLayout()
        edit_form.setHorizontalSpacing(18)
        edit_form.setVerticalSpacing(9)
        edit_form.setFieldGrowthPolicy(
            QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
        )
        edit_form.setRowWrapPolicy(
            QFormLayout.RowWrapPolicy.WrapLongRows
        )

        self.description_edit = QLineEdit(
            self.original_description
        )
        self.description_edit.setMaxLength(64)
        self.description_edit.setPlaceholderText(
            "Например: Основной провайдер"
        )
        edit_form.addRow(
            "Пользовательское имя:",
            self.description_edit,
        )

        self.wireless_ssid_edit: QLineEdit | None = None
        self.wireless_open_network_check: QCheckBox | None = None
        self.wireless_password_edit: QLineEdit | None = None
        self.wireless_bssid_edit: QLineEdit | None = None

        if self.wireless_isp_settings_supported:
            wireless_section = QLabel(
                "Подключение к Wi-Fi провайдера"
            )
            wireless_section.setObjectName(
                "internetSettingsSectionTitle"
            )
            edit_form.addRow("", wireless_section)

            band_value = QLabel(
                self.original_wireless_band_title
            )
            band_value.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            band_value.setToolTip(
                "Для смены диапазона удалите это подключение и "
                "создайте Wireless ISP в другом диапазоне."
            )
            edit_form.addRow(
                "Диапазон:",
                band_value,
            )

            self.wireless_ssid_edit = QLineEdit(
                self.original_wireless_ssid
            )
            self.wireless_ssid_edit.setMaxLength(32)
            self.wireless_ssid_edit.setPlaceholderText(
                "Имя Wi-Fi-сети провайдера"
            )
            edit_form.addRow(
                "Wi-Fi-сеть (SSID):",
                self.wireless_ssid_edit,
            )

            self.wireless_open_network_check = QCheckBox(
                "Сеть не защищена паролем"
            )
            self.wireless_open_network_check.setChecked(
                self.original_wireless_open_network
            )
            edit_form.addRow(
                "Защита:",
                self.wireless_open_network_check,
            )

            self.wireless_password_edit = QLineEdit()
            self.wireless_password_edit.setEchoMode(
                QLineEdit.EchoMode.Password
            )
            self.wireless_password_edit.setMaxLength(64)
            self.wireless_password_edit.setPlaceholderText(
                (
                    "Оставьте пустым, чтобы сохранить текущий пароль"
                    if self.original_wireless_password_configured
                    else "Пароль WPA/WPA2 — 8–63 символа"
                )
            )
            edit_form.addRow(
                "Пароль Wi-Fi:",
                self.wireless_password_edit,
            )

            self.wireless_bssid_edit = QLineEdit(
                self.original_wireless_bssid
            )
            self.wireless_bssid_edit.setMaxLength(17)
            self.wireless_bssid_edit.setPlaceholderText(
                "Необязательно, например AA:BB:CC:DD:EE:FF"
            )
            self.wireless_bssid_edit.setToolTip(
                "Пустое поле разрешает подключаться к любой точке "
                "с выбранным SSID."
            )
            edit_form.addRow(
                "BSSID:",
                self.wireless_bssid_edit,
            )

            self.wireless_open_network_check.toggled.connect(
                self._update_wireless_security_fields
            )
            self._update_wireless_security_fields()

        self.protocol_combo: QComboBox | None = None
        self.protocol_auth_widget: QWidget | None = None
        self.protocol_username_edit: QLineEdit | None = None
        self.protocol_password_edit: QLineEdit | None = None
        self.protocol_service_edit: QLineEdit | None = None
        self.protocol_server_edit: QLineEdit | None = None
        self.protocol_note_label: QLabel | None = None
        self.save_button: QPushButton | None = None
        self._protocol_previous_target = self.current_protocol
        self._protocol_mtu_values: dict[str, str] = {}

        if self.protocol_change_supported:
            protocol_section = QLabel(
                "Авторизация у провайдера"
            )
            protocol_section.setObjectName(
                "internetSettingsSectionTitle"
            )
            edit_form.addRow("", protocol_section)

            self.protocol_combo = QComboBox()
            for protocol_title, protocol_id in self.PROTOCOLS:
                self.protocol_combo.addItem(
                    protocol_title,
                    protocol_id,
                )

            protocol_index = self.protocol_combo.findData(
                self.current_protocol
            )
            self.protocol_combo.setCurrentIndex(
                protocol_index if protocol_index >= 0 else 0
            )
            self.protocol_combo.setToolTip(
                "Выберите IPoE, PPPoE, PPTP или L2TP. "
                "Физический порт и транспорт сохранятся."
            )
            edit_form.addRow(
                "Тип (протокол):",
                self.protocol_combo,
            )

            self.protocol_auth_widget = QWidget(self)
            protocol_auth_form = QFormLayout(
                self.protocol_auth_widget
            )
            protocol_auth_form.setContentsMargins(
                0,
                0,
                0,
                0,
            )
            protocol_auth_form.setHorizontalSpacing(18)
            protocol_auth_form.setVerticalSpacing(8)
            protocol_auth_form.setFieldGrowthPolicy(
                QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
            )

            self.protocol_username_edit = QLineEdit()
            self.protocol_username_edit.setMaxLength(128)
            self.protocol_username_edit.setText(
                str(
                    connection.get("provider_username")
                    or ""
                ).strip()
            )
            self.protocol_username_edit.setPlaceholderText(
                "Логин, выданный провайдером"
            )
            protocol_auth_form.addRow(
                "Имя пользователя:",
                self.protocol_username_edit,
            )

            self.protocol_password_edit = QLineEdit()
            self.protocol_password_edit.setMaxLength(256)
            self.protocol_password_edit.setEchoMode(
                QLineEdit.EchoMode.Password
            )
            self.protocol_password_edit.setPlaceholderText(
                "Пароль, выданный провайдером"
            )
            protocol_auth_form.addRow(
                "Пароль:",
                self.protocol_password_edit,
            )

            self.protocol_service_edit = QLineEdit()
            self.protocol_service_edit.setMaxLength(64)
            self.protocol_service_edit.setText(
                str(
                    connection.get("pppoe_service")
                    or ""
                ).strip()
            )
            self.protocol_service_edit.setPlaceholderText(
                "Необязательно"
            )
            protocol_auth_form.addRow(
                "Имя сервиса PPPoE:",
                self.protocol_service_edit,
            )

            self.protocol_server_edit = QLineEdit()
            self.protocol_server_edit.setMaxLength(253)
            self.protocol_server_edit.setText(
                str(
                    connection.get("provider_server")
                    or ""
                ).strip()
            )
            self.protocol_server_edit.setPlaceholderText(
                "Адрес PPTP/L2TP-сервера"
            )
            protocol_auth_form.addRow(
                "Сервер провайдера:",
                self.protocol_server_edit,
            )

            edit_form.addRow(
                "",
                self.protocol_auth_widget,
            )

            self.protocol_note_label = QLabel()
            self.protocol_note_label.setWordWrap(True)
            self.protocol_note_label.setObjectName(
                "internetSettingsNotice"
            )
            edit_form.addRow(
                "",
                self.protocol_note_label,
            )

            self.protocol_combo.currentIndexChanged.connect(
                self._update_protocol_fields
            )
        self.mtu_edit = QLineEdit(
            (
                str(self.original_mtu)
                if self.original_mtu is not None
                else ""
            )
        )
        self.mtu_edit.setPlaceholderText(
            "576–9000"
        )
        self.mtu_edit.setMaxLength(4)
        edit_form.addRow(
            "MTU:",
            self.mtu_edit,
        )

        self.mac_mode_combo: QComboBox | None = None
        self.mac_address_edit: QLineEdit | None = None

        if self.mac_settings_supported:
            self.mac_mode_combo = QComboBox()
            self.mac_mode_combo.addItem(
                "Заводской WAN MAC",
                "factory",
            )
            self.mac_mode_combo.addItem(
                "Указать вручную",
                "manual",
            )

            mac_mode_index = (
                self.mac_mode_combo.findData(
                    self.original_mac_mode
                )
            )

            if mac_mode_index >= 0:
                self.mac_mode_combo.setCurrentIndex(
                    mac_mode_index
                )

            edit_form.addRow(
                "MAC-адрес:",
                self.mac_mode_combo,
            )

            self.mac_address_edit = QLineEdit(
                (
                    self.original_manual_mac
                    if self.original_mac_mode
                    == "manual"
                    else ""
                )
            )
            self.mac_address_edit.setPlaceholderText(
                "Например: 02:11:22:33:44:55"
            )
            self.mac_address_edit.setMaxLength(17)
            self.mac_address_edit.setToolTip(
                "Ручной WAN MAC в формате "
                "AA:BB:CC:DD:EE:FF"
            )
            edit_form.addRow(
                "Ручной MAC:",
                self.mac_address_edit,
            )

            self.mac_mode_combo.currentIndexChanged.connect(
                self._update_mac_fields
            )
            self._update_mac_fields()

            mac_warning = QLabel(
                "Изменение MAC активного WAN может "
                "временно разорвать соединение и обновить "
                "выданный провайдером IP-адрес."
            )
            mac_warning.setWordWrap(True)
            mac_warning.setObjectName(
                "internetSettingsWarning"
            )
            edit_form.addRow("", mac_warning)

        self.ipv4_dhcp_check: QCheckBox | None = None
        self.ipv4_address_edit: QLineEdit | None = None
        self.ipv4_prefix_edit: QLineEdit | None = None
        self.ipv4_gateway_edit: QLineEdit | None = None
        self.dhcp_hostname_edit: QLineEdit | None = None
        self.dhcp_routes_check: QCheckBox | None = None
        self.dhcp_dns_routes_check: QCheckBox | None = None

        if self.ipv4_settings_supported:
            self.ipv4_dhcp_check = QCheckBox(
                "Получать IPv4-адрес автоматически (DHCP)"
            )
            self.ipv4_dhcp_check.setChecked(
                self.original_ipv4_dhcp
            )
            self.ipv4_dhcp_check.setToolTip(
                "DHCP автоматически получает адрес, маску, "
                "DNS и шлюз от провайдера"
            )
            edit_form.addRow(
                "Настройка IPv4:",
                self.ipv4_dhcp_check,
            )

            self.ipv4_address_edit = QLineEdit(
                self.original_ipv4_address
            )
            self.ipv4_address_edit.setPlaceholderText(
                "Например: 192.0.2.10"
            )
            edit_form.addRow(
                "IPv4-адрес:",
                self.ipv4_address_edit,
            )

            prefix_text = (
                str(self.original_ipv4_prefix)
                if self.original_ipv4_prefix is not None
                else ""
            )
            self.ipv4_prefix_edit = QLineEdit(
                prefix_text
            )
            self.ipv4_prefix_edit.setPlaceholderText(
                "1–32, например 24"
            )
            self.ipv4_prefix_edit.setMaxLength(2)
            edit_form.addRow(
                "Длина префикса:",
                self.ipv4_prefix_edit,
            )

            self.ipv4_gateway_edit = QLineEdit(
                self.original_ipv4_gateway
            )
            self.ipv4_gateway_edit.setPlaceholderText(
                "Например: 192.0.2.1"
            )
            edit_form.addRow(
                "Шлюз:",
                self.ipv4_gateway_edit,
            )

            if self.dhcp_client_supported:
                self.dhcp_hostname_edit = QLineEdit(
                    self.original_dhcp_hostname
                )
                self.dhcp_hostname_edit.setMaxLength(63)
                self.dhcp_hostname_edit.setPlaceholderText(
                    "Например: Keenetic"
                )
                self.dhcp_hostname_edit.setToolTip(
                    "Имя, которое DHCP-клиент передаёт "
                    "серверу провайдера"
                )
                edit_form.addRow(
                    "Имя DHCP-клиента:",
                    self.dhcp_hostname_edit,
                )

                self.dhcp_routes_check = QCheckBox(
                    "Принимать маршруты от DHCP-сервера"
                )
                self.dhcp_routes_check.setChecked(
                    self.original_dhcp_routes
                )
                self.dhcp_routes_check.setToolTip(
                    "Разрешить провайдеру передавать "
                    "дополнительные маршруты по DHCP"
                )
                edit_form.addRow(
                    "Маршруты DHCP:",
                    self.dhcp_routes_check,
                )

                self.dhcp_dns_routes_check = QCheckBox(
                    "Создавать маршруты к DNS провайдера"
                )
                self.dhcp_dns_routes_check.setChecked(
                    self.original_dhcp_dns_routes
                )
                self.dhcp_dns_routes_check.setToolTip(
                    "Создавать маршруты к DNS-серверам, "
                    "полученным через этот DHCP-клиент"
                )
                edit_form.addRow(
                    "Маршруты DNS:",
                    self.dhcp_dns_routes_check,
                )

            self.ipv4_dhcp_check.toggled.connect(
                self._update_ipv4_fields
            )
            self._update_ipv4_fields(
                self.original_ipv4_dhcp
            )

            ipv4_warning = QLabel(
                "Изменение IPv4 активного интернет-канала "
                "может временно разорвать соединение с роутером."
            )
            ipv4_warning.setWordWrap(True)
            ipv4_warning.setObjectName(
                "internetSettingsWarning"
            )
            edit_form.addRow("", ipv4_warning)

        self.ping_check_mode_combo: QComboBox | None = None
        self.ping_check_host_edit: QLineEdit | None = None
        self.ping_check_port_spin: QSpinBox | None = None
        self.ping_check_interval_spin: QSpinBox | None = None
        self.ping_check_max_fails_spin: QSpinBox | None = None
        self.ping_check_note_label: QLabel | None = None
        self._last_ping_check_mode = (
            self.original_ping_check_mode
        )

        if self.ping_check_supported:
            ping_section = QLabel(
                "Проверка доступности интернет-канала"
            )
            ping_section.setObjectName(
                "internetSettingsSectionTitle"
            )
            edit_form.addRow("", ping_section)

            self.ping_check_mode_combo = QComboBox()
            self.ping_check_mode_combo.addItem(
                "Выключено",
                "disabled",
            )
            self.ping_check_mode_combo.addItem(
                "Автоматически (Keenetic)",
                "automatic",
            )
            self.ping_check_mode_combo.addItem(
                "ICMP echo (Ping)",
                "icmp",
            )
            self.ping_check_mode_combo.addItem(
                "TCP/TLS — проверка порта",
                "tls",
            )
            self.ping_check_mode_combo.addItem(
                "TCP — проверка порта",
                "connect",
            )

            if self.original_ping_check_mode == "custom":
                self.ping_check_mode_combo.addItem(
                    (
                        "Существующий профиль "
                        "(не изменять)"
                    ),
                    "custom",
                )

            ping_mode_index = (
                self.ping_check_mode_combo.findData(
                    self.original_ping_check_mode
                )
            )

            if ping_mode_index < 0:
                ping_mode_index = 0

            self.ping_check_mode_combo.setCurrentIndex(
                ping_mode_index
            )
            self.ping_check_mode_combo.setToolTip(
                "Автоматический режим соответствует "
                "стандартной проверке веб-интерфейса Keenetic"
            )
            edit_form.addRow(
                "Режим Ping Check:",
                self.ping_check_mode_combo,
            )

            self.ping_check_host_edit = QLineEdit(
                self.original_ping_check_host
            )
            self.ping_check_host_edit.setMaxLength(253)
            self.ping_check_host_edit.setPlaceholderText(
                "Например: 8.8.8.8 или example.com"
            )
            edit_form.addRow(
                "Узел проверки:",
                self.ping_check_host_edit,
            )

            self.ping_check_port_spin = QSpinBox()
            self.ping_check_port_spin.setRange(
                1,
                65535,
            )
            self.ping_check_port_spin.setValue(
                self.original_ping_check_port
            )
            self.ping_check_port_spin.setToolTip(
                "TCP-порт удалённого узла. "
                "Для TLS обычно используется 443, "
                "для DNS по TCP — 53"
            )
            edit_form.addRow(
                "TCP-порт:",
                self.ping_check_port_spin,
            )

            self.ping_check_interval_spin = QSpinBox()
            self.ping_check_interval_spin.setRange(
                3,
                3600,
            )
            self.ping_check_interval_spin.setValue(
                self.original_ping_check_interval
            )
            self.ping_check_interval_spin.setSuffix(
                " с"
            )
            self.ping_check_interval_spin.setToolTip(
                "Период между проверками"
            )
            edit_form.addRow(
                "Интервал:",
                self.ping_check_interval_spin,
            )

            self.ping_check_max_fails_spin = QSpinBox()
            self.ping_check_max_fails_spin.setRange(
                1,
                10,
            )
            self.ping_check_max_fails_spin.setValue(
                self.original_ping_check_max_fails
            )
            self.ping_check_max_fails_spin.setToolTip(
                "Количество последовательных ошибок, "
                "после которых канал считается недоступным"
            )
            edit_form.addRow(
                "Неудачных попыток:",
                self.ping_check_max_fails_spin,
            )

            self.ping_check_note_label = QLabel()
            self.ping_check_note_label.setWordWrap(True)
            self.ping_check_note_label.setObjectName(
                "internetSettingsNotice"
            )
            edit_form.addRow(
                "",
                self.ping_check_note_label,
            )

            self.ping_check_mode_combo.currentIndexChanged.connect(
                self._update_ping_check_fields
            )
            self._update_ping_check_fields()

        self.provider_dns_check = QCheckBox(
            "Использовать DNS-серверы, полученные "
            "от провайдера"
        )
        self.provider_dns_check.setChecked(
            self.original_use_provider_dns
        )
        self.provider_dns_check.setToolTip(
            "Соответствует параметру ip.name-servers "
            "выбранного интерфейса"
        )
        edit_form.addRow(
            "DNS провайдера:",
            self.provider_dns_check,
        )

        primary_dns = (
            self.original_manual_dns[0]
            if len(self.original_manual_dns) >= 1
            else ""
        )
        secondary_dns = (
            self.original_manual_dns[1]
            if len(self.original_manual_dns) >= 2
            else ""
        )

        self.primary_dns_edit = QLineEdit(
            primary_dns
        )
        self.primary_dns_edit.setPlaceholderText(
            "Например: 1.1.1.1 или 2606:4700:4700::1111"
        )
        edit_form.addRow(
            "Основной DNS:",
            self.primary_dns_edit,
        )

        self.secondary_dns_edit = QLineEdit(
            secondary_dns
        )
        self.secondary_dns_edit.setPlaceholderText(
            "Например: 8.8.8.8 или 2001:4860:4860::8888"
        )
        edit_form.addRow(
            "Резервный DNS:",
            self.secondary_dns_edit,
        )

        dns_note_text = (
            "Оставьте оба поля пустыми, чтобы удалить "
            "ручные DNS этого подключения."
        )

        if len(self.original_manual_dns) > 2:
            dns_note_text += (
                "\nНа роутере найдено больше двух записей. "
                "При сохранении лишние DNS будут удалены."
            )

        dns_note = QLabel(
            dns_note_text
        )
        dns_note.setWordWrap(True)
        dns_note.setObjectName(
            "internetSettingsNotice"
        )
        edit_form.addRow("", dns_note)

        mtu_note = QLabel(
            "Изменяйте MTU только при необходимости. "
            "Неправильное значение может нарушить "
            "доступ к отдельным сайтам и сервисам."
        )
        mtu_note.setWordWrap(True)
        mtu_note.setObjectName(
            "internetSettingsWarning"
        )
        edit_form.addRow("", mtu_note)

        content_layout.addLayout(edit_form)

        details_title = QLabel(
            "Текущие параметры"
        )
        details_title.setObjectName(
            "internetSettingsSectionTitle"
        )
        content_layout.addWidget(details_title)

        form = QFormLayout()
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(9)
        form.setFieldGrowthPolicy(
            QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
        )
        form.setRowWrapPolicy(
            QFormLayout.RowWrapPolicy.WrapLongRows
        )

        fields = (
            (
                "Интерфейс",
                self.interface_id,
            ),
            (
                "Тип подключения",
                connection.get("type")
                or connection.get("connection_type"),
            ),
            (
                "Состояние",
                self._status_text(connection),
            ),
            (
                "IPv4-адрес",
                connection.get("address")
                or connection.get("ip"),
            ),
            (
                "IPv6-адрес",
                connection.get("ipv6_address"),
            ),
            (
                "Шлюз",
                connection.get("gateway"),
            ),
            (
                "DNS-серверы",
                connection.get("dns"),
            ),
            (
                "MAC-адрес",
                connection.get("mac"),
            ),
            (
                "Скорость линии",
                self._format_speed(
                    connection.get("link_speed_bps")
                ),
            ),
            (
                "Время подключения",
                connection.get("uptime"),
            ),
            (
                "Источник статистики",
                connection.get("traffic_source"),
            ),
            (
                "Приоритет",
                self._priority_text(connection),
            ),
        )

        for caption, value in fields:
            text = self._text(value)

            if not text:
                continue

            value_label = QLabel(text)
            value_label.setWordWrap(True)
            value_label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            form.addRow(
                f"{caption}:",
                value_label,
            )

        content_layout.addLayout(form)

        content_layout.addStretch(1)
        scroll_area.setWidget(
            scroll_content
        )
        root.addWidget(
            scroll_area,
            1,
        )

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )

        save_button = buttons.button(
            QDialogButtonBox.StandardButton.Save
        )
        self.save_button = save_button
        cancel_button = buttons.button(
            QDialogButtonBox.StandardButton.Cancel
        )

        if save_button is not None:
            save_button.setText("Сохранить")

        if cancel_button is not None:
            cancel_button.setText("Назад")

        buttons.accepted.connect(
            self._validate_and_accept
        )
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        if self.protocol_combo is not None:
            self._update_protocol_fields()

    def _selected_protocol(self) -> str:
        if self.protocol_combo is None:
            return self.current_protocol

        target = str(
            self.protocol_combo.currentData()
            or self.current_protocol
        ).strip().lower()

        return (
            target
            if target in {"none", "pppoe", "pptp", "l2tp"}
            else self.current_protocol
        )

    def _protocol_is_changed(self) -> bool:
        return (
            self.protocol_change_supported
            and self._selected_protocol()
            != self.current_protocol
        )

    def _set_standard_settings_enabled(
        self,
        enabled: bool,
    ) -> None:
        enabled = bool(enabled)

        if self.mac_mode_combo is not None:
            self.mac_mode_combo.setEnabled(enabled)

        if self.mac_address_edit is not None:
            self.mac_address_edit.setEnabled(enabled)

        if self.ipv4_dhcp_check is not None:
            self.ipv4_dhcp_check.setEnabled(enabled)

        for widget in (
            self.ipv4_address_edit,
            self.ipv4_prefix_edit,
            self.ipv4_gateway_edit,
            self.dhcp_hostname_edit,
            self.dhcp_routes_check,
            self.dhcp_dns_routes_check,
            self.ping_check_mode_combo,
            self.ping_check_host_edit,
            self.ping_check_port_spin,
            self.ping_check_interval_spin,
            self.ping_check_max_fails_spin,
        ):
            if widget is not None:
                widget.setEnabled(enabled)

        self.provider_dns_check.setEnabled(enabled)
        self.primary_dns_edit.setEnabled(enabled)
        self.secondary_dns_edit.setEnabled(enabled)

        if enabled:
            self._update_mac_fields()

            if self.ipv4_dhcp_check is not None:
                self._update_ipv4_fields(
                    self.ipv4_dhcp_check.isChecked()
                )

            self._update_ping_check_fields()

    def _update_protocol_fields(
        self,
        _index: int | None = None,
    ) -> None:
        if self.protocol_combo is None:
            return

        previous = self._protocol_previous_target

        if hasattr(self, "mtu_edit"):
            self._protocol_mtu_values[previous] = (
                self.mtu_edit.text().strip()
            )

        target = self._selected_protocol()
        self._protocol_previous_target = target
        changed = target != self.current_protocol
        authenticated = target != "none" and changed

        if self.protocol_auth_widget is not None:
            auth_layout = self.protocol_auth_widget.layout()

            for field in (
                self.protocol_username_edit,
                self.protocol_password_edit,
            ):
                if field is None:
                    continue
                field.setVisible(authenticated)
                label = auth_layout.labelForField(field)
                if label is not None:
                    label.setVisible(authenticated)

            if self.protocol_service_edit is not None:
                visible = target == "pppoe" and changed
                self.protocol_service_edit.setVisible(visible)
                label = auth_layout.labelForField(
                    self.protocol_service_edit
                )
                if label is not None:
                    label.setVisible(visible)

            if self.protocol_server_edit is not None:
                visible = (
                    target in {"pptp", "l2tp"}
                    and changed
                )
                self.protocol_server_edit.setVisible(visible)
                label = auth_layout.labelForField(
                    self.protocol_server_edit
                )
                if label is not None:
                    label.setVisible(visible)

            self.protocol_auth_widget.setVisible(changed)

        default_mtu = {
            "none": 1500,
            "pppoe": 1492,
            "pptp": 1400,
            "l2tp": 1500,
        }[target]

        if hasattr(self, "mtu_edit"):
            target_mtu = self._protocol_mtu_values.get(
                target
            )

            if target_mtu is None:
                target_mtu = (
                    str(self.original_mtu)
                    if (
                        target == self.current_protocol
                        and self.original_mtu is not None
                    )
                    else str(default_mtu)
                )

            if self.mtu_edit.text().strip() != target_mtu:
                self.mtu_edit.setText(target_mtu)

            max_mtu = (
                1492
                if target == "pppoe"
                else 1500
            )
            self.mtu_edit.setPlaceholderText(
                f"576–{max_mtu}"
            )

        self._set_standard_settings_enabled(
            not changed
        )

        if self.protocol_note_label is not None:
            current_title = {
                "none": "IPoE",
                "pppoe": "PPPoE",
                "pptp": "PPTP",
                "l2tp": "L2TP",
            }[self.current_protocol]
            target_title = {
                "none": "IPoE",
                "pppoe": "PPPoE",
                "pptp": "PPTP",
                "l2tp": "L2TP",
            }[target]

            if changed:
                self.protocol_note_label.setText(
                    f"Будет выполнена смена {current_title} → "
                    f"{target_title}. Физический порт, транспортный "
                    "IPv4, WAN MAC, DNS, приоритет и Ping Check "
                    "будут сохранены автоматически. Остальные "
                    "поля временно заблокированы до завершения "
                    "смены протокола."
                )
            else:
                self.protocol_note_label.setText(
                    f"Текущий протокол: {current_title}. "
                    "Выберите другой вариант, чтобы сменить тип "
                    "подключения в этом же окне."
                )

        if self.save_button is not None:
            self.save_button.setText(
                "Сменить тип"
                if changed
                else "Сохранить"
            )
            self.save_button.setToolTip(
                (
                    "Создать новый протокол на существующем "
                    "транспорте и удалить прежний после проверки"
                )
                if changed
                else "Сохранить параметры подключения"
            )

    def _update_wireless_security_fields(
        self,
        _checked: bool | None = None,
    ) -> None:
        if self.wireless_password_edit is None:
            return

        open_network = bool(
            self.wireless_open_network_check is not None
            and self.wireless_open_network_check.isChecked()
        )
        self.wireless_password_edit.setEnabled(
            not open_network
        )

    def _update_ping_check_fields(
        self,
        _index: int | None = None,
    ) -> None:
        mode = (
            str(
                self.ping_check_mode_combo.currentData()
                or "disabled"
            )
            if self.ping_check_mode_combo is not None
            else "disabled"
        )
        manual = mode in {
            "icmp",
            "tls",
            "connect",
        }
        port_enabled = mode in {
            "tls",
            "connect",
        }

        if (
            self.ping_check_port_spin is not None
            and mode != self._last_ping_check_mode
        ):
            if mode == "tls":
                self.ping_check_port_spin.setValue(
                    443
                )
            elif mode == "connect":
                self.ping_check_port_spin.setValue(
                    53
                )

        self._last_ping_check_mode = mode

        for widget in (
            self.ping_check_host_edit,
            self.ping_check_interval_spin,
            self.ping_check_max_fails_spin,
        ):
            if widget is not None:
                widget.setEnabled(manual)

        if self.ping_check_port_spin is not None:
            self.ping_check_port_spin.setEnabled(
                port_enabled
            )

        if self.ping_check_note_label is None:
            return

        if mode == "automatic":
            self.ping_check_note_label.setText(
                "Автоматический режим использует встроенный "
                "профиль Keenetic и проверяет несколько "
                "общедоступных узлов через TCP/443."
            )
        elif mode == "icmp":
            self.ping_check_note_label.setText(
                "ICMP-режим отправляет echo-запросы "
                "указанному IP-адресу или доменному имени."
            )
        elif mode == "tls":
            self.ping_check_note_label.setText(
                "TCP/TLS устанавливает TCP-соединение и "
                "выполняет TLS-проверку. Этот режим лучше "
                "обнаруживает перенаправление на портал "
                "провайдера."
            )
        elif mode == "connect":
            self.ping_check_note_label.setText(
                "TCP-режим проверяет возможность установить "
                "соединение с указанным портом без TLS."
            )
        elif mode == "custom":
            self.ping_check_note_label.setText(
                "На интерфейсе назначен сторонний или "
                "расширенный профиль. Он останется без "
                "изменений, пока не выбран другой режим."
            )
        else:
            self.ping_check_note_label.setText(
                "Проверка доступности для этого подключения "
                "будет отключена."
            )

    def _update_mac_fields(self) -> None:
        if (
            self.mac_mode_combo is None
            or self.mac_address_edit is None
        ):
            return

        self.mac_address_edit.setEnabled(
            self.mac_mode_combo.currentData()
            == "manual"
        )

    def _update_ipv4_fields(
        self,
        automatic: bool,
    ) -> None:
        manual_enabled = not bool(automatic)

        for widget in (
            self.ipv4_address_edit,
            self.ipv4_prefix_edit,
            self.ipv4_gateway_edit,
        ):
            if widget is not None:
                widget.setEnabled(
                    manual_enabled
                )

        for widget in (
            self.dhcp_hostname_edit,
            self.dhcp_routes_check,
            self.dhcp_dns_routes_check,
        ):
            if widget is not None:
                widget.setEnabled(
                    bool(automatic)
                )

    def _show_error(
        self,
        message: str,
    ) -> None:
        from PySide6.QtWidgets import QMessageBox

        box = QMessageBox(self)
        box.setWindowTitle(
            "Проверьте параметры"
        )
        box.setText(message)
        box.setIcon(
            QMessageBox.Icon.Warning
        )
        box.setStandardButtons(
            QMessageBox.StandardButton.Ok
        )

        ok_button = box.button(
            QMessageBox.StandardButton.Ok
        )

        if ok_button is not None:
            ok_button.setText("Хорошо")

        box.exec()
