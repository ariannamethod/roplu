"""Evaluate worker observations without polling.

To expire stale workers once from an operator's Python session, run
`from roplu.workers.health import expire` then `held = expire(db, cfg.heartbeat_ttl_s)`
with the local Database and Config. Reconcile the returned attempt IDs separately.
Reading health alone never changes reservations or worker state.
"""

from datetime import datetime, timedelta
from math import isfinite

from roplu.execution import attempts
from roplu.state.db import Database, utcnow


def _validate_ttl(ttl_s: int) -> None:
    if type(ttl_s) is not int or not 1 <= ttl_s <= 86400:
        raise ValueError("ttl_s must be an integer from 1 to 86400")


def evaluate(heartbeat_at: str | None, health: str, *, now: str, ttl_s: int) -> str:
    """Use the same inclusive freshness window as reservation admission."""
    _validate_ttl(ttl_s)
    if heartbeat_at is None:
        return "UNKNOWN"
    try:
        stamp = datetime.fromisoformat(heartbeat_at)
        current = datetime.fromisoformat(now)
    except (TypeError, ValueError):
        return "UNKNOWN"
    if stamp.tzinfo is None or current.tzinfo is None or stamp > current:
        return "UNKNOWN"
    if current - stamp > timedelta(seconds=ttl_s):
        return "STALE"
    return health if health in ("OK", "UNHEALTHY") else "UNKNOWN"


def classify(
    *,
    disk_free_pct: float | None = None,
    memory_free_pct: float | None = None,
    latency_ms: float | None = None,
) -> str:
    """Require at least 10% free disk and memory and at most 1 s latency.

    Only supplied measurements are checked. Missing all samples or receiving
    an invalid measurement leaves health unknown.
    """
    samples = (disk_free_pct, memory_free_pct, latency_ms)
    if all(value is None for value in samples):
        return "UNKNOWN"
    for value in samples:
        if value is not None and (
            type(value) not in (int, float)
            or value < 0
            or (isinstance(value, float) and not isfinite(value))
        ):
            return "UNKNOWN"
    free = [v for v in (disk_free_pct, memory_free_pct) if v is not None]
    if any(v > 100 for v in free):
        return "UNKNOWN"
    if any(v < 10 for v in free) or (latency_ms is not None and latency_ms > 1000):
        return "UNHEALTHY"
    return "OK"


def expire(db: Database, ttl_s: int = 120) -> list[str]:
    """Atomically block stale workers and return only newly held attempts."""
    _validate_ttl(ttl_s)
    held = []
    with db.write() as conn:
        now = utcnow()
        workers = conn.execute(
            "SELECT id, heartbeat_at, health FROM workers"
        ).fetchall()
        stale = {
            row["id"]
            for row in workers
            if evaluate(row["heartbeat_at"], row["health"], now=now, ttl_s=ttl_s)
            == "STALE"
        }
        if not stale:
            return []
        conn.executemany(
            """UPDATE workers SET health = 'UNKNOWN',
                      unhealthy_since = coalesce(unhealthy_since, ?)
               WHERE id = ? AND (health <> 'UNKNOWN' OR unhealthy_since IS NULL)""",
            ((now, worker) for worker in stale),
        )
        rows = conn.execute(
            """SELECT a.id, a.phase, r.worker_id FROM attempts a
               JOIN resources r ON r.id = a.resource_id
               WHERE a.phase <> 'RELEASED' AND a.phase <> 'HOLD' ORDER BY a.id"""
        ).fetchall()
        for row in rows:
            if row["worker_id"] in stale:
                attempts._change(
                    conn, dict(row), "HOLD", phase="HOLD", reason="heartbeat expired"
                )
                held.append(row["id"])
    return held
