"""Inspect and export the exact bytes bound to a local attempt."""

import sqlite3
from pathlib import Path
from tempfile import NamedTemporaryFile

from roplu.execution.attempts import _digest
from roplu.state.db import Database


def _lookup(conn: sqlite3.Connection, attempt_id: str) -> sqlite3.Row | None:
    return conn.execute(
        """SELECT a.artifact_digest, b.digest, b.body
           FROM attempts AS a JOIN artifacts AS b ON b.attempt_id = a.id
           WHERE a.id = ?""",
        (attempt_id,),
    ).fetchone()


def _verified(row: sqlite3.Row) -> bool:
    try:
        return _digest(row["body"]) == row["digest"] == row["artifact_digest"]
    except ValueError:
        # SQLite can store a non-blob value even in a BLOB column.
        return False


def metadata(conn: sqlite3.Connection, attempt: dict) -> dict | None:
    """Describe the stored artifact within the caller's read snapshot."""
    row = _lookup(conn, attempt["id"])
    if row is None:
        return None
    return {
        "digest": row["digest"] if isinstance(row["digest"], str) else None,
        "size": len(row["body"]) if isinstance(row["body"], bytes) else 0,
        "verified": _verified(row) and row["digest"] == attempt["artifact_digest"],
    }


def read_bytes(db: Database, attempt_id: str) -> bytes:
    """Return verified bytes or distinguish missing and corrupt evidence."""
    with db.read() as conn:
        row = _lookup(conn, attempt_id)
        if row is None:
            raise KeyError(attempt_id)
        if not _verified(row):
            raise ValueError("invalid artifact or digest mismatch")
        return row["body"]


def export(db: Database, attempt_id: str, dest: Path) -> None:
    """Publish a complete, private file only if the destination is unused."""
    body = read_bytes(db, attempt_id)
    # A same-directory hard link publishes atomically and refuses existing names,
    # including dangling symlinks. The context manager removes the staging name.
    with NamedTemporaryFile(dir=dest.parent, delete_on_close=False) as staged:
        staged.write(body)
        staged.close()
        dest.hardlink_to(staged.name)
