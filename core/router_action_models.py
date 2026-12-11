from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RouterActionRequest:
    """Typed command passed from GUI request methods to the monitor thread."""

    action_type: str
    payload: object = None

    session_generation: int | None = None
    expires_at: float | None = None


class RouterActionCancelled(RuntimeError):
    """A command was rejected by the local queue before contacting the router."""
