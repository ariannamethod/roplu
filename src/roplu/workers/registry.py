"""Atomic registration and health updates for local Docker workers."""

import json
import re
import sqlite3

from roplu.state.db import Database, utcnow


def _validate_id(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", value
    ):
        raise ValueError("invalid registry identifier")


def register(db: Database, node_id: str, worker_id: str, resource_id: str) -> None:
    """Add a slot without changing an existing worker's heartbeat or drain state."""
    with db.write() as conn:
        register_in(conn, node_id, worker_id, resource_id)


def register_in(
    conn: sqlite3.Connection, node_id: str, worker_id: str, resource_id: str
) -> None:
    """Register within the caller's transaction so a whole fleet commits together."""
    for value in (node_id, worker_id, resource_id):
        _validate_id(value)

    worker = conn.execute(
        "SELECT node_id, backend, capabilities FROM workers WHERE id = ?",
        (worker_id,),
    ).fetchone()
    if worker is not None and (
        worker["node_id"] != node_id
        or worker["backend"] != "docker"
        or json.loads(worker["capabilities"]) != ["node-test"]
    ):
        raise ValueError("worker already registered with a different identity")

    resource = conn.execute(
        "SELECT worker_id FROM resources WHERE id = ?", (resource_id,)
    ).fetchone()
    if resource is not None:
        if resource["worker_id"] != worker_id:
            raise ValueError("resource already bound to another worker")
        return

    now = utcnow()
    if worker is None:
        conn.execute(
            "INSERT INTO nodes(id, created_at) VALUES (?, ?) ON CONFLICT(id) DO NOTHING",
            (node_id, now),
        )
        conn.execute(
            """INSERT INTO workers
               (id, node_id, backend, capabilities, heartbeat_at, health)
               VALUES (?, ?, 'docker', ?, ?, 'OK')""",
            (worker_id, node_id, json.dumps(["node-test"]), now),
        )
    conn.execute(
        "INSERT INTO resources(id, worker_id, created_at) VALUES (?, ?, ?)",
        (resource_id, worker_id, now),
    )


def heartbeat(db: Database, worker_id: str, health: str = "OK") -> None:
    """Record a liveness report. Only a confirmed recovery clears the outage."""
    _validate_id(worker_id)
    if health not in ("OK", "UNKNOWN", "UNHEALTHY"):
        raise ValueError("invalid worker health")

    with db.write() as conn:
        now = utcnow()
        updated = conn.execute(
            """UPDATE workers SET heartbeat_at = :now, health = :health,
                   unhealthy_since = CASE WHEN :health = 'OK' THEN NULL
                                          ELSE coalesce(unhealthy_since, :now) END
               WHERE id = :worker""",
            {"now": now, "health": health, "worker": worker_id},
        )
        if not updated.rowcount:
            raise KeyError(worker_id)


def drain(db: Database, worker_id: str, enabled: bool) -> None:
    """Set admission policy without changing health or existing reservations."""
    _validate_id(worker_id)
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be a boolean")
    with db.write() as conn:
        updated = conn.execute(
            "UPDATE workers SET draining = ? WHERE id = ?", (enabled, worker_id)
        )
        if not updated.rowcount:
            raise KeyError(worker_id)
