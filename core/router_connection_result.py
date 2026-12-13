from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core.topology_engine import TopologyResult


@dataclass
class ConnectionResult:
    success: bool
    message: str

    connected_url: str | None = None
    connection_type: str | None = None

    system_data: dict[str, Any] | None = None
    version_data: dict[str, Any] | None = None
    internet_data: dict[str, Any] | None = None
    interface_data: dict[str, Any] | None = None
    internet_connections: list[dict[str, Any]] | None = None
    topology: TopologyResult | None = None
    associations_data: Any = None
    hotspot_data: Any = None
    wifi_networks: list[dict[str, Any]] | None = None
    clients: list[dict[str, Any]] | None = None
    wifi_capabilities: dict[str, Any] | None = None
    router_capabilities: dict[str, Any] | None = None
    compatibility_profile: dict[str, Any] | None = None
    ports: list[dict[str, Any]] | None = None
    usb_data: Any = None
    creation_options: dict[str, Any] | None = None

    model: str | None = None
    version: str | None = None
    uptime: str | None = None
    cpu_load: str | None = None
    ram_usage: str | None = None

    memory_total: int | None = None
    memory_free: int | None = None

    # Состояние фонового мониторинга. Поля имеют значения по
    # умолчанию, чтобы сохранить совместимость со старым UI и тестами.
    connection_state: str = ""
    consecutive_failures: int = 0
    confirmed_offline: bool = False
    transient_failure_suppressed: bool = False
    last_result_message: str = ""
    failure_kind: str = ""

    # Assigned by the worker after authentication; never a credential.
    action_session_generation: int | None = field(default=None, repr=False, compare=False)
