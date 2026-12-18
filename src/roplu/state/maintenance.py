"""Offline recovery into a fresh home and online snapshots of idle, drained state.

Keep backups and their trusted digests separately. A restored home stays drained
until the operator reconciles any work newer than the snapshot. Never use a
backup to roll back a running installation.
"""

import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import stat
from contextlib import closing, suppress
from pathlib import Path
from tempfile import TemporaryDirectory

from roplu.state.config import Config
from roplu.state.db import Database, _SCHEMA_V1
from roplu.state.documents import _object


def set_drain(db: Database, enabled: bool) -> None:
    """Serialize admission changes with local version activation."""
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be a boolean")
    fd = os.open(db.home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with db.write() as conn:
            conn.execute(
                """INSERT INTO settings(key, value) VALUES ('drain', ?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                ("1" if enabled else "0",),
            )
    finally:
        os.close(fd)


def _require_no_pending(conn: sqlite3.Connection) -> None:
    """Check all local reservations and outbound jobs in the caller's snapshot."""
    if conn.execute(
        "SELECT 1 FROM attempts WHERE phase <> 'RELEASED' LIMIT 1"
    ).fetchone():
        raise ValueError(
            "Active or held attempts. Use roplu pending to inspect active work."
        )
    for (raw,) in conn.execute(
        "SELECT value FROM settings WHERE key GLOB 'dispatch:*'"
    ):
        try:
            job = json.loads(raw, object_pairs_hook=_object)
        except (TypeError, ValueError, RecursionError):
            raise ValueError("Cannot confirm peer job state.") from None
        if not isinstance(job, dict) or job.get("phase") not in (
            "RELEASED",
            "NOT_STARTED",
        ):
            raise ValueError(
                "Unresolved peer jobs. Inspect peer history and recover the original IDs."
            )


def _require_idle(conn: sqlite3.Connection) -> None:
    if not conn.execute(
        "SELECT 1 FROM settings WHERE key='drain' AND value='1'"
    ).fetchone():
        raise ValueError("global drain required")
    _require_no_pending(conn)


def _validate(path: Path) -> None:
    # Validate a private, closed snapshot before publishing any of its bytes.
    try:
        with closing(sqlite3.connect(path.as_uri() + "?immutable=1", uri=True)) as conn:
            if conn.execute("PRAGMA user_version").fetchone() != (1,):
                raise ValueError("unsupported schema version")
            schema = "SELECT type, name, sql FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*' ORDER BY type, name"
            with closing(sqlite3.connect(":memory:")) as reference:
                for statement in _SCHEMA_V1:
                    reference.execute(statement)
                if (
                    conn.execute(schema).fetchall()
                    != reference.execute(schema).fetchall()
                ):
                    raise ValueError("unsupported database schema")
            if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("snapshot integrity check failed")
            if conn.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("snapshot foreign key check failed")
            _require_idle(conn)
    except sqlite3.Error as exc:
        raise ValueError("invalid SQLite snapshot") from exc


def _standalone(path: Path) -> None:
    if path.is_symlink() or any(
        os.path.lexists(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal")
    ):
        raise ValueError("expected standalone database without symlinks or sidecars")


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        os.fsync(stream.fileno())
        return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()


def _sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _publish(stage: Path, target: Path) -> None:
    _standalone(stage)
    _standalone(target)
    # A single hard link publishes only a complete file and cannot replace one.
    os.link(stage, target)
    _sync_dir(target.parent)


def backup(db: Database, dest: Path) -> str:
    """Publish one private, standalone snapshot outside the live home."""
    if dest.resolve().is_relative_to(db.home.resolve()) or db.path.is_symlink():
        raise ValueError("choose a separate backup path and a regular source")
    _standalone(dest)
    with TemporaryDirectory(dir=dest.parent) as directory:
        stage = Path(directory) / "snapshot"
        stage.touch(mode=0o600, exist_ok=False)
        # The writer fences admissions, including resume. SQLite backup needs a
        # separate read connection because the writer has an open transaction.
        with db.write() as fence:
            _require_idle(fence)
            with db.read() as reader, closing(sqlite3.connect(stage)) as out:
                reader.backup(out)
                if out.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                    raise RuntimeError("cannot create standalone snapshot")
        _validate(stage)
        digest = _digest(stage)
        _publish(stage, dest)
        return digest


def restore(src: Path, digest: str, home: Path) -> Database:
    """Verify the exact bytes to be installed, then claim an unused home."""
    home = Config(home).home
    if os.path.lexists(home):
        raise ValueError("restore requires a new home")
    _standalone(src)
    with TemporaryDirectory(dir=home.parent) as directory:
        stage = Path(directory) / "snapshot"
        stage.touch(mode=0o600, exist_ok=False)
        fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source, stage.open("wb") as output:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("expected a regular snapshot file")
            shutil.copyfileobj(source, output)
        if _digest(stage) != digest:
            raise ValueError("snapshot digest mismatch")
        _validate(stage)
        _standalone(src)
        home.mkdir(mode=0o700)
        # Keep the directory identity pinned until publication finishes. A failed
        # link must not leave an empty home blocking a manual retry.
        owner = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _publish(stage, home / "state.sqlite3")
        except (OSError, ValueError):
            # Preserve the original error. rmdir refuses any new contents,
            # including a database already linked when directory sync failed.
            with suppress(OSError):
                if os.path.samestat(os.fstat(owner), home.lstat()):
                    home.rmdir()
            raise
        finally:
            os.close(owner)
        _sync_dir(home.parent)
    return Database(home)
