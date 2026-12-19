"""Explicit recovery of existing attempts. No dispatch or automatic retry."""

import sqlite3
from typing import Any

from roplu.execution.backend import Backend
from roplu.state.db import Database

_ATTEMPTS = """
    SELECT a.id AS attempt_id, a.resource_id, a.phase, a.daemon_id, a.created_at,
           a.container_id, a.terminal IS NOT NULL AS staged,
           EXISTS (SELECT 1 FROM events AS e
                   WHERE e.attempt_id = a.id AND e.kind = 'STARTING') AS dispatched
      FROM attempts AS a
"""
_PENDING = _ATTEMPTS + " WHERE a.phase <> 'RELEASED'"


def plan(db: Database) -> list[dict[str, str]]:
    """Describe all occupied slots in creation order without contacting an engine."""
    with db.read() as conn:
        return read_plan(conn)


def read_plan(conn: sqlite3.Connection) -> list[dict[str, str]]:
    """Read pending attempts within the caller's inventory snapshot."""
    result = []
    for row in conn.execute(_PENDING + " ORDER BY a.created_at, a.id"):
        if not row["dispatched"]:
            reason = "No dispatch recorded. Review the reservation, then use roplu withdraw ID."
        elif row["staged"]:
            reason = "Recheck stored evidence and confirm cleanup."
        elif row["container_id"] is None:
            reason = "Check for an existing container by attempt identity."
        else:
            reason = "Reconcile the result. Use roplu withdraw ID only before start authorization."
        result.append(
            {
                "attempt_id": row["attempt_id"],
                "resource_id": row["resource_id"],
                "phase": row["phase"],
                "action": "reconcile" if row["dispatched"] else "review",
                "reason": reason,
            }
        )
    return result


def reconcile_pending(
    db: Database, backend: Backend, limit: int = 20, *, after_id: str | None = None
) -> list[dict[str, Any]]:
    """Reconcile one snapshot of up to 100 dispatched attempts on this daemon.

    Pass the last returned ID to continue after its creation time and ID,
    even if that attempt was released. Omit it to start from the oldest.
    Each call selects a fresh page. There is no automatic continuation.
    The single-attempt reconciler owns locking and fresh checks. Propagate
    unexpected failures without retrying or replacing uncertain observations.
    """
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer from 1 to 100")
    from roplu.execution.recovery import reconcile

    daemon_id = backend.daemon_id
    with db.read() as conn:
        created_at = None
        if after_id is not None:
            if not isinstance(after_id, str):
                raise ValueError("expected an attempt ID")
            cursor = conn.execute(
                f"""SELECT created_at FROM ({_ATTEMPTS})
                    WHERE attempt_id = ? AND daemon_id = ? AND dispatched""",
                (after_id, daemon_id),
            ).fetchone()
            if cursor is None:
                raise ValueError("expected a dispatched attempt on this daemon")
            created_at = cursor["created_at"]
        keys = [
            row[0]
            for row in conn.execute(
                f"""SELECT attempt_id FROM ({_PENDING})
                    WHERE dispatched AND daemon_id = ?
                      AND (? IS NULL OR (created_at, attempt_id) > (?, ?))
                    ORDER BY created_at, attempt_id LIMIT ?""",
                (daemon_id, after_id, created_at, after_id, limit),
            )
        ]
    return [reconcile(db, backend, key) for key in keys]
