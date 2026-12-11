from __future__ import annotations

import copy
import re
from typing import Any

from core.rci.capabilities import RouterCapabilities
from core.services.wifi_network_models import WifiLogicalSnapshot, WifiUpdateTarget
from core.services.wifi_network_models import WifiNetworkCapabilities as WifiNetworkCapabilities
from core.services.wifi_legacy_mutations import WifiLegacyMutationMixin
from core.services.wifi_network_apply import WifiNetworkApplyMixin
from core.services.wifi_network_preflight import WifiNetworkPreflightMixin
from core.services.wifi_network_read_service import WifiNetworkReadMixin
from core.services.wifi_network_verification import WifiNetworkVerificationMixin



class WiFiNetworkService(
    WifiNetworkReadMixin,
    WifiLegacyMutationMixin,
    WifiNetworkVerificationMixin,
    WifiNetworkPreflightMixin,
    WifiNetworkApplyMixin,
):
    """
    Чтение и управление домашними Wi‑Fi сетями Keenetic.

    Сервис отделяет от KeeneticClient:
    - сбор сетей и клиентов;
    - сохранение выключенных сетей;
    - расчёт активности клиентов;
    - создание, изменение и удаление точек доступа.
    """

    CONFIG_ENDPOINT = "show/sc/interface"
    RUNTIME_ENDPOINT = "show/interface"
    LOGICAL_CONFIG_QUERY = {
        "show": {"sc": {"mws": {"wlan": {}}}}
    }
    LOGICAL_RUNTIME_QUERY = {
        "show": {"mws": {"wlan": {}}}
    }
    LOGICAL_CACHE_TTL_SECONDS = 15.0
    LOGICAL_TOGGLE_VERIFY_ATTEMPTS = 16
    LOGICAL_TOGGLE_VERIFY_DELAY_SECONDS = 0.5
    LOGICAL_SAVED_VERIFY_ATTEMPTS = 5
    LOGICAL_SAVED_VERIFY_DELAY_SECONDS = 0.4

    BAND_TO_MASTER = {
        "2.4": "WifiMaster0",
        "5": "WifiMaster1",
        "6": "WifiMaster2",
    }
    BAND_TITLES = {
        "2.4": "2,4 ГГц",
        "5": "5 ГГц",
        "6": "6 ГГц",
    }
    BAND_TO_MWS = {
        "2.4": "0",
        "5": "1",
        "6": "2",
    }
    MWS_TO_BAND = {
        "0": "2.4",
        "1": "5",
        "2": "6",
    }
    FIRST_ADDITIONAL_SLOT_INDEX = 2
    MWS_SECURITY_ENCRYPTION = {
        "open": "none",
        "owe": "owe",
        "wpa2": "wpa2",
        "wpa2_wpa3": "wpa2+3",
        "wpa3": "wpa3",
    }
    MWS_SECURITY_OPTIONS = (
        ("WPA2-PSK", "wpa2"),
        ("WPA2/WPA3-PSK (смешанный)", "wpa2_wpa3"),
        ("WPA3-SAE", "wpa3"),
        ("OWE (открытая с шифрованием)", "owe"),
        ("Открытая сеть (без шифрования)", "open"),
    )
    LEGACY_SECURITY_OPTIONS = (
        ("WPA2-PSK", "wpa2"),
        ("Открытая сеть", "open"),
    )
    PASSWORD_SECURITY_MODES = frozenset(
        {"wpa2", "wpa2_wpa3", "wpa3"}
    )

    def __init__(self, client: Any) -> None:
        self.client = client
        self.known_networks: dict[str, dict[str, Any]] = {}
        self.client_counters: dict[
            str,
            tuple[float, float, float, float, float],
        ] = {}
        self.client_inventory: list[dict[str, Any]] = []
        self.client_port_bindings: dict[str, dict[str, Any]] = {}
        self._logical_snapshot = WifiLogicalSnapshot(
            config={},
            runtime={},
        )
        self._logical_snapshot_time = 0.0
        self._logical_management_supported: bool | None = None
        self._logical_capability_signature: tuple[Any, ...] | None = None

    # ------------------------------------------------------------------
    # Read model
    # ------------------------------------------------------------------
    @staticmethod
    def sort_networks(
        networks: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        group_order = {
            "Основная сеть": 0,
            "Гостевая сеть": 1,
            "Проводные подключения": 2,
            "Другая Wi-Fi сеть": 3,
        }
        return sorted(
            networks,
            key=lambda network: (
                group_order.get(str(network.get("group") or ""), 9),
                str(
                    network.get("ssid")
                    or network.get("name")
                    or ""
                ).lower(),
            ),
        )

    # ------------------------------------------------------------------
    # Validation and command planning
    # ------------------------------------------------------------------
    @staticmethod
    def normalize_bands(value: Any) -> tuple[str, ...]:
        if isinstance(value, str):
            values = [value]
        elif isinstance(value, (list, tuple, set)):
            values = list(value)
        else:
            values = []

        result: list[str] = []
        for item in values:
            text = str(item or "").strip().lower().replace(",", ".")
            normalized = ""
            if text in {"2.4", "2.4ghz", "2.4 ггц", "2"}:
                normalized = "2.4"
            elif text in {"5", "5ghz", "5 ггц"}:
                normalized = "5"
            elif text in {"6", "6ghz", "6 ггц"}:
                normalized = "6"
            if normalized and normalized not in result:
                result.append(normalized)
        return tuple(result)

    @staticmethod
    def valid_ssid(value: Any) -> bool:
        text = str(value or "").strip()
        return bool(text) and len(text.encode("utf-8")) <= 32 and "\n" not in text

    @staticmethod
    def valid_password(value: Any, *, required: bool = True) -> bool:
        text = str(value or "")
        if not text:
            return not required
        if len(text) == 64 and re.fullmatch(r"[0-9A-Fa-f]{64}", text):
            return True
        return 8 <= len(text) <= 63 and "\n" not in text

    @classmethod
    def normalize_security_mode(cls, value: Any) -> str:
        text = str(value or "").strip().casefold()
        compact = text.replace("-psk", "").replace("-sae", "")
        compact = compact.replace(" ", "").replace("_", "")
        if compact in {"open", "none", "disabled"}:
            return "open"
        if compact == "owe" or compact.startswith("owe("):
            return "owe"
        if compact in {
            "wpa2+3",
            "wpa2+wpa3",
            "wpa2/wpa3",
            "wpa2-3",
        } or ("wpa2" in compact and "wpa3" in compact):
            return "wpa2_wpa3"
        if compact == "wpa3" or compact.startswith("wpa3"):
            return "wpa3"
        if "wpa2" in compact:
            return "wpa2"
        return text

    @classmethod
    def security_uses_password(cls, security: Any) -> bool:
        return (
            cls.normalize_security_mode(security)
            in cls.PASSWORD_SECURITY_MODES
        )

    @classmethod
    def mws_encryption_value(cls, security: Any) -> str:
        normalized = cls.normalize_security_mode(security)
        return cls.MWS_SECURITY_ENCRYPTION.get(normalized, normalized)

    def create_network(
        self,
        settings: dict[str, Any],
    ) -> tuple[bool, str, dict[str, Any]]:
        if not self._session_ready():
            return False, "Нет активной сессии с роутером.", {}

        ssid = str(settings.get("ssid") or "").strip()
        bands = self.normalize_bands(settings.get("bands"))
        security = self.normalize_security_mode(
            settings.get("security") or "wpa2"
        )
        password = str(settings.get("password") or "")
        hidden = bool(settings.get("hidden", False))
        enabled = bool(settings.get("enabled", True)) and bool(bands)

        validation_error = self._validate_settings(
            ssid=ssid,
            bands=bands,
            security=security,
            password=password,
            password_required=self.security_uses_password(security),
            allow_empty_bands=True,
        )
        if validation_error:
            return False, validation_error, {"preflight_rejected": True}

        runtime = self.client.interface_service.read_runtime(required=False)
        config = self.client.interface_service.read_config(required=False)
        logical = self.read_logical_snapshot(force=True)
        capabilities = self.capabilities(
            interface_data=runtime,
            interface_config_data=config,
        )
        if self._logical_management_supported is False:
            if security not in {"wpa2", "open"}:
                return (
                    False,
                    "Этот режим безопасности доступен только для "
                    "сетей MWS на совместимых версиях KeeneticOS.",
                    {
                        "preflight_rejected": True,
                        "unsupported_legacy_security": True,
                    },
                )
            if not capabilities.legacy_supported:
                return (
                    False,
                    "Этот роутер не предоставляет поддерживаемый "
                    "способ создания Wi-Fi сетей.",
                    {
                        "preflight_rejected": True,
                        "mws_unsupported": True,
                    },
                )
            return self._create_legacy_network(
                ssid=ssid,
                bands=bands,
                security=security,
                password=password,
                hidden=hidden,
                enabled=enabled,
                runtime=runtime,
                config=config,
                capabilities=capabilities,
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
                {"preflight_rejected": True},
            )

        duplicate_interfaces = self._find_network_by_ssid(config, ssid)
        duplicate_profile = self._find_logical_profile_by_ssid(
            logical.config,
            ssid,
        )
        if duplicate_interfaces or duplicate_profile:
            return (
                False,
                f"Сеть с SSID «{ssid}» уже существует.",
                {
                    "preflight_rejected": True,
                    "interfaces": duplicate_interfaces,
                    "mws_profile_id": duplicate_profile,
                },
            )

        expected_interfaces = self._select_free_interfaces(
            bands=bands,
            available=capabilities.available_slots,
        )
        if len(expected_interfaces) != len(bands):
            return (
                False,
                "Нет свободной точки доступа для одного из диапазонов.",
                {
                    "preflight_rejected": True,
                    "available_slots": {
                        band: list(values)
                        for band, values
                        in capabilities.available_slots.items()
                    },
                },
            )

        profile_id = self._next_logical_profile_id(logical)
        create_command = self._build_logical_create_command(
            profile_id=profile_id,
            bridge_id=capabilities.home_bridge_id,
            bands=bands,
            ssid=ssid,
            password=password,
            security=security,
            hidden=hidden,
            enabled=enabled,
            existing_profiles=logical.config,
        )
        command_profile = create_command["mws"]["wlan"]
        command_fields = sorted(command_profile)
        commands = [
            create_command,
            {"system": {"configuration": {"save": {}}}},
        ]
        success, message = self.client.execute_rci_batch(
            commands,
            operation_name="Не удалось создать Wi-Fi сеть",
        )
        self._invalidate_logical_snapshot()
        if not success:
            rollback_ok, rollback_message = self._rollback_created_profile(
                profile_id
            )
            return (
                False,
                message,
                {
                    "mws_profile_id": profile_id,
                    "mws_command_fields": command_fields,
                    "rolled_back": rollback_ok,
                    "rollback_message": rollback_message,
                },
            )

        verified, verify_message, actual_interfaces = (
            self.verify_logical_network(
                profile_id=profile_id,
                expected_ssid=ssid,
                expected_bands=bands,
                expected_enabled=enabled,
                expected_security=security,
            )
        )
        if not verified:
            rollback_ok, rollback_message = self._rollback_created_profile(
                profile_id
            )
            return (
                False,
                "Проверка созданной сети не пройдена: "
                + verify_message
                + (
                    " Изменения автоматически отменены."
                    if rollback_ok
                    else " Автоматический откат не подтверждён: "
                    + rollback_message
                ),
                {
                    "mws_profile_id": profile_id,
                    "mws_command_fields": command_fields,
                    "expected_interfaces": expected_interfaces,
                    "interfaces": actual_interfaces,
                    "rolled_back": rollback_ok,
                },
            )

        self._forget_cached_interfaces(actual_interfaces)
        return (
            True,
            f"Wi-Fi сеть «{ssid}» создана.",
            {
                "mws_profile_id": profile_id,
                "mws_command_fields": command_fields,
                "interfaces": actual_interfaces,
                "expected_interfaces": expected_interfaces,
                "bands": list(bands),
                "mws_managed": True,
            },
        )

    def update_network(
        self,
        interface_ids: list[str],
        settings: dict[str, Any],
    ) -> tuple[bool, str, dict[str, Any]]:
        interfaces = self._normalize_interfaces(interface_ids)
        requested_profile_id = str(
            settings.get("mws_profile_id") or ""
        ).strip()
        if not interfaces and not requested_profile_id:
            return False, "Не указаны интерфейсы Wi-Fi сети.", {}
        if not self._session_ready():
            return False, "Нет активной сессии с роутером.", {}

        ssid = str(settings.get("ssid") or "").strip()
        security = self.normalize_security_mode(
            settings.get("security") or "wpa2"
        )
        password = str(settings.get("password") or "")
        hidden = bool(settings.get("hidden", False))
        bands_provided = "bands" in settings
        requested_bands = self.normalize_bands(
            settings.get("bands")
        )
        existing_interface_bands = tuple(
            band
            for band in (
                self.band_from_interface(item)
                for item in interfaces
            )
            if band != "unknown"
        )
        change_password = bool(
            settings.get("change_password", bool(password))
        )
        change_security = bool(
            settings.get("change_security", False)
        )

        validation_error = self._validate_settings(
            ssid=ssid,
            bands=(
                requested_bands
                if bands_provided
                else existing_interface_bands
            ),
            security=security,
            password=password,
            password_required=(
                self.security_uses_password(security)
                and change_password
            ),
            allow_empty_bands=bands_provided,
        )
        if validation_error:
            return (
                False,
                validation_error,
                {"preflight_rejected": True},
            )

        target = self._read_update_target(interfaces, requested_profile_id, ssid)
        if not isinstance(target, WifiUpdateTarget):
            return target
        config, runtime = target.config, target.runtime
        logical_snapshot = target.logical_snapshot
        profile_id, profile_config = target.profile_id, target.profile_config
        profile_interfaces = target.profile_interfaces
        mapped_profiles = target.mapped_profiles
        old_ssid = target.old_ssid
        ssid_changed = bool(old_ssid and old_ssid != ssid)
        configured_profile_bands = self._logical_profile_bands(
            profile_config
        )
        current_bands = (
            configured_profile_bands
            if profile_id
            else tuple(dict.fromkeys(existing_interface_bands))
        )
        effective_bands = (
            requested_bands
            if bands_provided
            else current_bands
        )
        bands_changed = bool(
            bands_provided
            and set(effective_bands) != set(current_bands)
        )

        legacy_mode = bool(
            self._legacy_mode_supported() and not profile_id
        )
        if legacy_mode:
            if security not in {"wpa2", "open"}:
                return (
                    False,
                    "Этот режим безопасности нельзя применить к "
                    "legacy Wi-Fi сети.",
                    {
                        "preflight_rejected": True,
                        "unsupported_legacy_security": True,
                    },
                )
            if not effective_bands:
                return (
                    False,
                    "Для KeeneticOS 4 выберите хотя бы один диапазон Wi-Fi.",
                    {
                        "preflight_rejected": True,
                        "band_missing": True,
                        "legacy_managed": True,
                    },
                )
            return self._update_legacy_network(
                interfaces=interfaces,
                current_bands=current_bands,
                requested_bands=effective_bands,
                ssid=ssid,
                security=security,
                password=password,
                hidden=hidden,
                change_password=change_password,
                change_security=change_security,
                config=config,
                runtime=runtime,
            )

        if bands_changed and not profile_id:
            return (
                False,
                "Изменение диапазонов доступно только для сети, "
                "которой управляет профиль MWS.",
                {
                    "preflight_rejected": True,
                    "logical_profile_missing": True,
                    "interfaces": interfaces,
                },
            )

        if bands_changed:
            rejected = self._check_band_change_capacity(target, effective_bands, current_bands)
            if rejected is not None:
                return rejected
        if mapped_profiles is None:
            mapped_profiles = self.configured_logical_profile_interfaces(logical_snapshot)
        preserved_interfaces = self._normalize_interfaces(
            [
                *interfaces,
                *[
                    interface_id
                    for mapped_interfaces in mapped_profiles.values()
                    for interface_id in mapped_interfaces
                ],
            ]
        )

        protected_system = any(
            (self._access_point_index(interface_id) or 0) < 2
            for interface_id in interfaces
        )
        if ssid_changed and protected_system and not profile_id:
            return (
                False,
                "Логический профиль системной Wi-Fi сети не найден. "
                "Изменение остановлено, чтобы имя в веб-интерфейсе "
                "и в эфире не разошлось.",
                {
                    "preflight_rejected": True,
                    "logical_profile_missing": True,
                    "interfaces": interfaces,
                },
            )

        previous_state = self._capture_update_state(
            config=config,
            runtime=runtime,
            interfaces=interfaces,
            preserved_interfaces=preserved_interfaces,
            profile_id=profile_id,
            profile_config=profile_config,
            profile_interfaces=profile_interfaces,
            change_password=change_password,
            change_security=change_security,
        )
        runtime_profile = logical_snapshot.runtime.get(profile_id)
        if not isinstance(runtime_profile, dict):
            runtime_profile = {}
        logical_enabled = self._logical_saved_enabled(profile_config)
        if logical_enabled is None:
            logical_enabled = self._logical_profile_enabled(
                profile_config,
                runtime_profile,
            )
        previous_state.update(
            {
                "bands_changed": bands_changed,
                "logical_bands": list(current_bands),
                "logical_enabled": bool(logical_enabled),
            }
        )

        if bands_changed:
            return self._update_network_bands(
                ssid=ssid,
                bands=effective_bands,
                security=security,
                password=password,
                hidden=hidden,
                change_password=change_password,
                change_security=change_security,
                profile_id=profile_id,
                profile_config=profile_config,
                profile_interfaces=profile_interfaces or interfaces,
                previous_state=previous_state,
            )

        return self._apply_network_settings(
            interfaces=interfaces,
            profile_id=profile_id,
            profile_config=profile_config,
            ssid=ssid,
            security=security,
            password=password,
            hidden=hidden,
            current_bands=current_bands,
            change_password=change_password,
            change_security=change_security,
            previous_state=previous_state,
        )

    def set_network_enabled(
        self,
        network_reference: Any,
        enabled: bool,
    ) -> tuple[bool, str, dict[str, Any]]:
        if not self._session_ready():
            return False, "Нет активной сессии с роутером.", {}

        logical = self.read_logical_snapshot(force=True)
        profile_id, interfaces, profile = self._resolve_logical_reference(
            network_reference,
            logical,
        )
        if not profile_id:
            legacy_requested = bool(
                isinstance(network_reference, dict)
                and network_reference.get("legacy_managed", False)
            )
            if (
                interfaces
                and self._legacy_mode_supported()
                and legacy_requested
            ):
                return self._set_legacy_network_enabled(
                    interfaces,
                    bool(enabled),
                )
            return (
                False,
                "Логический профиль Wi-Fi сети не найден. "
                "Управление остановлено, чтобы ползунок Keenetic "
                "и физические точки доступа не разошлись.",
                {
                    "preflight_rejected": True,
                    "logical_profile_missing": True,
                    "interfaces": interfaces,
                },
            )

        if enabled and not self._logical_profile_bands(profile):
            return (
                False,
                "Сначала назначьте сети диапазон 2,4 или 5 ГГц.",
                {
                    "preflight_rejected": True,
                    "band_missing": True,
                    "mws_profile_id": profile_id,
                    "interfaces": interfaces,
                },
            )

        commands = self._logical_toggle_commands(
            profile_id,
            bool(enabled),
        )
        success, message = self.client.execute_rci_batch(
            commands,
            operation_name=(
                "Не удалось включить Wi-Fi сеть"
                if enabled
                else "Не удалось выключить Wi-Fi сеть"
            ),
        )
        self._invalidate_logical_snapshot()
        if not success:
            return (
                False,
                message,
                {
                    "mws_profile_id": profile_id,
                    "interfaces": interfaces,
                },
            )

        saved_verified, saved_message = (
            self.verify_saved_logical_enabled(
                profile_id,
                bool(enabled),
            )
        )
        full_profile_fallback = False
        fallback_message = ""

        # On some recovered profiles the short MWS toggle is accepted
        # but does not materialize in show/sc/mws/wlan. Re-send the
        # existing saved profile as a full patch with only enable changed.
        # This mirrors the web editor and preserves every other setting.
        if not saved_verified and isinstance(profile, dict):
            fallback_commands = self._logical_full_toggle_commands(
                profile_id,
                profile,
                bool(enabled),
            )
            fallback_ok, fallback_message = (
                self.client.execute_rci_batch(
                    fallback_commands,
                    operation_name=(
                        "Не удалось закрепить включение Wi-Fi сети"
                        if enabled
                        else "Не удалось закрепить выключение Wi-Fi сети"
                    ),
                )
            )
            full_profile_fallback = bool(fallback_ok)
            self._invalidate_logical_snapshot()
            if fallback_ok:
                saved_verified, saved_message = (
                    self.verify_saved_logical_enabled(
                        profile_id,
                        bool(enabled),
                    )
                )

        physical_changed, physical_failures = (
            self._set_mapped_access_points_enabled(
                profile_id,
                interfaces,
                bool(enabled),
            )
        )
        self._invalidate_logical_snapshot()

        verified, verify_message = self.verify_logical_enabled(
            profile_id,
            bool(enabled),
            interfaces=interfaces,
        )

        self._record_logical_event(
            (
                "Состояние Wi-Fi сети подтверждено."
                if verified
                else "Команда принята, полная синхронизация ожидается."
            ),
            profile_id=profile_id,
            requested_enabled=bool(enabled),
            verified=verified,
            verification_message=verify_message,
            extra_details={
                "saved_verified": bool(saved_verified),
                "saved_verification_message": saved_message,
                "full_profile_fallback": bool(full_profile_fallback),
                "fallback_message": fallback_message,
                "physical_changed": physical_changed,
                "physical_failures": physical_failures,
            },
        )

        self._forget_cached_interfaces(interfaces)

        if physical_failures:
            return (
                False,
                (
                    "Логическая команда отправлена, но не удалось "
                    "изменить состояние связанных точек доступа: "
                    + "; ".join(physical_failures)
                ),
                {
                    "mws_profile_id": profile_id,
                    "interfaces": interfaces,
                    "enabled": bool(enabled),
                    "mws_managed": True,
                    "verified": bool(verified),
                    "verification_pending": not verified,
                    "full_profile_fallback": bool(full_profile_fallback),
                    "physical_changed": physical_changed,
                    "physical_failures": physical_failures,
                },
            )

        message_text = (
            "Wi-Fi сеть включена."
            if enabled
            else "Wi-Fi сеть выключена."
        )
        if full_profile_fallback:
            message_text += " Состояние MWS закреплено полным профилем."
        if physical_changed:
            message_text += (
                " Состояние связанных точек доступа синхронизировано."
            )
        if not verified:
            message_text = (
                "Команда принята роутером, но итоговое состояние Wi-Fi "
                f"не подтверждено: {verify_message}"
            )

        details = {
            "mws_profile_id": profile_id,
            "interfaces": interfaces,
            "enabled": bool(enabled),
            "mws_managed": True,
            "verified": bool(verified),
            "verification_pending": not verified,
            "verification_message": verify_message,
            "saved_verified": bool(saved_verified),
            "saved_verification_message": saved_message,
            "full_profile_fallback": bool(full_profile_fallback),
            "physical_changed": physical_changed,
            "physical_failures": physical_failures,
        }
        if not verified:
            return False, message_text, details
        return True, message_text, details

    @staticmethod
    def _logical_toggle_commands(
        profile_id: str,
        enabled: bool,
    ) -> list[dict[str, Any]]:
        return [
            {
                "mws": {
                    "wlan": {
                        "id": str(profile_id),
                        "enable": bool(enabled),
                    }
                }
            },
            {"system": {"configuration": {"save": {}}}},
        ]

    @staticmethod
    def _logical_full_toggle_commands(
        profile_id: str,
        profile: dict[str, Any],
        enabled: bool,
    ) -> list[dict[str, Any]]:
        patch = copy.deepcopy(profile)
        patch["id"] = str(profile_id)
        patch["enable"] = bool(enabled)
        return [
            {"mws": {"wlan": patch}},
            {"system": {"configuration": {"save": {}}}},
        ]

    def _set_mapped_access_points_enabled(
        self,
        profile_id: str,
        interfaces: list[str],
        enabled: bool,
    ) -> tuple[list[str], list[str]]:
        mapped = self._normalize_interfaces(interfaces)
        if not mapped:
            logical = self.read_logical_snapshot(force=True)
            mapped = self.configured_logical_profile_interfaces(
                logical
            ).get(profile_id, [])
        if not mapped:
            return [], []

        interface_service = getattr(
            self.client,
            "interface_service",
            None,
        )
        set_enabled = getattr(interface_service, "set_enabled", None)
        read_runtime = getattr(interface_service, "read_runtime", None)
        if not callable(set_enabled):
            return [], ["сервис физических интерфейсов недоступен"]

        runtime = (
            read_runtime(required=False)
            if callable(read_runtime)
            else {}
        )
        if not isinstance(runtime, dict):
            runtime = {}
        read_config = getattr(interface_service, "read_config", None)
        config = (
            read_config(required=False)
            if callable(read_config)
            else {}
        )
        if not isinstance(config, dict):
            config = {}

        changed: list[str] = []
        failures: list[str] = []
        for interface_id in mapped:
            active = self._interface_observed_state(
                runtime.get(interface_id),
                config.get(interface_id),
            )
            if active is not None and active == bool(enabled):
                continue

            success, message = set_enabled(
                interface_id,
                bool(enabled),
            )
            if success:
                changed.append(interface_id)
            else:
                failures.append(
                    f"{interface_id}: {message}"
                )

        return changed, failures

    def delete_network(
        self,
        network_reference: Any,
    ) -> tuple[bool, str, dict[str, Any]]:
        if not self._session_ready():
            return False, "Нет активной сессии с роутером.", {}

        logical = self.read_logical_snapshot(force=True)
        profile_id, interfaces, profile = self._resolve_logical_reference(
            network_reference,
            logical,
        )
        if not profile_id:
            legacy_requested = bool(
                isinstance(network_reference, dict)
                and network_reference.get("legacy_managed", False)
            )
            if (
                interfaces
                and self._legacy_mode_supported()
                and legacy_requested
            ):
                return self._delete_legacy_network(interfaces)
            return (
                False,
                "Логический профиль Wi-Fi сети не найден. "
                "Физические интерфейсы отдельно удаляться не будут.",
                {
                    "preflight_rejected": True,
                    "logical_profile_missing": True,
                    "interfaces": interfaces,
                },
            )

        # For an MWS-managed network the profile is the deletion target.
        # Physical AP indices are assigned by KeeneticOS and may include 0/1.
        # The built-in ``DEFAULT__`` profile is also removable in Keenetic's
        # own web UI, so only an unresolved physical-only reference is blocked.

        commands = [
            {
                "mws": {
                    "wlan": {
                        "id": profile_id,
                        "no": True,
                    }
                }
            },
            {"system": {"configuration": {"save": {}}}},
        ]
        success, message = self.client.execute_rci_batch(
            commands,
            operation_name="Не удалось удалить Wi-Fi сеть",
        )
        self._invalidate_logical_snapshot()
        if not success:
            rollback_ok, rollback_message = self._restore_logical_profile(
                profile_id,
                profile,
            )
            return (
                False,
                message,
                {
                    "mws_profile_id": profile_id,
                    "interfaces": interfaces,
                    "rolled_back": rollback_ok,
                    "rollback_message": rollback_message,
                },
            )

        verified, verify_message = self.verify_logical_deleted(profile_id)
        if not verified:
            rollback_ok, rollback_message = self._restore_logical_profile(
                profile_id,
                profile,
            )
            return (
                False,
                "Команда удаления отправлена, но проверка не пройдена: "
                + verify_message
                + (
                    " Профиль восстановлен."
                    if rollback_ok
                    else " Восстановление не подтверждено: "
                    + rollback_message
                ),
                {
                    "mws_profile_id": profile_id,
                    "interfaces": interfaces,
                    "rolled_back": rollback_ok,
                },
            )

        self._forget_cached_interfaces(interfaces)
        return (
            True,
            "Wi-Fi сеть удалена.",
            {
                "mws_profile_id": profile_id,
                "interfaces": interfaces,
                "mws_managed": True,
            },
        )

    # ------------------------------------------------------------------
    # Command helpers
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Small helpers
    # ------------------------------------------------------------------
    @classmethod
    def _find_logical_profile_by_ssid(
        cls,
        profiles: dict[str, Any],
        ssid: str,
    ) -> str:
        matches = cls._logical_profiles_by_ssid(profiles, ssid)
        return matches[0] if matches else ""

    @classmethod
    def _logical_profiles_by_ssid(
        cls,
        profiles: dict[str, Any],
        ssid: str,
    ) -> list[str]:
        target = str(ssid or "").strip().casefold()
        if not target:
            return []
        matches: list[str] = []
        for profile_id, profile in profiles.items():
            if not isinstance(profile, dict):
                continue
            ssid_data = profile.get("ssid")
            actual = (
                str(ssid_data.get("name") or "").strip()
                if isinstance(ssid_data, dict)
                else ""
            )
            if actual.casefold() == target:
                matches.append(str(profile_id))
        return matches

    @staticmethod
    def _next_logical_profile_id(
        snapshot: WifiLogicalSnapshot,
    ) -> str:
        used = {
            str(profile_id).casefold()
            for profile_id in set(snapshot.config) | set(snapshot.runtime)
        }
        index = 0
        while f"wlan{index}".casefold() in used:
            index += 1
        return f"wlan{index}"

    def _resolve_logical_reference(
        self,
        reference: Any,
        snapshot: WifiLogicalSnapshot,
    ) -> tuple[str, list[str], dict[str, Any]]:
        profile_id = ""
        interfaces: list[str] = []

        if isinstance(reference, dict):
            profile_id = str(
                reference.get("mws_profile_id")
                or reference.get("profile_id")
                or ""
            ).strip()
            interfaces = self._network_interfaces(reference)
        elif isinstance(reference, str):
            text = reference.strip()
            if text == "DEFAULT__" or re.fullmatch(r"wlan\d+", text, re.I):
                profile_id = text
            else:
                interfaces = self._normalize_interfaces(text)
        else:
            interfaces = self._normalize_interfaces(reference)

        mapped = self.configured_logical_profile_interfaces(snapshot)
        if profile_id and isinstance(snapshot.config.get(profile_id), dict):
            profile = copy.deepcopy(snapshot.config[profile_id])
            return profile_id, mapped.get(profile_id, interfaces), profile

        if interfaces:
            matched_id, matched_interfaces = self.match_logical_profile(
                interfaces,
                snapshot,
            )
            if matched_id:
                profile = snapshot.config.get(matched_id)
                if not isinstance(profile, dict):
                    profile = {}
                return (
                    matched_id,
                    matched_interfaces or interfaces,
                    copy.deepcopy(profile),
                )

        return "", interfaces, {}

    def _validate_settings(
        self,
        *,
        ssid: str,
        bands: tuple[str, ...],
        security: str,
        password: str,
        password_required: bool,
        allow_empty_bands: bool = False,
    ) -> str:
        if not self.valid_ssid(ssid):
            return "SSID должен содержать от 1 до 32 байт."
        if not bands and not allow_empty_bands:
            return "Выберите хотя бы один диапазон Wi-Fi."
        if security not in self.MWS_SECURITY_ENCRYPTION:
            return "Неподдерживаемый режим безопасности."
        if not self.valid_password(password, required=password_required):
            return "Пароль Wi-Fi должен содержать от 8 до 63 символов."
        return ""

    def _session_ready(self) -> bool:
        return self.client.session is not None and self.client.base_url is not None

    def _declared_logical_mws_support(self) -> bool | None:
        """Return safe version-based support, or None for unknown clients."""
        raw_capabilities = getattr(self.client, "capabilities", None)
        version_data = getattr(self.client, "version_data", None)
        capabilities = raw_capabilities
        if (
            not isinstance(capabilities, RouterCapabilities)
            or (
                capabilities.keeneticos_major <= 0
                and isinstance(version_data, dict)
                and bool(version_data)
            )
        ):
            if not isinstance(version_data, dict) or not version_data:
                return None
            capabilities = RouterCapabilities.from_version_data(version_data)

        major = int(capabilities.keeneticos_major or 0)
        minor = int(capabilities.keeneticos_minor or 0)
        signature = (
            major,
            minor,
            bool(capabilities.mws_component),
            bool(capabilities.logical_mws),
            str(
                version_data.get("release", "")
                if isinstance(version_data, dict)
                else ""
            ),
        )
        if signature != self._logical_capability_signature:
            self._logical_capability_signature = signature
            self._logical_management_supported = None
            self._invalidate_logical_snapshot()

        if major <= 0:
            return None
        return bool(capabilities.logical_mws)

    def _wifi_management_mode(self) -> str:
        capabilities = getattr(self.client, "capabilities", None)
        if isinstance(capabilities, RouterCapabilities):
            if capabilities.logical_mws:
                return "mws"
            if capabilities.legacy_wifi:
                return "legacy"
        if self._logical_management_supported is True:
            return "mws"
        if self._legacy_mode_supported():
            return "legacy"
        return "monitoring"

    def _legacy_mode_supported(self) -> bool:
        """Legacy physical AP management is limited to KeeneticOS 4."""
        if self._logical_management_supported is not False:
            return False
        version_data = getattr(self.client, "version_data", {})
        extract_version = getattr(self.client, "extract_version", None)
        version = ""
        if callable(extract_version) and isinstance(version_data, dict):
            try:
                version = str(extract_version(version_data) or "").strip()
            except (TypeError, ValueError):
                version = ""
        if not version:
            version = str(
                getattr(self.client, "keeneticos_version", "") or ""
            ).strip()
        match = re.search(r"(?:^|\D)(\d+)(?:\.|$)", version)
        return bool(match and int(match.group(1)) == 4)

    @classmethod
    def band_from_interface(cls, interface_id: str) -> str:
        text = str(interface_id or "").lower()
        if "wifimaster0" in text:
            return "2.4"
        if "wifimaster1" in text:
            return "5"
        if "wifimaster2" in text:
            return "6"
        return "unknown"

    @staticmethod
    def _access_point_index(interface_id: str) -> int | None:
        match = re.search(r"/AccessPoint(\d+)$", str(interface_id), re.I)
        return int(match.group(1)) if match else None

    @staticmethod
    def _is_access_point_id(interface_id: str) -> bool:
        return bool(re.search(r"/AccessPoint\d+$", interface_id, re.I))

    @classmethod
    def _network_interfaces(cls, network: dict[str, Any]) -> list[str]:
        raw = network.get("interfaces")
        if isinstance(raw, list):
            values = raw
        else:
            values = str(network.get("interface_id") or "").split(",")
        return cls._normalize_interfaces(values)

    @staticmethod
    def _normalize_interfaces(values: Any) -> list[str]:
        if isinstance(values, str):
            values = values.split(",")
        elif isinstance(values, dict):
            values = values.keys()
        elif not isinstance(values, (list, tuple, set)):
            try:
                values = list(values)
            except TypeError:
                return []
        result: list[str] = []
        for value in values:
            text = str(value or "").strip()
            if text and text not in result:
                result.append(text)
        return result

    @staticmethod
    def _safe_float(value: Any) -> float:
        try:
            return max(0.0, float(value or 0))
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _first_text(data: dict[str, Any], keys: tuple[str, ...]) -> str:
        lowered = {str(key).lower(): value for key, value in data.items()}
        for key in keys:
            value = lowered.get(key.lower())
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, dict):
                for nested in value.values():
                    if isinstance(nested, str) and nested.strip():
                        return nested.strip()
        for value in data.values():
            if isinstance(value, dict):
                nested = WiFiNetworkService._first_text(value, keys)
                if nested:
                    return nested
        return ""

    @staticmethod
    def _config_hidden(item: dict[str, Any]) -> bool:
        raw = item.get("hide-ssid")
        if isinstance(raw, dict):
            return True
        if raw is not None:
            return bool(raw)
        return False

    @staticmethod
    def _config_security_mode(item: dict[str, Any]) -> str:
        authentication = item.get("authentication")
        encryption = item.get("encryption")
        text = f"{authentication} {encryption}".lower()
        if "wpa" in text:
            return "wpa2"
        if "disable" in text or not text.strip("{} "):
            return "open"
        return "unknown"

    @staticmethod
    def _config_password(item: dict[str, Any]) -> str:
        authentication = item.get("authentication")
        if not isinstance(authentication, dict):
            return ""
        wpa_psk = authentication.get("wpa-psk")
        if isinstance(wpa_psk, dict):
            return str(
                wpa_psk.get("psk")
                or wpa_psk.get("key")
                or ""
            )
        if isinstance(wpa_psk, str):
            return wpa_psk
        return ""

    @classmethod
    def _home_bridge_id(cls, config: dict[str, Any]) -> str:
        if isinstance(config.get("Bridge0"), dict):
            return "Bridge0"
        for interface_id, item in config.items():
            if not isinstance(item, dict):
                continue
            if str(interface_id).lower().startswith("bridge"):
                return str(interface_id)
        return "Bridge0"

    @classmethod
    def _find_network_by_ssid(
        cls,
        config: dict[str, Any],
        ssid: str,
    ) -> list[str]:
        target = ssid.casefold()
        result = []
        for interface_id, item in config.items():
            if not isinstance(item, dict) or not cls._is_access_point_id(str(interface_id)):
                continue
            actual = cls._first_text(item, ("ssid", "network-name"))
            if actual.casefold() == target:
                result.append(str(interface_id))
        return result
