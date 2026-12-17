"""Read-only status shared by the CLI and dashboard."""

import json
import sqlite3
from typing import Any

from roplu import __version__, platforms
from roplu.workers import planning, peers
from roplu.execution import restart
from roplu.state.config import IMAGE
from roplu.state.db import Database, is_drained, utcnow
from roplu.workers.inventory import read_inventory


def _attempts(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Keep every live reservation, even outside the newest 100 attempts."""
    rows = conn.execute("""
        WITH recent AS (
            SELECT rowid AS position FROM attempts
            ORDER BY created_at DESC, rowid DESC LIMIT 100
        ), visible AS (
            SELECT position FROM recent
            UNION
            SELECT rowid FROM attempts WHERE phase <> 'RELEASED'
        )
        SELECT a.*, r.worker_id FROM visible v
        JOIN attempts a ON a.rowid = v.position
        JOIN resources r ON r.id = a.resource_id
        ORDER BY a.created_at DESC, a.rowid DESC
    """)
    result = []
    for row in rows:
        attempt = dict(row)
        for key in ("limits", "terminal", "cleanup"):
            if attempt[key] is not None:
                attempt[key] = json.loads(attempt[key])
        result.append(attempt)
    return result


def overview(db: Database, ttl_s: int = 120) -> dict[str, Any]:
    """Report total counts and bounded history from one inventory snapshot."""
    if type(ttl_s) is not int or not 1 <= ttl_s <= 86400:
        raise ValueError("ttl_s must be an integer from 1 to 86400")
    with db.read() as conn:
        inventory = read_inventory(conn)
        now = utcnow()
        attempts = _attempts(conn)
        total = conn.execute("SELECT count(*) FROM attempts").fetchone()[0]
        drain = is_drained(conn)
        pending = restart.read_plan(conn)
        cursor = conn.execute("SELECT COALESCE(max(seq),0) FROM events").fetchone()[0]
        dispatches = peers.history(conn)
        remote = peers.rows(conn, now, ttl_s, drain)
        _, blocked = planning.assess(inventory, now, ttl_s, drain)
        total_slots = inventory["capacity"]["total"]
        providers = platforms.summary(
            conn, now, remote, total_slots - len(blocked), total_slots
        )

    capacity = inventory["capacity"]
    return {
        "schema": "roplu.v1",
        "version": __version__,
        "generated_at": now,
        "ttl_s": ttl_s,
        "backend": {"name": "docker", "image": IMAGE, "profile": "node-test"},
        "drain": drain,
        **inventory,
        "peers": remote,
        "dispatches": dispatches,
        "platforms": providers,
        "pending": pending,
        "last_event_seq": cursor,
        "attempts": attempts,
        "counts": {
            "nodes": len(inventory["nodes"]),
            "workers": len(inventory["workers"]),
            "resources": capacity["total"],
            "attempts": total,
            "eligible": capacity["total"] - len(blocked),
            "active": capacity["leased"] + capacity["held"],
        },
    }
