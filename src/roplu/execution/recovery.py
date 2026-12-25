"""Reconcile local attempts by observation only. Never dispatch or replay input."""

from collections.abc import Callable
from typing import Any

from roplu.execution import attempts, runner, withdrawal
from roplu.execution.backend import Backend
from roplu.state.db import Database, utcnow
from roplu.state.locking import exclusive
from roplu.workers.registry import _validate_id


def mark_lost(db: Database, worker_id: str) -> list[str]:
    """Block admission and return newly held attempts in one transaction."""
    _validate_id(worker_id)
    with db.write() as conn:
        updated = conn.execute(
            """UPDATE workers SET health = CASE WHEN health = 'OK' THEN 'UNKNOWN'
                                                ELSE health END,
                      unhealthy_since = coalesce(unhealthy_since, ?)
               WHERE id = ?""",
            (utcnow(), worker_id),
        )
        if not updated.rowcount:
            raise KeyError(worker_id)
        rows = conn.execute(
            """SELECT a.id, a.phase FROM attempts a
               JOIN resources r ON r.id = a.resource_id
               WHERE r.worker_id = ? AND a.phase NOT IN ('RELEASED', 'HOLD')
               ORDER BY a.id""",
            (worker_id,),
        ).fetchall()
        for row in rows:
            attempts._change(
                conn, dict(row), "HOLD", phase="HOLD", reason="worker lost"
            )
        return [row["id"] for row in rows]


def _discover(db: Database, backend: Backend, attempt: dict[str, Any]) -> None:
    """Recover a lost create response only for a recorded dispatch intent."""
    key, daemon = attempt["id"], attempt["daemon_id"]
    with db.read() as conn:
        if not conn.execute(
            "SELECT 1 FROM events WHERE attempt_id = ? AND kind = 'STARTING'", (key,)
        ).fetchone():
            raise ValueError("dispatch never entered")
    runner._daemon(backend, daemon)
    state = backend.inspect(key, None)
    runner._daemon(backend, daemon)
    if (
        not isinstance(state, dict)
        or state.get("attempt_id") != key
        or state.get("daemon_id") != daemon
    ):
        raise ValueError("unconfirmed container identity")
    attempts.bind(db, key, state.get("container_id", ""))


def _settle_created(db: Database, backend: Backend, attempt: dict) -> dict:
    """Caller holds the per-attempt lock. A staged receipt survives lost rm replies."""
    key = attempt["id"]
    verify = getattr(backend, "verify_created", None)
    discard = getattr(backend, "discard_created", None)
    if not callable(verify) or not callable(discard):
        raise ValueError("backend cannot verify non-execution")
    if attempt["container_id"] is None:
        _discover(db, backend, attempt)
        attempt = attempts.fetch(db, key)
    identity = attempts._identity(attempt)
    cid = identity["container_id"]
    state = runner._inspect(backend, identity)
    if state is None:
        if attempt["terminal"] is None:
            raise ValueError("absence without prior evidence")
    else:
        if state.get("status") != "created":
            raise ValueError("container may have run")
        verify(key, cid)
        runner._daemon(backend, identity["daemon_id"])
    staged = withdrawal._stage_created(db, attempt)
    if state is not None:
        discard(key, cid)
    if runner._inspect(backend, identity) is not None:
        raise RuntimeError("removal unconfirmed")
    return withdrawal._release_created(db, staged, {**identity, "absent": True})


def withdraw(db: Database, key: str, connect: Callable[[], Backend]) -> dict:
    """Withdraw a reservation explicitly. The locked operations recheck the history."""
    with db.read() as conn:
        dispatched = conn.execute(
            "SELECT 1 FROM events WHERE attempt_id = ? AND kind = 'STARTING'", (key,)
        ).fetchone()
    if not dispatched:
        return withdrawal.withdraw(db, key)
    with exclusive(db.home, key):
        with db.read() as conn:
            withdrawal._checked(conn, key)
        current = attempts.fetch(db, key)
        if current["phase"] == "RELEASED":
            return current
        with db.read() as conn:
            if conn.execute(
                "SELECT 1 FROM events WHERE attempt_id = ? AND kind = 'RUNNING'", (key,)
            ).fetchone():
                raise ValueError("start already authorized")
        try:
            return _settle_created(db, connect(), current)
        except (OSError, RuntimeError, ValueError):
            attempts.hold(db, key, "withdrawal unconfirmed")
            raise


def _recover(
    db: Database, backend: Backend, key: str, *, cancelling: bool
) -> dict[str, Any]:
    before = attempts.fetch(db, key)
    try:
        with exclusive(db.home, key):
            attempt = attempts.fetch(db, key)
            if attempt["phase"] == "RELEASED":
                return attempt
            terminal = attempt["terminal"]
            if (
                isinstance(terminal, dict)
                and terminal.get("non_execution") == "NEVER_STARTED"
            ):
                return _settle_created(db, backend, attempt)
            if attempt["phase"] in ("RESERVED", "STARTING", "RUNNING"):
                # Without an attached owner only the worker's own line can show
                # that it received the whole input.
                attempts.hold(db, key, runner._LAUNCH_HOLD)
            if attempt["container_id"] is None:
                _discover(db, backend, attempt)
            runner.finish(db, backend, key)
    except BlockingIOError:
        if cancelling:
            _stop_attached(db, backend, key)
    except (OSError, RuntimeError, ValueError):
        attempts.hold(db, key, "recovery unconfirmed")
    latest = attempts.fetch(db, key)
    if latest["cancel_requested"] == before["cancel_requested"]:
        return latest
    # Whoever cancelled meanwhile may have found the lock taken and left the rest
    # to this owner. Only a look after the unlock cannot miss that.
    return _recover(db, backend, key, cancelling=False)


def _stop_attached(db: Database, backend: Backend, key: str) -> None:
    """Interrupt a blocked attach. Its lock owner retains cleanup authority."""
    attempt = attempts.fetch(db, key)
    if (
        attempt["phase"] not in ("RUNNING", "HOLD")
        or attempt["terminal"] is not None
        or not attempt["container_id"]
    ):
        return
    try:
        state = runner._inspect(backend, attempts._identity(attempt))
        if state is not None and state.get("status") == "running":
            backend.stop(key, attempt["container_id"])
    except (OSError, RuntimeError, ValueError):
        # The durable request remains visible to the owner and future recovery.
        return


def reconcile(db: Database, backend: Backend, attempt_id: str) -> dict[str, Any]:
    """Recheck one attempt without competing with a live owner."""
    return _recover(db, backend, attempt_id, cancelling=False)


def cancel(db: Database, backend: Backend, attempt_id: str) -> dict[str, Any]:
    """Persist cancellation even while the owner is blocked in attach."""
    attempts.cancel(db, attempt_id)
    return _recover(db, backend, attempt_id, cancelling=True)
