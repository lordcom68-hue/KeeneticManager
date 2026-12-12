"""Small SQLite transition history for saved routers; no addresses or credentials."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from typing import ContextManager

from core.services.router_availability import (
    AvailabilityObservation,
    AvailabilityRoute,
    ProbeTarget,
)

HISTORY_LIMIT = 200
_BUSY_TIMEOUT_MS = 60


def create_availability_schema(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS router_availability_history (
            id INTEGER PRIMARY KEY,
            router_id INTEGER NOT NULL REFERENCES routers(id) ON DELETE CASCADE,
            observed_at_ms INTEGER NOT NULL CHECK (observed_at_ms >= 0),
            kind TEXT NOT NULL CHECK (kind IN ('initial', 'state', 'route')),
            online INTEGER NOT NULL CHECK (online IN (0, 1)),
            last_route TEXT CHECK (last_route IN ('local', 'keendns')),
            CHECK (kind <> 'route' OR online = 1)
        )
        """
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_router_availability_recent "
        "ON router_availability_history(router_id, id DESC)"
    )
    connection.execute(
        """
        CREATE TRIGGER IF NOT EXISTS reset_router_availability_on_target_change
        AFTER UPDATE OF local_ip, keendns, connection_mode ON routers
        WHEN OLD.local_ip IS NOT NEW.local_ip OR OLD.keendns IS NOT NEW.keendns
          OR OLD.connection_mode IS NOT NEW.connection_mode
        BEGIN
            DELETE FROM router_availability_history WHERE router_id = OLD.id;
        END
        """
    )


class RouterAvailabilityStore:
    def __init__(self, connection: Callable[[], ContextManager[sqlite3.Connection]]) -> None:
        self._connection = connection

    def append(self, events: Sequence[tuple[AvailabilityObservation, ProbeTarget]]) -> set[int]:
        if not events:
            return set()
        changed = set()
        with self._connection() as connection:
            connection.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
            for event, target in events:
                # The original raw target is memory-only. Comparing it guards
                # against an edit/delete racing a queued observation, including
                # edits by an older app version using the same database.
                cursor = connection.execute(
                    """
                    INSERT INTO router_availability_history
                        (router_id, observed_at_ms, kind, online, last_route)
                    SELECT routers.id, ?, ?, ?, CASE WHEN ? THEN ? ELSE (
                        SELECT last_route FROM router_availability_history
                        WHERE router_id = routers.id ORDER BY id DESC LIMIT 1
                    ) END
                    FROM routers
                    WHERE routers.id = ?
                      AND COALESCE(routers.local_ip, '') = ?
                      AND COALESCE(routers.keendns, '') = ?
                      AND COALESCE(routers.connection_mode, 'auto') = ?
                    """,
                    (
                        event.observed_at_ms,
                        event.kind,
                        int(event.online),
                        int(event.online),
                        event.route,
                        event.router_id,
                        *target,
                    ),
                )
                if cursor.rowcount:
                    changed.add(event.router_id)

            for rid in changed:
                connection.execute(
                    """
                    DELETE FROM router_availability_history WHERE router_id = ? AND id < (
                        SELECT id FROM router_availability_history
                        WHERE router_id = ? ORDER BY id DESC LIMIT 1 OFFSET ?
                    )
                    """,
                    (rid, rid, HISTORY_LIMIT - 1),
                )
        return changed

    def last_route(self, router_id: int) -> AvailabilityRoute | None:
        with self._connection() as connection:
            connection.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
            row = connection.execute(
                "SELECT last_route FROM router_availability_history "
                "WHERE router_id = ? ORDER BY id DESC LIMIT 1",
                (router_id,),
            ).fetchone()
        return row[0] if row else None

    def recent(self, router_id: int) -> list[AvailabilityObservation]:
        """Ordered by observation sequence, not an adjustable computer clock."""
        with self._connection() as connection:
            connection.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
            rows = connection.execute(
                "SELECT observed_at_ms, kind, online, last_route FROM router_availability_history "
                "WHERE router_id = ? ORDER BY id DESC LIMIT ?",
                (router_id, HISTORY_LIMIT),
            ).fetchall()
        return [
            AvailabilityObservation(router_id, row[0], row[1], bool(row[2]), row[3]) for row in rows
        ]
