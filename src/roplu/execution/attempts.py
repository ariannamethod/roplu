"""Transactional attempt lifecycle. Only trusted local observations are receipts."""

import hashlib
import json
import re
import sqlite3
from collections.abc import Callable

from roplu.state.db import Database, utcnow
from roplu.execution.reservations import reserve as reserve

TIMEOUT_HOLD = "timeout pending terminal verification"


def _read(conn: sqlite3.Connection, attempt_id: str) -> dict:
    row = conn.execute("SELECT * FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
    if row is None:
        raise KeyError(attempt_id)
    result = dict(row)
    for key in ("limits", "terminal", "cleanup"):
        if result[key] is not None:
            result[key] = json.loads(result[key])
    return result


def fetch(db: Database, attempt_id: str) -> dict:
    with db.read() as conn:
        return _read(conn, attempt_id)


def _encode(value: dict) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _change(
    conn: sqlite3.Connection, attempt: dict, kind: str, **changes: object
) -> None:
    """Persist internal column changes and their event under the same writer lock."""
    now = utcnow()
    assignments = ", ".join(f"{key} = ?" for key in changes)
    conn.execute(
        f"UPDATE attempts SET {assignments}, updated_at = ? WHERE id = ?",
        (*changes.values(), now, attempt["id"]),
    )
    conn.execute(
        """INSERT INTO events(attempt_id, kind, at, detail) VALUES (?, ?, ?, ?)""",
        (attempt["id"], kind, now, _encode({"from": attempt["phase"], **changes})),
    )


def _require(attempt: dict, *phases: str) -> None:
    if attempt["phase"] not in phases:
        raise ValueError(f"invalid transition from {attempt['phase']}")


def starting(db: Database, attempt_id: str) -> None:
    with db.write() as conn:
        attempt = _read(conn, attempt_id)
        _require(attempt, "RESERVED")
        if attempt["cancel_requested"]:
            raise ValueError("cancellation requested")
        _change(conn, attempt, "STARTING", phase="STARTING")


def _container_id(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("expected a full container ID")


def bind(db: Database, attempt_id: str, container_id: str) -> None:
    _container_id(container_id)
    with db.write() as conn:
        attempt = _read(conn, attempt_id)
        if attempt["container_id"] == container_id:
            return
        _require(attempt, "STARTING", "HOLD")
        if attempt["container_id"] is not None:
            raise ValueError("container identity is immutable")
        if not conn.execute(
            "SELECT 1 FROM events WHERE attempt_id=? AND kind='STARTING'", (attempt_id,)
        ).fetchone():
            raise ValueError("attempt never entered dispatch")
        if conn.execute(
            "SELECT 1 FROM attempts WHERE daemon_id=? AND container_id=? AND phase <> 'RELEASED'",
            (attempt["daemon_id"], container_id),
        ).fetchone():
            raise ValueError("container already bound to an active attempt")
        _change(conn, attempt, "BOUND", container_id=container_id)


def running(db: Database, attempt_id: str) -> None:
    with db.write() as conn:
        attempt = _read(conn, attempt_id)
        _require(attempt, "STARTING")
        _container_id(attempt["container_id"])
        if attempt["cancel_requested"]:
            raise ValueError("cancellation requested")
        _change(conn, attempt, "RUNNING", phase="RUNNING")


def hold(db: Database, attempt_id: str, reason: str) -> None:
    """Keep the first cause of the current hold and all existing evidence.

    Only the controller's own timeout replaces an earlier cause. It decides the
    outcome, so whoever recovers the attempt has to find it.
    """
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("a hold requires a reason")
    with db.write() as conn:
        attempt = _read(conn, attempt_id)
        if attempt["phase"] == "RELEASED" or (
            attempt["phase"] == "HOLD" and not _overrides(attempt, reason)
        ):
            return
        _change(conn, attempt, "HOLD", phase="HOLD", reason=reason)


def _overrides(held: dict, reason: object) -> bool:
    """Say whether a new cause matters more than the one on record."""
    return (
        reason == TIMEOUT_HOLD
        and held["reason"] != TIMEOUT_HOLD
        and held["terminal"] is None
    )


def cancel(db: Database, attempt_id: str) -> None:
    with db.write() as conn:
        _cancel(conn, _read(conn, attempt_id))


def _cancel(conn: sqlite3.Connection, attempt: dict) -> None:
    if attempt["phase"] != "RELEASED" and not attempt["cancel_requested"]:
        _change(conn, attempt, "CANCEL_REQUESTED", cancel_requested=1)


def _identity(attempt: dict) -> dict:
    _container_id(attempt["container_id"])
    return {
        "daemon_id": attempt["daemon_id"],
        "container_id": attempt["container_id"],
        "attempt_id": attempt["id"],
    }


def _terminal(attempt: dict, receipt: dict) -> None:
    if not isinstance(receipt, dict):
        raise ValueError("missing terminal observation")
    code, outcome = receipt.get("exit_code"), receipt.get("outcome")
    if receipt != {**_identity(attempt), "exit_code": code, "outcome": outcome}:
        raise ValueError("terminal observation does not match the attempt")
    if type(code) is not int or not 0 <= code <= 255:
        raise ValueError("invalid exit code")
    if outcome not in ("SUCCEEDED", "FAILED", "CANCELLED", "TIMEOUT", "UNKNOWN"):
        raise ValueError("invalid outcome")
    if (outcome == "SUCCEEDED" and code != 0) or (outcome == "FAILED" and code == 0):
        raise ValueError("outcome conflicts with exit code")


def _digest(body: bytes) -> str:
    if not isinstance(body, bytes) or not body:
        raise ValueError("expected nonempty artifact bytes")
    return "sha256:" + hashlib.sha256(body).hexdigest()


def _verify(conn: sqlite3.Connection, attempt: dict) -> None:
    terminal = attempt["terminal"]
    _terminal(attempt, terminal)
    if (terminal["outcome"], terminal["exit_code"]) != (
        attempt["outcome"],
        attempt["exit_code"],
    ):
        raise ValueError("inconsistent terminal evidence")
    artifact = conn.execute(
        "SELECT digest, body FROM artifacts WHERE attempt_id = ?", (attempt["id"],)
    ).fetchone()
    if artifact is None or not (
        _digest(artifact["body"]) == artifact["digest"] == attempt["artifact_digest"]
    ):
        raise ValueError("missing or corrupt artifact")


def _store_artifact(
    conn: sqlite3.Connection, attempt_id: str, digest: str, body: bytes
) -> None:
    inserted = conn.execute(
        """INSERT INTO artifacts(attempt_id, digest, body) VALUES (?, ?, ?)
           ON CONFLICT(attempt_id) DO NOTHING""",
        (attempt_id, digest, body),
    )
    if not inserted.rowcount:
        raise ValueError("artifact exists without terminal evidence")


def stage(db: Database, attempt_id: str, terminal: dict, body: bytes) -> None:
    """Commit the observation and artifact together before any removal."""
    conclude(db, attempt_id, lambda attempt: (terminal, body))


def conclude(
    db: Database, attempt_id: str, build: Callable[[dict], tuple[dict, bytes]]
) -> dict:
    """Stage what build makes of the attempt as it is at the moment of storing.

    A cancellation that arrives while the end is being observed still counts.
    """
    with db.write() as conn:
        attempt = _read(conn, attempt_id)
        terminal, body = build(attempt)
        digest = _digest(body)
        if not isinstance(terminal, dict):
            raise ValueError("missing terminal observation")
        terminal = dict(terminal)
        _terminal(attempt, terminal)
        if attempt["terminal"] is not None:
            _verify(conn, attempt)
            if terminal != attempt["terminal"] or digest != attempt["artifact_digest"]:
                raise ValueError("conflicting evidence")
            return terminal
        _require(attempt, "RUNNING", "HOLD")
        if any(
            attempt[key] is not None
            for key in ("artifact_digest", "outcome", "exit_code")
        ):
            raise ValueError("incomplete prior evidence")
        _store_artifact(conn, attempt_id, digest, body)
        _change(
            conn,
            attempt,
            "VERIFYING",
            phase="VERIFYING",
            terminal=_encode(terminal),
            exit_code=terminal["exit_code"],
            outcome=terminal["outcome"],
            artifact_digest=digest,
        )
        return terminal


def release(db: Database, attempt_id: str, cleanup: dict) -> None:
    """Require verified absence plus independently rechecked stored evidence."""
    if not isinstance(cleanup, dict):
        raise ValueError("missing cleanup observation")
    cleanup = dict(cleanup)
    with db.write() as conn:
        attempt = _read(conn, attempt_id)
        if cleanup.get("absent") is not True or cleanup != {
            **_identity(attempt),
            "absent": True,
        }:
            raise ValueError("missing exact cleanup observation")
        if attempt["phase"] == "RELEASED" and cleanup == attempt["cleanup"]:
            return
        _require(attempt, "VERIFYING", "HOLD")
        _verify(conn, attempt)
        _change(
            conn,
            attempt,
            "RELEASED",
            phase="RELEASED",
            cleanup=_encode(cleanup),
            released_at=utcnow(),
        )
