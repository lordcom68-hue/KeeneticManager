from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass

from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QEventLoop,
    QObject,
    QThread,
    QTimer,
    Qt,
    Signal,
    Slot,
)
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkProxy, QSslConfiguration

from core.services.crash_report_service import report_background_exception
from core.services.reachability import ReachabilityTracker
from core.services.router_endpoint import (
    RouterProbeRoute,
    RouterRoute,
    router_endpoints,
    router_probe_routes,
)
from core.services.router_probe import RouterProbe, RouterProbeResult, router_probe_tls


@dataclass(frozen=True, slots=True)
class ManualRouterCheck:
    token: int
    router_id: int
    routes: tuple[RouterProbeRoute, ...]


class RouterStatusWorker(QThread):
    """Read-only, independently scheduled checks of explicitly saved endpoints."""

    observation = Signal(int, int, bool, str)  # id, profile generation, reachable, route
    freshness_changed = Signal(int, int, bool)  # id, profile generation, stale
    manual_result = Signal(object, str, object)  # token, route, RouterProbeResult
    _wake = Signal()
    MAX_PARALLEL = 4
    MANUAL_TIMEOUT_SECONDS = 3.0

    def __init__(self, interval_seconds=3.0, timeout_seconds=1.5, paused=False, parent=None):
        super().__init__(parent)
        self.interval_seconds = max(1.0, float(interval_seconds))
        self.timeout_seconds = max(0.5, float(timeout_seconds))
        self._routers: list[dict] = []
        self._generations: dict[int, int] = {}
        self._next_generation = 0
        self._lock = threading.Lock()
        self._paused = bool(paused)
        self._refresh_requested = False
        self._stop_event = threading.Event()
        self._reachability = ReachabilityTracker(failure_threshold=3)
        self._next_manual_token = 0
        self._manual_check: ManualRouterCheck | None = None

    @property
    def freshness_seconds(self) -> float:
        return self.interval_seconds + 2 * self.timeout_seconds

    def set_routers(self, routers: list[dict]) -> None:
        current = [
            {k: r.get(k) for k in ("id", "local_ip", "keendns", "connection_mode")}
            for r in routers
            if r.get("id") is not None
        ]
        with self._lock:
            old = {int(r["id"]): r for r in self._routers}
            stable = {int(r["id"]) for r in current if old.get(int(r["id"])) == r}
            self._generations = {
                rid: gen for rid, gen in self._generations.items() if rid in stable
            }
            for r in current:
                rid = int(r["id"])
                if rid not in self._generations:
                    self._next_generation += 1
                    self._generations[rid] = self._next_generation
            self._reachability.retain_only(stable)
            self._routers = current
            if self._manual_check is not None and self._manual_check.router_id not in stable:
                self._manual_check = None
        self._wake.emit()

    def is_current(self, router_id: int, generation: int) -> bool:
        with self._lock:
            return self._generations.get(router_id) == generation and not self._stop_event.is_set()

    def request_refresh(self) -> None:
        with self._lock:
            if self._refresh_requested:
                return
            self._refresh_requested = True
        self._wake.emit()

    def request_manual_check(self, router_id: int) -> ManualRouterCheck | None:
        """Request a one-off check of exactly one saved profile, even while paused."""
        with self._lock:
            profile = next((r for r in self._routers if int(r["id"]) == router_id), None)
            if profile is None or self._stop_event.is_set():
                return None
            self._next_manual_token += 1
            check = ManualRouterCheck(self._next_manual_token, router_id, router_probe_routes(profile))
            self._manual_check = check
        self._wake.emit()
        return check

    def cancel_manual_check(self, token: int) -> None:
        with self._lock:
            if self._manual_check is None or self._manual_check.token != token:
                return
            self._manual_check = None
        self._wake.emit()

    def _manual_snapshot(self) -> ManualRouterCheck | None:
        with self._lock:
            return self._manual_check if not self._stop_event.is_set() else None

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            if self._paused == bool(paused):
                return
            self._paused = bool(paused)
            self._refresh_requested = False
            # Delayed Qt signals from a previous mode cannot recolor rows.
            self._reachability.clear()
            for rid in self._generations:
                self._next_generation += 1
                self._generations[rid] = self._next_generation
        self._wake.emit()

    def is_paused(self) -> bool:
        with self._lock:
            return self._paused

    def stop(self) -> None:
        self._stop_event.set()
        self._wake.emit()

    def _snapshot(self) -> tuple[dict[tuple[int, int], dict], bool, bool]:
        with self._lock:
            refresh = self._refresh_requested
            self._refresh_requested = False
            return (
                {(int(r["id"]), self._generations[int(r["id"])]): r for r in self._routers},
                self._paused,
                refresh,
            )

    def _result(self, key: tuple[int, int], online: bool, address: str):
        rid, generation = key
        with self._lock:
            if self._generations.get(rid) != generation or self._stop_event.is_set():
                return None
            return self._reachability.update(router_id=rid, probe_online=online, address=address)

    def _new_probe(
        self, manager: QNetworkAccessManager, profile: dict, tls: QSslConfiguration, parent: QObject
    ) -> RouterProbe:
        return RouterProbe(manager, router_endpoints(profile), self.timeout_seconds, tls, parent)

    def run(self) -> None:
        loop = QEventLoop()
        scheduler = _StatusSchedule(self, loop)
        self._wake.connect(scheduler.pump, Qt.ConnectionType.QueuedConnection)
        scheduler.reschedule()
        try:
            loop.exec()
        finally:
            self._wake.disconnect(scheduler.pump)
            scheduler.cancel()
            scheduler.deleteLater()
            # Destruct the manager and its sockets in their own thread.
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


class _StatusSchedule(QObject):
    """State owned only by the Qt I/O thread; no global polling barrier."""

    def __init__(self, worker: RouterStatusWorker, loop: QEventLoop) -> None:
        super().__init__()
        self._worker = worker
        self._loop = loop
        self._manager = QNetworkAccessManager(self)
        self._manager.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
        self._tls = router_probe_tls()
        self._due: dict[tuple[int, int], float] = {}
        self._active: dict[tuple[int, int], RouterProbe] = {}
        self._forced: set[tuple[int, int]] = set()
        self._valid_until: dict[tuple[int, int], float] = {}
        self._stale: set[tuple[int, int]] = set()
        self._manual_plan: ManualRouterCheck | None = None
        self._manual_active: dict[RouterRoute, RouterProbe] = {}
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.pump)

    def reschedule(self) -> None:
        self._timer.start(0)

    def cancel(self) -> None:
        self._timer.stop()
        self._cancel_manual()
        for key in tuple(self._active):
            self._cancel_probe(key)

    def _cancel_probe(self, key: tuple[int, int]) -> None:
        probe = self._active.pop(key)
        probe.cancel()
        probe.deleteLater()

    def _cancel_manual(self) -> None:
        for route, probe in tuple(self._manual_active.items()):
            self._release_manual(route, probe)

    def _release_manual(self, route: RouterRoute, probe: RouterProbe) -> None:
        if self._manual_active.get(route) is probe:
            self._manual_active.pop(route)
            probe.cancel()
            probe.deleteLater()

    def _emit_manual(
        self, plan: ManualRouterCheck, route: RouterRoute, detail: RouterProbeResult
    ) -> None:
        if self._worker._manual_snapshot() is plan:
            self._worker.manual_result.emit(plan.token, route, detail)

    def _start_manual(self, plan: ManualRouterCheck, item: RouterProbeRoute) -> None:
        if item.endpoint is None or self._worker._manual_snapshot() is not plan:
            return
        route = item.route
        try:
            probe = RouterProbe(
                self._manager, (item.endpoint,), self._worker.MANUAL_TIMEOUT_SECONDS, self._tls, self,
            )
            self._manual_active[route] = probe
            probe.endpoint_checked.connect(lambda detail: self._emit_manual(plan, route, detail))
            probe.finished.connect(lambda _ok, _url: self._release_manual(route, probe))
            probe.start()
        except Exception as error:
            live = self._manual_active.get(route)
            if live is not None:
                self._release_manual(route, live)
            report_background_exception(
                "router_status_worker.manual_probe", error, details={"router_id": plan.router_id}
            )
            self._emit_manual(plan, route, RouterProbeResult("internal_error"))

    def _sync_manual(self) -> None:
        plan = self._worker._manual_snapshot()
        if self._manual_plan is plan:
            return
        self._cancel_manual()
        self._manual_plan = plan
        if plan is not None:
            # At most two independent probes, outside the periodic FIFO.
            for item in plan.routes:
                self._start_manual(plan, item)

    @Slot()
    def pump(self) -> None:
        if self._worker._stop_event.is_set():
            self.cancel()
            self._loop.quit()
            return
        self._timer.stop()
        self._sync_manual()
        profiles, paused, refresh = self._worker._snapshot()
        now = time.monotonic()
        for key in self._due.keys() - profiles.keys():
            self._due.pop(key, None)
            self._valid_until.pop(key, None)
            self._stale.discard(key)
            if key in self._active:
                self._cancel_probe(key)
        self._forced.intersection_update(profiles)
        for key in profiles:
            self._due.setdefault(key, now)

        if refresh:
            # A running probe is already a check for this manual request;
            # do not launch a redundant second request for the same profile.
            self._forced.update(profiles.keys() - self._active.keys())
            for key in self._forced:
                self._due[key] = now

        for key, due in tuple(self._valid_until.items()):
            if now >= due:
                self._valid_until.pop(key)
                self._set_stale(key, True)

        # The earliest due profiles get the available slots. A quick result
        # schedules only its own next poll, without waiting for other hosts.
        ready = sorted(
            (self._due[key], key)
            for key in profiles
            if key not in self._active and (not paused or key in self._forced)
        )
        for due, key in ready:
            if due > now or len(self._active) >= self._worker.MAX_PARALLEL:
                break
            self._forced.discard(key)
            self._start_probe(key, profiles[key])

        deadlines = list(self._valid_until.values())
        if len(self._active) < self._worker.MAX_PARALLEL:
            deadlines.extend(
                self._due[key]
                for key in profiles
                if key not in self._active and (not paused or key in self._forced)
            )
        if deadlines:
            delay = math.ceil((min(deadlines) - time.monotonic()) * 1000)
            self._timer.start(min(2**31 - 1, max(0, delay)))

    def _start_probe(self, key: tuple[int, int], profile: dict) -> None:
        try:
            probe = self._worker._new_probe(self._manager, profile, self._tls, self)
            self._active[key] = probe
            probe.finished.connect(lambda online, address: self._finish(key, online, address))
            probe.start()
        except Exception as error:
            report_background_exception(
                "router_status_worker.probe", error, details={"router_id": key[0]}
            )
            # An internal error is not an observation about the router.
            # Preserve unknown before the first sample; invalidate a previous
            # sample instead of manufacturing an offline result for history.
            if key in self._active:
                self._cancel_probe(key)
            if self._valid_until.pop(key, None) is not None:
                self._set_stale(key, True)
            self._schedule_next(key)

    def _schedule_next(self, key: tuple[int, int]) -> float:
        now = time.monotonic()
        self._due[key] = now + self._worker.interval_seconds
        self.reschedule()
        return now

    def _set_stale(self, key: tuple[int, int], stale: bool) -> None:
        if stale != (key in self._stale):
            if stale:
                self._stale.add(key)
            else:
                self._stale.discard(key)
            if self._worker.is_current(*key):
                self._worker.freshness_changed.emit(*key, stale)

    def _finish(self, key: tuple[int, int], online: bool, address: str) -> None:
        if key in self._active:
            self._cancel_probe(key)
        now = self._schedule_next(key)
        result = self._worker._result(key, online, address)
        if result is not None:
            if result.transient_failure_suppressed:
                self._valid_until.pop(key, None)
            else:
                # Old red can be as misleading as old green when a poll stops
                # producing results. Only a fresh confirmed observation renews it.
                self._valid_until[key] = now + self._worker.freshness_seconds
            self._set_stale(key, result.transient_failure_suppressed)
            self._worker.observation.emit(*key, result.online, result.address)
