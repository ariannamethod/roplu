"""Read-only inspection of local slots. Only reserve can admit an attempt."""

from collections import Counter
from typing import Any

from roplu.workers import health
from roplu.execution import restart
from roplu.state.db import Database, is_drained, utcnow
from roplu.workers.inventory import read_inventory


def _worker_block(worker: dict[str, Any], status: str) -> str | None:
    if worker["draining"]:
        return "worker_drain"
    if status != "OK":
        return status.lower()
    if worker["unhealthy_since"] is not None:
        return "unhealthy"
    if worker["backend"] != "docker" or worker["capabilities"] != ["node-test"]:
        return "unsupported_profile"
    return None


def assess(
    inventory: dict[str, Any], now: str, ttl_s: int, drain: bool
) -> tuple[dict[str, int], list[dict[str, str]]]:
    """Annotate a private inventory snapshot with health and identify blocked slots."""
    counts = {"OK": 0, "UNKNOWN": 0, "STALE": 0, "UNHEALTHY": 0}
    worker_blocks = {}
    for worker in inventory["workers"]:
        status = health.evaluate(
            worker["heartbeat_at"], worker["health"], now=now, ttl_s=ttl_s
        )
        worker["effective_health"] = status
        counts[status] += 1
        worker_blocks[worker["id"]] = _worker_block(worker, status)

    blocked = []
    for slot in inventory["resources"]:
        if slot["state"] != "FREE":
            reason = slot["state"].lower()
        elif drain:
            reason = "global_drain"
        else:
            reason = worker_blocks.get(slot["worker_id"], "missing_worker")
        if reason:
            blocked.append({"resource_id": slot["id"], "reason": reason})

    return counts, blocked


def advice(db: Database, ttl_s: int = 120) -> dict[str, Any]:
    """Report the first blocker per slot and suggest inspection commands.

    A widespread outage means at least two workers and at least half the
    registered workers lack a fresh OK report. This warning changes no policy.
    """
    health._validate_ttl(ttl_s)
    if not db.path.is_file():
        raise FileNotFoundError(db.path)
    with db.read() as conn:
        inventory = read_inventory(conn)
        now = utcnow()
        pending = restart.read_plan(conn)
        drain = is_drained(conn)

    counts, blocked = assess(inventory, now, ttl_s, drain)
    total = len(inventory["resources"])
    warnings = []
    if not total or any(item["reason"] == "missing_worker" for item in blocked):
        warnings.append("incomplete_inventory")
    if counts["UNKNOWN"]:
        warnings.append("incomplete_health")
    unavailable = len(inventory["workers"]) - counts["OK"]
    if unavailable >= 2 and unavailable * 2 >= len(inventory["workers"]):
        warnings.append("widespread_outage")

    commands = ["roplu status"]
    if warnings or blocked:
        commands.extend(["roplu workers", "roplu resources"])
    if pending:
        commands.append("roplu pending")
    return {
        "schema": "roplu.advice.v1",
        "observation_only": True,
        "generated_at": now,
        "ttl_s": ttl_s,
        "drain": drain,
        "health_counts": counts,
        "total": total,
        "eligible": total - len(blocked),
        "blocked": blocked,
        "attempts": pending,
        "warnings": warnings,
        "recommendations": commands,
    }


def capacity_summary(db: Database, ttl_s: int = 120) -> dict[str, Any]:
    """Count the first blocker per slot in a single local advice snapshot."""
    report = advice(db, ttl_s)
    reasons = Counter(item["reason"] for item in report["blocked"])
    return {
        "schema": "roplu.capacity-summary.v1",
        "observation_only": True,
        "generated_at": report["generated_at"],
        "ttl_s": report["ttl_s"],
        "drain": report["drain"],
        "health_counts": report["health_counts"],
        "total": report["total"],
        "eligible": report["eligible"],
        "blocked_by": dict(sorted(reasons.items())),
        "pending_count": len(report["attempts"]),
        "warnings": report["warnings"],
    }
