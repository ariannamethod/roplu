"""Fixed paired-host operations on an authenticated channel. No network listener."""

import base64
import json
import re
import sqlite3
import sys
from pathlib import Path

from roplu.evidence import artifacts, records
from roplu.execution import attempts, recovery, runner, withdrawal, workload
from roplu.workers import peers, registry
from roplu.execution.backend import Backend
from roplu.state.config import Config
from roplu.state.db import Database, is_drained
from roplu.execution.docker import Docker
from roplu.state.documents import _object
from roplu.state.locking import exclusive

_SLOT = "test-1"


def _id(value: str) -> bool:
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{32}", value))


def _payload(home: Path, revision: str) -> bytes:
    sample = workload.demo()
    if workload.revision(sample) == revision:
        return sample
    approved = workload.snapshot(home / "approved" / revision[7:])
    if workload.revision(approved) != revision:
        raise ValueError("unexpected workload digest")
    return approved


def _job(db: Database, engine: Backend, action: str, job: dict) -> dict:
    if not isinstance(job, dict) or set(job) != {"id", "task", "revision"}:
        raise ValueError("invalid job")
    key = job["id"]
    registry._validate_id(job["task"])
    if not _id(key) or not re.fullmatch(r"sha256:[0-9a-f]{64}", job["revision"]):
        raise ValueError("invalid job identity")
    try:
        current = attempts.fetch(db, key)
    except KeyError:
        if action == "recover":
            # Serialized with dispatch, so delayed messages can never start this ID.
            with db.write() as conn:
                peers._put(conn, "fenced:" + key, job)
            return {"absent": True, "fenced_id": key}
        with db.read() as conn:
            if conn.execute(
                "SELECT 1 FROM settings WHERE key=?", ("fenced:" + key,)
            ).fetchone():
                raise ValueError("dispatch was fenced")
        payload = _payload(db.home, job["revision"])
        current = runner.submit(
            db,
            engine,
            Config(db.home, timeout_s=120, heartbeat_ttl_s=600),
            job["task"],
            _SLOT,
            payload,
            operation_id=key,
        )
    if (
        current["task_id"] != job["task"]
        or current["input_revision"] != job["revision"]
        or current["daemon_id"] != engine.daemon_id
    ):
        raise ValueError("different job")
    if action == "recover" and current["phase"] != "RELEASED":
        if current["phase"] == "RESERVED":
            # The channel lock excludes dispatch. Recheck the absence of STARTING
            # under the attempt lock before issuing a cancellation receipt.
            withdrawal.withdraw(db, key)
        else:
            recovery.reconcile(db, engine, key)
    result = {"record": records.attempt_record(db, key)}
    if result["record"]["artifact"] is not None:
        return {
            **result,
            "artifact_b64": base64.b64encode(artifacts.read_bytes(db, key)).decode(
                "ascii"
            ),
        }
    return result


def respond(db: Database, engine: Backend, request: dict) -> dict:
    """One serialized operation per paired state directory. Includes restart recovery."""
    action = request["action"]
    keys = {"schema", "id", "binding", "action", "nonce", "sequence"}
    if action in ("run", "recover"):
        keys.add("job")
    if (
        set(request) != keys
        or request["schema"] != peers.SCHEMA
        or type(request["sequence"]) is not int
        or not 1 <= request["sequence"] < 2**63
        or not _id(request["nonce"])
        or not _id(request["binding"])
        or action
        not in ("enroll", "heartbeat", "drain", "resume", "revoke", "run", "recover")
    ):
        raise ValueError("invalid operation")
    name = request["id"]
    registry._validate_id(name)
    identity = {"name": name, "binding": request["binding"], "daemon": engine.daemon_id}
    channel = db.home / "channel"
    channel.mkdir(mode=0o700, exist_ok=True)
    if channel.is_symlink():
        raise ValueError("invalid channel path")
    with exclusive(channel, "0" * 32):
        if action in ("enroll", "heartbeat", "resume", "run"):
            probe = getattr(engine, "preflight", None)
            if probe:
                probe()
        with db.write() as conn:
            try:
                registered = peers._get(conn, "controller")
            except KeyError:
                if (
                    action != "enroll"
                    or conn.execute("SELECT 1 FROM workers LIMIT 1").fetchone()
                ):
                    raise ValueError("new worker requires enrollment")
                registry.register_in(conn, name, "peer", _SLOT)
                registered = {**identity, "revoked": False}
                peers._put(conn, "controller", registered)
            if any(registered[k] != v for k, v in identity.items()):
                raise ValueError("mismatched controller or engine")
            if request["sequence"] <= registered.get("sequence", 0):
                raise ValueError("outdated operation")
            registered["sequence"] = request["sequence"]
            if registered["revoked"] and action != "revoke":
                raise ValueError("revoked")
            if action == "revoke":
                if conn.execute(
                    "SELECT 1 FROM attempts WHERE phase<>'RELEASED'"
                ).fetchone():
                    raise ValueError("active work remains")
                registered["revoked"] = True
            peers._put(conn, "controller", registered)
            if action in ("resume", "drain", "revoke"):
                conn.execute(
                    "UPDATE workers SET draining=? WHERE id='peer'",
                    (int(action != "resume"),),
                )
        if action in ("enroll", "heartbeat", "resume", "run"):
            registry.heartbeat(db, "peer")
        extra = _job(db, engine, action, request["job"]) if "job" in request else {}
        with db.read() as conn:
            draining = is_drained(conn) or bool(
                conn.execute("SELECT draining FROM workers WHERE id='peer'").fetchone()[
                    0
                ]
            )
            free = not conn.execute(
                "SELECT 1 FROM attempts WHERE phase<>'RELEASED'"
            ).fetchone()
        return {
            **{k: v for k, v in request.items() if k != "job"},
            "daemon": engine.daemon_id,
            "draining": draining,
            "free": free,
            "revoked": action == "revoke",
            **extra,
        }


def serve(home: Path) -> None:
    """Exchange one line at a time with a trusted launcher."""
    db = Database(home)
    while line := sys.stdin.buffer.readline(peers.MAX_MESSAGE + 1):
        if len(line) > peers.MAX_MESSAGE or not line.endswith(b"\n"):
            raise ValueError("oversized frame")
        try:
            request = json.loads(line.decode(), object_pairs_hook=_object)
            response = respond(db, Docker(), request)
        except (
            ValueError,
            KeyError,
            RuntimeError,
            OSError,
            TypeError,
            RecursionError,
            sqlite3.Error,
        ):
            response = {"error": "Worker did not confirm this request."}
        data = records.canonical(response)
        sys.stdout.buffer.write(data + b"\n")
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    serve(Path.home() / ".local/share/roplu-peer")
