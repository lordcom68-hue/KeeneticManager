"""Pure presentation and normalization helpers for the WAN settings form."""
from __future__ import annotations

import ipaddress
import re
from typing import Any

from core.network_values import mac_address


def _connection_is_connected(connection: dict[str, Any]) -> bool:
    value = (
        connection.get("connected")
        or connection.get("link")
        or connection.get("status")
    )
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {
        "yes", "true", "up", "online", "connected", "running",
    }


def _connection_is_enabled(connection: dict[str, Any]) -> bool:
    value = connection.get("enabled")
    if value is None:
        state = str(connection.get("state") or "").strip().lower()
        return state not in {"disabled", "off"}
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in {
        "no", "false", "0", "off", "disabled",
    }


class InternetConnectionSettingsFormatting:
    """Keep text/number formatting independent of Qt widgets and form state."""

    @classmethod
    def _normalize_provider_host(
        cls,
        value: str,
    ) -> str:
        text = str(value or "").strip()

        if (
            not text
            or len(text) > 253
            or any(
                character.isspace()
                for character in text
            )
            or "://" in text
            or "/" in text
            or any(
                character in "\r\n\x00"
                for character in text
            )
        ):
            return ""

        try:
            return str(ipaddress.ip_address(text))
        except ValueError:
            pass

        try:
            ascii_name = (
                text.rstrip(".")
                .encode("idna")
                .decode("ascii")
            )
        except UnicodeError:
            return ""

        labels = ascii_name.split(".")

        if not labels:
            return ""

        for label in labels:
            if (
                not label
                or len(label) > 63
                or label.startswith("-")
                or label.endswith("-")
                or any(
                    character
                    not in (
                        "abcdefghijklmnopqrstuvwxyz"
                        "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                        "0123456789-"
                    )
                    for character in label
                )
            ):
                return ""

        return ascii_name.lower()

    @staticmethod
    def _valid_wireless_ssid(value: str) -> bool:
        text = str(value or "")

        if (
            not text
            or any(character in "\r\n\x00" for character in text)
        ):
            return False

        try:
            size = len(text.encode("utf-8"))
        except UnicodeError:
            return False

        return 1 <= size <= 32

    @staticmethod
    def _valid_wireless_password(value: str) -> bool:
        text = str(value or "")

        if any(character in "\r\n\x00" for character in text):
            return False

        if re.fullmatch(r"[0-9A-Fa-f]{64}", text):
            return True

        try:
            return 8 <= len(text.encode("utf-8")) <= 63
        except UnicodeError:
            return False

    @staticmethod
    def _normalize_ping_check_host(
        value: str,
    ) -> str:
        text = str(value or "").strip()

        if (
            not text
            or len(text) > 253
            or any(
                character.isspace()
                for character in text
            )
            or "://" in text
            or "/" in text
        ):
            return ""

        try:
            return str(
                ipaddress.ip_address(text)
            )
        except ValueError:
            pass

        try:
            ascii_name = (
                text.rstrip(".")
                .encode("idna")
                .decode("ascii")
            )
        except UnicodeError:
            return ""

        labels = ascii_name.split(".")

        if not labels:
            return ""

        for label in labels:
            if (
                not label
                or len(label) > 63
                or label.startswith("-")
                or label.endswith("-")
                or any(
                    character
                    not in (
                        "abcdefghijklmnopqrstuvwxyz"
                        "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                        "0123456789-"
                    )
                    for character in label
                )
            ):
                return ""

        return ascii_name.lower()

    _normalize_mac_address = staticmethod(mac_address)

    @staticmethod
    def _parse_mtu(value: Any) -> int | None:
        try:
            mtu = int(float(value))
        except (TypeError, ValueError):
            return None

        return mtu if mtu > 0 else None

    @staticmethod
    def _text(value: Any) -> str:
        if value is None or isinstance(value, bool):
            return ""

        if isinstance(value, (list, tuple, set)):
            items = [
                str(item).strip()
                for item in value
                if str(item).strip()
            ]
            return ", ".join(items)

        if isinstance(value, dict):
            items = [
                str(item).strip()
                for item in value.values()
                if str(item).strip()
            ]
            return ", ".join(items)

        text = str(value).strip()

        if text in {
            "",
            "-",
            "—",
            "None",
            "null",
            "False",
        }:
            return ""

        return text

    @classmethod
    def _status_text(
        cls,
        connection: dict[str, Any],
    ) -> str:
        enabled = _connection_is_enabled(
            connection
        )
        connected = (
            _connection_is_connected(
                connection
            )
        )

        if not enabled:
            return "Выключено"

        if connected:
            return "Подключено"

        return "Нет соединения"

    @staticmethod
    def _format_speed(value: Any) -> str:
        try:
            speed = float(value)
        except (TypeError, ValueError):
            return ""

        if speed <= 0:
            return ""

        if speed >= 1_000_000_000:
            return f"{speed / 1_000_000_000:.1f} Гбит/с"

        if speed >= 1_000_000:
            return f"{speed / 1_000_000:.0f} Мбит/с"

        if speed >= 1_000:
            return f"{speed / 1_000:.0f} Кбит/с"

        return f"{speed:.0f} бит/с"

    @staticmethod
    def _priority_text(
        connection: dict[str, Any],
    ) -> str:
        value = connection.get("global_order")

        try:
            order = int(value)
        except (TypeError, ValueError):
            return ""

        return str(order + 1)
