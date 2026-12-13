from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core.services.router_endpoint import parse_endpoint


RESCUER_MODE = "rescuer"
RESCUED_MODE = "rescued"
MIXED_MODE = "mixed"
MODE_TITLES = {
    RESCUER_MODE: "Спасатель",
    RESCUED_MODE: "Спасаемый",
    MIXED_MODE: "Смешанный",
}


@dataclass(frozen=True, slots=True)
class RescueModeOperation:
    kind: str
    # Keep the full existing reference for execution, but do not compare
    # unrelated snapshot data such as client lists and runtime counters.
    target: str | dict[str, Any] = field(repr=False, compare=False)
    title: str
    original_enabled: bool | None
    desired_enabled: bool
    reference_id: str
    interfaces: tuple[str, ...] = ()
    bands: tuple[str, ...] = ()
    ssid: str = ""
    legacy_managed: bool = False


@dataclass
class RescueModeContext:
    """Снимок состояний WISP-клиента и точки раздачи роутера."""

    mode: str
    available: bool
    message: str
    wisp_connections: list[dict[str, Any]]
    wifi_networks: list[dict[str, Any]]

    @property
    def wisp_names(self) -> tuple[str, ...]:
        return tuple(
            str(
                item.get("name")
                or item.get("description")
                or item.get("interface_id")
                or "Wireless ISP"
            )
            for item in self.wisp_connections
        )

    @property
    def wifi_names(self) -> tuple[str, ...]:
        return tuple(
            str(
                item.get("name")
                or item.get("ssid")
                or item.get("mws_profile_id")
                or "Wi-Fi"
            )
            for item in self.wifi_networks
        )

    def payload(self) -> dict[str, Any]:
        return {
            "wisp_connections": [
                dict(item) for item in self.wisp_connections
            ],
            "wifi_networks": [
                dict(item) for item in self.wifi_networks
            ],
        }


class RescueModeService:
    """
    Управляет сочетанием WISP-клиента и точки раздачи Wi-Fi.

    Операции выполняются одной последовательностью в потоке роутера.
    Если второй шаг не подтверждён, уже применённые изменения
    возвращаются в исходное состояние.
    """

    VALID_MODES = frozenset(MODE_TITLES)

    @classmethod
    def with_confirmed_mode(
        cls,
        context: RescueModeContext,
        mode: str,
    ) -> RescueModeContext:
        """Возвращает подтверждённое состояние после успешной операции."""
        normalized_mode = str(mode or "").strip().lower()
        if normalized_mode not in cls.VALID_MODES:
            return context

        wisp_enabled, wifi_enabled = cls._desired_states(normalized_mode)
        wisp_connections = [
            {**item, "enabled": wisp_enabled}
            for item in context.wisp_connections
        ]
        wifi_networks = [
            {**item, "enabled": wifi_enabled}
            for item in context.wifi_networks
        ]
        return cls.inspect(wisp_connections, wifi_networks)

    def __init__(self, client: Any) -> None:
        self.client = client

    @staticmethod
    def _desired_states(mode: str) -> tuple[bool, bool]:
        return mode in {RESCUED_MODE, MIXED_MODE}, mode in {RESCUER_MODE, MIXED_MODE}

    @staticmethod
    def _enabled_state(item: dict[str, Any]) -> bool | None:
        for key in ("enabled", "up"):
            value = item.get(key)
            if value is None:
                continue
            if isinstance(value, (bool, int, float)):
                return bool(value)
            state = str(value).strip().lower()
            if state in {"1", "true", "yes", "on", "up", "enabled"}:
                return True
            if state in {"0", "false", "no", "off", "down", "disabled"}:
                return False
            return None
        return None

    @classmethod
    def has_unknown_state(cls, context: RescueModeContext) -> bool:
        return any(
            cls._enabled_state(item) is None
            for item in (*context.wisp_connections, *context.wifi_networks)
        )

    @staticmethod
    def _is_wisp(connection: dict[str, Any]) -> bool:
        interface_id = str(
            connection.get("interface_id") or ""
        ).strip()
        delete_kind = str(
            connection.get("delete_kind") or ""
        ).strip().lower()
        connection_type = " ".join(
            str(connection.get(key) or "")
            for key in (
                "type",
                "provider_protocol",
                "description",
            )
        ).lower()
        return bool(
            interface_id
            and (
                connection.get("wireless_isp_settings_supported")
                or delete_kind == "wireless.isp"
                or (
                    "/wifistation" in interface_id.lower()
                    and "wireless isp" in connection_type
                )
            )
        )

    @staticmethod
    def _assigned_wifi_network(network: dict[str, Any]) -> bool:
        if str(
            network.get("network_type") or "wifi"
        ).strip().lower() != "wifi":
            return False

        interfaces = network.get("interfaces")
        assigned_interfaces = bool(
            isinstance(interfaces, (list, tuple, set))
            and any(
                "/accesspoint" in str(item).lower()
                for item in interfaces
            )
        )
        bands = network.get("bands")
        assigned_bands = bool(
            isinstance(bands, (list, tuple, set))
            and any(str(item or "").strip() for item in bands)
        )
        manageable = bool(
            str(network.get("mws_profile_id") or "").strip()
            or network.get("legacy_managed")
            or assigned_interfaces
        )
        return manageable and (assigned_interfaces or assigned_bands)

    @classmethod
    def inspect(
        cls,
        internet_connections: Any,
        wifi_networks: Any,
    ) -> RescueModeContext:
        wisp = [
            dict(item)
            for item in (internet_connections or [])
            if isinstance(item, dict) and cls._is_wisp(item)
        ]
        wifi = [
            dict(item)
            for item in (wifi_networks or [])
            if isinstance(item, dict)
            and cls._assigned_wifi_network(item)
        ]

        if not wisp:
            return RescueModeContext(
                mode="unavailable",
                available=False,
                message="Wireless ISP не настроен.",
                wisp_connections=[],
                wifi_networks=wifi,
            )
        if not wifi:
            return RescueModeContext(
                mode="unavailable",
                available=False,
                message=(
                    "Нет Wi-Fi сети с назначенным диапазоном."
                ),
                wisp_connections=wisp,
                wifi_networks=[],
            )

        wisp_enabled = [cls._enabled_state(item) for item in wisp]
        wifi_enabled = [cls._enabled_state(item) for item in wifi]
        any_wisp = any(wisp_enabled)
        any_wifi = any(wifi_enabled)

        if not any_wisp and any_wifi:
            mode = RESCUER_MODE
            message = "Активен режим «Спасатель»."
        elif any_wisp and not any_wifi:
            mode = RESCUED_MODE
            message = "Активен режим «Спасаемый»."
        elif not any_wisp and not any_wifi:
            mode = "inactive"
            message = "WISP и раздача Wi-Fi выключены."
        else:
            mode = MIXED_MODE
            message = "WISP и раздача Wi-Fi включены одновременно."

        return RescueModeContext(
            mode=mode,
            available=True,
            message=message,
            wisp_connections=wisp,
            wifi_networks=wifi,
        )

    @classmethod
    def plan(
        cls,
        mode: str,
        context: RescueModeContext,
    ) -> tuple[RescueModeOperation, ...]:
        """Pure, ordered operations for both the preview and execution."""
        if not context.available or mode not in cls.VALID_MODES:
            return ()
        desired_wisp, desired_wifi = cls._desired_states(mode)
        wisp_operations = []
        wifi_operations = []
        for item in context.wisp_connections:
            original = cls._enabled_state(item)
            if bool(original) == desired_wisp:
                continue
            interface_id = str(item.get("interface_id") or "").strip()
            wisp_operations.append(RescueModeOperation(
                "wisp",
                interface_id,
                str(item.get("name") or item.get("description") or interface_id),
                original,
                desired_wisp,
                interface_id,
            ))

        for item in context.wifi_networks:
            original = cls._enabled_state(item)
            if bool(original) == desired_wifi:
                continue
            profile_id = str(item.get("mws_profile_id") or item.get("profile_id") or "").strip()
            interfaces = item.get("interfaces")
            if not isinstance(interfaces, list):
                interfaces = str(item.get("interface_id") or "").split(",")
            bands = item.get("bands")
            wifi_operations.append(RescueModeOperation(
                "wifi",
                dict(item),
                str(item.get("name") or item.get("ssid") or item.get("mws_profile_id") or "Wi-Fi"),
                original,
                desired_wifi,
                profile_id,
                tuple(dict.fromkeys(filter(None, (str(value or "").strip() for value in interfaces)))),
                tuple(sorted(filter(None, (str(value or "").strip() for value in bands))))
                if isinstance(bands, (list, tuple, set)) else (),
                str(item.get("ssid") or ""),
                bool(item.get("legacy_managed")),
            ))

        # Bring up the replacement path before disabling the current one,
        # preserving the rescue workflow's existing operation order.
        if mode == RESCUER_MODE:
            return (*wifi_operations, *wisp_operations)
        return (*wisp_operations, *wifi_operations)

    def apply(
        self,
        mode: str,
        payload: Any,
        *,
        router_profile: dict[str, Any] | None = None,
    ) -> tuple[bool, str, dict[str, Any]]:
        requested_mode = str(mode or "").strip().lower()
        if requested_mode not in self.VALID_MODES:
            message = "Неизвестный режим работы."
            details = {
                "preflight_rejected": True,
            }
            self._record_mode_event(
                message,
                requested_mode=requested_mode,
                context=None,
                success=False,
                operations=(),
                completed=[],
                extra_details=details,
            )
            return False, message, details

        source = dict(payload) if isinstance(payload, dict) else {}
        context = self.inspect(
            source.get("wisp_connections"),
            source.get("wifi_networks"),
        )
        if not context.available:
            details = {
                "preflight_rejected": True,
                "mode": context.mode,
            }
            self._record_mode_event(
                context.message,
                requested_mode=requested_mode,
                context=context,
                success=False,
                operations=(),
                completed=[],
                extra_details=details,
            )
            return False, context.message, details

        operations = self.plan(requested_mode, context)
        changed: list[RescueModeOperation] = []
        confirmed_after_error: list[RescueModeOperation] = []
        handoff_pending = False
        handoff_connection_mode = ""
        for operation_index, operation in enumerate(operations):
            kind, target, title, desired = (
                operation.kind, operation.target, operation.title, operation.desired_enabled
            )
            expected_handoff_mode = ""
            if operation_index == len(operations) - 1:
                expected_handoff_mode = self.planned_handoff(
                    operations,
                    connection_type=getattr(self.client, "connection_type", ""),
                    router_profile=router_profile,
                )
            success, message, recovered, pending = self._set_state_confirmed(
                kind,
                target,
                desired,
                expected_handoff_mode=expected_handoff_mode,
            )
            if success:
                changed.append(operation)
                if recovered:
                    confirmed_after_error.append(operation)
                if pending:
                    handoff_pending = True
                    handoff_connection_mode = expected_handoff_mode
                continue

            # Даже операция, вернувшая ошибку, могла примениться
            # частично. Поэтому пробуем вернуть и её, и все
            # подтверждённые предыдущие шаги.
            rollback_items = changed + [operation]
            rollback_failures = self._rollback(rollback_items)
            rollback_text = (
                " Исходное состояние восстановлено."
                if not rollback_failures
                else (
                    " Не удалось полностью восстановить состояние: "
                    + "; ".join(rollback_failures)
                )
            )
            result_message = (
                f"Не удалось изменить «{title}»: {message}"
                + rollback_text
            )
            result_details = {
                "mode": requested_mode,
                "failed_kind": kind,
                "failed_target": title,
                "rolled_back": not rollback_failures,
                "rollback_attempted": True,
                "rollback_failures": rollback_failures,
                "confirmed_after_error": [
                    self._operation_diagnostic(item)
                    for item in confirmed_after_error
                ],
            }
            self._record_mode_event(
                result_message,
                requested_mode=requested_mode,
                context=context,
                success=False,
                operations=operations,
                completed=changed,
                extra_details=result_details,
            )
            return (
                False,
                result_message,
                result_details,
            )

        title = MODE_TITLES[requested_mode]
        if not operations:
            message = f"Режим «{title}» уже включён."
        elif requested_mode == RESCUER_MODE:
            message = (
                "Режим «Спасатель» включён: Wireless ISP выключен, "
                "раздача Wi-Fi включена."
            )
        elif requested_mode == RESCUED_MODE:
            message = (
                "Режим «Спасаемый» включён: Wireless ISP включён, "
                "раздача Wi-Fi выключена."
            )
        else:
            message = (
                "Режим «Смешанный» включён: Wireless ISP и "
                "раздача Wi-Fi включены одновременно."
            )
        details = {
            "mode": requested_mode,
            "changed": len(operations),
            "state": "unknown" if handoff_pending else "confirmed",
            "handoff_pending": handoff_pending,
            "handoff_connection_mode": handoff_connection_mode,
            "wisp_interfaces": [
                str(item.get("interface_id") or "")
                for item in context.wisp_connections
            ],
            "wifi_names": list(context.wifi_names),
            "confirmed_after_error": [
                self._operation_diagnostic(item)
                for item in confirmed_after_error
            ],
        }
        if handoff_pending:
            recovery_path = {
                "keendns": "через KeenDNS",
                "local": "через локальный адрес",
                "auto": "по сохранённым адресам",
            }[handoff_connection_mode]
            message = (
                "Команда переключения отправлена. "
                f"Подтверждаю режим {recovery_path}."
            )
        self._record_mode_event(
            message,
            requested_mode=requested_mode,
            context=context,
            success=True,
            operations=operations,
            completed=changed,
            extra_details=details,
        )
        return True, message, details

    @staticmethod
    def _operation_diagnostic(
        operation: RescueModeOperation,
    ) -> dict[str, Any]:
        kind, target, title = operation.kind, operation.target, operation.title
        if kind == "wisp":
            target_id = str(target)
            interfaces: list[str] = []
        else:
            network = target if isinstance(target, dict) else {}
            target_id = str(
                network.get("mws_profile_id")
                or network.get("name")
                or title
            )
            raw_interfaces = network.get("interfaces")
            interfaces = (
                [str(item) for item in raw_interfaces]
                if isinstance(raw_interfaces, (list, tuple, set))
                else []
            )
        details: dict[str, Any] = {
            "kind": kind,
            "target": target_id,
            "title": str(title),
            "original_enabled": bool(operation.original_enabled),
            "requested_enabled": operation.desired_enabled,
        }
        if interfaces:
            details["interfaces"] = interfaces
        return details

    def _record_mode_event(
        self,
        message: str,
        *,
        requested_mode: str,
        context: RescueModeContext | None,
        success: bool,
        operations: tuple[RescueModeOperation, ...],
        completed: list[RescueModeOperation],
        extra_details: dict[str, Any] | None = None,
    ) -> None:
        diagnostics = getattr(self.client, "diagnostics", None)
        record_event = getattr(diagnostics, "record_event", None)
        if not callable(record_event):
            return

        context_details: dict[str, Any] = {}
        if context is not None:
            context_details = {
                "initial_mode": context.mode,
                "wisp_interfaces": [
                    str(item.get("interface_id") or "")
                    for item in context.wisp_connections
                ],
                "wifi_profiles": [
                    str(
                        item.get("mws_profile_id")
                        or item.get("name")
                        or ""
                    )
                    for item in context.wifi_networks
                ],
                "wifi_names": list(context.wifi_names),
            }

        try:
            record_event(
                "rescue_mode_switch",
                str(message),
                endpoint="rescue/mode",
                details={
                    "requested_mode": str(requested_mode),
                    "success": bool(success),
                    **context_details,
                    "planned_steps": [
                        self._operation_diagnostic(item)
                        for item in operations
                    ],
                    "completed_steps": [
                        self._operation_diagnostic(item)
                        for item in completed
                    ],
                    **dict(extra_details or {}),
                },
            )
        except Exception:
            # Диагностика не должна влиять на переключение режима.
            return

    def _set_state(
        self,
        kind: str,
        target: object,
        enabled: bool,
    ) -> tuple[bool, str]:
        if kind == "wisp":
            return self.client.interface_service.set_enabled(
                interface_id=str(target),
                enabled=bool(enabled),
            )

        success, message, _details = (
            self.client.wifi_network_service.set_network_enabled(
                target,
                bool(enabled),
            )
        )
        return bool(success), str(message)

    def _set_state_confirmed(
        self,
        kind: str,
        target: object,
        enabled: bool,
        *,
        expected_handoff_mode: str = "",
    ) -> tuple[bool, str, bool, bool]:
        """Apply a state and resolve an ambiguous lost HTTP response."""
        attempts = getattr(
            getattr(self.client, "diagnostics", None),
            "connection_attempts",
            None,
        )
        previous_attempt = (
            attempts[-1]
            if isinstance(attempts, list) and attempts
            else None
        )
        success, message = self._set_state(kind, target, enabled)
        if success:
            return (
                True,
                message,
                False,
                bool(expected_handoff_mode),
            )

        if (
            expected_handoff_mode
            and self._last_failure_allows_handoff(previous_attempt)
        ):
            return True, message, False, True

        verified, verification_message = self._verify_state(
            kind,
            target,
            enabled,
        )
        if verified:
            return (
                True,
                (
                    "Ответ на команду не получен, но требуемое "
                    "состояние подтверждено повторным чтением."
                ),
                True,
                False,
            )

        verification_suffix = (
            f" Проверка состояния: {verification_message}"
            if verification_message
            else ""
        )
        return False, str(message) + verification_suffix, False, False

    @classmethod
    def planned_handoff(
        cls,
        operations: tuple[RescueModeOperation, ...],
        *,
        connection_type: object,
        router_profile: dict[str, Any] | None,
    ) -> str:
        """Predict the existing final-step reconnect policy, not reachability."""
        if not operations or operations[-1].desired_enabled:
            return ""
        kind = operations[-1].kind
        remote = "keendns" in str(connection_type or "").strip().lower()
        if kind == "wifi" and not remote:
            preferred = "keendns"
        elif kind == "wisp" and remote:
            preferred = "local"
        else:
            return ""
        return (
            preferred if router_profile is None
            else cls._configured_handoff_mode(router_profile, preferred)
        )

    @staticmethod
    def _configured_handoff_mode(router: dict[str, Any], preferred: str) -> str:
        """Select a saved route without bypassing explicit connection preferences."""
        profile_mode = str(router.get("connection_mode") or "auto").strip().lower()
        if profile_mode not in {"local", "keendns", "auto"}:
            profile_mode = "auto"
        if profile_mode in {preferred, "auto"}:
            remote = preferred == "keendns"
            field = "keendns" if remote else "local_ip"
            if parse_endpoint(router.get(field), remote=remote):
                return preferred
        # Fall back to the saved profile immediately, not after the handoff timeout.
        return profile_mode

    def _last_failure_allows_handoff(
        self,
        previous_attempt: object,
    ) -> bool:
        diagnostics = getattr(self.client, "diagnostics", None)
        attempts = getattr(diagnostics, "connection_attempts", None)
        if not isinstance(attempts, list) or not attempts:
            return False
        latest = attempts[-1]
        if latest is previous_attempt or not isinstance(latest, dict):
            return False
        failure_kind = str(latest.get("failure_kind") or "").lower()
        return failure_kind in {"connection_error", "timeout"}

    def _verify_state(
        self,
        kind: str,
        target: object,
        enabled: bool,
    ) -> tuple[bool, str]:
        if kind == "wisp":
            verify = getattr(
                self.client.interface_service,
                "verify_admin_state",
                None,
            )
            if not callable(verify):
                return False, "проверка WISP недоступна"
            return verify(
                interface_id=str(target),
                expected_enabled=bool(enabled),
            )

        network = target if isinstance(target, dict) else {}
        profile_id = str(
            network.get("mws_profile_id") or ""
        ).strip()
        if not profile_id:
            return False, "не определён MWS-профиль"

        verify = getattr(
            self.client.wifi_network_service,
            "verify_logical_enabled",
            None,
        )
        if not callable(verify):
            return False, "проверка Wi-Fi недоступна"

        raw_interfaces = network.get("interfaces")
        interfaces = (
            [str(item) for item in raw_interfaces]
            if isinstance(raw_interfaces, (list, tuple, set))
            else []
        )
        return verify(
            profile_id,
            bool(enabled),
            interfaces=interfaces,
        )

    def _rollback(
        self,
        operations: list[RescueModeOperation],
    ) -> list[str]:
        failures: list[str] = []
        for operation in reversed(operations):
            success, message, _recovered, _pending = self._set_state_confirmed(
                operation.kind,
                operation.target,
                bool(operation.original_enabled),
            )
            if not success:
                failures.append(f"{operation.title}: {message}")
        return failures
