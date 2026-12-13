"""Bounded, cancellable read-only check of one saved router profile."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import time
from dataclasses import dataclass
from typing import Literal

from PySide6.QtCore import QObject, QTimer, Qt, QUrl, Signal
from PySide6.QtNetwork import (
    QNetworkAccessManager,
    QNetworkReply,
    QNetworkRequest,
    QSslCertificate,
    QSslConfiguration,
)

from core.services.router_endpoint import RouterEndpoint, is_keenetic_version


ProbeOutcome = Literal[
    "confirmed", "unconfirmed", "timeout", "dns_error", "tls_error", "connection_refused",
    "network_error", "redirect", "http_error", "internal_error",
]


@dataclass(frozen=True, slots=True)
class RouterProbeResult:
    outcome: ProbeOutcome
    elapsed_ms: int | None = None
    http_status: int | None = None


def router_probe_tls() -> QSslConfiguration:
    """Keep platform PKI and honor an explicitly configured PEM trust bundle."""
    config = QSslConfiguration.defaultConfiguration()
    candidates = {
        os.environ.get("SSL_CERT_FILE", ""),
        os.environ.get("REQUESTS_CA_BUNDLE", ""),
    }
    try:
        for raw in os.environ.get("SSL_CERT_DIR", "").split(os.pathsep):
            if raw:
                candidates.update(
                    str(path)
                    for path in Path(raw).iterdir()
                    if re.fullmatch(r"[0-9a-fA-F]{8}\.\d+", path.name)
                )
    except OSError:
        pass  # The normal platform roots still apply.
    for filename in sorted(candidates - {""}):
        certificates = QSslCertificate.fromPath(
            filename, syntax=QSslCertificate.PatternSyntax.FixedString
        )
        if certificates:
            config.addCaCertificates(certificates)
    return config


class RouterProbe(QObject):
    """One event-loop driven profile probe; one absolute deadline per endpoint.

    The deadline begins before GET /auth, includes resolution and TLS, and is
    shared with the optional version lookup. Aborting a reply does not join a
    Python thread or wait for DNS/HTTP on the scheduler thread.
    """

    finished = Signal(bool, str)
    endpoint_checked = Signal(object)  # RouterProbeResult, no addresses or payloads
    MAX_VERSION_BYTES = 32_768

    def __init__(
        self,
        manager: QNetworkAccessManager,
        endpoints: tuple[RouterEndpoint, ...],
        timeout_seconds: float,
        tls: QSslConfiguration,
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._manager = manager
        self._endpoints = iter(endpoints)
        self._timeout = timeout_seconds
        self._tls = tls
        self._endpoint: RouterEndpoint | None = None
        self._reply: QNetworkReply | None = None
        self._started_at = 0.0
        self._deadline = 0.0
        self._done = False
        self._body = bytearray()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._timeout_endpoint)

    def start(self) -> None:
        self._next_endpoint()

    def cancel(self) -> None:
        self._done = True
        self._timer.stop()
        self._discard_reply()

    def _discard_reply(self) -> None:
        reply = self._reply
        self._reply = None  # abort() can emit finished synchronously
        if reply is not None:
            if not reply.isFinished():
                reply.abort()
            reply.deleteLater()

    def _finish(self, success: bool) -> None:
        address = self._endpoint.url if (success and self._endpoint) else ""
        self.cancel()
        self.finished.emit(success, address)

    def _next_endpoint(self) -> None:
        self._discard_reply()
        if self._done:
            return
        self._endpoint = next(self._endpoints, None)
        if self._endpoint is None:
            self._finish(False)
            return
        self._started_at = time.monotonic()
        self._deadline = self._started_at + self._timeout
        self._timer.start(max(1, round(self._timeout * 1_000)))
        self._get("/auth")

    def _get(self, path: str) -> None:
        assert self._endpoint is not None
        request = QNetworkRequest(QUrl(self._endpoint.url + path))
        attribute = QNetworkRequest.Attribute
        manual = QNetworkRequest.LoadControl.Manual
        request.setAttribute(
            attribute.RedirectPolicyAttribute, QNetworkRequest.RedirectPolicy.ManualRedirectPolicy
        )
        request.setAttribute(attribute.AuthenticationReuseAttribute, manual)
        request.setAttribute(attribute.CookieLoadControlAttribute, manual)
        request.setAttribute(attribute.CookieSaveControlAttribute, manual)
        request.setAttribute(
            attribute.CacheLoadControlAttribute, QNetworkRequest.CacheLoadControl.AlwaysNetwork
        )
        request.setAttribute(attribute.CacheSaveControlAttribute, False)
        request.setRawHeader(b"Accept", b"application/json")
        request.setRawHeader(b"User-Agent", b"KeeneticManager/RouterStatusCheck")
        request.setSslConfiguration(self._tls)
        self._body.clear()
        reply = self._manager.get(request)
        self._reply = reply
        reply.setReadBufferSize(self.MAX_VERSION_BYTES + 1)
        if path == "/auth":
            reply.metaDataChanged.connect(lambda: self._auth_response(reply))
            reply.finished.connect(lambda: self._auth_response(reply, final=True))
        else:
            reply.readyRead.connect(lambda: self._read_version(reply))
            reply.finished.connect(lambda: self._version_response(reply))

    def _valid(self, reply: QNetworkReply) -> bool:
        if self._done or self._reply is not reply:
            return False
        if time.monotonic() >= self._deadline:
            self._timeout_endpoint()
            return False
        return True

    def _timeout_endpoint(self) -> None:
        self._complete_endpoint("timeout")

    def _complete_endpoint(self, outcome: ProbeOutcome, status: int | None = None) -> None:
        if self._done or self._endpoint is None:
            return
        self._timer.stop()
        self._discard_reply()
        elapsed_ms = max(0, round((time.monotonic() - self._started_at) * 1000))
        self.endpoint_checked.emit(RouterProbeResult(outcome, elapsed_ms, status))
        if self._done:
            return
        if outcome == "confirmed":
            self._finish(True)
        else:
            self._next_endpoint()

    @staticmethod
    def _status(reply: QNetworkReply) -> int:
        return reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) or 0

    @staticmethod
    def _header(reply: QNetworkReply, name: bytes) -> bytes:
        for key, value in reply.rawHeaderPairs():
            if bytes(key).lower() == name:
                return bytes(value)
        return b""

    @staticmethod
    def _network_outcome(reply: QNetworkReply) -> ProbeOutcome:
        errors = QNetworkReply.NetworkError
        return {
            errors.HostNotFoundError: "dns_error",
            errors.SslHandshakeFailedError: "tls_error",
            errors.ConnectionRefusedError: "connection_refused",
            errors.TimeoutError: "timeout",
        }.get(reply.error(), "network_error")

    def _unexpected_reply(self, reply: QNetworkReply, status: int) -> None:
        if 300 <= status < 400:
            self._complete_endpoint("redirect", status)
        elif status >= 400:
            self._complete_endpoint("http_error", status)
        elif status and reply.error() == QNetworkReply.NetworkError.NoError:
            self._complete_endpoint("unconfirmed", status)
        else:
            self._complete_endpoint(self._network_outcome(reply), status or None)

    def _auth_response(self, reply: QNetworkReply, *, final: bool = False) -> None:
        if not self._valid(reply):
            return
        status = self._status(reply)
        if status == 401:
            if all(
                self._header(reply, key).strip() for key in (b"x-ndm-realm", b"x-ndm-challenge")
            ):
                self._complete_endpoint("confirmed", status)
            else:
                self._complete_endpoint("unconfirmed", status)
        elif status == 200 and b"html" not in self._header(reply, b"content-type").lower():
            self._discard_reply()
            self._get("/rci/show/version")
        elif status or final:
            self._unexpected_reply(reply, status)

    def _read_version(self, reply: QNetworkReply) -> None:
        if self._valid(reply):
            remaining = self.MAX_VERSION_BYTES + 1 - len(self._body)
            self._body.extend(bytes(reply.read(remaining)))
            if len(self._body) > self.MAX_VERSION_BYTES:
                self._complete_endpoint("unconfirmed", 200)

    def _version_response(self, reply: QNetworkReply) -> None:
        if not self._valid(reply):
            return
        status = self._status(reply)
        if status != 200 or reply.error() != QNetworkReply.NetworkError.NoError:
            self._unexpected_reply(reply, status)
            return
        self._read_version(reply)
        if self._reply is not reply:  # oversize body or deadline already handled
            return
        try:
            valid = is_keenetic_version(json.loads(self._body))
        except (ValueError, RecursionError):
            valid = False
        self._complete_endpoint("confirmed" if valid else "unconfirmed", status)
