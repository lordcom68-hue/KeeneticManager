"""Read-back checks for Wi-Fi changes: saved settings, MWS and physical interfaces."""
from __future__ import annotations

import time


class WifiNetworkVerificationMixin:
    def verify_saved_logical_enabled(
        self,
        profile_id: str,
        expected_enabled: bool,
    ) -> tuple[bool, str]:
        last_value: bool | None = None
        for _ in range(self.LOGICAL_SAVED_VERIFY_ATTEMPTS):
            logical = self.read_logical_snapshot(force=True)
            profile = logical.config.get(profile_id)
            if isinstance(profile, dict):
                last_value = self._logical_saved_enabled(profile)
                # show/sc contains configured commands: after `enable=false`
                # Keenetic removes the enable command instead of serializing
                # a false value. Runtime MWS bands can remain stale even when
                # the mapped AccessPoint interfaces have already switched.
                actual = False if last_value is None else bool(last_value)
                if actual == bool(expected_enabled):
                    return True, "Сохранённое состояние MWS подтверждено."
            time.sleep(self.LOGICAL_SAVED_VERIFY_DELAY_SECONDS)

        text = (
            "не указано"
            if last_value is None
            else "включено"
            if last_value
            else "выключено"
        )
        return (
            False,
            f"{profile_id}: сохранённое состояние MWS={text}",
        )

    def verify_logical_network(
        self,
        *,
        profile_id: str,
        expected_ssid: str,
        expected_bands: tuple[str, ...],
        expected_enabled: bool,
        expected_security: str | None = None,
    ) -> tuple[bool, str, list[str]]:
        mismatches: list[str] = []
        interfaces: list[str] = []

        for _ in range(6):
            logical = self.read_logical_snapshot(force=True)
            profile = logical.config.get(profile_id)
            runtime_profile = logical.runtime.get(profile_id)
            if not isinstance(profile, dict):
                mismatches = [f"{profile_id}: профиль MWS не найден"]
                time.sleep(0.35)
                continue
            if not isinstance(runtime_profile, dict):
                runtime_profile = {}

            mismatches = []
            ssid_data = profile.get("ssid")
            actual_ssid = (
                str(ssid_data.get("name") or "").strip()
                if isinstance(ssid_data, dict)
                else ""
            )
            if actual_ssid != expected_ssid:
                mismatches.append(
                    f"{profile_id}: логическое имя не сохранено"
                )

            if expected_security is not None:
                actual_security = self._logical_security_mode(
                    profile,
                    "unknown",
                )
                if actual_security != self.normalize_security_mode(
                    expected_security
                ):
                    mismatches.append(
                        f"{profile_id}: режим безопасности не сохранён"
                    )

            actual_bands = set(self._logical_profile_bands(profile))
            if set(expected_bands) != actual_bands:
                mismatches.append(
                    f"{profile_id}: диапазоны не сохранены"
                )

            interfaces = self.configured_logical_profile_interfaces(
                logical
            ).get(profile_id, [])
            mapped_bands = {
                self.band_from_interface(interface_id)
                for interface_id in interfaces
            }
            if set(expected_bands) != mapped_bands:
                mismatches.append(
                    f"{profile_id}: точки доступа не назначены"
                )

            config = self.client.interface_service.read_config(
                required=False
            )
            runtime = self.client.interface_service.read_runtime(
                required=False
            )
            physical_state_confirmed = True
            for interface_id in interfaces:
                item = config.get(interface_id)
                if not isinstance(item, dict):
                    physical_state_confirmed = False
                    continue
                actual_interface_enabled = self._interface_observed_state(
                    runtime.get(interface_id),
                    item,
                )
                if actual_interface_enabled != expected_enabled:
                    physical_state_confirmed = False
                    mismatches.append(
                        f"{interface_id}: состояние точки доступа "
                        "не подтверждено"
                    )

            saved_enabled = self._logical_saved_enabled(profile)
            if saved_enabled is not None:
                actual_enabled = saved_enabled
            elif not expected_bands:
                actual_enabled = False
            elif physical_state_confirmed:
                # KeeneticOS may omit enable=false from show/sc/mws/wlan and
                # keep stale MWS runtime flags.  The physical AP state is the
                # authoritative confirmation in that case.
                actual_enabled = expected_enabled
            else:
                actual_enabled = self._logical_profile_enabled(
                    profile,
                    runtime_profile,
                )
            if actual_enabled != expected_enabled:
                mismatches.append(
                    f"{profile_id}: сохранённое состояние не подтверждено"
                )

            for interface_id in interfaces:
                item = config.get(interface_id)
                if not isinstance(item, dict):
                    mismatches.append(
                        f"{interface_id}: конфигурация не найдена"
                    )
                    continue
                physical_ssid = self._first_text(
                    item,
                    ("ssid", "network-name"),
                )
                if physical_ssid != expected_ssid:
                    mismatches.append(
                        f"{interface_id}: физический SSID не сохранён"
                    )

            if not mismatches:
                return True, "Логическая сеть подтверждена.", interfaces
            time.sleep(0.35)

        return False, "; ".join(mismatches), interfaces

    def verify_logical_enabled(
        self,
        profile_id: str,
        expected_enabled: bool,
        *,
        interfaces: list[str] | None = None,
    ) -> tuple[bool, str]:
        last_saved: bool | None = None
        last_mws_states: dict[str, bool] = {}
        last_physical_states: dict[str, bool | None] = {}
        expected_interfaces = self._normalize_interfaces(interfaces or [])

        for _ in range(self.LOGICAL_TOGGLE_VERIFY_ATTEMPTS):
            logical = self.read_logical_snapshot(force=True)
            profile = logical.config.get(profile_id)
            runtime_profile = logical.runtime.get(profile_id)

            if isinstance(profile, dict):
                last_saved = self._logical_saved_enabled(profile)

            if not isinstance(runtime_profile, dict):
                runtime_profile = {}
            last_mws_states = self._logical_band_states(
                runtime_profile
            )

            observed_interfaces = (
                expected_interfaces
                or self.configured_logical_profile_interfaces(
                    logical
                ).get(profile_id, [])
            )
            interface_service = getattr(
                self.client,
                "interface_service",
                None,
            )
            read_runtime = getattr(
                interface_service,
                "read_runtime",
                None,
            )
            runtime = (
                read_runtime(required=False)
                if callable(read_runtime)
                else {}
            )
            if not isinstance(runtime, dict):
                runtime = {}
            read_config = getattr(
                interface_service,
                "read_config",
                None,
            )
            config = (
                read_config(required=False)
                if callable(read_config)
                else {}
            )
            if not isinstance(config, dict):
                config = {}
            last_physical_states = {
                interface_id: self._interface_observed_state(
                    runtime.get(interface_id),
                    config.get(interface_id),
                )
                for interface_id in observed_interfaces
            }

            saved_actual = (
                True if last_saved is None else bool(last_saved)
            )
            if last_mws_states:
                logical_ok = (
                    all(last_mws_states.values())
                    if expected_enabled
                    else not any(last_mws_states.values())
                )
            else:
                logical_ok = saved_actual == bool(expected_enabled)

            if last_physical_states:
                known_physical = all(
                    value is not None
                    for value in last_physical_states.values()
                )
                if not known_physical and not expected_interfaces:
                    # Compatibility callers that do not provide a captured
                    # interface list only ask about the logical MWS switch.
                    physical_ok = logical_ok
                else:
                    physical_ok = bool(known_physical) and (
                        all(
                            value is True
                            for value in last_physical_states.values()
                        )
                        if expected_enabled
                        else all(
                            value is False
                            for value in last_physical_states.values()
                        )
                    )
            else:
                physical_ok = logical_ok

            if physical_ok and expected_interfaces:
                if logical_ok:
                    return True, "Логическое и физическое состояние подтверждено."
                return (
                    True,
                    "Физическое состояние Wi-Fi подтверждено; "
                    "runtime MWS ещё содержит предыдущее значение.",
                )

            if logical_ok and physical_ok:
                return True, "Логическое состояние Wi-Fi подтверждено."

            time.sleep(self.LOGICAL_TOGGLE_VERIFY_DELAY_SECONDS)

        saved_text = (
            "не указано"
            if last_saved is None
            else "включено"
            if last_saved
            else "выключено"
        )
        mws_text = (
            ", ".join(
                f"{band}={'on' if value else 'off'}"
                for band, value in last_mws_states.items()
            )
            or "нет данных"
        )
        physical_text = (
            ", ".join(
                f"{name}={('unknown' if value is None else 'up' if value else 'down')}"
                for name, value in last_physical_states.items()
            )
            or "нет данных"
        )
        return (
            False,
            f"{profile_id}: saved={saved_text}; "
            f"mws={mws_text}; physical={physical_text}",
        )

    def verify_logical_deleted(
        self,
        profile_id: str,
    ) -> tuple[bool, str]:
        for _ in range(6):
            logical = self.read_logical_snapshot(force=True)
            if (
                profile_id not in logical.config
                and profile_id not in logical.runtime
            ):
                return True, "Логический профиль удалён."
            time.sleep(0.35)
        return False, f"{profile_id}: профиль MWS всё ещё существует"

    def verify_network(
        self,
        *,
        interfaces: list[str],
        expected_ssid: str,
        expected_enabled: bool | None,
        expected_interface_states: dict[str, bool] | None = None,
        logical_profile_id: str = "",
    ) -> tuple[bool, str]:
        mismatches: list[str] = []

        for _ in range(4):
            config = self.client.interface_service.read_config(
                required=False
            )
            runtime = self.client.interface_service.read_runtime(
                required=False
            )
            mismatches = []

            for interface_id in interfaces:
                item = config.get(interface_id)
                if not isinstance(item, dict):
                    mismatches.append(
                        f"{interface_id}: конфигурация не найдена"
                    )
                    continue

                actual_ssid = self._first_text(
                    item,
                    ("ssid", "network-name"),
                )
                if actual_ssid != expected_ssid:
                    mismatches.append(
                        f"{interface_id}: SSID не сохранён"
                    )

                interface_expected = (
                    expected_interface_states.get(interface_id)
                    if isinstance(expected_interface_states, dict)
                    and interface_id in expected_interface_states
                    else expected_enabled
                )
                if interface_expected is not None:
                    actual_enabled = self._interface_observed_state(
                        runtime.get(interface_id),
                        item,
                    )
                    if actual_enabled != bool(interface_expected):
                        mismatches.append(
                            f"{interface_id}: состояние "
                            "не подтверждено"
                        )

            target_keys = {
                interface_id.casefold()
                for interface_id in interfaces
            }
            for interface_id, interface_expected in (
                expected_interface_states or {}
            ).items():
                if interface_id.casefold() in target_keys:
                    continue
                item = config.get(interface_id)
                if not isinstance(item, dict):
                    mismatches.append(
                        f"{interface_id}: конфигурация соседней "
                        "Wi-Fi сети не найдена"
                    )
                    continue
                actual_enabled = self._interface_observed_state(
                    runtime.get(interface_id),
                    item,
                )
                if actual_enabled != bool(interface_expected):
                    mismatches.append(
                        f"{interface_id}: состояние соседней "
                        "Wi-Fi сети изменилось"
                    )

            if logical_profile_id:
                logical = self.read_logical_snapshot(force=True)
                profile = logical.config.get(
                    logical_profile_id
                )
                if not isinstance(profile, dict):
                    mismatches.append(
                        f"{logical_profile_id}: профиль MWS "
                        "не найден"
                    )
                else:
                    ssid_data = profile.get("ssid")
                    logical_ssid = (
                        str(ssid_data.get("name") or "").strip()
                        if isinstance(ssid_data, dict)
                        else ""
                    )
                    if logical_ssid != expected_ssid:
                        mismatches.append(
                            f"{logical_profile_id}: логическое "
                            "имя не сохранено"
                        )

                matched_id, mapped_interfaces = (
                    self.match_logical_profile(
                        interfaces,
                        logical,
                    )
                )
                mapped = {
                    value.casefold()
                    for value in mapped_interfaces
                }
                expected = {
                    value.casefold()
                    for value in interfaces
                }
                if (
                    matched_id != logical_profile_id
                    or not expected.issubset(mapped)
                ):
                    mismatches.append(
                        f"{logical_profile_id}: связь с точками "
                        "доступа не подтверждена"
                    )

            if not mismatches:
                return True, "Сеть подтверждена."

            time.sleep(0.35)

        return False, "; ".join(mismatches)

    def verify_deleted(
        self,
        interfaces: list[str],
    ) -> tuple[bool, str]:
        for _ in range(4):
            config = self.client.interface_service.read_config(required=False)
            remaining = []
            for interface_id in interfaces:
                item = config.get(interface_id)
                if isinstance(item, dict) and self.valid_ssid(
                    self._first_text(item, ("ssid", "network-name"))
                ):
                    remaining.append(interface_id)
            if not remaining:
                return True, "Сеть удалена."
            time.sleep(0.35)
        return False, "SSID остаётся у: " + ", ".join(remaining)
