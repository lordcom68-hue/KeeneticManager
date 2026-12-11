from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from functools import lru_cache
import http.client
import json
import ssl
import threading

from PySide6.QtCore import QThread, Signal

from core.services.crash_report_service import report_background_exception
from core.services.reachability import ReachabilityTracker
from core.services.router_endpoint import is_keenetic_version, parse_endpoint, router_endpoints


@lru_cache(maxsize=1)
def _trusted_context() -> ssl.SSLContext:
    # The read-only context can be reused by simultaneous outbound HTTPS checks.
    return ssl.create_default_context()


class RouterStatusWorker(QThread):
    """Read-only probes of explicitly saved endpoints. No login, discovery or writes."""

    status_changed = Signal(int, bool, str)  # retained for older consumers
    observation = Signal(int, int, bool, str)  # id, profile generation, reachable, route
    cycle_completed = Signal()
    MAX_PARALLEL = 4
    MAX_VERSION_BYTES = 32_768

    def __init__(self, interval_seconds=3.0, timeout_seconds=1.5, paused=False, parent=None):
        super().__init__(parent)
        self.interval_seconds = max(1.0, float(interval_seconds))
        self.timeout_seconds = max(0.5, float(timeout_seconds))
        self._routers: list[dict] = []
        self._generations: dict[int, int] = {}
        self._next_generation = 0
        self._routers_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._paused = bool(paused)
        self._refresh_requested = False
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._reachability = ReachabilityTracker(failure_threshold=3)

    def set_routers(self, routers: list[dict]) -> None:
        # Do not retain account data or vault references in the probe worker.
        current = [
            {k: r.get(k) for k in ("id", "local_ip", "keendns", "connection_mode")}
            for r in routers
            if r.get("id") is not None
        ]
        with self._routers_lock:
            old = {int(r["id"]): r for r in self._routers}
            stable = {int(r["id"]) for r in current if old.get(int(r["id"])) == r}
            self._generations = {
                rid: gen for rid, gen in self._generations.items() if rid in stable
            }
            for r in current:
                rid = int(r["id"])
                if rid not in stable:
                    self._next_generation += 1
                    self._generations[rid] = self._next_generation
            self._reachability.retain_only(stable)
            self._routers = current
        self._wake_event.set()

    def is_current(self, router_id: int, generation: int) -> bool:
        with self._routers_lock:
            return self._generations.get(router_id) == generation and not self._stop_event.is_set()

    def request_refresh(self) -> None:
        with self._state_lock:
            self._refresh_requested = True
        self._wake_event.set()

    def set_paused(self, paused: bool) -> None:
        with self._state_lock:
            self._paused = bool(paused)
        # Queued Qt signals from the old cycle cannot recolor a paused or
        # resumed inventory. A new check starts with no stale debounce state.
        with self._routers_lock:
            self._reachability.clear()
            for rid in self._generations:
                self._next_generation += 1
                self._generations[rid] = self._next_generation
        self._wake_event.set()

    def is_paused(self) -> bool:
        with self._state_lock:
            return self._paused

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()

    def run(self) -> None:
        with ThreadPoolExecutor(max_workers=self.MAX_PARALLEL, thread_name_prefix="roster") as pool:
            while not self._stop_event.is_set():
                self._wake_event.clear()
                with self._state_lock:
                    force = self._refresh_requested
                    self._refresh_requested = False
                    paused = self._paused
                if paused and not force:
                    self._wake_event.wait(0.25)
                    continue
                with self._routers_lock:
                    snapshot = [(r, self._generations[int(r["id"])]) for r in self._routers]
                self._run_cycle(pool, snapshot, force)
                if not self._stop_event.is_set():
                    self.cycle_completed.emit()
                self._wake_event.wait(self.interval_seconds if not self.is_paused() else 0.1)

    def _run_cycle(self, pool, snapshot, force):
        entries = iter(snapshot)
        pending = {}
        try:
            while not self._stop_event.is_set() and (force or not self.is_paused()):
                while len(pending) < self.MAX_PARALLEL:
                    pair = next(entries, None)
                    if pair is None:
                        break
                    router, generation = pair
                    rid = int(router["id"])
                    if self.is_current(rid, generation):
                        pending[pool.submit(self._check_router, router)] = (rid, generation)
                if not pending:
                    return
                done, _ = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
                for future in done:
                    rid, generation = pending.pop(future)
                    try:
                        online, address = future.result()
                    except Exception as error:
                        report_background_exception(
                            "router_status_worker.probe", error, details={"router_id": rid}
                        )
                        online, address = False, ""
                    with self._routers_lock:
                        if self._generations.get(rid) != generation or self._stop_event.is_set():
                            continue
                        result = self._reachability.update(
                            router_id=rid, probe_online=online, address=address
                        )
                    self.observation.emit(rid, generation, result.online, result.address)
                    self.status_changed.emit(rid, result.online, result.address)
        finally:
            for future in pending:
                future.cancel()

    def _check_router(self, router: dict) -> tuple[bool, str]:
        for target in router_endpoints(router):
            if self._stop_event.is_set():
                break
            if self._check_keendns_http(target.scheme, target.host, target.port):
                return True, target.url
        return False, ""

    def _check_keendns_http(self, scheme: str, host: str, port: int) -> bool:
        """Probe the management service, never just a TCP listener or proxy HTML."""
        connection = None
        try:
            if scheme == "https":
                connection = http.client.HTTPSConnection(
                    host,
                    port=port,
                    timeout=self.timeout_seconds,
                    context=_trusted_context(),
                )
            else:
                connection = http.client.HTTPConnection(
                    host, port=port, timeout=self.timeout_seconds
                )
            headers = {
                "Accept": "application/json",
                "User-Agent": "KeeneticManager/RouterStatusCheck",
            }
            connection.request("GET", "/auth", headers=headers)
            response = connection.getresponse()
            if response.status == 401:
                return all(
                    (response.getheader(key) or "").strip()
                    for key in ("X-NDM-Realm", "X-NDM-Challenge")
                )
            if (
                response.status != 200
                or "html" in (response.getheader("Content-Type") or "").lower()
            ):
                return False
            # Some configurations do not challenge. Confirm the expected
            # version schema rather than accepting any 200 (e.g. a portal).
            connection.close()
            if self._stop_event.is_set():
                return False
            connection.request("GET", "/rci/show/version", headers=headers)
            version = connection.getresponse()
            if version.status != 200:
                return False
            raw = version.read(self.MAX_VERSION_BYTES + 1)
            if len(raw) > self.MAX_VERSION_BYTES:
                return False
            data = json.loads(raw)
            return is_keenetic_version(data)
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            return False
        finally:
            if connection is not None:
                connection.close()

    def _keendns_targets(self, value: str) -> list[tuple[str, str, int]]:
        endpoint = parse_endpoint(value, remote=True)
        return [(endpoint.scheme, endpoint.host, endpoint.port)] if endpoint else []
