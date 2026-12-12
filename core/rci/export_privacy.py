"""Privacy rules used only when creating a diagnostic archive for sharing."""

from __future__ import annotations

import ipaddress
import json
import math
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, is_dataclass
from os import PathLike
from urllib.parse import unquote

REDACTED = "[REDACTED]"
REDACTION_VERSION = 5

# Keep only public RCI operation labels, not arbitrary endpoint paths or names.
PUBLIC_ENDPOINTS = frozenset(
    {
        "auth",
        "connection",
        "show/components",
        "show/interface",
        "show/interface/stat",
        "show/ip/hotspot",
        "show/ip/route",
        "show/log",
        "show/mws/wlan",
        "show/ping-check",
        "show/sc/interface",
        "show/sc/mws/wlan",
        "show/sc/ping-check",
        "show/site-survey",
        "show/system",
        "show/version",
    }
)

PUBLIC_JSON_FILES = frozenset(
    {
        "router_record.json",
        "application_settings.json",
        "database_schema.json",
        "connection_state.json",
        "compatibility_profile.json",
        "firmware_catalog_summary.json",
        "router_self_check_summary.json",
        "router_self_check_history.json",
    }
)
PUBLIC_LOG_FILES = frozenset(
    {
        "application.log",
        "priority_debug.log",
        "hardware_guard.log",
        "crash_report.jsonl",
        "fatal_python.log",
    }
)

_IDENTITY_FIELDS = {
    "name",
    "login",
    "user",
    "username",
    "user-name",
    "account",
    "profile",
    "profile-name",
    "router-name",
    "client-name",
    "display-name",
    "group-name",
    "device-name",
    "host",
    "hostname",
    "host-name",
    "domain",
    "fqdn",
    "server",
    "server-name",
    "keendns",
    "keen-dns",
    "address",
    "remote-address",
    "local-address",
    "ip",
    "ipv4",
    "ipv6",
    "local-ip",
    "remote-ip",
    "public-ip",
    "mac",
    "mac-address",
    "bssid",
    "ssid",
    "serial",
    "serial-number",
    "service-tag",
    "device-id",
    "client-id",
    "router-id",
    "selected-router-id",
    "profile-id",
    "cid",
    "cloud-id",
    "cloud-cid",
    "file-name",
    "filename",
    "path",
    "directory",
    "url",
    "uri",
}
_OPAQUE_FIELDS = {
    "raw",
    "raw-body",
    "raw-response",
    "response-body",
    "response-text",
    "request-body",
    "payload-bytes",
    "serials",
    "credentials",
    "authorization",
    "cookie",
    "set-cookie",
    "challenge",
    "realm",
    "auth",
    "session",
    "credential",
    "keyring",
    "private",
}
_SECRET_TERMS = {
    "password",
    "passwd",
    "passphrase",
    "secret",
    "token",
    "psk",
    "apikey",
    "api-key",
    "private-key",
    "preshared-key",
    "keyring-ref",
    "credential-ref",
    "auth-user-pass",
    "http-proxy-user-pass",
    "authorization",
    "cookie",
    "x-ndm-challenge",
    "x-ndm-realm",
}
# Some RCI generators emit compound fields without hyphens, including
# lower/all-uppercase WireGuard names (PRIVATEKEY / PRESHAREDKEY).
_COMPACT_PRIVATE_FIELDS = {
    field.replace("-", "")
    for field in _IDENTITY_FIELDS | _OPAQUE_FIELDS | _SECRET_TERMS
} | {"accesstoken", "refreshtoken", "clientsecret", "sharedsecret"}

_SAFE_BOOLEAN_FIELDS = {
    "password-configured",
    "contains-local-paths",
    "contains-addresses",
    "contains-credentials",
}

_TECHNICAL_VALUES = {
    "snapshot-source": {"live", "cached", "unavailable"},
    "connection-mode": {"auto", "local", "keendns"},
    "connection-type": {"local", "keendns", "ip", "direct"},
}
_CONNECTION_STATES = {
    "unknown",
    "connected",
    "offline",
    "unstable",
    "retrying",
    "reconnecting",
    "authentication_required",
    "no_snapshot",
    "disconnected",
    "handoff",
}
for _field in (
    "connection-state",
    "transport-state",
    "current-connection-status",
    "last-connection-state",
    "previous-state",
    "new-state",
):
    _TECHNICAL_VALUES[_field] = _CONNECTION_STATES


_CID_ANNOTATION = re.compile(r"(?i)\b(?:cid|cloud[\s_.-]*(?:id|cid))\s+(?:['\"])?[\w.-]+")
_LABEL_NAMES = (
    r"(?:pass(?:word|wd|phrase)?|secret|(?:access[-_. ]?|refresh[-_. ]?|auth[-_. ]?)?token|"
    r"api[-_. ]?key|psk|private[-_. ]?key|preshared[-_. ]?key|credential(?:[-_. ]?ref)?|"
    r"authorization|(?:set[-_. ]?)?cookie|x[-_. ]?ndm[-_. ]?(?:realm|challenge)|"
    r"username|user[-_. ]?name|user|login|name|(?:router|device|client|group)[-_. ]?name|"
    r"profile(?:[-_. ]?(?:name|id))?|cid|cloud[-_. ]?(?:id|cid)|"
    r"keendns|keen[-_. ]?dns|host(?:[-_. ]?name)?|mac(?:[-_. ]?address)?|"
    r"bssid|ssid|serial(?:[-_. ]?number)?|device[-_. ]?id|"
    r"(?:(?:local|remote|public)[-_. ]?)?ip(?:v[46])?|(?:file[-_. ]?)?path|"
    r"filename|file[-_. ]?name|directory|логин|пароль|профиль|учётная запись)"
)
_LABEL = re.compile(rf"(?im)(?<![\w-])({_LABEL_NAMES})[\"']?\s*[:=][ \t]*[^\r\n|;]+")
_SPACE_LABEL = re.compile(
    r"(?im)(?<![\w-])(login|user[-_. ]?name|password|passphrase|profile|"
    r"логин|имя пользователя|пароль|профиль)[ \t]+[^\r\n|;]+"
)
_AUTH_VALUE = re.compile(r"(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9+/_.~=-]{4,}")
_KNOWN_BLOCK = re.compile(
    r"(?is)-----BEGIN\s+(?:(?:RSA|EC|OPENSSH|DSA|ENCRYPTED)\s+)?"
    r"(?:PRIVATE KEY|CERTIFICATE|OPENVPN STATIC KEY[^\r\n]*)-----.*?"
    r"(?:-----END[^\r\n]*-----|\Z)"
)
_OPENVPN_BLOCK = re.compile(
    r"(?is)<(?P<tag>key|cert|ca|tls-auth|tls-crypt(?:-v2)?|pkcs12|secret)>.*?"
    r"(?:</(?P=tag)>|\Z)"
)
_URL = re.compile(r"(?i)\b(?:[a-z][a-z0-9+.-]{0,24}://|www\.)[^\s<>'\"|,]+")
_EMAIL = re.compile(r"(?i)(?<![\w@])[\w.+%-]+@[\w.-]+")
_MAC = re.compile(
    r"(?i)(?<![0-9a-f])(?:[0-9a-f]{2}(?::[0-9a-f]{2}){5}"
    r"|[0-9a-f]{2}(?:-[0-9a-f]{2}){5}|[0-9a-f]{4}(?:\.[0-9a-f]{4}){2}"
    r"|[0-9a-f]{12})(?![0-9a-f])"
)
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?!\w|\.\d)(?:/\d{1,2})?")
_IPV6_CANDIDATE = re.compile(r"(?i)(?<![\w:])[0-9a-f:.]{0,4}(?::[0-9a-f:.]{0,39})+(?:%[\w.-]+)?")
_DNS_OR_FILENAME = re.compile(r"(?i)(?<![\w.-])(?:[^\W_][\w-]*\.)+[^\W\d_][\w-]*(?![\w-])")
_QUOTED_PATH = re.compile(
    r"""(?P<q>['"])(?:[a-zA-Z]:[/\\]|[/\\~.]?[/\\]|[^\s'"|/\\]+[/\\])[^'"\r\n]*(?P=q)"""
)
_PATH_LINE_TAIL = re.compile(
    r"""(?im)(?<![\w/:])(?:[a-z]:[\\/]|\\\\+|//|~[\\/]|[/\\]"""
    r"""|\.\.?[\\/]|(?:\$HOME|%[a-z_]+%)[\\/]|[\w.-]+[\\/])[^ \t\r\n|;][^\r\n|;]*"""
)
_SAFE_VERSION = re.compile(r"\d{1,4}(?:\.\d{1,4}){1,4}(?:[-_][A-Za-z0-9]{1,12})?")
_SAFE_TIMESTAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)")
_MAX_KNOWN_VALUES = 2048
_MAX_KNOWN_LENGTH = 256


def _key_name(key: str) -> str:
    camel_split = re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", key.strip())
    return re.sub(r"[\s_.-]+", "-", camel_split).lower()


def _private_key(key: str) -> bool:
    if key in _SAFE_BOOLEAN_FIELDS:
        return False
    compact = key.replace("-", "")
    if compact in _COMPACT_PRIVATE_FIELDS or compact.endswith(("privatekey", "presharedkey")):
        return True
    pieces = key.split("-")
    return (
        any(
            word in pieces
            for word in (
                "cid",
                "password",
                "passwd",
                "passphrase",
                "secret",
                "token",
                "cookie",
                "psk",
            )
        )
        or any(f"-{term}-" in f"-{key}-" for term in _SECRET_TERMS)
        or key.endswith(
            (
                "-url",
                "-uri",
                "-host",
                "-hostname",
                "-address",
                "-ip",
                "-mac",
                "-path",
                "-directory",
                "-filename",
                "-file-name",
                "-serial",
                "-cloud-id",
            )
        )
    )


def _ipv6_replacement(match: re.Match[str]) -> str:
    value = match[0]
    address = value.rstrip(".")
    candidate = address.lstrip(":") if not address.startswith("::") else address
    if candidate.count(":") < 2:
        return value
    try:
        parsed = ipaddress.ip_address(candidate)
    except ValueError:
        return value
    return REDACTED + value[len(address) :] if parsed.version == 6 else value


def snapshot_member(endpoint: str, index: int) -> str:
    candidate = endpoint.strip().strip("/")
    if candidate.startswith("rci/"):
        candidate = candidate[4:]
    if candidate in PUBLIC_ENDPOINTS:
        return f"snapshots/{candidate.replace('/', '_')}.json"
    return f"snapshots/snapshot_{index:03d}.json"


def extra_member(filename: str, index: int) -> str:
    name = str(filename or "")
    return name if name in PUBLIC_JSON_FILES else f"attachments/metadata_{index:03d}.json"


def log_member(name: str, index: int) -> str:
    if name in PUBLIC_LOG_FILES:
        return f"logs/{name}"
    if re.fullmatch(r"priority_debug_router_(?:\d+|unknown)\.log", name):
        return "logs/priority_debug_router.log"
    for prefix in ("connection_attempts", "operation_history"):
        if re.fullmatch(rf"{prefix}_router_(?:\d+|unknown)\.jsonl(?:\.1)?", name):
            return f"logs/{prefix}.jsonl"
    suffix = "jsonl" if is_json_lines(name) else "log"
    return f"logs/log_{index:03d}.{suffix}"


def is_json_lines(name: str) -> bool:
    return name.endswith((".jsonl", ".jsonl.1"))


def parse_json_lines(text: str) -> list[dict]:
    records = []
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            continue  # Do not copy an unparsed or partial record into the archive.
        if isinstance(record, dict):
            records.append(record)
    return records


class ExportRedactor:
    """Redact at the export boundary, leaving the local caches intact."""

    def __init__(self, sources: Iterable[object], sanitize_secrets: Callable[[str], str]) -> None:
        self._sanitize_secrets = sanitize_secrets
        private: set[str] = set()
        for source in sources:
            self._collect(source, private)
        # Limit resource use on very large local logs. Structured redaction is
        # applied regardless of whether a value fits in this free-text index.
        values = sorted(private, key=lambda value: (-len(value), value))
        self._known = (
            re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, values)) + r")(?!\w)", re.IGNORECASE)
            if values
            else None
        )

    @classmethod
    def _collect(
        cls,
        value: object,
        found: set[str],
        key: str = "",
        depth: int = 0,
        *,
        nested_private: bool = False,
    ) -> None:
        if depth > 64 or len(found) >= _MAX_KNOWN_VALUES:
            return
        private = nested_private or _private_key(key)
        if isinstance(value, Mapping):
            for name, item in value.items():
                field = _key_name(str(name))
                cls._collect(item, found, field, depth + 1, nested_private=private)
        elif isinstance(value, (list, tuple)):
            for item in value:
                cls._collect(item, found, key, depth + 1, nested_private=private)
        elif isinstance(value, str) and private:
            clean = value.strip()
            if 2 <= len(clean) <= _MAX_KNOWN_LENGTH and clean != REDACTED:
                found.add(clean)
        elif isinstance(value, int) and not isinstance(value, bool) and key in {"cid", "cloud-id"}:
            found.add(str(value))

    def text(self, value: str) -> str:
        # Percent-encoded paths and URLs should take the same privacy route.
        text = value
        for _ in range(2):
            decoded = unquote(text) if "%" in text else text
            if decoded == text:
                break
            text = decoded
        text = self._sanitize_secrets(text)
        text = _KNOWN_BLOCK.sub(REDACTED, text)
        text = _OPENVPN_BLOCK.sub(REDACTED, text)
        text = _URL.sub(REDACTED, text)
        text = _EMAIL.sub(REDACTED, text)
        text = _AUTH_VALUE.sub(REDACTED, text)
        text = _LABEL.sub(lambda match: f"{match[1]}: {REDACTED}", text)
        text = _SPACE_LABEL.sub(lambda match: f"{match[1]}: {REDACTED}", text)
        text = _CID_ANNOTATION.sub(f"CID: {REDACTED}", text)
        text = _QUOTED_PATH.sub(REDACTED, text)
        text = _PATH_LINE_TAIL.sub(REDACTED, text)
        text = _IPV6_CANDIDATE.sub(_ipv6_replacement, text)
        text = _MAC.sub(REDACTED, text)
        text = _IPV4.sub(REDACTED, text)
        text = _DNS_OR_FILENAME.sub(REDACTED, text)
        return self._known.sub(REDACTED, text) if self._known is not None else text

    def value(self, value: object, *, parent_key: str = "", depth: int = 0):
        if depth > 64:
            return REDACTED
        if value is None:
            return None
        if parent_key in _SAFE_BOOLEAN_FIELDS and isinstance(value, bool):
            return value
        if _private_key(parent_key):
            return REDACTED
        if is_dataclass(value) and not isinstance(value, type):
            value = asdict(value)
        if isinstance(value, Mapping):
            result = {}
            for index, (key, nested) in enumerate(value.items(), 1):
                raw_key = str(key)
                field = _key_name(raw_key)
                if parent_key == "rci-success-by-endpoint" and raw_key in PUBLIC_ENDPOINTS:
                    export_key = raw_key
                else:
                    export_key = self.text(raw_key)
                if not export_key or export_key in result:
                    export_key = f"[REDACTED field {index}]"
                    while export_key in result:
                        export_key += "_"
                if parent_key == "iapp" and field == "key":
                    result[export_key] = REDACTED
                else:
                    result[export_key] = self.value(nested, parent_key=field, depth=depth + 1)
            return result
        if isinstance(value, (list, tuple, set)):
            items = sorted(value, key=str) if isinstance(value, set) else value
            return [self.value(item, parent_key=parent_key, depth=depth + 1) for item in items]
        if isinstance(value, float) and not math.isfinite(value):
            return REDACTED
        if isinstance(value, (bool, int, float)):
            return value
        if isinstance(value, PathLike):
            return REDACTED
        if isinstance(value, str):
            if value in _TECHNICAL_VALUES.get(parent_key, ()):
                return value
            if parent_key.endswith("endpoint") and value in PUBLIC_ENDPOINTS:
                return value
            if (
                parent_key.endswith("at") or parent_key == "timestamp"
            ) and _SAFE_TIMESTAMP.fullmatch(value):
                return value
            if parent_key.endswith("version") and _SAFE_VERSION.fullmatch(value):
                return value
            return self.text(value)
        # Avoid falling back to repr()/str() on opaque objects or binary data.
        return REDACTED
