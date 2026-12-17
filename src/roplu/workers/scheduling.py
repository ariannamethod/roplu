"""Operator-owned schedule occurrences on one durable Roplu controller."""

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from roplu.evidence import records
from roplu.execution import recovery, runner, workload
from roplu.execution.backend import Backend
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.state.locking import exclusive
from roplu.workers.profiles import DigestReference
from roplu.workers.registry import _validate_id


class UnresolvedOccurrence(RuntimeError):
    """The stored intent has no unique matching attempt. Never dispatch again."""


@dataclass(frozen=True, slots=True)
class ReviewedTest:
    """Only local operator code may assign a directory, digest and slot."""

    name: str
    slot: str
    directory: Path
    input_revision: str

    def __post_init__(self) -> None:
        _validate_id(self.name)
        _validate_id(self.slot)
        DigestReference(self.input_revision)
        if not self.directory.is_absolute():
            raise ValueError("expected an absolute test directory")


def occurrence_id(name: str, scheduled_for: datetime) -> str:
    """One schedule name and exact scheduled UTC minute, regardless of retries."""
    _validate_id(name)
    if not isinstance(scheduled_for, datetime) or scheduled_for.utcoffset() is None:
        raise ValueError("an offset-aware scheduled time is required")
    stamp = scheduled_for.astimezone(UTC)
    if stamp.second or stamp.microsecond:
        raise ValueError("use a minute-aligned schedule")
    body = records.canonical({"name": name, "utc": stamp.isoformat()})
    return "scheduled-" + sha256(body).hexdigest()[:54]


def _lookup(db: Database, task: str, binding: dict) -> str:
    with db.read() as conn:
        rows = conn.execute(
            "SELECT id FROM attempts WHERE task_id=? LIMIT 2", (task,)
        ).fetchall()
        if len(rows) != 1:
            raise UnresolvedOccurrence("expected one attempt for " + task)
        record = records.read_record(conn, rows[0]["id"])
    if not records.verify_record(record) or any(
        record["attempt"][k] != v for k, v in binding.items()
    ):
        raise UnresolvedOccurrence("attempt evidence differs for " + task)
    return str(rows[0]["id"])


def run_occurrence(
    cfg: Config,
    backend: Backend,
    job: ReviewedTest,
    scheduled_for: datetime,
    *,
    recover_only: bool = False,
) -> dict:
    """Return a verified record or fail closed. Only the first caller may submit.

    A durable intent precedes submission. A crash before reservation burns this
    occurrence. Recovery reads the original attempt and never resends input.
    """
    task = occurrence_id(job.name, scheduled_for)
    binding = {
        "resource_id": job.slot,
        "input_revision": job.input_revision,
        "limits": cfg.limits(),
        "daemon_id": backend.daemon_id,
        "image": IMAGE,
    }
    operation: str | None
    marker = "schedule.v1." + task
    db = Database(cfg.home, initialize=False)
    # Serialize callbacks across processes, including the gap before reserve().
    with exclusive(db.home, task[-32:]):
        with db.write() as conn:
            saved = conn.execute(
                "SELECT value FROM settings WHERE key=?", (marker,)
            ).fetchone()
            if saved is None:
                if (
                    recover_only
                    or conn.execute(
                        "SELECT 1 FROM attempts WHERE task_id=?", (task,)
                    ).fetchone()
                ):
                    raise UnresolvedOccurrence("missing scheduling intent for " + task)
                payload = workload.snapshot(job.directory)
                if workload.revision(payload) != job.input_revision:
                    raise ValueError("reviewed input changed")
                operation = uuid4().hex
                binding["id"] = operation
                conn.execute(
                    "INSERT INTO settings(key,value) VALUES (?,?)",
                    (marker, records.canonical(binding).decode()),
                )
            else:
                intent = json.loads(saved["value"])
                operation = intent.get("id") if isinstance(intent, dict) else None
                if not isinstance(operation, str) or not re.fullmatch(
                    "[a-f0-9]{32}", operation
                ):
                    raise UnresolvedOccurrence("invalid scheduling intent for " + task)
                binding["id"] = operation
                if saved["value"] != records.canonical(binding).decode():
                    raise UnresolvedOccurrence("schedule binding changed for " + task)
        if saved is None:
            # Deliberately let exceptions escape. A repeated callback or explicit
            # observation consults the durable intent even if no reply arrived.
            submitted = runner.submit(
                db, backend, cfg, task, job.slot, payload, operation_id=operation
            )
            key = _lookup(db, task, binding)
            if submitted["id"] != key:
                raise UnresolvedOccurrence("unexpected submission reply for " + task)
        else:
            key = _lookup(db, task, binding)
            recovery.reconcile(db, backend, key)
        record = records.attempt_record(db, key)
        if not records.verify_record(record):
            raise UnresolvedOccurrence("invalid execution evidence for " + task)
        return record
