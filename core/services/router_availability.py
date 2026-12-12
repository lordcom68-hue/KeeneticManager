"""Live availability is not restored from historical data."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

AvailabilityRoute = Literal["local", "keendns"]
ObservationKind = Literal["initial", "state", "route"]
AvailabilityState = Literal["unknown", "paused", "stale", "online", "offline"]
ProbeTarget = tuple[str, str, str]


def probe_target(profile: dict) -> ProbeTarget:
    """The persisted settings identifying an episode; not part of the history."""
    return (
        str(profile.get("local_ip") or ""),
        str(profile.get("keendns") or ""),
        str(profile.get("connection_mode") or "auto"),
    )


@dataclass(frozen=True, slots=True)
class AvailabilityObservation:
    router_id: int
    observed_at_ms: int  # UTC Unix epoch milliseconds
    kind: ObservationKind
    online: bool
    route: AvailabilityRoute | None


@dataclass(frozen=True, slots=True)
class AvailabilityView:
    state: AvailabilityState
    unavailable_seconds: int | None = None


@dataclass(slots=True)
class _ProbeState:
    signature: tuple[bool, AvailabilityRoute | None] | None = None
    valid_until: float | None = None
    offline_since: float | None = None
    stale: bool = False


class RouterAvailabilityTracker:
    """A lease plus transition detection, independent of SQLite and Qt."""

    def __init__(self, *, enabled: bool, freshness_seconds: float) -> None:
        self.enabled = enabled
        self.freshness_seconds = freshness_seconds
        self._states: dict[int, _ProbeState] = {}

    def set_enabled(self, enabled: bool) -> None:
        if enabled != self.enabled:
            self.enabled = enabled
            self._states.clear()

    def retain(self, unchanged: set[int]) -> None:
        for rid in self._states.keys() - unchanged:
            self._states.pop(rid)

    def mark_stale(self, router_id: int) -> None:
        if self.enabled and (state := self._states.get(router_id)) is not None:
            state.stale = True
            state.offline_since = None

    def observe(
        self,
        router_id: int,
        online: bool,
        route: AvailabilityRoute | None,
        *,
        monotonic_now: float,
        observed_at_ms: int,
    ) -> AvailabilityObservation | None:
        if not self.enabled:
            return None
        state = self._states.get(router_id)
        if state is None:
            state = self._states[router_id] = _ProbeState()
        previous = state.signature
        signature = (online, route if online else None)
        if online:
            state.offline_since = None
        elif (
            state.offline_since is None
            or state.stale
            or state.valid_until is None
            or monotonic_now >= state.valid_until
        ):
            # Even if Qt could not deliver a freshness notification on time,
            # an expired lease is not continuous coverage.
            state.offline_since = monotonic_now
        state.signature = signature
        state.stale = False
        state.valid_until = monotonic_now + self.freshness_seconds

        if previous == signature:
            return None
        kind: ObservationKind
        if previous is None:
            kind = "initial"
        elif previous[0] != online:
            kind = "state"
        else:
            kind = "route"
        return AvailabilityObservation(router_id, observed_at_ms, kind, *signature)

    def snapshot(self, router_id: int, *, monotonic_now: float) -> AvailabilityView:
        if not self.enabled:
            return AvailabilityView("paused")
        state = self._states.get(router_id)
        if state is None or state.signature is None or state.valid_until is None:
            return AvailabilityView("unknown")
        if state.stale or monotonic_now >= state.valid_until:
            return AvailabilityView("stale")
        if state.signature[0]:
            return AvailabilityView("online")
        since = state.offline_since if state.offline_since is not None else monotonic_now
        return AvailabilityView("offline", max(0, int(monotonic_now - since)))
