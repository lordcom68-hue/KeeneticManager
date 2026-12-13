from __future__ import annotations

import sqlite3
import time
from collections import deque
from itertools import islice
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer, Slot

from core.router_status_worker import ManualRouterCheck
from core.services.router_availability import (
    AvailabilityObservation,
    AvailabilityRoute,
    ProbeTarget,
    RouterAvailabilityTracker,
    probe_target,
)
from core.services.router_availability_store import RouterAvailabilityStore
from core.services.router_endpoint import parse_endpoint
from core.services.router_probe import RouterProbeResult
from ui.dialogs.router_availability_history import RouterAvailabilityHistoryDialog
from ui.dialogs.router_reachability_check import RouterReachabilityCheckDialog
from ui.widgets.router_availability_panel import RouterAvailabilityPanel

if TYPE_CHECKING:
    from ui.main_window import MainWindow


_MAX_PENDING = 2_000
_FLUSH_BATCH = 128


class RouterAvailabilityController(QObject):
    """Display background history and keep manual checks separate from it."""

    def __init__(
        self,
        window: MainWindow,
        store: RouterAvailabilityStore,
        *,
        enabled: bool,
        freshness_seconds: float,
    ) -> None:
        super().__init__(window)
        self.window = window
        self._store = store
        self._worker = window.router_status_worker
        self._check_plan: ManualRouterCheck | None = None
        self._check_dialog: RouterReachabilityCheckDialog | None = None
        self._worker.manual_result.connect(self._manual_result)
        self._check_timer = QTimer(self)
        self._check_timer.setSingleShot(True)
        self._check_timer.timeout.connect(self._manual_timeout)
        self._tracker = RouterAvailabilityTracker(
            enabled=enabled, freshness_seconds=freshness_seconds
        )
        self._monotonic = time.monotonic
        self._panel: RouterAvailabilityPanel | None = None
        self._dialog: RouterAvailabilityHistoryDialog | None = None
        self._dialog_rid: int | None = None
        self._selected: int | None = None
        self._targets: dict[int, ProbeTarget] = {}
        self._addresses: dict[int, dict[str, AvailabilityRoute]] = {}
        self._last_route: dict[int, AvailabilityRoute | None] = {}
        self._pending: deque[tuple[AvailabilityObservation, ProbeTarget]] = deque(
            maxlen=_MAX_PENDING
        )
        self._write_error = False
        self._closing = False

        self._write_timer = QTimer(window)
        self._write_timer.setSingleShot(True)
        self._write_timer.timeout.connect(self.flush_pending)
        self._display_timer = QTimer(window)
        self._display_timer.setInterval(1_000)
        self._display_timer.timeout.connect(self.render)

    def attach(self, panel: RouterAvailabilityPanel) -> None:
        self._panel = panel
        panel.history_requested.connect(self.open_history)
        panel.check_requested.connect(self.open_manual_check)
        self.render()

    def set_profiles(self, profiles: dict[int, dict]) -> None:
        targets = {rid: probe_target(profile) for rid, profile in profiles.items()}
        unchanged = {rid for rid, target in targets.items() if self._targets.get(rid) == target}
        if self._check_plan is not None and self._check_plan.router_id not in unchanged:
            self._close_manual_check()
        addresses = {rid: self._addresses[rid] for rid in unchanged}
        for rid in targets.keys() - unchanged:
            local_ip, keendns, mode = targets[rid]
            local = parse_endpoint(local_ip, remote=False) if mode in ("auto", "local") else None
            remote = parse_endpoint(keendns, remote=True) if mode in ("auto", "keendns") else None
            route_by_address: dict[str, AvailabilityRoute] = {}
            if local:
                route_by_address[local.url] = "local"
            if remote:
                route_by_address[remote.url] = "keendns"
            addresses[rid] = route_by_address
        self._targets = targets
        self._addresses = addresses
        self._last_route = {
            rid: route for rid, route in self._last_route.items() if rid in unchanged
        }
        self._tracker.retain(unchanged)
        self._pending = deque(
            (item for item in self._pending if item[0].router_id in unchanged),
            maxlen=_MAX_PENDING,
        )
        self.select(self._selected)

    def select(self, router_id: int | None) -> None:
        selected = router_id if router_id in self._targets else None
        if selected != self._selected:
            self._close_manual_check()
        self._selected = selected
        if self._selected is not None and self._selected not in self._last_route:
            try:
                self._last_route[self._selected] = self._store.last_route(self._selected)
            except sqlite3.Error:
                # No blocking retry from the selected view or probe path.
                pass
        self.render()

    def set_enabled(self, enabled: bool) -> None:
        self._tracker.set_enabled(enabled)
        self.render()

    def mark_stale(self, router_id: int) -> None:
        self._tracker.mark_stale(router_id)
        if router_id == self._selected:
            self.render()

    def observe(self, router_id: int, online: bool, address: str) -> None:
        if (
            self._closing
            or not self._tracker.enabled
            or not (endpoints := self._addresses.get(router_id))
        ):
            return
        route = endpoints.get(address) if online else None
        if online and route is None:
            return  # Cannot trust a response pointing outside the saved probe plan.
        if online:
            self._last_route[router_id] = route
        event = self._tracker.observe(
            router_id,
            online,
            route,
            monotonic_now=self._monotonic(),
            observed_at_ms=time.time_ns() // 1_000_000,
        )
        if event is not None:
            self._pending.append((event, self._targets[router_id]))
            if not self._write_timer.isActive():
                self._write_timer.start(100)
        if router_id == self._selected:
            self.render()

    def render(self) -> None:
        rid = self._selected
        view = None if rid is None else self._tracker.snapshot(rid, monotonic_now=self._monotonic())
        if self._panel is not None:
            self._panel.render(
                view, self._last_route.get(rid), has_target=bool(self._addresses.get(rid))
            )
        # The panel's own lease must expire even if the probe thread is
        # suspended or exits without delivering a final freshness signal.
        if view is not None and view.state in ("online", "offline") and not self._closing:
            if not self._display_timer.isActive():
                self._display_timer.start()
        else:
            self._display_timer.stop()

    def flush_pending(self, *, drain: bool = False) -> None:
        self._write_timer.stop()
        if not self._pending:
            return
        # A normal timer tick stays small; after closing there is no next
        # timer to save the remainder. The hard queue cap bounds this final
        # SQLite transaction, and the same short busy timeout still applies.
        batch = list(self._pending) if drain else list(islice(self._pending, _FLUSH_BATCH))
        try:
            changed_ids = self._store.append(batch)
        except sqlite3.Error:
            if not self._write_error and not self._closing:
                self.window.statusBar().showMessage(
                    "Не удалось сохранить историю. Повторим попытку.", 5_000
                )
            self._write_error = True
            if not self._closing:
                self._write_timer.start(2_000)
            return
        self._write_error = False
        for _ in batch:
            self._pending.popleft()
        if not self._closing and self._dialog_rid in changed_ids:
            self._refresh_dialog()
        if self._pending and not self._closing:
            self._write_timer.start(100)

    def open_history(self) -> None:
        rid = self._selected
        if rid is None or self._dialog is not None or self._closing:
            return
        profile = self.window.router_profiles_by_id.get(rid)
        if profile is None:
            return
        self.flush_pending()
        self._dialog_rid = rid
        self._dialog = dialog = RouterAvailabilityHistoryDialog(str(profile["name"]), self.window)
        self._refresh_dialog()
        try:
            dialog.exec()
        finally:
            self._dialog = None
            self._dialog_rid = None
            dialog.deleteLater()

    def _refresh_dialog(self) -> None:
        if self._dialog is None or self._dialog_rid is None:
            return
        try:
            events = self._store.recent(self._dialog_rid)
        except sqlite3.Error:
            self._dialog.set_events([], unavailable=True)
        else:
            self._dialog.set_events(events)

    @Slot()
    def open_manual_check(self) -> None:
        rid = self._selected
        if rid is None or self._closing:
            return
        if self._check_dialog is not None:
            self._check_dialog.raise_()
            self._check_dialog.activateWindow()
            return
        profile = self.window.router_profiles_by_id.get(rid)
        if profile is None or (plan := self._worker.request_manual_check(rid)) is None:
            return
        dialog = RouterReachabilityCheckDialog(str(profile["name"]), plan, self.window)
        self._check_plan = plan
        self._check_dialog = dialog
        dialog.finished.connect(self._manual_closed)
        dialog.show()
        if dialog.pending:
            # The worker has its own per-route deadline; this covers an
            # unexpectedly stopped worker as well, without claiming offline.
            self._check_timer.start(round((self._worker.MANUAL_TIMEOUT_SECONDS + 2) * 1000))

    @Slot(object, str, object)
    def _manual_result(self, token: int, route: str, result: RouterProbeResult) -> None:
        plan, dialog = self._check_plan, self._check_dialog
        if plan is None or dialog is None or self._closing or plan.token != token:
            return
        dialog.set_result(route, result)
        if not dialog.pending:
            self._check_timer.stop()
            self._worker.cancel_manual_check(token)

    @Slot()
    def _manual_timeout(self) -> None:
        if self._check_plan is not None and self._check_dialog is not None:
            for route in tuple(self._check_dialog.pending):
                self._manual_result(
                    self._check_plan.token, route, RouterProbeResult("internal_error")
                )

    @Slot(int)
    def _manual_closed(self, _result: int) -> None:
        self._check_timer.stop()
        if self._check_plan is not None:
            self._worker.cancel_manual_check(self._check_plan.token)
            self._check_plan = None
        if self._check_dialog is not None:
            self._check_dialog.deleteLater()
            self._check_dialog = None

    def _close_manual_check(self) -> None:
        if self._check_dialog is not None:
            self._check_dialog.reject()

    def stop(self) -> None:
        self._closing = True
        self._close_manual_check()
        self._display_timer.stop()
        self.flush_pending(drain=True)
        if self._dialog is not None:
            self._dialog.reject()
