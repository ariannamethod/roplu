"""Read-only Prometheus exposition and bounded lifecycle event pages."""

import json
from collections import Counter

from roplu.workers import health
from roplu.state.db import Database, utcnow
from roplu.workers.inventory import read_inventory

_PHASES = ("RESERVED", "STARTING", "RUNNING", "VERIFYING", "HOLD", "RELEASED")
_OUTCOMES = ("SUCCEEDED", "FAILED", "CANCELLED", "TIMEOUT", "UNKNOWN")
_HEALTH = ("OK", "UNKNOWN", "UNHEALTHY", "STALE")
_STATES = ("FREE", "LEASED", "HOLD")
_HELP = {
    "workers": "Registered workers by current heartbeat health.",
    "slots": "Resource slots by reservation state, independent of worker eligibility.",
    "attempts": "Recorded attempts by current lifecycle phase.",
    "outcomes": "Recorded attempts with an outcome, including those awaiting cleanup.",
}


def render(db: Database, ttl_s: int = 120) -> str:
    """Emit a consistent snapshot, including zeroes for unobserved label values."""
    if type(ttl_s) is not int or not 1 <= ttl_s <= 86400:
        raise ValueError("invalid heartbeat TTL")
    with db.read() as conn:
        inventory = read_inventory(conn)
        now = utcnow()
        phases: Counter[str] = Counter()
        outcomes: Counter[str] = Counter()
        for phase, outcome, count in conn.execute(
            "SELECT phase, outcome, count(*) FROM attempts GROUP BY phase, outcome"
        ):
            phases[phase] += count
            if outcome is not None:
                outcomes[outcome] += count

    workers = inventory["workers"]
    statuses = Counter(
        health.evaluate(w["heartbeat_at"], w["health"], now=now, ttl_s=ttl_s)
        for w in workers
    )
    slots = Counter(r["state"] for r in inventory["resources"])
    lines = []
    for name, label, values, counts in (
        ("workers", "health", _HEALTH, statuses),
        ("slots", "state", _STATES, slots),
        ("attempts", "phase", _PHASES, phases),
        ("outcomes", "outcome", _OUTCOMES, outcomes),
    ):
        lines.append(f"# HELP roplu_{name} {_HELP[name]}")
        lines.append(f"# TYPE roplu_{name} gauge")
        lines.extend(
            f'roplu_{name}{{{label}="{value}"}} {counts[value]}' for value in values
        )

    cpus = sum((w["active_cpus"] for w in workers), 0.0)
    memory = sum(w["active_memory_mb"] for w in workers)
    lines.extend(
        (
            "# HELP roplu_committed_cpus CPU cores reserved for outstanding work.",
            "# TYPE roplu_committed_cpus gauge",
            f"roplu_committed_cpus {cpus}",
            "# HELP roplu_committed_memory_bytes Memory reserved for outstanding work in bytes.",
            "# TYPE roplu_committed_memory_bytes gauge",
            f"roplu_committed_memory_bytes {memory * 1024 * 1024}",
        )
    )
    return "\n".join(lines) + "\n"


def _detail(raw: str) -> dict[str, str | int]:
    """Export only typed lifecycle fields, excluding free text and receipts."""
    try:
        detail = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    if not isinstance(detail, dict):
        return {}
    result: dict[str, str | int] = {}
    for key, values in (("from", _PHASES), ("phase", _PHASES), ("outcome", _OUTCOMES)):
        if detail.get(key) in values:
            result[key] = detail[key]
    code = detail.get("exit_code")
    if type(code) is int and 0 <= code <= 255:
        result["exit_code"] = code
    if detail.get("cancel_requested") == 1:
        result["cancel_requested"] = 1
    return result


def events(db: Database, after: int = 0, limit: int = 100) -> list[dict]:
    """Return up to 100 events strictly after a SQLite sequence number."""
    if type(after) is not int or not 0 <= after < 2**63:
        raise ValueError("invalid event cursor")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("event limit must be between 1 and 100")
    with db.read() as conn:
        rows = conn.execute(
            """SELECT seq, attempt_id, kind, at,
                      CASE WHEN length(CAST(detail AS BLOB)) <= 8192
                           THEN detail ELSE '{}' END AS detail
               FROM events WHERE seq > ? ORDER BY seq LIMIT ?""",
            (after, limit),
        )
        return [dict(row) | {"detail": _detail(row["detail"])} for row in rows]
