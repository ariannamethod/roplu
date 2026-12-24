"""Dispatch once, then close attempts only from independent engine observations."""

import json
from typing import Any

from roplu.execution import attempts
from roplu.execution.backend import Backend
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.state.locking import exclusive
from roplu.execution.workload import revision

_LAUNCH_HOLD = "dispatch unconfirmed"
# What an exit code means once the worker's own line confirms it. The worker
# exits 2 when its test run was killed and 124 at its own deadline.
_WORKER_OUTCOMES = {0: "SUCCEEDED", 1: "FAILED", 2: "FAILED", 124: "TIMEOUT"}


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


def _confirmed(backend: Backend, attempt: dict[str, Any], code: int) -> bool:
    """Find the line that the worker writes after its test run and before it exits.

    An exit code can also come from a signal or from the engine. The line binds it
    to this attempt and its complete input, even if the attached client was lost.
    """
    read_log = getattr(backend, "read_log", None)
    if not callable(read_log):
        return False
    log = read_log(attempt["container_id"])
    if not isinstance(log, bytes):
        raise ValueError("unverified log")
    line = json.dumps(
        {
            "roplu": 1,
            "attempt": attempt["id"],
            "input": attempt["input_revision"],
            "exit": code,
        },
        separators=(",", ":"),
    )
    # Whatever follows the last newline is a line that was cut short.
    return line.encode() in log.split(b"\n")[:-1]


def _decided(attempt: dict[str, Any]) -> str | None:
    """Return the outcome that nothing in the container can change any more."""
    if attempt["cancel_requested"]:
        return "CANCELLED"
    return "TIMEOUT" if attempt["reason"] == attempts.TIMEOUT_HOLD else None


def _needs_line(attempt: dict[str, Any], code: int) -> bool:
    return code in _WORKER_OUTCOMES and _decided(attempt) is None


def _outcome(attempt: dict[str, Any], code: int, confirmed: bool) -> str:
    result = _WORKER_OUTCOMES.get(code, "UNKNOWN") if confirmed else "UNKNOWN"
    return _decided(attempt) or result


def _close(db: Database, backend: Backend, attempt: dict[str, Any]) -> None:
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
        and _decided(attempts.fetch(db, key))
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
            confirmed = False
            if _needs_line(attempts.fetch(db, key), code):
                try:
                    confirmed = _confirmed(backend, attempt, code)
                except (OSError, RuntimeError, ValueError):
                    # Hold for the log only while the line could still decide.
                    if _needs_line(attempts.fetch(db, key), code):
                        raise
                _daemon(backend, identity["daemon_id"])

            def receipt(latest: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
                outcome = _outcome(latest, code, confirmed)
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
        attempts.hold(db, attempt_id, attempts.TIMEOUT_HOLD)
    attempt = attempts.fetch(db, attempt_id)
    if attempt["phase"] == "RELEASED":
        return attempt
    try:
        _close(db, backend, attempt)
    except (OSError, RuntimeError, ValueError):
        # Backend exception text can include local data. Keep a stable cause only.
        attempts.hold(db, attempt_id, "terminal or cleanup unconfirmed")
    return attempts.fetch(db, attempt_id)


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
