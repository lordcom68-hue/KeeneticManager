"""One authority parser for explicitly saved management endpoints (never discovery)."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class RouterEndpoint:
    scheme: str
    host: str
    explicit_port: int | None = None

    @property
    def port(self) -> int:
        return self.explicit_port or (443 if self.scheme == "https" else 80)

    @property
    def authority(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.explicit_port}" if self.explicit_port else host

    @property
    def url(self) -> str:
        return f"{self.scheme}://{self.authority}"


def parse_endpoint(value: object, *, remote: bool) -> RouterEndpoint | None:
    """Only allow a single IP (LAN) or DNS name (KeenDNS), plus an optional port.

    An explicit LAN HTTPS scheme is respected, never downgraded. On KeenDNS
    even pasted http:// addresses are upgraded to HTTPS. No userinfo/path,
    query, fragment, zone id or invalid/ambiguous port reaches HTTP or logs.
    """
    raw = str(value or "").strip()
    if not raw or any(ord(c) < 33 or ord(c) == 127 for c in raw) or any(c in raw for c in "@?#\\%"):
        return None
    try:
        # Bare IPv6 must be bracketed before URL parsing. With a port the
        # caller must use [addr]:port; an unbracketed literal is always an IP.
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            ip = None
        if ip is not None and ip.version == 6:
            raw = f"[{ip}]"
        parts = urlsplit(raw if "://" in raw else "//" + raw)
        if (parts.scheme and parts.scheme not in {"http", "https"}) or parts.path not in ("", "/"):
            return None
        host = parts.hostname or ""
        port = parts.port  # raises for an out-of-range or non-numeric port
        if not host or port == 0 or parts.netloc.endswith(":"):
            return None
        if parts.netloc.count("[") or parts.netloc.count("]"):
            if not re.fullmatch(r"\[[^\[\]]+\](?::[0-9]+)?", parts.netloc):
                return None
        if remote:
            try:
                ipaddress.ip_address(host)
            except ValueError:
                pass
            else:
                return None
            host = host.encode("idna").decode("ascii").lower()
            labels = host.split(".")
            if (
                len(labels) < 2
                or len(host) > 253
                or not any(c.isalpha() for c in labels[-1])
                or any(
                    not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                    for label in labels
                )
            ):
                return None
        else:
            host = str(ipaddress.ip_address(host))
        return RouterEndpoint("https" if remote else (parts.scheme or "http"), host, port)
    except (ValueError, UnicodeError):
        return None


def router_endpoints(router: dict) -> tuple[RouterEndpoint, ...]:
    mode = str(router.get("connection_mode") or "auto").lower()
    endpoints = []
    for field, kind in (("local_ip", "local"), ("keendns", "keendns")):
        if mode in ("auto", kind):
            endpoint = parse_endpoint(router.get(field), remote=kind == "keendns")
            if endpoint is not None:
                endpoints.append(endpoint)
    return tuple(endpoints)


def is_keenetic_version(data: object) -> bool:
    return (
        isinstance(data, dict)
        and bool(data.get("release"))
        and any(key in data for key in ("ndw", "hw_id", "hw_version", "device"))
    )
