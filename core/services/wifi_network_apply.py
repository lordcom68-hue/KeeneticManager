"""MWS apply and recovery: write plans, post-write checks and captured configuration."""
from __future__ import annotations

import copy
import time
from typing import Any

from core.services.wifi_network_models import WifiLogicalSnapshot


class WifiNetworkApplyMixin:
    def _update_network_bands(
        self,
        *,
        ssid: str,
        bands: tuple[str, ...],
        security: str,
        password: str,
        hidden: bool,
        change_password: bool,
        change_security: bool,
        profile_id: str,
        profile_config: dict[str, Any],
        profile_interfaces: list[str],
        previous_state: dict[str, Any],
    ) -> tuple[bool, str, dict[str, Any]]:
        """Переносит MWS-профиль между диапазонами с проверкой новых AP."""
        preserved_states = previous_state.get(
            "preserved_interface_states"
        )
        if not isinstance(preserved_states, dict):
            preserved_states = {}

        old_targets = self._normalize_interfaces(profile_interfaces)
        old_target_keys = {
            interface_id.casefold()
            for interface_id in old_targets
        }
        old_target_states_by_band: dict[str, bool] = {}
        for interface_id in old_targets:
            state = preserved_states.get(interface_id)
            band = self.band_from_interface(interface_id)
            if isinstance(state, bool) and band != "unknown":
                old_target_states_by_band[band] = state

        logical_enabled = bool(
            previous_state.get("logical_enabled", True)
        )
        resulting_enabled = logical_enabled and bool(bands)
        logical_command = self._build_logical_update_command(
            profile_id=profile_id,
            profile_config=profile_config,
            ssid=ssid,
            hidden=hidden,
            password=password,
            security=security,
            change_password=change_password,
            change_security=change_security,
            bands=bands,
        )
        # A profile saved without bands often has no explicit ``enable``
        # field.  KeeneticOS then treats it as enabled by default as soon as a
        # band is assigned.  Preserve the observed state explicitly so that a
        # dormant profile remains off until the user presses "Enable".
        logical_command["mws"]["wlan"]["enable"] = resulting_enabled
        success, message = self.client.execute_rci_batch(
            [
                logical_command,
                {"system": {"configuration": {"save": {}}}},
            ],
            operation_name="Не удалось изменить диапазоны Wi-Fi сети",
        )
        self._invalidate_logical_snapshot()
        if not success:
            rollback_ok, rollback_message = (
                self._rollback_network_update(previous_state)
            )
            return (
                False,
                message
                + (
                    " Исходные параметры восстановлены."
                    if rollback_ok
                    else " Откат не подтверждён: " + rollback_message
                ),
                {
                    "mws_profile_id": profile_id,
                    "interfaces": old_targets,
                    "rolled_back": rollback_ok,
                },
            )

        actual_interfaces: list[str] = []
        mapping_confirmed = False
        latest_logical = WifiLogicalSnapshot(config={}, runtime={})
        mapping_message = "профиль не вернул новые точки доступа"
        expected_band_set = set(bands)
        for _ in range(8):
            latest_logical = self.read_logical_snapshot(force=True)
            profile = latest_logical.config.get(profile_id)
            mapped = self.configured_logical_profile_interfaces(
                latest_logical
            ).get(profile_id, [])
            configured_bands = (
                set(self._logical_profile_bands(profile))
                if isinstance(profile, dict)
                else set()
            )
            mapped_bands = {
                self.band_from_interface(interface_id)
                for interface_id in mapped
            }
            mapped_bands.discard("unknown")
            if (
                configured_bands == expected_band_set
                and mapped_bands == expected_band_set
            ):
                actual_interfaces = self._normalize_interfaces(mapped)
                mapping_confirmed = True
                break
            mapping_message = (
                "сохранены диапазоны "
                f"{sorted(configured_bands)}, назначены "
                f"{sorted(mapped_bands)}"
            )
            time.sleep(0.35)

        if not mapping_confirmed:
            rollback_ok, rollback_message = (
                self._rollback_network_update(previous_state)
            )
            return (
                False,
                "Роутер не подтвердил новые диапазоны: "
                + mapping_message
                + (
                    " Исходные параметры восстановлены."
                    if rollback_ok
                    else " Откат не подтверждён: " + rollback_message
                ),
                {
                    "mws_profile_id": profile_id,
                    "interfaces": old_targets,
                    "rolled_back": rollback_ok,
                },
            )

        target_states: dict[str, bool] = {}
        repair_commands: list[dict[str, Any]] = []
        for interface_id in actual_interfaces:
            interface_arg = self.client.quote_cli_argument(interface_id)
            band = self.band_from_interface(interface_id)
            desired_state = old_target_states_by_band.get(
                band,
                resulting_enabled,
            )
            target_states[interface_id] = bool(desired_state)
            repair_commands.append(
                {
                    "parse": (
                        f"interface {interface_arg} ssid "
                        + self.client.quote_cli_argument(ssid)
                    )
                }
            )
            # Security of an MWS-managed network is applied by the logical
            # profile.  Repeating it on a newly assigned physical AP may race
            # with MWS and undo WPA3/OWE/open transitions.
            repair_commands.append(
                {
                    "parse": (
                        f"interface {interface_arg} hide-ssid"
                        if hidden
                        else f"interface {interface_arg} no hide-ssid"
                    )
                }
            )
            repair_commands.append(
                {
                    "parse": (
                        f"interface {interface_arg} up"
                        if desired_state
                        else f"interface {interface_arg} no up"
                    )
                }
            )

        neighbour_states = {
            interface_id: bool(state)
            for interface_id, state in preserved_states.items()
            if isinstance(state, bool)
            and interface_id.casefold() not in old_target_keys
        }
        actual_target_keys = {
            interface_id.casefold()
            for interface_id in actual_interfaces
        }
        for interface_id, was_enabled in neighbour_states.items():
            if interface_id.casefold() in actual_target_keys:
                continue
            interface_arg = self.client.quote_cli_argument(interface_id)
            repair_commands.append(
                {
                    "parse": (
                        f"interface {interface_arg} up"
                        if was_enabled
                        else f"interface {interface_arg} no up"
                    )
                }
            )

        repair_commands.append(
            {"system": {"configuration": {"save": {}}}}
        )
        success, message = self.client.execute_rci_batch(
            repair_commands,
            operation_name="Не удалось закрепить новые диапазоны Wi-Fi сети",
        )
        self._invalidate_logical_snapshot()
        if not success:
            rollback_ok, rollback_message = (
                self._rollback_network_update(previous_state)
            )
            return (
                False,
                message
                + (
                    " Исходные параметры восстановлены."
                    if rollback_ok
                    else " Откат не подтверждён: " + rollback_message
                ),
                {
                    "mws_profile_id": profile_id,
                    "interfaces": actual_interfaces,
                    "rolled_back": rollback_ok,
                },
            )

        logical_ok, logical_message, verified_interfaces = (
            self.verify_logical_network(
                profile_id=profile_id,
                expected_ssid=ssid,
                expected_bands=bands,
                expected_enabled=resulting_enabled,
                expected_security=(
                    security if change_security else None
                ),
            )
        )
        final_interfaces = (
            verified_interfaces or actual_interfaces
        )
        expected_states = {
            **neighbour_states,
            **{
                interface_id: target_states.get(
                    interface_id,
                    resulting_enabled,
                )
                for interface_id in final_interfaces
            },
        }
        physical_ok, physical_message = self.verify_network(
            interfaces=final_interfaces,
            expected_ssid=ssid,
            expected_enabled=None,
            expected_interface_states=expected_states,
            logical_profile_id=(
                profile_id if final_interfaces else ""
            ),
        )
        if not logical_ok or not physical_ok:
            verify_message = "; ".join(
                item
                for item in (logical_message, physical_message)
                if item
            )
            rollback_ok, rollback_message = (
                self._rollback_network_update(previous_state)
            )
            return (
                False,
                "Проверка новых диапазонов не пройдена: "
                + verify_message
                + (
                    " Исходные параметры восстановлены."
                    if rollback_ok
                    else " Откат не подтверждён: " + rollback_message
                ),
                {
                    "mws_profile_id": profile_id,
                    "interfaces": final_interfaces,
                    "rolled_back": rollback_ok,
                },
            )

        self._record_network_update_event(
            "Изменение диапазонов Wi-Fi сети подтверждено.",
            profile_id=profile_id,
            interfaces=final_interfaces,
            preserved_interface_states=expected_states,
            verified=True,
            verification_message=(
                logical_message + " " + physical_message
            ).strip(),
            extra_details={
                "bands": list(bands),
                "requested_security": (
                    security if change_security else None
                ),
            },
        )
        self._forget_cached_interfaces(
            [*old_targets, *final_interfaces]
        )
        return (
            True,
            f"Wi-Fi сеть «{ssid}» изменена.",
            {
                "interfaces": final_interfaces,
                "previous_interfaces": old_targets,
                "mws_profile_id": profile_id,
                "bands": list(bands),
                "logical_profile_updated": True,
                "physical_state_preserved": True,
            },
        )

    def _build_logical_update_command(
        self,
        *,
        profile_id: str,
        profile_config: dict[str, Any],
        ssid: str,
        hidden: bool,
        password: str,
        security: str,
        change_password: bool,
        change_security: bool,
        bands: tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        # KeeneticOS 5.01 accepts a small MWS patch for ordinary changes, but
        # silently ignores some security transitions (notably WPA3 and open)
        # unless the existing profile context is supplied as well.  Reusing
        # the router's own saved profile also preserves model-specific fields
        # without guessing which features that firmware supports.
        patch: dict[str, Any] = (
            copy.deepcopy(profile_config)
            if change_security
            else {}
        )
        patch["id"] = profile_id

        saved_ssid = patch.get("ssid")
        ssid_patch = (
            copy.deepcopy(saved_ssid)
            if isinstance(saved_ssid, dict)
            else {}
        )
        ssid_patch.update({"name": ssid, "hide": hidden})
        patch["ssid"] = ssid_patch

        if bands is not None:
            patch["band"] = self._logical_band_command_value(
                bands
            )

        if change_password and self.security_uses_password(security):
            patch["wpa"] = {"psk": password}

        if change_security:
            if security == "open":
                # The KeeneticOS 5.01 web UI removes both saved commands when
                # switching an existing MWS profile to an open network.  The
                # scalar value ``none`` is accepted during profile creation,
                # but is silently ignored for this update transition.
                patch["encryption"] = {"no": True}
                patch["wpa"] = {"psk": {"no": True}}
            else:
                patch["encryption"] = self.mws_encryption_value(
                    security
                )

        return {"mws": {"wlan": patch}}

    def _capture_update_state(
        self,
        *,
        config: dict[str, Any],
        runtime: dict[str, Any],
        interfaces: list[str],
        preserved_interfaces: list[str],
        profile_id: str,
        profile_config: dict[str, Any],
        profile_interfaces: list[str],
        change_password: bool,
        change_security: bool,
    ) -> dict[str, Any]:
        physical: dict[str, dict[str, Any]] = {}
        preserved_interface_states: dict[str, bool] = {}

        for interface_id in self._normalize_interfaces(
            preserved_interfaces
        ):
            item = config.get(interface_id)
            if not isinstance(item, dict):
                continue
            enabled = self._interface_observed_state(
                runtime.get(interface_id),
                item,
            )
            if isinstance(enabled, bool):
                preserved_interface_states[interface_id] = enabled

        for interface_id in interfaces:
            item = config.get(interface_id)
            if not isinstance(item, dict):
                continue
            physical[interface_id] = {
                "ssid": self._first_text(
                    item,
                    ("ssid", "network-name"),
                ),
                "hidden": self._config_hidden(item),
                "security": self._config_security_mode(item),
                "password": self._config_password(item),
                "enabled": preserved_interface_states.get(
                    interface_id
                ),
            }

        ssid_data = profile_config.get("ssid")
        logical_ssid = (
            str(ssid_data.get("name") or "").strip()
            if isinstance(ssid_data, dict)
            else ""
        )
        logical_hidden = (
            bool(ssid_data.get("hide"))
            if isinstance(ssid_data, dict)
            else False
        )
        wpa = profile_config.get("wpa")
        logical_password = (
            str(wpa.get("psk") or "")
            if isinstance(wpa, dict)
            else ""
        )

        return {
            "interfaces": list(interfaces),
            "physical": physical,
            "preserved_interface_states": preserved_interface_states,
            "profile_id": profile_id,
            "profile_config": copy.deepcopy(profile_config),
            "profile_interfaces": list(profile_interfaces),
            "logical_ssid": logical_ssid,
            "logical_hidden": logical_hidden,
            "logical_password": logical_password,
            "change_password": change_password,
            "change_security": change_security,
        }

    def _rollback_network_update(
        self,
        state: dict[str, Any],
    ) -> tuple[bool, str]:
        commands: list[dict[str, Any]] = []
        profile_id = str(state.get("profile_id") or "")
        profile_config = state.get("profile_config")
        if not isinstance(profile_config, dict):
            profile_config = {}

        if profile_id:
            logical_patch: dict[str, Any] = {
                "id": profile_id,
                "ssid": {
                    "name": str(
                        state.get("logical_ssid") or ""
                    ),
                    "hide": bool(
                        state.get("logical_hidden", False)
                    ),
                },
            }
            if state.get("bands_changed"):
                old_bands = self.normalize_bands(
                    state.get("logical_bands")
                )
                logical_patch["band"] = (
                    self._logical_band_command_value(old_bands)
                )
                logical_patch["enable"] = bool(
                    state.get("logical_enabled", False)
                )
            if (
                state.get("change_password")
            ):
                logical_password = str(
                    state.get("logical_password") or ""
                )
                logical_patch["wpa"] = {
                    "psk": (
                        logical_password
                        if logical_password
                        else {"no": True}
                    )
                }
            if state.get("change_security"):
                encryption = str(
                    profile_config.get("encryption") or ""
                ).strip()
                logical_patch["encryption"] = (
                    encryption if encryption else {"no": True}
                )
                saved_wpa = profile_config.get("wpa")
                saved_psk = (
                    str(saved_wpa.get("psk") or "")
                    if isinstance(saved_wpa, dict)
                    else ""
                )
                if not saved_psk:
                    logical_patch["wpa"] = {
                        "psk": {"no": True}
                    }

            commands.append(
                {"mws": {"wlan": logical_patch}}
            )

        physical = state.get("physical")
        if not isinstance(physical, dict):
            physical = {}

        for interface_id, old in physical.items():
            if not isinstance(old, dict):
                continue

            interface_arg = self.client.quote_cli_argument(
                interface_id
            )
            old_ssid = str(old.get("ssid") or "")
            if old_ssid:
                commands.append(
                    {
                        "parse": (
                            f"interface {interface_arg} ssid "
                            + self.client.quote_cli_argument(
                                old_ssid
                            )
                        )
                    }
                )

            if state.get("change_password"):
                old_password = str(
                    old.get("password") or ""
                )
                if old_password:
                    commands.append(
                        {
                            "parse": (
                                f"interface {interface_arg} "
                                "authentication wpa-psk "
                                + self.client.quote_cli_argument(
                                    old_password
                                )
                            )
                        }
                    )

            if state.get("change_security"):
                commands.extend(
                    self._security_commands(
                        interface_arg=interface_arg,
                        security=str(
                            old.get("security") or "wpa2"
                        ),
                        password=str(
                            old.get("password") or ""
                        ),
                        change_password=bool(
                            old.get("password")
                        ),
                    )
                )

            commands.append(
                {
                    "parse": (
                        f"interface {interface_arg} hide-ssid"
                        if bool(old.get("hidden"))
                        else (
                            f"interface {interface_arg} "
                            "no hide-ssid"
                        )
                    )
                }
            )


        preserved_states = state.get("preserved_interface_states")
        if not isinstance(preserved_states, dict):
            preserved_states = {
                interface_id: bool(item["enabled"])
                for interface_id, item in physical.items()
                if isinstance(item, dict)
                and isinstance(item.get("enabled"), bool)
            }
        for interface_id, was_enabled in preserved_states.items():
            if not isinstance(was_enabled, bool):
                continue
            interface_arg = self.client.quote_cli_argument(
                interface_id
            )
            commands.append(
                {
                    "parse": (
                        f"interface {interface_arg} up"
                        if was_enabled
                        else f"interface {interface_arg} no up"
                    )
                }
            )

        commands.append(
            {"system": {"configuration": {"save": {}}}}
        )
        success, message = self.client.execute_rci_batch(
            commands,
            operation_name="Откат изменения Wi-Fi сети",
        )
        self._invalidate_logical_snapshot()
        if not success:
            return False, message

        old_ssid = str(state.get("logical_ssid") or "")
        for old in physical.values():
            if not old_ssid and isinstance(old, dict) and old.get("ssid"):
                old_ssid = str(old["ssid"])
                break

        physical_verified, physical_message = self.verify_network(
            interfaces=self._normalize_interfaces(
                state.get("interfaces")
            ),
            expected_ssid=old_ssid,
            expected_enabled=None,
            expected_interface_states=preserved_states,
            # Bandless profiles intentionally have no current AP linkage.
            # Their logical mapping is verified separately below.
            logical_profile_id="",
        )
        if not profile_id:
            return physical_verified, physical_message

        old_bands = self.normalize_bands(state.get("logical_bands"))
        logical_verified, logical_message, _ = self.verify_logical_network(
            profile_id=profile_id,
            expected_ssid=str(state.get("logical_ssid") or old_ssid),
            expected_bands=old_bands,
            expected_enabled=(
                bool(state.get("logical_enabled", False))
                if old_bands
                else False
            ),
            expected_security=(
                self._logical_security_mode(profile_config, "open")
                if state.get("change_security")
                else None
            ),
        )
        return (
            physical_verified and logical_verified,
            f"{logical_message} {physical_message}".strip(),
        )

    def _build_logical_create_command(
        self,
        *,
        profile_id: str,
        bridge_id: str,
        bands: tuple[str, ...],
        ssid: str,
        password: str,
        security: str,
        hidden: bool,
        enabled: bool,
        existing_profiles: dict[str, Any],
    ) -> dict[str, Any]:
        profile: dict[str, Any] = {
            "id": profile_id,
            "bind": {"interface": bridge_id},
            "band": self._logical_band_command_value(bands),
            # KeeneticOS names an unencrypted MWS profile ``none``. The
            # application's public model uses ``open`` only as a UI value.
            "encryption": self.mws_encryption_value(security),
            "ssid": {
                "name": ssid,
                "hide": hidden,
            },
            # Keenetic's web UI toggle reads the saved MWS field. Always
            # write it explicitly, including the enabled=True case.
            "enable": bool(enabled),
        }

        # The MWS command tree differs between KeeneticOS versions and
        # hardware families. Sending a valid but unsupported branch makes
        # RCI reject the whole command with ``no input``. Derive optional
        # defaults from fields exposed by at least one existing profile.
        optional_defaults = self._logical_create_optional_defaults(
            existing_profiles
        )
        profile.update(optional_defaults)
        if self.security_uses_password(security):
            profile["wpa"] = {"psk": password}
        return {"mws": {"wlan": profile}}

    @classmethod
    def _logical_create_optional_defaults(
        cls,
        existing_profiles: dict[str, Any],
    ) -> dict[str, Any]:
        def supports(*path: str) -> bool:
            for candidate in existing_profiles.values():
                current: Any = candidate
                for key in path:
                    if not isinstance(current, dict) or key not in current:
                        break
                    current = current[key]
                else:
                    return True
            return False

        result: dict[str, Any] = {}
        if supports("schedule"):
            result["schedule"] = {"no": True}
        if supports("wps", "enable"):
            result["wps"] = {"enable": False}
        if supports("peer-isolation"):
            result["peer-isolation"] = False
        if supports("rrm", "enable"):
            result["rrm"] = {"enable": False}

        ft: dict[str, Any] = {}
        if supports("ft", "enable"):
            ft["enable"] = False
        if supports("ft", "skip-band"):
            ft["skip-band"] = {"no": True}
        if supports("ft", "mdid"):
            ft["mdid"] = {"no": True}
        if supports("ft", "iapp", "key"):
            ft["iapp"] = {"key": {"no": True}}
        if ft:
            result["ft"] = ft

        band_steering: dict[str, Any] = {}
        if supports("band-steering", "enable"):
            band_steering["enable"] = False
        if supports("band-steering", "prefer-band"):
            band_steering["prefer-band"] = {"no": True}
        if band_steering:
            result["band-steering"] = band_steering

        if supports("mlo", "enable"):
            result["mlo"] = {"enable": False}
        return result

    def _logical_band_command_value(
        self,
        bands: tuple[str, ...],
    ) -> list[str] | dict[str, bool]:
        values = [
            self.BAND_TO_MWS[band]
            for band in bands
        ]
        # This is the same deletion marker used by Keenetic's own web UI.
        # An empty JSON list is not the canonical RCI representation for
        # removing the saved `band` command.
        return values if values else {"no": True}

    def _rollback_created_profile(
        self,
        profile_id: str,
    ) -> tuple[bool, str]:
        success, message = self.client.execute_rci_batch(
            [
                {"mws": {"wlan": {"id": profile_id, "no": True}}},
                {"system": {"configuration": {"save": {}}}},
            ],
            operation_name="Откат создания Wi-Fi сети",
        )
        self._invalidate_logical_snapshot()
        if not success:
            return False, message
        return self.verify_logical_deleted(profile_id)

    def _restore_logical_profile(
        self,
        profile_id: str,
        profile: dict[str, Any],
    ) -> tuple[bool, str]:
        if not isinstance(profile, dict) or not profile:
            return False, "Исходный профиль MWS не сохранён."
        restored = copy.deepcopy(profile)
        restored["id"] = profile_id
        success, message = self.client.execute_rci_batch(
            [
                {"mws": {"wlan": restored}},
                {"system": {"configuration": {"save": {}}}},
            ],
            operation_name="Восстановление Wi-Fi сети",
        )
        self._invalidate_logical_snapshot()
        if not success:
            return False, message
        for _ in range(6):
            logical = self.read_logical_snapshot(force=True)
            current = logical.config.get(profile_id)
            if isinstance(current, dict):
                return True, "Профиль MWS восстановлен."
            time.sleep(0.35)
        return False, f"{profile_id}: профиль MWS не восстановлен"

    def _apply_network_settings(
        self,
        *,
        interfaces: list[str],
        profile_id: str,
        profile_config: dict[str, Any],
        ssid: str,
        security: str,
        password: str,
        hidden: bool,
        current_bands: tuple[str, ...],
        change_password: bool,
        change_security: bool,
        previous_state: dict[str, Any],
    ) -> tuple[bool, str, dict[str, Any]]:
        """Apply an in-place edit, verify, then roll back if it cannot be confirmed."""
        requested_security = security if change_security else None
        commands: list[dict[str, Any]] = []
        if profile_id:
            commands.append(
                self._build_logical_update_command(
                    profile_id=profile_id,
                    profile_config=profile_config,
                    ssid=ssid,
                    hidden=hidden,
                    password=password,
                    security=security,
                    change_password=change_password,
                    change_security=change_security,
                )
            )

        for interface_id in interfaces:
            interface_arg = self.client.quote_cli_argument(
                interface_id
            )
            commands.append(
                {
                    "parse": (
                        f"interface {interface_arg} ssid "
                        + self.client.quote_cli_argument(ssid)
                    )
                }
            )
            # MWS is the source of truth for a logical Wi-Fi profile.  Sending
            # another security command directly to its physical AccessPoint
            # can race with MWS propagation and restore the previous mode.
            # Physical commands are therefore reserved for legacy networks.
            if (change_password or change_security) and not profile_id:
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
                        else (
                            f"interface {interface_arg} "
                            "no hide-ssid"
                        )
                    )
                }
            )

        preserved_states = previous_state.get(
            "preserved_interface_states"
        )
        if not isinstance(preserved_states, dict):
            preserved_states = {}
        for interface_id, was_enabled in preserved_states.items():
            if not isinstance(was_enabled, bool):
                continue
            interface_arg = self.client.quote_cli_argument(
                interface_id
            )
            commands.append(
                {
                    "parse": (
                        f"interface {interface_arg} up"
                        if was_enabled
                        else f"interface {interface_arg} no up"
                    )
                }
            )

        commands.append(
            {"system": {"configuration": {"save": {}}}}
        )

        success, message = self.client.execute_rci_batch(
            commands,
            operation_name="Не удалось изменить Wi-Fi сеть",
        )
        self._invalidate_logical_snapshot()
        if not success:
            self._record_network_update_event(
                "Не удалось изменить Wi-Fi сеть.",
                profile_id=profile_id,
                interfaces=interfaces,
                preserved_interface_states=preserved_states,
                verified=False,
                verification_message=message,
                extra_details={
                    "batch_failed": True,
                    "requested_security": requested_security,
                },
            )
            return (
                False,
                message,
                {
                    "interfaces": interfaces,
                    "mws_profile_id": profile_id,
                },
            )

        verified, verify_message = self.verify_network(
            interfaces=interfaces,
            expected_ssid=ssid,
            expected_enabled=None,
            expected_interface_states=preserved_states,
            logical_profile_id=profile_id,
        )
        if verified and profile_id:
            logical_verified, logical_message, _ = (
                self.verify_logical_network(
                    profile_id=profile_id,
                    expected_ssid=ssid,
                    expected_bands=current_bands,
                    expected_enabled=bool(
                        previous_state.get("logical_enabled", True)
                    ),
                    expected_security=requested_security,
                )
            )
            verified = logical_verified
            verify_message = (
                f"{verify_message} {logical_message}".strip()
            )
        if not verified:
            rollback_ok, rollback_message = (
                self._rollback_network_update(previous_state)
            )
            self._record_network_update_event(
                "Проверка изменения Wi-Fi сети не пройдена.",
                profile_id=profile_id,
                interfaces=interfaces,
                preserved_interface_states=preserved_states,
                verified=False,
                verification_message=verify_message,
                extra_details={
                    "rolled_back": rollback_ok,
                    "rollback_message": rollback_message,
                    "requested_security": requested_security,
                },
            )
            return (
                False,
                "Параметры отправлены, но проверка не пройдена: "
                + verify_message
                + (
                    " Изменения автоматически отменены."
                    if rollback_ok
                    else (
                        " Автоматический откат не подтверждён: "
                        + rollback_message
                    )
                ),
                {
                    "interfaces": interfaces,
                    "mws_profile_id": profile_id,
                    "rolled_back": rollback_ok,
                },
            )

        self._record_network_update_event(
            "Изменение Wi-Fi сети подтверждено.",
            profile_id=profile_id,
            interfaces=interfaces,
            preserved_interface_states=preserved_states,
            verified=True,
            verification_message=verify_message,
            extra_details={
                "requested_security": requested_security,
            },
        )
        self._forget_cached_interfaces(interfaces)
        return (
            True,
            f"Wi-Fi сеть «{ssid}» изменена.",
            {
                "interfaces": interfaces,
                "mws_profile_id": profile_id,
                "logical_profile_updated": bool(profile_id),
                "physical_state_preserved": True,
                "preserved_interfaces": list(preserved_states),
                "requested_security": requested_security,
            },
        )
