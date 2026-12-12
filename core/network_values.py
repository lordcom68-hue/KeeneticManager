"""Shared normalization of values from KeeneticOS; no I/O or Qt dependencies."""
from __future__ import annotations

import ipaddress
from collections.abc import Iterator
from itertools import chain
from typing import Any


_TRUE_WORDS = frozenset({"yes", "true", "1", "on", "enabled"})
_IPV6_KEYS = ("address", "ipv6-address", "ipv6_address", "global-address", "global_address")
_IPV6_KEY_SET = frozenset(_IPV6_KEYS)
_IP_SEPARATORS = str.maketrans("\n,;", "   ")


def switch_is_on(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in _TRUE_WORDS
    return isinstance(value, (int, float)) and value != 0


def mac_address(value: Any) -> str:
    compact = "".join(char for char in str(value or "") if char.isalnum()).upper()
    if len(compact) != 12 or any(char not in "0123456789ABCDEF" for char in compact):
        return ""
    return ":".join(compact[index:index + 2] for index in range(0, 12, 2))


def capability_tokens(value: Any) -> set[str]:
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, (list, tuple, set)):
        return set()
    return {token.lower() for item in value if (token := str(item).strip())}


def wifi_interfaces(network: dict[str, Any]) -> list[str]:
    values = network.get("interfaces")
    if not isinstance(values, list):
        values = str(network.get("interface_id") or "").split(",")
    return list(dict.fromkeys(text for item in values if (text := str(item or "").strip())))


def find_first_value(data: Any, keys: tuple[str, ...]) -> Any | None:
    """Prefer fields on this object before walking its children depth-first."""
    normalized = {key.lower() for key in keys}
    seen: set[int] = set()
    stack: list[Iterator[Any]] = [iter((data,))]
    while stack:
        item = next(stack[-1], _END)
        if item is _END:
            stack.pop()
        elif isinstance(item, dict) and id(item) not in seen:
            seen.add(id(item))
            for key, value in item.items():
                if value is not None and str(key).lower() in normalized:
                    return value
            stack.append(iter(item.values()))
        elif isinstance(item, list) and id(item) not in seen:
            seen.add(id(item))
            stack.append(iter(item))
    return None


def _ipv6_children(item: dict) -> Iterator[Any]:
    return chain(
        (item[key] for key in _IPV6_KEYS if key in item),
        (nested for key, nested in item.items() if key not in _IPV6_KEY_SET),
    )


def first_ipv6_address(data: Any) -> str | None:
    """Find the first non-link-local IPv6, falling back to the first link-local."""
    first_local = None
    seen: set[int] = set()
    stack: list[Iterator[Any]] = [iter((data,))]
    while stack:
        item = next(stack[-1], _END)
        if item is _END:
            stack.pop()
        elif isinstance(item, dict) and id(item) not in seen:
            seen.add(id(item))
            stack.append(_ipv6_children(item))
        elif isinstance(item, (list, tuple, set)) and id(item) not in seen:
            seen.add(id(item))
            stack.append(iter(item))
        elif isinstance(item, str):
            for token in item.translate(_IP_SEPARATORS).split():
                address_text = token.strip("[]() ").split("/", 1)[0].split("%", 1)[0].strip()
                if ":" not in address_text:
                    continue
                try:
                    address = ipaddress.IPv6Address(address_text)
                except ValueError:
                    continue
                if not address.is_link_local:
                    return str(address)
                if first_local is None:
                    first_local = str(address)
    return first_local


_END = object()
