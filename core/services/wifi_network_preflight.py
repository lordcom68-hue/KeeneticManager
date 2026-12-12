"""Read-only target resolution and capacity checks before Wi-Fi writes."""
from __future__ import annotations

from typing import Any

from core.services.wifi_network_models import WifiUpdateTarget


_RejectedUpdate = tuple[bool, str, dict[str, Any]]


class WifiNetworkPreflightMixin:
    def _read_update_target(
        self, interfaces: list[str], requested_profile_id: str, ssid: str,
    ) -> WifiUpdateTarget | _RejectedUpdate:
        """Resolve the current APs and MWS profile, and reject an SSID collision."""
        config = self.client.interface_service.read_config(
            required=False
        )
        runtime = self.client.interface_service.read_runtime(
            required=False
        )
        if not isinstance(runtime, dict):
            runtime = {}
        interface_ssids = {
            interface_id: self._first_text(item, ("ssid", "network-name"))
            if isinstance(item := config.get(interface_id), dict) else ""
            for interface_id in interfaces
        }
        missing_interfaces = [
            interface_id for interface_id, name in interface_ssids.items()
            if not self.valid_ssid(name)
        ]
        if missing_interfaces:
            return (
                False,
                "Интерфейс редактируемой сети больше не найден. "
                "Обновите данные роутера и повторите попытку.",
                {
                    "preflight_rejected": True,
                    "missing_interfaces": missing_interfaces,
                },
            )

        old_ssids = set(interface_ssids.values()) - {""}
        old_ssid = next(iter(old_ssids)) if len(old_ssids) == 1 else ""

        logical_snapshot = self.read_logical_snapshot(force=True)
        mapped_profiles = None
        if requested_profile_id and isinstance(
            logical_snapshot.config.get(requested_profile_id),
            dict,
        ):
            profile_id = requested_profile_id
            mapped_profiles = self.configured_logical_profile_interfaces(logical_snapshot)
            profile_interfaces = mapped_profiles.get(profile_id, interfaces)
        else:
            profile_id, profile_interfaces = self.match_logical_profile(
                interfaces,
                logical_snapshot,
            )
        same_profile_runtime_interfaces = (
            self.logical_profile_interfaces(
                logical_snapshot.runtime
            ).get(profile_id, [])
            if profile_id
            else []
        )
        own_interface_keys = {
            interface_id.casefold()
            for interface_id in self._normalize_interfaces(
                [*interfaces, *same_profile_runtime_interfaces]
            )
        }
        duplicates = [
            interface_id
            for interface_id in self._find_network_by_ssid(config, ssid)
            if interface_id.casefold() not in own_interface_keys
        ]
        duplicate_profiles = [
            other_profile_id
            for other_profile_id in self._logical_profiles_by_ssid(
                logical_snapshot.config,
                ssid,
            )
            if other_profile_id.casefold() != profile_id.casefold()
        ]
        if duplicates or duplicate_profiles:
            return (
                False,
                f"Сеть с SSID «{ssid}» уже существует.",
                {
                    "preflight_rejected": True,
                    "interfaces": duplicates,
                    "mws_profile_ids": duplicate_profiles,
                },
            )
        profile_config = logical_snapshot.config.get(profile_id)
        if not isinstance(profile_config, dict):
            profile_config = {}
        if not old_ssid:
            ssid_data = profile_config.get("ssid")
            if isinstance(ssid_data, dict):
                old_ssid = str(ssid_data.get("name") or "").strip()
        return WifiUpdateTarget(
            config=config,
            runtime=runtime,
            logical_snapshot=logical_snapshot,
            profile_id=profile_id,
            profile_config=profile_config,
            profile_interfaces=profile_interfaces,
            mapped_profiles=mapped_profiles,
            old_ssid=old_ssid,
        )

    def _check_band_change_capacity(
        self,
        target: WifiUpdateTarget,
        requested_bands: tuple[str, ...],
        current_bands: tuple[str, ...],
    ) -> _RejectedUpdate | None:
        capabilities = self.capabilities(
            interface_data=target.runtime, interface_config_data=target.config,
        )
        bind = target.profile_config.get("bind")
        profile_segment = (
            str(bind.get("interface") or "").strip()
            if isinstance(bind, dict)
            else ""
        ) or capabilities.home_bridge_id
        occupied_by_other_profiles = (
            self._logical_occupied_bands(
                target.logical_snapshot.config,
                segment=profile_segment,
                exclude_profile_id=target.profile_id,
            )
        )
        unsupported = [
            band
            for band in requested_bands
            if band not in capabilities.supported_bands
        ]
        unavailable = [
            band
            for band in requested_bands
            if band not in current_bands
            and (
                band in occupied_by_other_profiles
                or not capabilities.physical_available_slots.get(band)
            )
        ]
        if unsupported or unavailable:
            unavailable_titles = [
                self.BAND_TITLES.get(band, band)
                for band in (*unsupported, *unavailable)
            ]
            return (
                False,
                "Нет свободной точки доступа для диапазонов: "
                + ", ".join(dict.fromkeys(unavailable_titles)),
                {
                    "preflight_rejected": True,
                    "unsupported_bands": unsupported,
                    "unavailable_bands": unavailable,
                    "available_slots": {
                        band: list(values)
                        for band, values
                        in capabilities.physical_available_slots.items()
                    },
                    "occupied_bands": sorted(
                        occupied_by_other_profiles
                    ),
                },
            )
        return None
