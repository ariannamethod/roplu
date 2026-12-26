"""Plan and reconcile a bounded local worker inventory. No cloud credentials or RPC."""

import sqlite3
from pathlib import Path
from typing import Any, Protocol

from roplu.workers import planning, registry
from roplu.evidence import records
from roplu.state.config import IMAGE
from roplu.state.db import Database, is_drained, utcnow
from roplu.state.documents import load_object
from roplu.workers.inventory import read_inventory

_MAX_BYTES = 65536
_FIELDS = {"schema", "node_id", "backend", "profile", "max_slots", "workers"}


class WorkerBackend(Protocol):
    """Read-only probe for the worker host, separate from the attempt lifecycle.

    A backend whose preflight also refuses new work can offer observe() for this
    plan. An engine that is refused can then still be drained.
    """

    @property
    def daemon_id(self) -> str: ...

    def preflight(self) -> str: ...


class FleetConflict(ValueError):
    """A fixed operator message, never interpolated file content or local paths."""


def load(path: Path) -> dict[str, Any]:
    spec = load_object(path, _MAX_BYTES)
    if set(spec) != _FIELDS:
        raise ValueError("invalid fleet")
    if (
        spec["schema"] != "roplu.fleet.v1"
        or spec["backend"] != "local-docker"
        or spec["profile"] != "node-test"
        or type(spec["max_slots"]) is not int
        or not 1 <= spec["max_slots"] <= 64
        or not isinstance(spec["workers"], list)
        or not spec["workers"]
    ):
        raise ValueError("unsupported fleet")
    registry._validate_id(spec["node_id"])
    workers: set[str] = set()
    slots: set[str] = set()
    for worker in spec["workers"]:
        if (
            not isinstance(worker, dict)
            or set(worker) != {"id", "slots", "draining"}
            or not isinstance(worker["slots"], list)
            or not worker["slots"]
            or not isinstance(worker["draining"], bool)
        ):
            raise ValueError("invalid worker")
        registry._validate_id(worker["id"])
        if worker["id"] in workers:
            raise ValueError("duplicate worker")
        workers.add(worker["id"])
        for slot in worker["slots"]:
            registry._validate_id(slot)
            if slot in slots:
                raise ValueError("duplicate slot")
            slots.add(slot)
        worker["slots"].sort()
    if len(slots) > spec["max_slots"]:
        raise ValueError("slot ceiling exceeded")
    spec["workers"].sort(key=lambda row: row["id"])
    return spec


def _diff(spec: dict[str, Any], current: dict[str, Any]) -> list[dict[str, str]]:
    if any(node["id"] != spec["node_id"] for node in current["nodes"]):
        raise FleetConflict("Host identity differs. Use a separate home for each host.")
    workers = {w["id"]: w for w in current["workers"]}
    slots = {r["id"]: r["worker_id"] for r in current["resources"]}
    changes: list[dict[str, str]] = []
    for target in spec["workers"]:
        name = target["id"]
        worker = workers.get(name)
        if worker and (
            worker["node_id"] != spec["node_id"]
            or worker["backend"] != "docker"
            or worker["capabilities"] != ["node-test"]
        ):
            raise FleetConflict("Worker identity differs. Review the local inventory.")
        if worker and worker["draining"] and not target["draining"]:
            raise FleetConflict(
                "Worker is drained. Resume separately after inspection."
            )
        for slot in target["slots"]:
            if slot in slots:
                if slots[slot] != name:
                    raise FleetConflict("Slot belongs to another worker.")
            else:
                changes.append({"action": "register", "worker": name, "slot": slot})
                slots[slot] = name
        if target["draining"] and not (worker and worker["draining"]):
            changes.append({"action": "drain", "worker": name})
    if len(slots) > spec["max_slots"]:
        raise FleetConflict("Local slots including retained slots exceed max_slots.")
    return changes


def reconcile(
    db: Database,
    path: Path,
    backend: WorkerBackend,
    ttl_s: int,
    *,
    expect: str | None = None,
) -> dict[str, Any]:
    """Compare and commit under a single writer lock. Never issue a workload."""
    spec = load(path)
    platform = getattr(backend, "observe", backend.preflight)()
    file = db.path.stat()
    target = records._digest(
        {
            "home": str(db.home),
            "file": [file.st_dev, file.st_ino],
            "daemon": backend.daemon_id,
            "image": IMAGE,
            "platform": platform,
        }
    )
    with db.read() if expect is None else db.write() as conn:
        current = read_inventory(conn)
        drained = is_drained(conn)
        _, blocked = planning.assess(current, utcnow(), ttl_s, drained)
        changes = _diff(spec, current)
        plan = {
            "schema": "roplu.fleet-plan.v1",
            "target": target,
            "platform": platform,
            "desired": spec,
            "inventory_digest": records._digest(current),
            "global_drain": drained,
            "capacity_before": current["capacity"],
            "blocked_before": blocked,
            "changes": changes,
        }
        digest = records._digest(plan)
        if expect is not None:
            if digest != expect:
                raise FleetConflict(
                    "Fleet plan changed. Review a fresh plan before applying."
                )
            _apply(conn, spec["node_id"], changes)
        return {**plan, "digest": digest, "applied": expect is not None}


def _apply(conn: sqlite3.Connection, node: str, changes: list[dict[str, str]]) -> None:
    for change in changes:
        if change["action"] == "register":
            registry.register_in(conn, node, change["worker"], change["slot"])
        elif change["action"] == "drain":
            conn.execute(
                "UPDATE workers SET draining=1 WHERE id=?", (change["worker"],)
            )
        else:
            raise FleetConflict("Unsupported fleet action.")
