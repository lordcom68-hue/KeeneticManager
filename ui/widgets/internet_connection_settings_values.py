"""WAN form validation and payload construction, separate from widget layout."""
from __future__ import annotations

import ipaddress
import re
from typing import Any

from ui.widgets.internet_connection_settings_formatting import InternetConnectionSettingsFormatting


class InternetConnectionSettingsValues(InternetConnectionSettingsFormatting):
    """Compute original and proposed settings from the form's existing controls.

    Access to controls is supplied by the dialog; this module does not own
    widget creation, signals or layout.
    """

    def _validated_protocol_change(
        self,
        *,
        description: str,
    ) -> dict[str, Any] | None:
        if not self._protocol_is_changed():
            return None

        target = self._selected_protocol()
        mtu_text = self.mtu_edit.text().strip()

        try:
            mtu = int(mtu_text)
        except ValueError:
            self._show_error(
                "MTU должен быть целым числом."
            )
            return None

        max_mtu = 1492 if target == "pppoe" else 1500

        if not 576 <= mtu <= max_mtu:
            self._show_error(
                f"Для выбранного протокола MTU должен "
                f"быть от 576 до {max_mtu}."
            )
            return None

        result: dict[str, Any] = {
            "target_protocol": target,
            "description": description,
            "mtu": mtu,
        }

        if target == "none":
            return result

        if (
            self.protocol_username_edit is None
            or self.protocol_password_edit is None
        ):
            self._show_error(
                "Поля авторизации провайдера не созданы."
            )
            return None

        username = (
            self.protocol_username_edit.text()
            .strip()
        )
        password = self.protocol_password_edit.text()
        protocol_title = target.upper()

        if not username:
            self._show_error(
                f"Укажите имя пользователя {protocol_title}."
            )
            return None

        if not password:
            self._show_error(
                f"Укажите пароль {protocol_title}."
            )
            return None

        if any(
            character in "\r\n\x00"
            for character in username + password
        ):
            self._show_error(
                "Учётные данные содержат недопустимые символы."
            )
            return None

        result.update(
            {
                "username": username,
                "password": password,
            }
        )

        if target == "pppoe":
            service = (
                self.protocol_service_edit.text().strip()
                if self.protocol_service_edit is not None
                else ""
            )

            if any(
                character in "\r\n\x00"
                for character in service
            ):
                self._show_error(
                    "Имя сервиса содержит недопустимые символы."
                )
                return None

            result["service"] = service
        else:
            server = self._normalize_provider_host(
                (
                    self.protocol_server_edit.text()
                    if self.protocol_server_edit is not None
                    else ""
                )
            )

            if not server:
                self._show_error(
                    f"Укажите корректный адрес "
                    f"{protocol_title}-сервера."
                )
                return None

            result["server"] = server

        return result

    def protocol_change_settings(
        self,
    ) -> dict[str, Any] | None:
        if self._protocol_change_settings is None:
            return None

        return dict(self._protocol_change_settings)

    def _validated_wireless_isp_changes(
        self,
    ) -> dict[str, Any] | None:
        if not self.wireless_isp_settings_supported:
            return {}

        if (
            self.wireless_ssid_edit is None
            or self.wireless_open_network_check is None
            or self.wireless_password_edit is None
            or self.wireless_bssid_edit is None
        ):
            return {}

        result: dict[str, Any] = {}
        ssid = self.wireless_ssid_edit.text()

        if not self._valid_wireless_ssid(ssid):
            self._show_error(
                "SSID Wireless ISP должен занимать от 1 до 32 байт."
            )
            return None

        if ssid != self.original_wireless_ssid:
            result["ssid"] = ssid

        open_network = (
            self.wireless_open_network_check.isChecked()
        )
        password = self.wireless_password_edit.text()

        if open_network:
            if not self.original_wireless_open_network:
                result["open_network"] = True
        else:
            protection_changed = (
                open_network
                != self.original_wireless_open_network
            )

            if password:
                if not self._valid_wireless_password(password):
                    self._show_error(
                        "Пароль WPA/WPA2 должен содержать 8–63 "
                        "символа или 64 шестнадцатеричные цифры."
                    )
                    return None
                result["password"] = password
                if protection_changed:
                    result["open_network"] = False
            elif protection_changed:
                self._show_error(
                    "Для перехода с открытой сети на защищённую "
                    "укажите новый пароль Wi-Fi."
                )
                return None

        bssid = (
            self.wireless_bssid_edit.text()
            .strip()
            .upper()
            .replace("-", ":")
        )

        if bssid and not re.fullmatch(
            r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}",
            bssid,
        ):
            self._show_error(
                "BSSID должен иметь вид AA:BB:CC:DD:EE:FF."
            )
            return None

        if bssid != self.original_wireless_bssid:
            result["bssid"] = bssid

        return result

    def _validate_and_accept(self) -> None:
        if not self.interface_id:
            self._show_error(
                "Не удалось определить интерфейс."
            )
            return

        description = (
            self.description_edit.text()
            .strip()
        )

        if not description:
            self._show_error(
                "Пользовательское имя не может быть пустым."
            )
            return

        if self._protocol_is_changed():
            protocol_settings = (
                self._validated_protocol_change(
                    description=description,
                )
            )

            if protocol_settings is None:
                return

            self._protocol_change_settings = (
                protocol_settings
            )
            self.accept()
            return

        mtu_text = self.mtu_edit.text().strip()
        mtu: int | None = None

        if mtu_text:
            try:
                mtu = int(mtu_text)
            except ValueError:
                self._show_error(
                    "MTU должен быть целым числом."
                )
                return

            if not 576 <= mtu <= 9000:
                self._show_error(
                    "MTU должен находиться в диапазоне "
                    "от 576 до 9000."
                )
                return

        use_provider_dns = (
            self.provider_dns_check.isChecked()
        )

        manual_dns = self._validated_manual_dns()

        if manual_dns is None:
            return

        ipv4_settings = (
            self._validated_ipv4_settings()
        )

        if ipv4_settings is None:
            return

        dhcp_client_settings = (
            self._validated_dhcp_client_settings()
        )

        if dhcp_client_settings is None:
            return

        mac_settings = (
            self._validated_mac_settings()
        )

        if mac_settings is None:
            return

        ping_check_settings = (
            self._validated_ping_check_settings()
        )

        if ping_check_settings is None:
            return

        wireless_isp_changes = (
            self._validated_wireless_isp_changes()
        )

        if wireless_isp_changes is None:
            return

        if (
            description == self.original_description
            and mtu == self.original_mtu
            and use_provider_dns
            == self.original_use_provider_dns
            and manual_dns
            == self.original_manual_dns
            and ipv4_settings
            == self._original_ipv4_settings()
            and dhcp_client_settings
            == self._original_dhcp_client_settings()
            and mac_settings
            == self._original_mac_settings()
            and ping_check_settings
            == self._original_ping_check_settings()
            and not wireless_isp_changes
        ):
            self.reject()
            return

        self.accept()

    def changes(self) -> dict[str, Any]:
        if self._protocol_change_settings is not None:
            return {}

        result: dict[str, Any] = {}

        description = (
            self.description_edit.text()
            .strip()
        )

        if description != self.original_description:
            result["description"] = description

        mtu_text = self.mtu_edit.text().strip()
        mtu = (
            int(mtu_text)
            if mtu_text
            else None
        )

        if mtu != self.original_mtu:
            result["mtu"] = mtu

        use_provider_dns = (
            self.provider_dns_check.isChecked()
        )

        if (
            use_provider_dns
            != self.original_use_provider_dns
        ):
            result[
                "use_provider_dns"
            ] = use_provider_dns

        manual_dns = self._validated_manual_dns()

        if manual_dns is None:
            return result

        if manual_dns != self.original_manual_dns:
            result["manual_dns"] = manual_dns

        ipv4_settings = (
            self._validated_ipv4_settings()
        )

        if (
            ipv4_settings is not None
            and ipv4_settings
            != self._original_ipv4_settings()
        ):
            result["ipv4"] = ipv4_settings

        dhcp_client_settings = (
            self._validated_dhcp_client_settings()
        )

        if (
            dhcp_client_settings is not None
            and dhcp_client_settings
            != self._original_dhcp_client_settings()
        ):
            result[
                "dhcp_client"
            ] = dhcp_client_settings

        mac_settings = (
            self._validated_mac_settings()
        )

        if (
            mac_settings is not None
            and mac_settings
            != self._original_mac_settings()
        ):
            result["mac"] = mac_settings

        ping_check_settings = (
            self._validated_ping_check_settings()
        )

        if (
            ping_check_settings is not None
            and ping_check_settings
            != self._original_ping_check_settings()
        ):
            result[
                "ping_check"
            ] = ping_check_settings

        wireless_isp_changes = (
            self._validated_wireless_isp_changes()
        )

        if wireless_isp_changes:
            result["wireless_isp"] = (
                wireless_isp_changes
            )

        return result

    def _original_ping_check_settings(
        self,
    ) -> dict[str, Any]:
        if not self.ping_check_supported:
            return {}

        if self.original_ping_check_mode == "disabled":
            return {
                "mode": "disabled",
            }

        if self.original_ping_check_mode == "automatic":
            return {
                "mode": "automatic",
            }

        if self.original_ping_check_mode == "custom":
            return {
                "mode": "custom",
                "profile": (
                    self.original_ping_check_profile
                ),
            }

        result = {
            "mode": self.original_ping_check_mode,
            "host": self.original_ping_check_host,
            "interval": (
                self.original_ping_check_interval
            ),
            "max_fails": (
                self.original_ping_check_max_fails
            ),
        }

        if self.original_ping_check_mode in {
            "tls",
            "connect",
        }:
            result["port"] = (
                self.original_ping_check_port
            )

        return result

    def _validated_ping_check_settings(
        self,
    ) -> dict[str, Any] | None:
        if not self.ping_check_supported:
            return {}

        if self.ping_check_mode_combo is None:
            return {}

        mode = str(
            self.ping_check_mode_combo.currentData()
            or "disabled"
        )

        if mode == "disabled":
            return {
                "mode": "disabled",
            }

        if mode == "automatic":
            return {
                "mode": "automatic",
            }

        if mode == "custom":
            return self._original_ping_check_settings()

        if mode not in {
            "icmp",
            "tls",
            "connect",
        }:
            self._show_error(
                "Выбран неизвестный режим Ping Check."
            )
            return None

        if (
            self.ping_check_host_edit is None
            or self.ping_check_interval_spin is None
            or self.ping_check_max_fails_spin is None
        ):
            self._show_error(
                "Поля Ping Check не созданы."
            )
            return None

        host = self._normalize_ping_check_host(
            self.ping_check_host_edit.text()
        )

        if not host:
            self._show_error(
                "Укажите корректный IP-адрес или имя "
                "узла для Ping Check."
            )
            return None

        result = {
            "mode": mode,
            "host": host,
            "interval": (
                self.ping_check_interval_spin.value()
            ),
            "max_fails": (
                self.ping_check_max_fails_spin.value()
            ),
        }

        if mode in {
            "tls",
            "connect",
        }:
            if self.ping_check_port_spin is None:
                self._show_error(
                    "Поле TCP-порта не создано."
                )
                return None

            result["port"] = (
                self.ping_check_port_spin.value()
            )

        return result

    def _original_mac_settings(
        self,
    ) -> dict[str, Any]:
        if not self.mac_settings_supported:
            return {}

        if self.original_mac_mode == "manual":
            return {
                "mode": "manual",
                "address": self.original_manual_mac,
            }

        return {
            "mode": "factory",
        }

    def _validated_mac_settings(
        self,
    ) -> dict[str, Any] | None:
        if not self.mac_settings_supported:
            return {}

        if (
            self.mac_mode_combo is None
            or self.mac_address_edit is None
        ):
            self._show_error(
                "Поля настройки MAC не созданы."
            )
            return None

        mode = str(
            self.mac_mode_combo.currentData()
            or "factory"
        )

        if mode == "factory":
            return {
                "mode": "factory",
            }

        normalized = self._normalize_mac_address(
            self.mac_address_edit.text()
        )

        if not normalized:
            self._show_error(
                "Укажите MAC-адрес в формате "
                "AA:BB:CC:DD:EE:FF."
            )
            return None

        octets = [
            int(part, 16)
            for part in normalized.split(":")
        ]

        if normalized in {
            "00:00:00:00:00:00",
            "FF:FF:FF:FF:FF:FF",
        }:
            self._show_error(
                "Нельзя использовать нулевой или "
                "широковещательный MAC-адрес."
            )
            return None

        if octets[0] & 1:
            self._show_error(
                "Нельзя использовать групповой "
                "(multicast) MAC-адрес."
            )
            return None

        return {
            "mode": "manual",
            "address": normalized,
        }

    def _original_dhcp_client_settings(
        self,
    ) -> dict[str, Any]:
        if not self.dhcp_client_supported:
            return {}

        return {
            "hostname": self.original_dhcp_hostname,
            "routes": self.original_dhcp_routes,
            "dns_routes": (
                self.original_dhcp_dns_routes
            ),
        }

    def _validated_dhcp_client_settings(
        self,
    ) -> dict[str, Any] | None:
        if not self.dhcp_client_supported:
            return {}

        if (
            self.ipv4_dhcp_check is None
            or not self.ipv4_dhcp_check.isChecked()
        ):
            # При ручном IPv4 параметры DHCP-клиента
            # не применяются и не считаются изменёнными.
            return self._original_dhcp_client_settings()

        if (
            self.dhcp_hostname_edit is None
            or self.dhcp_routes_check is None
            or self.dhcp_dns_routes_check is None
        ):
            self._show_error(
                "Поля DHCP-клиента не созданы."
            )
            return None

        hostname = (
            self.dhcp_hostname_edit.text()
            .strip()
        )

        if not hostname:
            self._show_error(
                "Имя DHCP-клиента не может быть пустым."
            )
            return None

        if len(hostname) > 63:
            self._show_error(
                "Имя DHCP-клиента не должно превышать "
                "63 символа."
            )
            return None

        allowed = set(
            "abcdefghijklmnopqrstuvwxyz"
            "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
            "0123456789-."
        )

        if (
            any(
                character not in allowed
                for character in hostname
            )
            or hostname.startswith(("-", "."))
            or hostname.endswith(("-", "."))
        ):
            self._show_error(
                "Имя DHCP-клиента может содержать только "
                "латинские буквы, цифры, точки и дефисы."
            )
            return None

        return {
            "hostname": hostname,
            "routes": (
                self.dhcp_routes_check.isChecked()
            ),
            "dns_routes": (
                self.dhcp_dns_routes_check.isChecked()
            ),
        }

    def _original_ipv4_settings(
        self,
    ) -> dict[str, Any]:
        if not self.ipv4_settings_supported:
            return {}

        if self.original_ipv4_dhcp:
            return {
                "dhcp": True,
            }

        return {
            "dhcp": False,
            "address": self.original_ipv4_address,
            "prefix": self.original_ipv4_prefix,
            "gateway": self.original_ipv4_gateway,
        }

    def _validated_ipv4_settings(
        self,
    ) -> dict[str, Any] | None:
        if not self.ipv4_settings_supported:
            return {}

        if self.ipv4_dhcp_check is None:
            return {}

        if self.ipv4_dhcp_check.isChecked():
            return {
                "dhcp": True,
            }

        if (
            self.ipv4_address_edit is None
            or self.ipv4_prefix_edit is None
            or self.ipv4_gateway_edit is None
        ):
            self._show_error(
                "Поля IPv4 не созданы."
            )
            return None

        address_text = (
            self.ipv4_address_edit.text()
            .strip()
        )
        prefix_text = (
            self.ipv4_prefix_edit.text()
            .strip()
        )
        gateway_text = (
            self.ipv4_gateway_edit.text()
            .strip()
        )

        if not address_text:
            self._show_error(
                "Укажите ручной IPv4-адрес."
            )
            return None

        if not prefix_text:
            self._show_error(
                "Укажите длину префикса IPv4."
            )
            return None

        if not gateway_text:
            self._show_error(
                "Укажите IPv4-адрес шлюза."
            )
            return None

        try:
            address = ipaddress.ip_address(
                address_text
            )
        except ValueError:
            self._show_error(
                "Некорректный IPv4-адрес."
            )
            return None

        if not isinstance(
            address,
            ipaddress.IPv4Address,
        ):
            self._show_error(
                "В поле IPv4-адреса указан IPv6."
            )
            return None

        try:
            prefix = int(prefix_text)
        except ValueError:
            self._show_error(
                "Длина префикса должна быть целым числом."
            )
            return None

        if not 1 <= prefix <= 32:
            self._show_error(
                "Длина префикса должна быть от 1 до 32."
            )
            return None

        try:
            gateway = ipaddress.ip_address(
                gateway_text
            )
        except ValueError:
            self._show_error(
                "Некорректный IPv4-адрес шлюза."
            )
            return None

        if not isinstance(
            gateway,
            ipaddress.IPv4Address,
        ):
            self._show_error(
                "В поле шлюза указан IPv6."
            )
            return None

        return {
            "dhcp": False,
            "address": str(address),
            "prefix": prefix,
            "gateway": str(gateway),
        }

    def _manual_dns_values(self) -> list[str]:
        values = [
            self.primary_dns_edit.text().strip(),
            self.secondary_dns_edit.text().strip(),
        ]

        return [
            value
            for value in values
            if value
        ]

    def _validated_manual_dns(
        self,
    ) -> list[str] | None:
        values = self._manual_dns_values()
        normalized: list[str] = []

        for value in values:
            try:
                address = ipaddress.ip_address(
                    value
                )
            except ValueError:
                self._show_error(
                    (
                        f"Некорректный DNS-адрес: {value}. "
                        "Введите IPv4 или IPv6 адрес."
                    )
                )
                return None

            text = str(address)

            if text in normalized:
                self._show_error(
                    "Основной и резервный DNS не должны "
                    "совпадать."
                )
                return None

            normalized.append(text)

        return normalized
