"""Admit one local Docker attempt while holding the SQLite writer lock."""

import json
import re
import sqlite3
from datetime import datetime, timedelta
from uuid import uuid4

from roplu.state.config import IMAGE, Config, require_runnable
from roplu.state.db import Database, is_drained, utcnow
from roplu.workers.registry import _validate_id, register_in


def _check_worker(
    conn: sqlite3.Connection, resource_id: str, now: str, ttl_s: int
) -> None:
    worker = conn.execute(
        """SELECT w.* FROM workers AS w
           JOIN resources AS r ON r.worker_id = w.id WHERE r.id = ?""",
        (resource_id,),
    ).fetchone()
    if worker is None:
        raise KeyError(resource_id)
    if is_drained(conn):
        raise ValueError("global drain is active")
    if (
        worker["draining"]
        or worker["health"] != "OK"
        or worker["unhealthy_since"] is not None
    ):
        raise ValueError("worker is draining or unhealthy")
    if worker["backend"] != "docker" or json.loads(worker["capabilities"]) != [
        "node-test"
    ]:
        raise ValueError("worker does not support the local Docker profile")
    stamp = worker["heartbeat_at"]
    if not isinstance(stamp, str):
        raise ValueError("missing heartbeat")
    heartbeat = datetime.fromisoformat(stamp)
    if heartbeat.tzinfo is None:
        raise ValueError("heartbeat has no UTC offset")
    age = datetime.fromisoformat(now) - heartbeat
    if not timedelta(0) <= age <= timedelta(seconds=ttl_s):
        raise ValueError("stale or future heartbeat")


def _request(
    db: Database,
    task_id: str,
    input_revision: str,
    image: str,
    limits: dict[str, int | float],
    daemon_id: str,
    *,
    ttl_s: int = 120,
    operation_id: str | None = None,
) -> tuple[Config, str]:
    """Validate the immutable request before opening its writer transaction."""
    _validate_id(task_id)
    if not isinstance(input_revision, str) or not re.fullmatch(
        r"(?:[0-9a-f]{40}|(?:sha256:)?[0-9a-f]{64})", input_revision
    ):
        raise ValueError("expected a full input commit or SHA-256 digest")
    if image != IMAGE:
        raise ValueError("expected the pinned Node image")
    if (
        not isinstance(daemon_id, str)
        or not daemon_id.strip()
        or not daemon_id.isprintable()
    ):
        raise ValueError("invalid daemon identity")
    if not isinstance(limits, dict) or limits.keys() != Config(db.home).limits().keys():
        raise ValueError("expected the complete Docker limits")
    timeout, memory, pids = limits["timeout_s"], limits["memory_mb"], limits["pids"]
    if (
        not isinstance(timeout, int)
        or not isinstance(memory, int)
        or not isinstance(pids, int)
    ):
        raise ValueError("expected integer timeout, memory and process limits")
    config = Config(db.home, timeout, memory, limits["cpus"], pids, ttl_s)
    require_runnable(config.limits())
    if operation_id is not None and not re.fullmatch(r"[0-9a-f]{32}", operation_id):
        raise ValueError("invalid operation identifier")
    attempt_id = operation_id if operation_id is not None else uuid4().hex
    return config, attempt_id


def _reserve(
    conn: sqlite3.Connection,
    task_id: str,
    resource_id: str,
    input_revision: str,
    image: str,
    config: Config,
    daemon_id: str,
    attempt_id: str,
    now: str,
) -> None:
    """Persist one validated request inside the caller's writer transaction."""
    _check_worker(conn, resource_id, now, config.heartbeat_ttl_s)
    # Legacy reservations may store a SHA-256 digest without its algorithm.
    bare = input_revision.removeprefix("sha256:")
    alternate = f"sha256:{bare}" if len(bare) == 64 else bare
    if conn.execute(
        """SELECT 1 FROM attempts WHERE task_id = ? AND input_revision IN (?, ?)
           AND phase <> 'RELEASED' AND resource_id <> ?""",
        (task_id, bare, alternate, resource_id),
    ).fetchone():
        raise ValueError("task and input already active on another resource")
    inserted = conn.execute(
        """INSERT INTO attempts
           (id, task_id, resource_id, phase, created_at, updated_at,
            input_revision, image, limits, daemon_id)
           VALUES (?, ?, ?, 'RESERVED', ?, ?, ?, ?, ?, ?)
           ON CONFLICT(resource_id) WHERE phase <> 'RELEASED' DO NOTHING""",
        (
            attempt_id,
            task_id,
            resource_id,
            now,
            now,
            input_revision,
            image,
            json.dumps(config.limits(), sort_keys=True),
            daemon_id,
        ),
    )
    if not inserted.rowcount:
        raise ValueError("resource already reserved")
    conn.execute(
        """INSERT INTO events(attempt_id, kind, at, detail)
           VALUES (?, 'RESERVED', ?, '{}')""",
        (attempt_id, now),
    )


def reserve(
    db: Database,
    task_id: str,
    resource_id: str,
    input_revision: str,
    image: str,
    limits: dict[str, int | float],
    daemon_id: str,
    *,
    ttl_s: int = 120,
    operation_id: str | None = None,
    register_worker: tuple[str, str] | None = None,
) -> str:
    """Commit optional slot registration, reservation and event together."""
    _validate_id(resource_id)
    if register_worker is not None and not isinstance(register_worker, tuple):
        raise ValueError("expected a (node_id, worker_id) tuple")
    config, attempt_id = _request(
        db,
        task_id,
        input_revision,
        image,
        limits,
        daemon_id,
        ttl_s=ttl_s,
        operation_id=operation_id,
    )
    with db.write() as conn:
        if register_worker is not None:
            node_id, worker_id = register_worker
            register_in(conn, node_id, worker_id, resource_id)
        _reserve(
            conn,
            task_id,
            resource_id,
            input_revision,
            image,
            config,
            daemon_id,
            attempt_id,
            utcnow(),
        )
    return attempt_id
