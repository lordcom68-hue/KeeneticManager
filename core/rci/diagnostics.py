from __future__ import annotations

import copy
import json
import re
import zipfile
from dataclasses import asdict, is_dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from core.rci.export_privacy import (
    REDACTION_VERSION,
    ExportRedactor,
    extra_member,
    is_json_lines,
    log_member,
    parse_json_lines,
    snapshot_member,
)
from core.services.diagnostic_build_info import diagnostic_runtime_metadata

REDACTED = "[REDACTED]"

_SECRET_KEY_PARTS = {
    "password",
    "passwd",
    "passphrase",
    "secret",
    "token",
    "private-key",
    "private_key",
    "preshared-key",
    "preshared_key",
    "psk",
    "auth",
    "authorization",
    "cookie",
    "session",
    "challenge",
    "credential",
}

_SECRET_CHILD_KEYS = {
    ("iapp", "key"),
}

_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN[ \t]+"
    r"(?:RSA |EC |OPENSSH |DSA )?"
    r"(?:PRIVATE KEY|ENCRYPTED PRIVATE KEY|CERTIFICATE)"
    r"-----.*?"
    r"-----END[ \t]+"
    r"(?:RSA |EC |OPENSSH |DSA )?"
    r"(?:PRIVATE KEY|ENCRYPTED PRIVATE KEY|CERTIFICATE)"
    r"-----",
    re.IGNORECASE | re.DOTALL,
)

_OPENVPN_BLOCK_RE = re.compile(
    r"<(?P<tag>"
    r"key|cert|ca|tls-auth|tls-crypt|"
    r"tls-crypt-v2|pkcs12|secret"
    r")>"
    r".*?"
    r"</(?P=tag)>",
    re.IGNORECASE | re.DOTALL,
)

_INLINE_SECRET_RE = re.compile(
    r"(?im)^(\s*"
    r"(?:password|passwd|passphrase|secret|token|"
    r"auth-user-pass|http-proxy-user-pass|"
    r"private-key|preshared-key|psk)"
    r"\s*(?:=|:|\s)\s*)"
    r"(.+?)\s*$"
)

_URI_CREDENTIAL_RE = re.compile(
    r"(?P<scheme>[a-z][a-z0-9+.-]*://)"
    r"(?P<user>[^/\s:@]+):"
    r"(?P<password>[^@\s/]+)@",
    re.IGNORECASE,
)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat()


def _unique_archive_name(
    value: str,
    used_names: set[str],
) -> str:
    """Return a stable ZIP member name without duplicate entries."""
    normalized = str(value or "").replace("\\", "/").lstrip("/")
    candidate = normalized or "file"
    if candidate not in used_names:
        used_names.add(candidate)
        return candidate

    path = PurePosixPath(candidate)
    parent = "" if str(path.parent) == "." else f"{path.parent}/"
    suffix = path.suffix
    stem = path.name[: -len(suffix)] if suffix else path.name
    index = 2
    while True:
        alternative = f"{parent}{stem}_{index}{suffix}"
        if alternative not in used_names:
            used_names.add(alternative)
            return alternative
        index += 1


def sanitize_text(value: str) -> str:
    text = str(value)

    text = _PEM_BLOCK_RE.sub(
        "-----BEGIN REDACTED-----\n"
        f"{REDACTED}\n"
        "-----END REDACTED-----",
        text,
    )

    def replace_openvpn(
        match: re.Match[str],
    ) -> str:
        tag = match.group("tag")
        return (
            f"<{tag}>\n"
            f"{REDACTED}\n"
            f"</{tag}>"
        )

    text = _OPENVPN_BLOCK_RE.sub(
        replace_openvpn,
        text,
    )

    text = _INLINE_SECRET_RE.sub(
        lambda match: (
            f"{match.group(1)}{REDACTED}"
        ),
        text,
    )

    text = _URI_CREDENTIAL_RE.sub(
        lambda match: (
            f"{match.group('scheme')}"
            f"{match.group('user')}:"
            f"{REDACTED}@"
        ),
        text,
    )

    return text


def _key_is_sensitive(key: Any) -> bool:
    normalized = (
        str(key or "")
        .strip()
        .lower()
        .replace("_", "-")
    )

    if normalized in _SECRET_KEY_PARTS:
        return True

    return any(
        part in normalized
        for part in (
            "password",
            "passwd",
            "passphrase",
            "private-key",
            "preshared-key",
            "access-token",
            "refresh-token",
            "client-secret",
            "shared-secret",
        )
    )


def _child_key_is_sensitive(
    parent_key: Any,
    key: Any,
) -> bool:
    """Return whether a normally generic child key is secret in context."""
    normalized_parent = (
        str(parent_key or "")
        .strip()
        .lower()
        .replace("_", "-")
    )
    normalized_key = (
        str(key or "")
        .strip()
        .lower()
        .replace("_", "-")
    )
    return (
        normalized_parent,
        normalized_key,
    ) in _SECRET_CHILD_KEYS


def sanitize_value(
    value: Any,
    *,
    parent_key: str = "",
) -> Any:
    if _key_is_sensitive(parent_key):
        return REDACTED

    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, nested in value.items():
            key_text = str(key)
            if _child_key_is_sensitive(parent_key, key_text):
                result[key_text] = REDACTED
                continue
            result[key_text] = sanitize_value(
                nested,
                parent_key=key_text,
            )
        return result

    if isinstance(value, list):
        return [
            sanitize_value(
                nested,
                parent_key=parent_key,
            )
            for nested in value
        ]

    if isinstance(value, tuple):
        return [
            sanitize_value(
                nested,
                parent_key=parent_key,
            )
            for nested in value
        ]

    if isinstance(value, set):
        return [
            sanitize_value(
                nested,
                parent_key=parent_key,
            )
            for nested in sorted(
                value,
                key=lambda item: str(item),
            )
        ]

    if isinstance(value, str):
        return sanitize_text(value)

    return value


class DiagnosticCollector:
    """
    Собирает ограниченный журнал RCI и создаёт безопасный ZIP.

    Все снимки, события, метаданные и текстовые журналы проходят
    повторную очистку непосредственно перед записью в архив.
    """

    MAX_EVENTS = 500
    MAX_SNAPSHOTS = 64
    MAX_LOG_BYTES = 2_000_000
    MAX_CONNECTION_ATTEMPTS = 1000

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.snapshots: dict[str, Any] = {}
        self.connection_attempts: list[dict[str, Any]] = []

        # Успешные RCI-запросы происходят десятки раз за один
        # цикл мониторинга. В 0.19.3 каждый из них занимал место
        # в events.json и вытеснял полезные ошибки за считанные
        # минуты. Теперь успехи хранятся в компактной статистике,
        # а событийный журнал предназначен для ошибок и важных
        # операций.
        self.rci_success_total = 0
        self.rci_success_by_endpoint: dict[str, int] = {}
        self.first_rci_success_at: str | None = None
        self.last_rci_success_at: str | None = None
        self.last_rci_success_endpoint: str | None = None

    def clear(self) -> None:
        self.events.clear()
        self.snapshots.clear()
        self.connection_attempts.clear()
        self.rci_success_total = 0
        self.rci_success_by_endpoint.clear()
        self.first_rci_success_at = None
        self.last_rci_success_at = None
        self.last_rci_success_endpoint = None

    def record_snapshot(
        self,
        endpoint: str,
        data: Any,
    ) -> None:
        key = str(endpoint or "snapshot").strip()

        self.snapshots[key] = copy.deepcopy(data)

        while len(self.snapshots) > self.MAX_SNAPSHOTS:
            oldest = next(iter(self.snapshots))
            self.snapshots.pop(oldest, None)

    def record_rci_success(
        self,
        endpoint: str,
    ) -> None:
        """
        Учитывает успешный RCI-запрос без добавления шумного
        события в events.json.
        """
        normalized_endpoint = str(
            endpoint or "unknown"
        ).strip() or "unknown"
        timestamp = _now_iso()

        self.rci_success_total += 1
        self.rci_success_by_endpoint[normalized_endpoint] = (
            self.rci_success_by_endpoint.get(
                normalized_endpoint,
                0,
            )
            + 1
        )

        if self.first_rci_success_at is None:
            self.first_rci_success_at = timestamp

        self.last_rci_success_at = timestamp
        self.last_rci_success_endpoint = normalized_endpoint

    def statistics_dict(self) -> dict[str, Any]:
        event_type_counts: dict[str, int] = {}

        for event in self.events:
            event_type = str(
                event.get("type") or "unknown"
            )
            event_type_counts[event_type] = (
                event_type_counts.get(event_type, 0)
                + 1
            )

        return {
            "rci_success_total": self.rci_success_total,
            "rci_success_by_endpoint": dict(
                sorted(
                    self.rci_success_by_endpoint.items()
                )
            ),
            "first_rci_success_at": self.first_rci_success_at,
            "last_rci_success_at": self.last_rci_success_at,
            "last_rci_success_endpoint": (
                self.last_rci_success_endpoint
            ),
            "event_type_counts": event_type_counts,
            "connection_attempt_count": len(
                self.connection_attempts
            ),
        }

    def record_event(
        self,
        event_type: str,
        message: str,
        *,
        endpoint: str | None = None,
        details: Any = None,
    ) -> None:
        event: dict[str, Any] = {
            "timestamp": _now_iso(),
            "type": str(event_type),
            "message": str(message),
        }

        if endpoint:
            event["endpoint"] = str(endpoint)

        if details is not None:
            event["details"] = copy.deepcopy(details)

        self.events.append(event)

        if len(self.events) > self.MAX_EVENTS:
            del self.events[
                : len(self.events) - self.MAX_EVENTS
            ]

    def record_exception(
        self,
        error: BaseException,
        *,
        endpoint: str | None = None,
        message: str | None = None,
    ) -> None:
        self.record_event(
            "exception",
            message or str(error),
            endpoint=endpoint,
            details={
                "exception_type": (
                    type(error).__name__
                ),
                "exception": str(error),
            },
        )

    def record_connection_attempt(
        self,
        attempt: dict[str, Any],
    ) -> None:
        """Сохраняет ограниченную историю сетевых попыток."""
        self.connection_attempts.append(
            copy.deepcopy(attempt)
        )

        if (
            len(self.connection_attempts)
            > self.MAX_CONNECTION_ATTEMPTS
        ):
            del self.connection_attempts[
                : len(self.connection_attempts)
                - self.MAX_CONNECTION_ATTEMPTS
            ]

    @staticmethod
    def _capabilities_dict(
        capabilities: Any,
    ) -> dict[str, Any]:
        if capabilities is None:
            return {}

        if is_dataclass(capabilities):
            return asdict(capabilities)

        if isinstance(capabilities, dict):
            return dict(capabilities)

        to_dict = getattr(
            capabilities,
            "to_dict",
            None,
        )

        if callable(to_dict):
            result = to_dict()

            if isinstance(result, dict):
                return result

        result: dict[str, Any] = {}

        for name in (
            "usb",
            "storage",
            "wireguard",
            "openvpn",
            "zerotier",
            "mobile",
            "smb",
        ):
            if hasattr(capabilities, name):
                result[name] = bool(
                    getattr(capabilities, name)
                )

        return result

    @staticmethod
    def _resolve_archive_path(
        destination: str | Path,
    ) -> Path:
        path = Path(destination).expanduser()

        if (
            path.suffix.lower() == ".zip"
            and not path.is_dir()
        ):
            path.parent.mkdir(
                parents=True,
                exist_ok=True,
            )
            return path

        path.mkdir(
            parents=True,
            exist_ok=True,
        )

        timestamp = (
            datetime.now()
            .astimezone()
            .strftime("%Y-%m-%d_%H-%M-%S")
        )

        return (
            path
            / f"keenetic_diagnostic_{timestamp}_{uuid4().hex[:12]}.zip"
        )

    def _read_export_logs(self, paths: list[str | Path]) -> list[tuple[Path, str | list[dict]]]:
        logs: list[tuple[Path, str | list[dict]]] = []
        for value in paths:
            path = Path(value)
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                with path.open("rb") as stream:
                    raw = stream.read(self.MAX_LOG_BYTES + 1)
                if len(raw) > self.MAX_LOG_BYTES:
                    # Never export the trailing partial record.
                    raw = raw[: self.MAX_LOG_BYTES].rpartition(b"\n")[0]
                if not raw or b"\0" in raw:
                    continue
                text = raw.decode("utf-8-sig")
            except (OSError, UnicodeError):
                continue
            logs.append((path, parse_json_lines(text) if is_json_lines(path.name) else text))
        return logs

    def create_archive(
        self,
        destination: str | Path,
        *,
        metadata: dict[str, Any] | None = None,
        capabilities: Any = None,
        application_logs: list[str | Path] | None = None,
        extra_json_files: dict[str, Any] | None = None,
    ) -> Path:
        archive_path = self._resolve_archive_path(destination)
        information = dict(metadata or {})
        features = self._capabilities_dict(capabilities)
        statistics = self.statistics_dict()
        logs = self._read_export_logs(application_logs or [])
        extras = extra_json_files or {}
        redactor = ExportRedactor(
            [
                information, features, *extras.values(),
                self.events, self.connection_attempts, *self.snapshots.values(),
                *({"path": str(path), "file_name": path.name} for path, _ in logs),
                *(log for _, log in logs if isinstance(log, list)),
            ],
            sanitize_text,
        )

        manifest = {
            **diagnostic_runtime_metadata(),
            "created_at": _now_iso(),
            "metadata": redactor.value(information),
            "capabilities": redactor.value(features),
            "snapshot_count": len(self.snapshots),
            "event_count": len(self.events),
            "connection_attempt_count": len(self.connection_attempts),
            "statistics": redactor.value(statistics),
            "security": {
                "redaction_version": REDACTION_VERSION,
                "vpn_embedded_secrets_removed": True,
                "wifi_roaming_secrets_removed": True,
                "privacy_redaction": "network-and-user-identifiers",
            },
        }

        # Only expose a finished archive, including on error or cancellation.
        with TemporaryDirectory(prefix=".keenetic-export-", dir=archive_path.parent) as working:
            temporary = Path(working) / "diagnostics.zip"
            with zipfile.ZipFile(temporary, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
                used_names: set[str] = set()

                def write_bytes(filename: str, payload: bytes) -> None:
                    archive.writestr(_unique_archive_name(filename, used_names), payload)

                def write_json(filename: str, payload: Any) -> None:
                    write_bytes(filename, json.dumps(
                        payload, ensure_ascii=False, indent=2, allow_nan=False,
                    ).encode("utf-8"))

                write_json("manifest.json", manifest)
                write_json("events.json", redactor.value(self.events))
                write_json("statistics.json", manifest["statistics"])
                write_json("connection_attempts.json", redactor.value(self.connection_attempts))

                for index, (filename, value) in enumerate(extras.items(), 1):
                    write_json(extra_member(filename, index), redactor.value(value))

                for index, (endpoint, snapshot) in enumerate(self.snapshots.items(), 1):
                    write_json(snapshot_member(endpoint, index), redactor.value(snapshot))

                for index, (path, log) in enumerate(logs, 1):
                    member = log_member(path.name, index)
                    if isinstance(log, list):
                        safe_log = "".join(
                            json.dumps(redactor.value(line), ensure_ascii=False, allow_nan=False) + "\n"
                            for line in log
                        )
                    else:
                        safe_log = redactor.text(log)
                    write_bytes(member, safe_log.encode("utf-8"))

            temporary.replace(archive_path)
        return archive_path
