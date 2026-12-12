"""Legacy AccessPoint changes, their CLI command lists and rollback."""
from __future__ import annotations

import copy
from typing import Any

from core.services.wifi_network_models import WifiNetworkCapabilities


class WifiLegacyMutationMixin:
    def _create_legacy_network(
        self,
        *,
        ssid: str,
        bands: tuple[str, ...],
        security: str,
        password: str,
        hidden: bool,
        enabled: bool,
        runtime: dict[str, Any],
        config: dict[str, Any],
        capabilities: WifiNetworkCapabilities,
    ) -> tuple[bool, str, dict[str, Any]]:
        if not bands:
            return (
                False,
                "Для KeeneticOS 4 выберите хотя бы один диапазон Wi-Fi.",
                {
                    "preflight_rejected": True,
                    "band_missing": True,
                    "legacy_managed": True,
                },
            )
        unsupported = [
            band for band in bands
            if band not in capabilities.supported_bands
        ]
        if unsupported:
            return (
                False,
                "Роутер не поддерживает выбранные диапазоны: "
                + ", ".join(unsupported),
                {"preflight_rejected": True, "legacy_managed": True},
            )
        duplicates = self._find_network_by_ssid(config, ssid)
        if duplicates:
            return (
                False,
                f"Сеть с SSID «{ssid}» уже существует.",
                {
                    "preflight_rejected": True,
                    "interfaces": duplicates,
                    "legacy_managed": True,
                },
            )
        interfaces = self._select_free_interfaces(
            bands=bands,
            available=capabilities.physical_available_slots,
        )
        if len(interfaces) != len(bands):
            return (
                False,
                "Нет свободной физической точки доступа для одного "
                "из выбранных диапазонов.",
                {
                    "preflight_rejected": True,
                    "legacy_managed": True,
                    "available_slots": {
                        band: list(values)
                        for band, values
                        in capabilities.physical_available_slots.items()
                    },
                },
            )

        bridge_id = capabilities.home_bridge_id
        target_by_band = {
            self.band_from_interface(interface_id): interface_id
            for interface_id in interfaces
        }
        follow_target = target_by_band.get("2.4", "")
        commands: list[dict[str, Any]] = []
        for interface_id in interfaces:
            band = self.band_from_interface(interface_id)
            commands.extend(
                self._legacy_configure_interface_commands(
                    interface_id=interface_id,
                    ssid=ssid,
                    security=security,
                    password=password,
                    hidden=hidden,
                    enabled=enabled,
                    change_password=(security != "open"),
                    follow_target=(
                        follow_target if band == "5" else ""
                    ),
                )
            )
            commands.append(
                self._legacy_bridge_command(
                    bridge_id,
                    interface_id,
                    include=True,
                )
            )
        commands.append({"system": {"configuration": {"save": {}}}})

        success, message = self.client.execute_rci_batch(
            commands,
            operation_name="Не удалось создать legacy Wi-Fi сеть",
        )
        if not success:
            self._cleanup_legacy_interfaces(
                interfaces,
                config=config,
                operation_name="Откат создания legacy Wi-Fi сети",
            )
            return False, message, {
                "interfaces": interfaces,
                "legacy_managed": True,
            }

        verified, verify_message = self.verify_network(
            interfaces=interfaces,
            expected_ssid=ssid,
            expected_enabled=enabled,
        )
        if not verified:
            rollback_ok, rollback_message = self._cleanup_legacy_interfaces(
                interfaces,
                config=config,
                operation_name="Откат создания legacy Wi-Fi сети",
            )
            return (
                False,
                "Проверка созданной legacy-сети не пройдена: "
                + verify_message
                + (
                    " Изменения отменены."
                    if rollback_ok
                    else " Откат не подтверждён: " + rollback_message
                ),
                {
                    "interfaces": interfaces,
                    "legacy_managed": True,
                    "rolled_back": rollback_ok,
                },
            )

        self._forget_cached_interfaces(interfaces)
        return (
            True,
            f"Wi-Fi сеть «{ssid}» создана в legacy-режиме.",
            {
                "interfaces": interfaces,
                "bands": list(bands),
                "legacy_managed": True,
                "mws_managed": False,
            },
        )

    def _update_legacy_network(
        self,
        *,
        interfaces: list[str],
        current_bands: tuple[str, ...],
        requested_bands: tuple[str, ...],
        ssid: str,
        security: str,
        password: str,
        hidden: bool,
        change_password: bool,
        change_security: bool,
        config: dict[str, Any],
        runtime: dict[str, Any],
    ) -> tuple[bool, str, dict[str, Any]]:
        protected = any(
            (self._access_point_index(interface_id) or 0) < 2
            for interface_id in interfaces
        )
        bands_changed = set(current_bands) != set(requested_bands)
        if protected and bands_changed:
            return (
                False,
                "У системной сети KeeneticOS 4 можно изменить имя, "
                "безопасность и состояние, но не состав диапазонов.",
                {
                    "preflight_rejected": True,
                    "protected": interfaces,
                    "legacy_managed": True,
                },
            )

        capabilities = self.capabilities(
            interface_data=runtime,
            interface_config_data=config,
        )
        unsupported = [
            band for band in requested_bands
            if band not in capabilities.supported_bands
        ]
        if unsupported:
            return (
                False,
                "Роутер не поддерживает выбранные диапазоны: "
                + ", ".join(unsupported),
                {"preflight_rejected": True, "legacy_managed": True},
            )

        current_by_band: dict[str, str] = {}
        for interface_id in interfaces:
            band = self.band_from_interface(interface_id)
            if band != "unknown" and band not in current_by_band:
                current_by_band[band] = interface_id

        target_by_band: dict[str, str] = {}
        preferred_indices = {
            index
            for index in (
                self._access_point_index(interface_id)
                for interface_id in interfaces
            )
            if index is not None
        }
        for band in requested_bands:
            existing = current_by_band.get(band)
            if existing:
                target_by_band[band] = existing
                continue
            candidates = list(
                capabilities.physical_available_slots.get(band, ())
            )
            preferred = next(
                (
                    candidate
                    for candidate in candidates
                    if self._access_point_index(candidate)
                    in preferred_indices
                ),
                "",
            )
            selected = preferred or (candidates[0] if candidates else "")
            if not selected:
                return (
                    False,
                    "Нет свободной физической точки доступа для "
                    f"диапазона {self.BAND_TITLES.get(band, band)}.",
                    {
                        "preflight_rejected": True,
                        "legacy_managed": True,
                        "unavailable_band": band,
                    },
                )
            target_by_band[band] = selected
            index = self._access_point_index(selected)
            if index is not None:
                preferred_indices.add(index)

        targets = [target_by_band[band] for band in requested_bands]
        removed = [
            interface_id for interface_id in interfaces
            if interface_id not in targets
        ]
        affected = self._normalize_interfaces([*interfaces, *targets])
        previous_state = self._capture_legacy_state(
            affected,
            config=config,
            runtime=runtime,
        )
        bridge_id = self._legacy_bridge_for_interfaces(
            config,
            interfaces,
        ) or capabilities.home_bridge_id
        network_enabled = any(
            self._interface_observed_state(
                runtime.get(interface_id),
                config.get(interface_id),
            ) is True
            for interface_id in interfaces
        )
        existing_password = next(
            (
                self._config_password(config.get(interface_id) or {})
                for interface_id in interfaces
                if self._config_password(config.get(interface_id) or {})
            ),
            "",
        )
        effective_password = password or existing_password
        added = [item for item in targets if item not in interfaces]
        if security != "open" and added and not effective_password:
            return (
                False,
                "Для добавления нового диапазона в legacy-режиме "
                "введите пароль WPA2 ещё раз.",
                {
                    "preflight_rejected": True,
                    "password_required": True,
                    "legacy_managed": True,
                },
            )

        follow_target = target_by_band.get("2.4", "")
        commands: list[dict[str, Any]] = []
        expected_states: dict[str, bool] = {}
        for band in requested_bands:
            interface_id = target_by_band[band]
            old_state = self._interface_observed_state(
                runtime.get(interface_id),
                config.get(interface_id),
            )
            desired_state = (
                bool(old_state)
                if interface_id in interfaces and old_state is not None
                else network_enabled
            )
            expected_states[interface_id] = desired_state
            commands.extend(
                self._legacy_configure_interface_commands(
                    interface_id=interface_id,
                    ssid=ssid,
                    security=security,
                    password=effective_password,
                    hidden=hidden,
                    enabled=desired_state,
                    change_password=(
                        change_password
                        or change_security
                        or interface_id in added
                    ),
                    follow_target=(
                        follow_target if band == "5" else ""
                    ),
                )
            )
            commands.append(
                self._legacy_bridge_command(
                    bridge_id,
                    interface_id,
                    include=True,
                )
            )

        for interface_id in removed:
            commands.extend(
                self._legacy_cleanup_interface_commands(
                    interface_id,
                    bridge_ids=self._legacy_interface_bridges(
                        config,
                        interface_id,
                    ),
                )
            )
        commands.append({"system": {"configuration": {"save": {}}}})

        success, message = self.client.execute_rci_batch(
            commands,
            operation_name="Не удалось изменить legacy Wi-Fi сеть",
        )
        if not success:
            rollback_ok, rollback_message = self._rollback_legacy_state(
                previous_state
            )
            return False, message, {
                "interfaces": interfaces,
                "legacy_managed": True,
                "rolled_back": rollback_ok,
                "rollback_message": rollback_message,
            }

        verified, verify_message = self.verify_network(
            interfaces=targets,
            expected_ssid=ssid,
            expected_enabled=None,
            expected_interface_states=expected_states,
        )
        removed_verified, removed_message = self.verify_deleted(removed)
        if not verified or not removed_verified:
            rollback_ok, rollback_message = self._rollback_legacy_state(
                previous_state
            )
            return (
                False,
                "Проверка legacy-сети не пройдена: "
                + "; ".join(
                    part for part in (verify_message, removed_message)
                    if part and part != "Сеть удалена."
                )
                + (
                    " Исходные параметры восстановлены."
                    if rollback_ok
                    else " Откат не подтверждён: " + rollback_message
                ),
                {
                    "interfaces": targets,
                    "legacy_managed": True,
                    "rolled_back": rollback_ok,
                },
            )

        self._forget_cached_interfaces(affected)
        return (
            True,
            f"Wi-Fi сеть «{ssid}» изменена в legacy-режиме.",
            {
                "interfaces": targets,
                "previous_interfaces": interfaces,
                "bands": list(requested_bands),
                "legacy_managed": True,
                "mws_managed": False,
            },
        )

    def _set_legacy_network_enabled(
        self,
        interfaces: list[str],
        enabled: bool,
    ) -> tuple[bool, str, dict[str, Any]]:
        config = self.client.interface_service.read_config(required=False)
        runtime = self.client.interface_service.read_runtime(required=False)
        previous_state = self._capture_legacy_state(
            interfaces,
            config=config,
            runtime=runtime,
        )
        ordered = sorted(
            interfaces,
            key=lambda interface_id: bool(
                self._legacy_follow_target(config.get(interface_id) or {})
            ),
            reverse=not enabled,
        )
        commands = [
            {
                "parse": (
                    "interface "
                    + self.client.quote_cli_argument(interface_id)
                    + (" up" if enabled else " no up")
                )
            }
            for interface_id in ordered
        ]
        commands.append({"system": {"configuration": {"save": {}}}})
        success, message = self.client.execute_rci_batch(
            commands,
            operation_name=(
                "Не удалось включить legacy Wi-Fi сеть"
                if enabled
                else "Не удалось выключить legacy Wi-Fi сеть"
            ),
        )
        if not success:
            rollback_ok, rollback_message = self._rollback_legacy_state(
                previous_state
            )
            return False, message, {
                "interfaces": interfaces,
                "legacy_managed": True,
                "rolled_back": rollback_ok,
                "rollback_message": rollback_message,
            }
        ssid = self._first_text(
            config.get(interfaces[0]) or {},
            ("ssid", "network-name"),
        )
        verified, verify_message = self.verify_network(
            interfaces=interfaces,
            expected_ssid=ssid,
            expected_enabled=enabled,
        )
        if not verified:
            rollback_ok, rollback_message = self._rollback_legacy_state(
                previous_state
            )
            return False, (
                "Команда принята, но состояние legacy-сети не подтверждено: "
                + verify_message
                + (
                    " Исходное состояние восстановлено."
                    if rollback_ok
                    else " Откат не подтверждён: " + rollback_message
                )
            ), {
                "interfaces": interfaces,
                "legacy_managed": True,
                "rolled_back": rollback_ok,
            }
        return True, (
            "Legacy Wi-Fi сеть включена."
            if enabled
            else "Legacy Wi-Fi сеть выключена."
        ), {
            "interfaces": interfaces,
            "enabled": enabled,
            "legacy_managed": True,
        }

    def _delete_legacy_network(
        self,
        interfaces: list[str],
    ) -> tuple[bool, str, dict[str, Any]]:
        if any(
            (self._access_point_index(interface_id) or 0) < 2
            for interface_id in interfaces
        ):
            return (
                False,
                "Основную и гостевую системные сети удалять нельзя.",
                {
                    "preflight_rejected": True,
                    "protected": interfaces,
                    "legacy_managed": True,
                },
            )
        config = self.client.interface_service.read_config(required=False)
        runtime = self.client.interface_service.read_runtime(required=False)
        previous_state = self._capture_legacy_state(
            interfaces,
            config=config,
            runtime=runtime,
        )
        success, message = self._cleanup_legacy_interfaces(
            interfaces,
            config=config,
            operation_name="Не удалось удалить legacy Wi-Fi сеть",
        )
        if not success:
            rollback_ok, rollback_message = self._rollback_legacy_state(
                previous_state
            )
            return False, message, {
                "interfaces": interfaces,
                "legacy_managed": True,
                "rolled_back": rollback_ok,
                "rollback_message": rollback_message,
            }
        verified, verify_message = self.verify_deleted(interfaces)
        if not verified:
            rollback_ok, rollback_message = self._rollback_legacy_state(
                previous_state
            )
            return False, (
                "Удаление legacy-сети не подтверждено: "
                + verify_message
                + (
                    " Сеть восстановлена."
                    if rollback_ok
                    else " Восстановление не подтверждено: "
                    + rollback_message
                )
            ), {
                "interfaces": interfaces,
                "legacy_managed": True,
                "rolled_back": rollback_ok,
            }
        self._forget_cached_interfaces(interfaces)
        return True, "Legacy Wi-Fi сеть удалена.", {
            "interfaces": interfaces,
            "legacy_managed": True,
        }

    def _legacy_configure_interface_commands(
        self,
        *,
        interface_id: str,
        ssid: str,
        security: str,
        password: str,
        hidden: bool,
        enabled: bool,
        change_password: bool,
        follow_target: str = "",
    ) -> list[dict[str, Any]]:
        interface_arg = self.client.quote_cli_argument(interface_id)
        commands: list[dict[str, Any]] = [
            {
                "parse": (
                    f"interface {interface_arg} ssid "
                    + self.client.quote_cli_argument(ssid)
                )
            }
        ]
        commands.extend(
            self._security_commands(
                interface_arg=interface_arg,
                security=security,
                password=password,
                change_password=change_password,
            )
        )
        commands.append(
            {
                "parse": (
                    f"interface {interface_arg} hide-ssid"
                    if hidden
                    else f"interface {interface_arg} no hide-ssid"
                )
            }
        )
        if self.band_from_interface(interface_id) == "5":
            commands.append(
                {
                    "parse": (
                        f"interface {interface_arg} follow access-point "
                        + self.client.quote_cli_argument(follow_target)
                        if follow_target
                        else (
                            f"interface {interface_arg} "
                            "no follow access-point"
                        )
                    )
                }
            )
        commands.append(
            {
                "parse": (
                    f"interface {interface_arg} up"
                    if enabled
                    else f"interface {interface_arg} no up"
                )
            }
        )
        return commands

    def _legacy_cleanup_interface_commands(
        self,
        interface_id: str,
        *,
        bridge_ids: list[str],
    ) -> list[dict[str, Any]]:
        interface_arg = self.client.quote_cli_argument(interface_id)
        commands: list[dict[str, Any]] = []
        for bridge_id in bridge_ids:
            commands.append(
                self._legacy_bridge_command(
                    bridge_id,
                    interface_id,
                    include=False,
                )
            )
        commands.extend(
            [
                {"parse": f"interface {interface_arg} no up"},
                {
                    "parse": (
                        f"interface {interface_arg} no follow access-point"
                    )
                },
                {"parse": f"interface {interface_arg} no hide-ssid"},
                {
                    "parse": (
                        f"interface {interface_arg} "
                        "no authentication wpa-psk"
                    )
                },
                {"parse": f"interface {interface_arg} encryption disable"},
                {"parse": f"interface {interface_arg} no ssid"},
            ]
        )
        return commands

    def _cleanup_legacy_interfaces(
        self,
        interfaces: list[str],
        *,
        config: dict[str, Any],
        operation_name: str,
    ) -> tuple[bool, str]:
        commands: list[dict[str, Any]] = []
        for interface_id in interfaces:
            commands.extend(
                self._legacy_cleanup_interface_commands(
                    interface_id,
                    bridge_ids=self._legacy_interface_bridges(
                        config,
                        interface_id,
                    ),
                )
            )
        commands.append({"system": {"configuration": {"save": {}}}})
        return self.client.execute_rci_batch(
            commands,
            operation_name=operation_name,
        )

    def _capture_legacy_state(
        self,
        interfaces: list[str],
        *,
        config: dict[str, Any],
        runtime: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "interfaces": {
                interface_id: {
                    "config": copy.deepcopy(
                        config.get(interface_id)
                        if isinstance(config.get(interface_id), dict)
                        else {}
                    ),
                    "enabled": self._interface_observed_state(
                        runtime.get(interface_id),
                        config.get(interface_id),
                    ),
                    "bridges": self._legacy_interface_bridges(
                        config,
                        interface_id,
                    ),
                }
                for interface_id in interfaces
            }
        }

    def _rollback_legacy_state(
        self,
        state: dict[str, Any],
    ) -> tuple[bool, str]:
        raw_interfaces = state.get("interfaces")
        if not isinstance(raw_interfaces, dict):
            return False, "Исходное состояние legacy-сети отсутствует."
        current_config = self.client.interface_service.read_config(
            required=False
        )
        commands: list[dict[str, Any]] = []
        for interface_id, raw_state in raw_interfaces.items():
            if not isinstance(raw_state, dict):
                continue
            bridge_ids = set(
                self._legacy_interface_bridges(
                    current_config,
                    str(interface_id),
                )
            )
            bridge_ids.update(
                str(value)
                for value in raw_state.get("bridges") or []
                if str(value).strip()
            )
            commands.extend(
                self._legacy_cleanup_interface_commands(
                    str(interface_id),
                    bridge_ids=sorted(bridge_ids),
                )
            )

        for interface_id, raw_state in raw_interfaces.items():
            if not isinstance(raw_state, dict):
                continue
            old_config = raw_state.get("config")
            if not isinstance(old_config, dict):
                continue
            old_ssid = self._first_text(
                old_config,
                ("ssid", "network-name"),
            )
            if not self.valid_ssid(old_ssid):
                continue
            old_security = self._config_security_mode(old_config)
            old_password = self._config_password(old_config)
            enabled = raw_state.get("enabled")
            commands.extend(
                self._legacy_configure_interface_commands(
                    interface_id=str(interface_id),
                    ssid=old_ssid,
                    security=(
                        "open" if old_security == "open" else "wpa2"
                    ),
                    password=old_password,
                    hidden=self._config_hidden(old_config),
                    enabled=bool(enabled),
                    change_password=bool(old_password),
                    follow_target=self._legacy_follow_target(old_config),
                )
            )
            for bridge_id in raw_state.get("bridges") or []:
                commands.append(
                    self._legacy_bridge_command(
                        str(bridge_id),
                        str(interface_id),
                        include=True,
                    )
                )
        commands.append({"system": {"configuration": {"save": {}}}})
        return self.client.execute_rci_batch(
            commands,
            operation_name="Восстановление legacy Wi-Fi сети",
        )

    def _legacy_bridge_command(
        self,
        bridge_id: str,
        interface_id: str,
        *,
        include: bool,
    ) -> dict[str, Any]:
        bridge_arg = self.client.quote_cli_argument(bridge_id)
        interface_arg = self.client.quote_cli_argument(interface_id)
        return {
            "parse": (
                ("interface " if include else "no interface ")
                + bridge_arg
                + " include "
                + interface_arg
            )
        }

    @classmethod
    def _legacy_include_values(cls, value: Any) -> list[str]:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        if isinstance(value, dict):
            direct = value.get("interface")
            if isinstance(direct, str) and direct.strip():
                return [direct.strip()]
            result: list[str] = []
            for nested in value.values():
                result.extend(cls._legacy_include_values(nested))
            return list(dict.fromkeys(result))
        if isinstance(value, (list, tuple, set)):
            result: list[str] = []
            for nested in value:
                result.extend(cls._legacy_include_values(nested))
            return list(dict.fromkeys(result))
        return []

    @classmethod
    def _legacy_interface_bridges(
        cls,
        config: dict[str, Any],
        interface_id: str,
    ) -> list[str]:
        result: list[str] = []
        target = str(interface_id).casefold()
        for bridge_id, item in config.items():
            if (
                not str(bridge_id).casefold().startswith("bridge")
                or not isinstance(item, dict)
            ):
                continue
            included = {
                value.casefold()
                for value in cls._legacy_include_values(item.get("include"))
            }
            if target in included:
                result.append(str(bridge_id))
        return result

    @classmethod
    def _legacy_bridge_for_interfaces(
        cls,
        config: dict[str, Any],
        interfaces: list[str],
    ) -> str:
        for interface_id in interfaces:
            bridges = cls._legacy_interface_bridges(config, interface_id)
            if bridges:
                return bridges[0]
        return ""

    @staticmethod
    def _legacy_follow_target(config_item: dict[str, Any]) -> str:
        follow = config_item.get("follow")
        if isinstance(follow, dict):
            return str(follow.get("access-point") or "").strip()
        return ""

    def _security_commands(
        self,
        *,
        interface_arg: str,
        security: str,
        password: str,
        change_password: bool,
    ) -> list[dict[str, Any]]:
        if security == "open":
            return [
                {"parse": f"interface {interface_arg} no authentication wpa-psk"},
                {"parse": f"interface {interface_arg} encryption disable"},
            ]

        commands = [
            {"parse": f"interface {interface_arg} encryption enable"},
            {"parse": f"interface {interface_arg} encryption wpa2"},
        ]
        if change_password:
            commands.insert(
                0,
                {
                    "parse": (
                        f"interface {interface_arg} authentication wpa-psk "
                        + self.client.quote_cli_argument(password)
                    )
                },
            )
        return commands

    @classmethod
    def _select_free_interfaces(
        cls,
        *,
        bands: tuple[str, ...],
        available: dict[str, tuple[str, ...]],
    ) -> list[str]:
        if not bands:
            return []

        by_band: dict[str, dict[int, str]] = {}
        for band in bands:
            index_map: dict[int, str] = {}
            for interface_id in available.get(band, ()):
                index = cls._access_point_index(interface_id)
                if index is not None:
                    index_map[index] = interface_id
            by_band[band] = index_map

        common_indices: set[int] | None = None
        for index_map in by_band.values():
            indices = set(index_map)
            common_indices = (
                indices
                if common_indices is None
                else common_indices & indices
            )

        if common_indices:
            index = min(common_indices)
            return [by_band[band][index] for band in bands]

        selected: list[str] = []
        for band in bands:
            index_map = by_band.get(band) or {}
            if not index_map:
                return []
            selected.append(index_map[min(index_map)])
        return selected
