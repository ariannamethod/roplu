"""Dispatch once, then close attempts only from independent engine observations."""

import json
from typing import Any

from roplu.execution import attempts
from roplu.execution.backend import Backend
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.state.locking import exclusive
from roplu.execution.workload import revision

_TIMEOUT_HOLD = "timeout pending terminal verification"
_LAUNCH_HOLD = "dispatch unconfirmed"
# The worker exits 1 when its test run fails and 124 at its own deadline. Any
# other nonzero code may come from the engine, a signal or a rejected input.
_WORKER_OUTCOMES = {0: "SUCCEEDED", 1: "FAILED", 124: "TIMEOUT"}


def _daemon(backend: Backend, expected: str) -> None:
    if backend.daemon_id != expected:
        raise RuntimeError("daemon identity changed")


def _inspect(backend: Backend, identity: dict[str, str]) -> dict[str, Any] | None:
    _daemon(backend, identity["daemon_id"])
    state = backend.inspect(identity["attempt_id"], identity["container_id"])
    _daemon(backend, identity["daemon_id"])
    if state is not None and (
        not isinstance(state, dict)
        or any(state.get(key) != value for key, value in identity.items())
    ):
        raise RuntimeError("unverified container identity")
    return state


def _artifact(attempt: dict[str, Any], terminal: dict[str, Any]) -> bytes:
    result = {
        "task_id": attempt["task_id"],
        "input_revision": attempt["input_revision"],
        "image": attempt["image"],
        **terminal,
    }
    return json.dumps(result, sort_keys=True, separators=(",", ":")).encode()


def _ended(attempt: dict[str, Any], timed_out: bool) -> str | None:
    """Return the outcome if the operator or this controller ended the run."""
    if attempt["cancel_requested"]:
        return "CANCELLED"
    if timed_out or attempt["reason"] == _TIMEOUT_HOLD:
        return "TIMEOUT"
    return None


def _outcome(attempt: dict[str, Any], timed_out: bool, code: int, trusted: bool) -> str:
    ended = _ended(attempt, timed_out)
    if ended is not None:
        return ended
    if attempt["phase"] == "HOLD" or not trusted:
        # Something was lost before the end was stored, or this release misreports.
        # The code can then be the engine's own. Some releases write 0 after a crash.
        return "UNKNOWN"
    return _WORKER_OUTCOMES.get(code, "UNKNOWN")


def _trusted(backend: Backend) -> bool:
    """Ask the engine that reports the end. Another one may have admitted the work."""
    misreports = getattr(backend, "misreports_crash", None)
    return misreports is None or not misreports()


def _close(
    db: Database, backend: Backend, attempt: dict[str, Any], timed_out: bool
) -> None:
    key, cid = attempt["id"], attempt["container_id"]
    if not cid:
        raise ValueError("missing container binding")
    identity = {
        "attempt_id": key,
        "container_id": cid,
        "daemon_id": attempt["daemon_id"],
    }
    terminal = attempt["terminal"]
    if terminal is not None:
        # Idempotent staging rechecks the stored bytes and the original receipt.
        if not isinstance(terminal, dict):
            raise ValueError("invalid terminal receipt")
        attempts.stage(db, key, terminal, _artifact(attempt, terminal))

    state = _inspect(backend, identity)
    if (
        state is not None
        and state.get("status") == "running"
        and terminal is None
        and _ended(attempts.fetch(db, key), timed_out)
    ):
        # Also after a failed stop, or one that a lost controller never sent.
        backend.stop(key, cid)
        state = _inspect(backend, identity)

    if state is not None:
        code = state.get("exit_code")
        if (
            state.get("status") != "exited"
            or type(code) is not int
            or not 0 <= code <= 255
        ):
            raise ValueError("unverified exit")
        if terminal is None:
            now = attempts.fetch(db, key)
            possible = {
                _outcome(now, timed_out, code, trust) for trust in (True, False)
            }
            # Ask only if the answer matters, because a failed question means HOLD.
            trusted = len(possible) > 1 and _trusted(backend)

            def receipt(latest: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
                outcome = _outcome(latest, timed_out, code, trusted)
                observed = {**identity, "exit_code": code, "outcome": outcome}
                return observed, _artifact(latest, observed)

            terminal = attempts.conclude(db, key, receipt)
        elif terminal["exit_code"] != code:
            raise ValueError("exit changed after staging")

        _daemon(backend, identity["daemon_id"])
        backend.remove(key, cid)
        if _inspect(backend, identity) is not None:
            raise RuntimeError("removal unconfirmed")
    elif terminal is None:
        raise ValueError("absent without terminal evidence")

    attempts.release(db, key, {**identity, "absent": True})


def finish(
    db: Database, backend: Backend, attempt_id: str, *, timed_out: bool = False
) -> dict[str, Any]:
    """Observe and clean up a bound attempt while the caller owns its lock."""
    if timed_out:
        # Store this before the stop, which can fail or outlive this process.
        attempts.hold(db, attempt_id, _TIMEOUT_HOLD)
    while True:
        attempt = attempts.fetch(db, attempt_id)
        if attempt["phase"] == "RELEASED":
            return attempt
        try:
            _close(db, backend, attempt, timed_out)
        except (OSError, RuntimeError, ValueError):
            # Backend exception text can include local data. Keep a stable cause only.
            attempts.hold(db, attempt_id, "terminal or cleanup unconfirmed")
        latest = attempts.fetch(db, attempt_id)
        if latest["cancel_requested"] == attempt["cancel_requested"]:
            return latest
        # Whoever cancelled meanwhile left the rest to this owner. A cancelled
        # attempt can need less evidence, so check once more.


def _dispatch(
    db: Database,
    backend: Backend,
    cfg: Config,
    key: str,
    daemon_id: str,
    payload: bytes,
) -> bool:
    """Return whether the one permitted start exceeded its time budget."""
    attempts.starting(db, key)
    _daemon(backend, daemon_id)
    cid = backend.create(key, cfg.limits())
    attempts.bind(db, key, cid)
    _daemon(backend, daemon_id)
    attempts.running(db, key)
    try:
        backend.start(cid, payload, cfg.timeout_s)
    except TimeoutError:
        return True
    return False


def _run_reserved(
    db: Database,
    backend: Backend,
    cfg: Config,
    key: str,
    daemon_id: str,
    payload: bytes,
) -> dict[str, Any]:
    """Drive a newly reserved attempt once, retaining any uncertain dispatch."""
    try:
        with exclusive(db.home, key):
            try:
                timed_out = _dispatch(db, backend, cfg, key, daemon_id, payload)
            except (OSError, RuntimeError, ValueError):
                attempts.hold(db, key, _LAUNCH_HOLD)
                return attempts.fetch(db, key)
            return finish(db, backend, key, timed_out=timed_out)
    except (OSError, ValueError):
        attempts.hold(db, key, "dispatch lock unavailable")
        return attempts.fetch(db, key)


def submit(
    db: Database,
    backend: Backend,
    cfg: Config,
    task_id: str,
    resource_id: str,
    payload: bytes,
    *,
    operation_id: str | None = None,
    register_worker: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """Admit one immutable input. A failed launch is never retried.

    Pass (node_id, worker_id) to register the slot during admission after
    preflight. Existing workers retain their health and heartbeat.
    """
    preflight = getattr(backend, "preflight", None)
    if preflight is not None:
        preflight()
    daemon_id = backend.daemon_id
    key = attempts.reserve(
        db,
        task_id,
        resource_id,
        revision(payload),
        IMAGE,
        cfg.limits(),
        daemon_id,
        ttl_s=cfg.heartbeat_ttl_s,
        register_worker=register_worker,
        **({"operation_id": operation_id} if operation_id is not None else {}),
    )
    return _run_reserved(db, backend, cfg, key, daemon_id, payload)
