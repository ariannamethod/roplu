"""Local inventory and resource commitments from a single SQLite snapshot."""

import json
import sqlite3
from typing import Any

from roplu.state.db import Database


def read_inventory(conn: sqlite3.Connection) -> dict[str, Any]:
    """Read within the caller's transaction. Held slots still consume limits."""
    nodes = [
        dict(row)
        for row in conn.execute("SELECT id, created_at FROM nodes ORDER BY id")
    ]
    workers = {}
    for row in conn.execute("""
        SELECT id, node_id, backend, capabilities, heartbeat_at, health,
               unhealthy_since, draining
        FROM workers ORDER BY id
    """):
        workers[row["id"]] = {
            **dict(row),
            "capabilities": json.loads(row["capabilities"]),
            "active_cpus": 0.0,
            "active_memory_mb": 0,
        }

    resources = []
    capacity = {"total": 0, "free": 0, "leased": 0, "held": 0}
    for row in conn.execute("""
        SELECT r.id, r.worker_id, r.created_at, a.id AS attempt_id, a.phase, a.limits
        FROM resources AS r
        LEFT JOIN attempts AS a ON a.resource_id = r.id AND a.phase <> 'RELEASED'
        ORDER BY r.id
    """):
        if row["attempt_id"] is None:
            state = "FREE"
            capacity["free"] += 1
        else:
            worker = workers[row["worker_id"]]
            limits = json.loads(row["limits"])
            worker["active_cpus"] += limits["cpus"]
            worker["active_memory_mb"] += limits["memory_mb"]
            if row["phase"] == "HOLD":
                state = "HOLD"
                capacity["held"] += 1
            else:
                state = "LEASED"
                capacity["leased"] += 1

        resources.append(
            {
                "id": row["id"],
                "worker_id": row["worker_id"],
                "created_at": row["created_at"],
                "state": state,
                "attempt_id": row["attempt_id"],
            }
        )

    capacity["total"] = len(resources)
    return {
        "nodes": nodes,
        "workers": list(workers.values()),
        "resources": resources,
        "capacity": capacity,
    }


def snapshot(db: Database) -> dict[str, Any]:
    """Return the inventory in stable identifier order."""
    with db.read() as conn:
        return read_inventory(conn)
