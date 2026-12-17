"""Settle proven non-execution without fabricating an exit or accepting a timeout."""

import sqlite3

from roplu.execution import attempts
from roplu.evidence import records
from roplu.state.db import Database, utcnow
from roplu.state.locking import exclusive


def _checked(conn: sqlite3.Connection, key: str) -> dict:
    """Recheck the durable row, event sequence and any stored bytes under BEGIN IMMEDIATE."""
    record = records.read_record(conn, key)
    if not records.verify_record(record):
        raise ValueError("inconsistent attempt history or evidence")
    row = record["attempt"]
    # Only SQL NULL represents a missing receipt. A JSON null or duplicate key
    # must not disappear in decoding and authorize a new settlement.
    raw = conn.execute(
        "SELECT terminal, cleanup FROM attempts WHERE id = ?", (key,)
    ).fetchone()
    for field in ("terminal", "cleanup"):
        value = row[field]
        if raw[field] != (None if value is None else attempts._encode(value)):
            raise ValueError("ambiguous receipt")
    details = conn.execute(
        "SELECT detail FROM events WHERE attempt_id = ? ORDER BY seq", (key,)
    )
    for event, stored in zip(record["events"], details, strict=True):
        if stored[0] != attempts._encode(event["detail"]):
            raise ValueError("ambiguous event")
    return row


def _stage(conn: sqlite3.Connection, row: dict) -> None:
    """Write a distinct receipt. Replaying its history checks the dispatch boundary."""
    attempts._cancel(conn, row)
    body = records._withdrawal_artifact(row)
    digest = attempts._digest(body)
    attempts._store_artifact(conn, row["id"], digest, body)
    attempts._change(
        conn,
        row,
        "WITHDRAWN",
        phase="VERIFYING",
        terminal=attempts._encode(records._withdrawal_receipt(row)),
        outcome="CANCELLED",
        artifact_digest=digest,
    )


def _release(conn: sqlite3.Connection, staged: dict, cleanup: dict | None) -> dict:
    attempts._change(
        conn,
        staged,
        "RELEASED",
        phase="RELEASED",
        cleanup=None if cleanup is None else attempts._encode(cleanup),
        released_at=utcnow(),
    )
    _checked(conn, staged["id"])
    return attempts._read(conn, staged["id"])


def withdraw(db: Database, attempt_id: str) -> dict:
    """Withdraw under the dispatch lock, strictly before recorded STARTING.

    A concurrent owner has priority. Neither lock contention nor uncertainty
    persists a cancellation or changes the reservation.
    """
    with exclusive(db.home, attempt_id), db.write() as conn:
        row = _checked(conn, attempt_id)
        if row["phase"] == "RELEASED":
            return attempts._read(conn, attempt_id)
        attempts._require(row, "RESERVED", "HOLD")
        if (
            row["container_id"] is not None
            or conn.execute(
                """SELECT 1 FROM events WHERE attempt_id = ?
               AND kind NOT IN ('RESERVED', 'HOLD', 'CANCEL_REQUESTED')""",
                (attempt_id,),
            ).fetchone()
        ):
            raise ValueError("dispatch cannot be ruled out")
        _stage(conn, row)
        return _release(conn, attempts._read(conn, attempt_id), None)


def _bound(conn: sqlite3.Connection, expected: dict) -> dict:
    """Require the same snapshot the lock owner used for its Docker observation."""
    key = expected["id"]
    row = _checked(conn, key)
    attempts._container_id(row["container_id"])
    if records.canonical(attempts._read(conn, key)) != records.canonical(expected):
        raise ValueError("attempt changed during observation")
    if conn.execute(
        "SELECT 1 FROM events WHERE attempt_id = ? AND kind = 'RUNNING'", (key,)
    ).fetchone():
        raise ValueError("start already authorized")
    if (
        row["phase"] != "RELEASED"
        and conn.execute(
            """SELECT 1 FROM attempts WHERE daemon_id = ? AND container_id = ?
           AND id <> ? AND phase <> 'RELEASED'""",
            (row["daemon_id"], row["container_id"], key),
        ).fetchone()
    ):
        raise ValueError("ambiguous container binding")
    if row["terminal"] is not None and row["terminal"] != records._withdrawal_receipt(
        row
    ):
        raise ValueError("conflicting terminal receipt")
    return row


def _stage_created(db: Database, attempt: dict) -> dict:
    """Caller owns exclusive and has verified exact never-started state or prior staging."""
    with db.write() as conn:
        row = _bound(conn, attempt)
        if row["terminal"] is None:
            attempts._require(row, "STARTING", "HOLD")
            _stage(conn, row)
            _checked(conn, row["id"])
        return attempts._read(conn, row["id"])


def _release_created(db: Database, staged: dict, cleanup: dict) -> dict:
    """Caller still owns exclusive and has confirmed absence on the same daemon."""
    with db.write() as conn:
        row = _bound(conn, staged)
        if (
            row["terminal"] is None
            or not isinstance(cleanup, dict)
            or cleanup != {**attempts._identity(row), "absent": True}
            or cleanup["absent"] is not True
        ):
            raise ValueError("missing non-execution or exact cleanup observation")
        if row["phase"] == "RELEASED":
            return attempts._read(conn, row["id"])
        attempts._require(row, "VERIFYING", "HOLD")
        return _release(conn, row, cleanup)
