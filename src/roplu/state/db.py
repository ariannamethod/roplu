"""Local SQLite state and transaction boundaries for Roplu."""

import os
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

_SCHEMA_V1 = (
    """CREATE TABLE nodes (
        id TEXT PRIMARY KEY NOT NULL,
        created_at TEXT NOT NULL
    );""",
    """CREATE TABLE workers (
        id TEXT PRIMARY KEY NOT NULL,
        node_id TEXT NOT NULL REFERENCES nodes(id),
        backend TEXT NOT NULL,
        capabilities TEXT NOT NULL CHECK (json_valid(capabilities)),
        heartbeat_at TEXT,
        health TEXT NOT NULL DEFAULT 'UNKNOWN',
        unhealthy_since TEXT,
        draining INTEGER NOT NULL DEFAULT 0 CHECK (draining IN (0, 1))
    );""",
    """CREATE TABLE resources (
        id TEXT PRIMARY KEY NOT NULL,
        worker_id TEXT NOT NULL REFERENCES workers(id),
        created_at TEXT NOT NULL
    );""",
    """CREATE TABLE settings (
        key TEXT PRIMARY KEY NOT NULL,
        value TEXT NOT NULL
    );""",
    """CREATE TABLE attempts (
        id TEXT PRIMARY KEY NOT NULL,
        task_id TEXT NOT NULL,
        resource_id TEXT NOT NULL REFERENCES resources(id),
        phase TEXT NOT NULL CHECK (phase IN (
            'RESERVED', 'STARTING', 'RUNNING', 'VERIFYING', 'HOLD', 'RELEASED'
        )),
        outcome TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        input_revision TEXT NOT NULL,
        image TEXT NOT NULL,
        limits TEXT NOT NULL CHECK (json_valid(limits)),
        daemon_id TEXT NOT NULL,
        container_id TEXT,
        exit_code INTEGER,
        cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK (cancel_requested IN (0, 1)),
        reason TEXT,
        terminal TEXT CHECK (terminal IS NULL OR json_valid(terminal)),
        artifact_digest TEXT,
        cleanup TEXT CHECK (cleanup IS NULL OR json_valid(cleanup)),
        released_at TEXT
    );""",
    """CREATE UNIQUE INDEX one_live_attempt_per_resource
        ON attempts(resource_id) WHERE phase <> 'RELEASED';""",
    """CREATE TRIGGER preserve_attempt BEFORE UPDATE ON attempts
    WHEN OLD.phase = 'RELEASED'
        OR NEW.id IS NOT OLD.id
        OR NEW.task_id IS NOT OLD.task_id
        OR NEW.resource_id IS NOT OLD.resource_id
    BEGIN
        SELECT RAISE(ABORT, 'attempt identity and released records are immutable');
    END;""",
    """CREATE TRIGGER retain_attempt BEFORE DELETE ON attempts
    BEGIN
        SELECT RAISE(ABORT, 'cannot delete an attempt');
    END;""",
    """CREATE TABLE artifacts (
        attempt_id TEXT PRIMARY KEY NOT NULL REFERENCES attempts(id),
        digest TEXT NOT NULL,
        body BLOB NOT NULL
    );""",
    """CREATE TABLE events (
        seq INTEGER PRIMARY KEY,
        attempt_id TEXT NOT NULL REFERENCES attempts(id),
        kind TEXT NOT NULL,
        at TEXT NOT NULL,
        detail TEXT NOT NULL CHECK (json_valid(detail)),
        UNIQUE(attempt_id, kind, detail)
    );""",
    """PRAGMA user_version = 1;""",
)


def is_drained(conn: sqlite3.Connection) -> bool:
    """Read global admission policy in the caller's transaction."""
    row = conn.execute("SELECT value FROM settings WHERE key='drain'").fetchone()
    if row is not None and row[0] not in ("0", "1"):
        raise ValueError("invalid global drain state")
    return row is not None and row[0] == "1"


def utcnow() -> str:
    """Return an ISO 8601 UTC timestamp with an explicit offset."""
    return datetime.now(UTC).isoformat(timespec="microseconds")


class Database:
    """Open a fresh connection for each snapshot or atomic state change."""

    def __init__(self, home: Path, *, initialize: bool = True) -> None:
        self.home = home
        self.path = home / "state.sqlite3"
        self._existing_only = not initialize
        if initialize:
            home.mkdir(mode=0o700, parents=True, exist_ok=True)
        if home.is_symlink():
            raise ValueError("use a dedicated state directory")
        if initialize:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
        info = self.path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("expected a standalone state file")
        # Hold the writer lock across both the version check and the migration.
        with self.write() if initialize else self.read() as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version == 1:
                required = {
                    "nodes",
                    "workers",
                    "resources",
                    "settings",
                    "attempts",
                    "artifacts",
                    "events",
                    "one_live_attempt_per_resource",
                    "preserve_attempt",
                    "retain_attempt",
                }
                existing = {
                    row[0] for row in conn.execute("SELECT name FROM sqlite_schema")
                }
                if not required <= existing:
                    raise ValueError("incomplete database schema version 1")
                return
            if (
                not initialize
                or version != 0
                or conn.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
            ):
                raise ValueError(f"unsupported database schema version {version}")
            # executescript can commit before the script starts, releasing the lock.
            for statement in _SCHEMA_V1:
                conn.execute(statement)

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """Read a consistent snapshot across multiple queries."""
        with self._transaction(writable=False) as conn:
            yield conn

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """Reserve the writer before reading state for a change."""
        with self._transaction(writable=True) as conn:
            yield conn

    @contextmanager
    def _transaction(self, *, writable: bool) -> Iterator[sqlite3.Connection]:
        location: Path | str = self.path
        if self._existing_only:
            location = self.path.resolve().as_uri() + (
                "?mode=rw" if writable else "?mode=ro"
            )
        with closing(
            sqlite3.connect(
                location, timeout=10, isolation_level=None, uri=self._existing_only
            )
        ) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            # REPLACE must also run the delete trigger on conflicting attempts.
            conn.execute("PRAGMA recursive_triggers = ON")
            if not writable:
                conn.execute("PRAGMA query_only = ON")
            conn.execute("BEGIN IMMEDIATE" if writable else "BEGIN")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
