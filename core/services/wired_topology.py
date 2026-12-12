from __future__ import annotations

import ipaddress
import re
from collections import Counter
from typing import Any

from core.services.interface_service import InterfaceService


class WiredTopology:
    """Read-only interpretation of saved and live switch/Ethernet topology.

    This stateless class complements the full TopologyEngine graph with
    switch-port/VLAN helpers and grouping of cable uplinks. KeeneticClient
    inherits these helpers for compatibility. They never send RCI or change
    router configuration.
    """

    truthy = staticmethod(InterfaceService.truthy)
    interface_is_enabled = staticmethod(InterfaceService.interface_is_enabled)
    normalize_ipv4_text = staticmethod(InterfaceService.normalize_ipv4_text)

    @classmethod
    def correct_switch_port_assignments_from_config(
        cls,
        ports: list[dict[str, Any]],
        interface_config_data: dict[str, Any],
    ) -> None:
        """
        Исправляет назначение портов встроенного коммутатора
        по авторитетной сохранённой конфигурации.

        Некоторые версии KeeneticOS продолжают возвращать
        public=True в show/interface после снятия роли inet.
        Если доверять только runtime-данным, уже возвращённый
        в домашний VLAN LAN-порт ошибочно отображается как WAN.

        Для switch-порта правило однозначно:
            есть роль inet -> WAN;
            роли inet нет  -> LAN.

        Отдельный аппаратный WAN не имеет switchport-конфигурации
        и этим методом не изменяется.
        """
        if not isinstance(ports, list):
            return

        if not isinstance(
            interface_config_data,
            dict,
        ):
            return

        internet_roles = {
            "inet",
            "internet",
            "wan",
        }

        for port in ports:
            if not isinstance(port, dict):
                continue

            if str(
                port.get("kind")
                or "ethernet"
            ).strip().lower() != "ethernet":
                continue

            port_id = str(
                port.get("interface_id")
                or port.get("id")
                or ""
            ).strip()

            if not port_id:
                continue

            port_config = (
                interface_config_data.get(
                    port_id
                )
            )

            if not isinstance(port_config, dict):
                continue

            # Только порты встроенного коммутатора.
            # Отдельный аппаратный WAN здесь не трогаем.
            if not isinstance(
                port_config.get("switchport"),
                dict,
            ):
                continue

            has_internet_role = any(
                str(
                    role.get("role")
                    or ""
                ).strip().lower()
                in internet_roles
                for role in cls.extract_port_roles(
                    port_config
                )
            )

            assignment = (
                "WAN"
                if has_internet_role
                else "LAN"
            )
            port["role"] = assignment

            physical_name = str(
                port.get("physical_name")
                or port.get("name")
                or ""
            ).strip()

            port["description"] = (
                ""
                if physical_name == assignment
                else f"Назначение: {assignment}"
            )

    @classmethod
    def split_config_tokens(
        cls,
        value: Any,
    ) -> list[str]:
        if isinstance(value, list):
            result: list[str] = []

            for item in value:
                result.extend(
                    cls.split_config_tokens(
                        item
                    )
                )

            return list(
                dict.fromkeys(result)
            )

        text = str(value or "").strip()

        if not text:
            return []

        return [
            token.strip()
            for token in text.split(",")
            if token.strip()
        ]

    @classmethod
    def find_home_bridge_id(
        cls,
        interface_config: dict[str, Any],
    ) -> str:
        """Возвращает основной домашний Bridge для Ethernet-порта."""
        bridge0 = interface_config.get("Bridge0")

        if isinstance(bridge0, dict):
            return "Bridge0"

        candidates: list[tuple[int, str]] = []

        for interface_id, item in interface_config.items():
            if not isinstance(item, dict):
                continue

            name = str(interface_id or "").strip()

            if not name.lower().startswith("bridge"):
                continue

            security = item.get("security-level")
            is_private = False

            if isinstance(security, dict):
                is_private = cls.truthy(
                    security.get("private")
                )
            else:
                is_private = (
                    str(security or "").strip().lower()
                    == "private"
                )

            description = str(
                item.get("description")
                or item.get("rename")
                or ""
            ).strip().lower()
            score = 0

            if is_private:
                score += 10

            if any(
                marker in description
                for marker in (
                    "home",
                    "домаш",
                    "lan",
                )
            ):
                score += 5

            if cls.collect_included_interfaces(
                item.get("include")
            ):
                score += 1

            candidates.append((-score, name))

        if not candidates:
            return ""

        return min(candidates)[1]

    @classmethod
    def dedicated_wan_runtime_info(
        cls,
        *,
        transport_id: str,
        interface_data: dict[str, Any],
    ) -> dict[str, Any]:
        """Возвращает физический порт отдельного Ethernet-контроллера."""
        runtime = interface_data.get(transport_id)

        if not isinstance(runtime, dict):
            return {}

        traits = {
            str(value or "").strip().lower()
            for value in (runtime.get("traits") or [])
        }

        if "switch" in traits:
            return {}

        interface_type = str(
            runtime.get("type") or ""
        ).strip().lower()

        if "ethernet" not in interface_type:
            return {}

        raw_port = runtime.get("port")
        port: dict[str, Any] | None = None

        if isinstance(raw_port, dict):
            if raw_port.get("id"):
                port = raw_port
            else:
                candidates = [
                    candidate
                    for candidate in raw_port.values()
                    if isinstance(candidate, dict)
                    and candidate.get("id")
                ]

                if len(candidates) == 1:
                    port = candidates[0]

        if not isinstance(port, dict):
            return {}

        port_id = str(port.get("id") or "").strip()

        if not port_id:
            return {}

        label = str(
            port.get("label")
            or port.get("interface-name")
            or "0"
        ).strip()
        link = str(
            port.get("link")
            or runtime.get("link")
            or "unknown"
        ).strip().lower()

        return {
            "transport_id": transport_id,
            "port_id": port_id,
            "port_label": "WAN",
            "port_number": label or "0",
            "port_display_name": (
                f"WAN (порт {label})"
                if label
                else "WAN"
            ),
            "parent_id": transport_id,
            "link": link,
            "speed": port.get("speed") or runtime.get("speed"),
            "duplex": port.get("duplex") or runtime.get("duplex"),
        }

    @staticmethod
    def group_authenticated_cable_connections(
        *,
        connections: list[dict[str, Any]],
        interface_config_data: dict[str, Any],
    ) -> list[dict[str, Any]]:
        by_id = {
            str(connection.get("interface_id") or "").strip(): connection
            for connection in connections
        }
        hidden_transports: set[str] = set()
        transport_references: Counter[str] | None = None

        for connection in connections:
            interface_id = str(
                connection.get("interface_id") or ""
            ).strip()
            config_item = interface_config_data.get(interface_id)

            if not isinstance(config_item, dict):
                continue

            if not (
                config_item.get("pppoe")
                or re.fullmatch(r"PPPoE\d+", interface_id)
                or re.fullmatch(r"PPTP\d+", interface_id)
                or re.fullmatch(r"L2TP\d+", interface_id)
            ):
                continue

            connect = config_item.get("connect")
            transport_id = (
                str(connect.get("via") or "").strip()
                if isinstance(connect, dict)
                else ""
            )

            if not transport_id:
                continue

            connection["transport_interface_id"] = transport_id
            transport = by_id.get(transport_id)
            transport_config = interface_config_data.get(transport_id)
            transport_is_independent = False

            if isinstance(transport_config, dict):
                transport_ip = transport_config.get("ip")
                transport_is_independent = (
                    isinstance(transport_ip, dict)
                    and isinstance(transport_ip.get("global"), dict)
                )

            # The topology snapshot can have many tunnels. Index all
            # 'via' references once, and do no extra pass if none need it.
            if transport_references is None:
                transport_references = Counter(
                    str(candidate_connect.get("via") or "").strip()
                    for candidate in interface_config_data.values()
                    if isinstance(candidate, dict)
                    and isinstance(candidate_connect := candidate.get("connect"), dict)
                )

            if isinstance(transport, dict):
                connection["transport_name"] = str(
                    transport.get("name")
                    or transport.get("description")
                    or transport_id
                )
                transport_ipv4 = (
                    transport.get("ipv4")
                    or transport.get("ip")
                )

                try:
                    parsed_transport_ipv4 = ipaddress.ip_address(
                        str(transport_ipv4 or "").split("/", 1)[0]
                    )
                except ValueError:
                    parsed_transport_ipv4 = None

                if (
                    parsed_transport_ipv4 is not None
                    and parsed_transport_ipv4.version == 4
                ):
                    connection["transport_ipv4"] = str(
                        transport_ipv4
                    )
                elif transport.get("ipv4_dhcp"):
                    connection["transport_ipv4"] = "DHCP (ожидание)"

                if (
                    not transport_is_independent
                    and transport_references[transport_id] == 1
                ):
                    hidden_transports.add(transport_id)

        return [
            connection
            for connection in connections
            if str(
                connection.get("interface_id") or ""
            ).strip()
            not in hidden_transports
        ]

    @staticmethod
    def extract_port_access_vid(
        port_config: dict[str, Any],
    ) -> int | None:
        switchport = port_config.get(
            "switchport"
        )

        if not isinstance(switchport, dict):
            return None

        access = switchport.get("access")

        if not isinstance(access, dict):
            return None

        try:
            return int(access.get("vid"))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def extract_port_switch_mode(
        port_config: dict[str, Any],
    ) -> str:
        switchport = port_config.get(
            "switchport"
        )

        if not isinstance(switchport, dict):
            return "access"

        raw_modes = switchport.get("mode")

        if isinstance(raw_modes, list):
            for item in raw_modes:
                if not isinstance(item, dict):
                    continue

                mode = str(
                    item.get("mode")
                    or ""
                ).strip().lower()

                if mode:
                    return mode

        if isinstance(raw_modes, dict):
            mode = str(
                raw_modes.get("mode")
                or ""
            ).strip().lower()

            if mode:
                return mode

        return "access"

    @staticmethod
    def extract_port_roles(
        port_config: dict[str, Any],
    ) -> list[dict[str, str]]:
        raw_roles = port_config.get("role")
        result: list[dict[str, str]] = []

        if isinstance(raw_roles, dict):
            raw_roles = [raw_roles]

        if not isinstance(raw_roles, list):
            return result

        for item in raw_roles:
            if not isinstance(item, dict):
                continue

            role = str(
                item.get("role")
                or ""
            ).strip()
            ifor = str(
                item.get("ifor")
                or ""
            ).strip()

            if not role:
                continue

            result.append(
                {
                    "role": role,
                    "ifor": ifor,
                }
            )

        return result

    @classmethod
    def choose_internal_vlan_id(
        cls,
        interface_config: dict[str, Any],
    ) -> int | None:
        used: set[int] = {1}

        for interface_id, item in (
            interface_config.items()
        ):
            match = re.search(
                r"/Vlan(\d+)$",
                str(interface_id),
                flags=re.IGNORECASE,
            )

            if match:
                used.add(
                    int(match.group(1))
                )

            if not isinstance(item, dict):
                continue

            vid = cls.extract_port_access_vid(
                item
            )

            if vid is not None:
                used.add(vid)

            for key in ("ipoe", "iseg"):
                metadata = item.get(key)

                if not isinstance(metadata, dict):
                    continue

                for token in (
                    cls.split_config_tokens(
                        metadata.get("busy-vlan")
                    )
                ):
                    try:
                        used.add(int(token))
                    except ValueError:
                        pass

        for vid in range(2, 4095):
            if vid not in used:
                return vid

        return None

    @staticmethod
    def extract_vlan_interface_parts(
        interface_id: str,
    ) -> tuple[str, int] | None:
        match = re.fullmatch(
            r"(.+)/Vlan(\d+)",
            str(interface_id or "").strip(),
            flags=re.IGNORECASE,
        )

        if match is None:
            return None

        return match.group(1), int(match.group(2))

    @staticmethod
    def collect_included_interfaces(
        value: Any,
    ) -> list[str]:
        result: list[str] = []
        seen: set[str] = set()

        def walk(candidate: Any) -> None:
            if isinstance(candidate, str):
                text = candidate.strip()

                if text and text not in seen:
                    seen.add(text)
                    result.append(text)
                return

            if isinstance(candidate, list):
                for nested in candidate:
                    walk(nested)
                return

            if not isinstance(candidate, dict):
                return

            direct = candidate.get("interface")

            if isinstance(direct, str):
                walk(direct)

            for key, nested in candidate.items():
                if key == "interface":
                    continue

                if isinstance(nested, (dict, list)):
                    walk(nested)

        walk(value)
        return result

    @classmethod
    def find_home_vlan_id(
        cls,
        *,
        parent_id: str,
        provider_port_id: str,
        provider_vlan_id: int,
        interface_config: dict[str, Any],
    ) -> int | None:
        bridge_candidates: list[tuple[int, int]] = []

        for bridge_id, item in interface_config.items():
            if not isinstance(item, dict):
                continue

            included = cls.collect_included_interfaces(
                item.get("include")
            )

            if not included:
                continue

            description = str(
                item.get("description")
                or ""
            ).strip().lower()
            security = item.get("security-level")
            is_private = False

            if isinstance(security, dict):
                is_private = cls.truthy(
                    security.get("private")
                )
            else:
                is_private = (
                    str(security or "")
                    .strip()
                    .lower()
                    == "private"
                )

            score = 0

            if str(bridge_id).lower() == "bridge0":
                score += 4

            if is_private:
                score += 3

            if (
                "home" in description
                or "домаш" in description
            ):
                score += 2

            for included_id in included:
                parts = cls.extract_vlan_interface_parts(
                    included_id
                )

                if parts is None:
                    continue

                included_parent, included_vlan = parts

                if (
                    included_parent == parent_id
                    and included_vlan != provider_vlan_id
                ):
                    bridge_candidates.append(
                        (score, included_vlan)
                    )

        if bridge_candidates:
            best_score = max(score for score, _ in bridge_candidates)
            best_vlans = {
                vlan
                for score, vlan in bridge_candidates
                if score == best_score
            }

            if len(best_vlans) == 1:
                return next(iter(best_vlans))

        sibling_vlans: list[int] = []
        prefix = parent_id + "/"

        for port_id, port_item in interface_config.items():
            if (
                port_id == provider_port_id
                or not str(port_id).startswith(prefix)
                or not isinstance(port_item, dict)
            ):
                continue

            suffix = str(port_id)[len(prefix):]

            if not suffix.isdigit():
                continue

            roles = cls.extract_port_roles(port_item)

            if any(
                str(role.get("role") or "")
                .strip()
                .lower()
                == "inet"
                for role in roles
            ):
                continue

            access_vid = cls.extract_port_access_vid(
                port_item
            )

            if (
                access_vid is not None
                and access_vid != provider_vlan_id
            ):
                sibling_vlans.append(access_vid)

        if sibling_vlans:
            ordered = Counter(sibling_vlans).most_common(2)

            if (
                len(ordered) == 1
                or ordered[0][1] > ordered[1][1]
            ):
                return ordered[0][0]

        return None

    @classmethod
    def find_runtime_ethernet_port(
        cls,
        *,
        interface_runtime: dict[str, Any],
        port_id: str,
        parent_id: str,
    ) -> dict[str, Any]:
        """
        Находит физический порт в show/interface.

        На разных версиях KeeneticOS порт может находиться
        непосредственно по ID либо внутри parent -> port.
        """
        if not isinstance(interface_runtime, dict):
            return {}

        target = str(port_id or "").strip()

        if not target:
            return {}

        direct = interface_runtime.get(target)

        if isinstance(direct, dict):
            return direct

        parents: list[dict[str, Any]] = []
        parent = interface_runtime.get(parent_id)

        if isinstance(parent, dict):
            parents.append(parent)

        parents.extend(
            item
            for key, item in interface_runtime.items()
            if key != parent_id and isinstance(item, dict)
        )

        for candidate_parent in parents:
            raw_ports = candidate_parent.get("port")
            candidates: list[dict[str, Any]] = []

            if isinstance(raw_ports, dict):
                if raw_ports.get("id"):
                    candidates = [raw_ports]
                else:
                    candidates = [
                        item
                        for item in raw_ports.values()
                        if isinstance(item, dict)
                    ]
            elif isinstance(raw_ports, list):
                candidates = [
                    item
                    for item in raw_ports
                    if isinstance(item, dict)
                ]

            for candidate in candidates:
                candidate_id = str(
                    candidate.get("id")
                    or ""
                ).strip()

                if candidate_id == target:
                    return candidate

        return {}

    @classmethod
    def runtime_ethernet_port_state(
        cls,
        *,
        interface_runtime: dict[str, Any],
        port_id: str,
        parent_id: str,
    ) -> dict[str, Any]:
        """Возвращает подтверждённое физическое состояние порта."""
        port = cls.find_runtime_ethernet_port(
            interface_runtime=interface_runtime,
            port_id=port_id,
            parent_id=parent_id,
        )

        if not port:
            return {
                "known": False,
                "active": False,
                "link": "unknown",
                "speed": None,
            }

        link = str(
            port.get("link")
            or ""
        ).strip().lower()
        connected = str(
            port.get("connected")
            or ""
        ).strip().lower()
        state = str(
            port.get("state")
            or ""
        ).strip().lower()

        known = bool(
            link in {"up", "down"}
            or connected in {
                "yes",
                "no",
                "true",
                "false",
                "1",
                "0",
            }
            or state in {"up", "down"}
        )
        active = bool(
            link == "up"
            or connected in {"yes", "true", "1"}
            or (not link and state == "up")
        )

        return {
            "known": known,
            "active": active,
            "link": link or state or "unknown",
            "speed": port.get("speed"),
        }

    @classmethod
    def find_static_ipv4_network_conflict(
        cls,
        *,
        ipv4_settings: Any,
        interface_config: dict[str, Any],
        interface_runtime: dict[str, Any],
    ) -> dict[str, str]:
        if (
            not isinstance(ipv4_settings, dict)
            or cls.truthy(ipv4_settings.get("dhcp"))
        ):
            return {}

        address = cls.normalize_ipv4_text(
            ipv4_settings.get("address")
        )

        try:
            prefix = int(
                ipv4_settings.get("prefix")
            )
            target = ipaddress.IPv4Interface(
                f"{address}/{prefix}"
            ).network
        except (TypeError, ValueError):
            return {}

        for interface_id, runtime_item in (
            interface_runtime.items()
        ):
            if not isinstance(runtime_item, dict):
                continue

            config_item = interface_config.get(
                interface_id
            )

            if isinstance(config_item, dict):
                if (
                    "up" in config_item
                    and not cls.truthy(
                        config_item.get("up")
                    )
                ):
                    continue

            if not cls.interface_is_enabled(runtime_item):
                continue

            security = str(
                runtime_item.get("security-level")
                or ""
            ).strip().lower()

            if not (
                cls.truthy(runtime_item.get("global"))
                or security == "public"
            ):
                continue

            current_address = cls.normalize_ipv4_text(
                runtime_item.get("address")
            )
            current_mask = str(
                runtime_item.get("mask")
                or ""
            ).strip()

            if not current_address or not current_mask:
                continue

            try:
                current_network = ipaddress.IPv4Interface(
                    f"{current_address}/{current_mask}"
                ).network
            except ValueError:
                continue

            if target.overlaps(current_network):
                return {
                    "interface_id": str(interface_id),
                    "network": str(current_network),
                    "target_network": str(target),
                }

        return {}
