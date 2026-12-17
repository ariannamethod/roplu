"""Controller for paired, operator-owned machines over trusted stdio."""

import argparse
import base64
import hashlib
import json
import re
import sqlite3
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

from roplu.workers import health, registry
from roplu import platforms
from roplu.evidence import records
from roplu.execution import workload
from roplu.state.config import IMAGE
from roplu.state.db import Database, is_drained, utcnow
from roplu.state.documents import _object

Transport = Callable[[dict], dict]
SCHEMA = "roplu.peer.v1"
MAX_MESSAGE = 1 << 20


class PeerError(ValueError):
    """Only fixed operator messages may be raised here."""


def _get(conn: sqlite3.Connection, key: str) -> dict:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if not row:
        raise KeyError(key)
    return json.loads(row[0])


def _put(conn: sqlite3.Connection, key: str, data: dict) -> None:
    conn.execute(
        "INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, records.canonical(data).decode()),
    )


def rows(conn: sqlite3.Connection, now: str, ttl_s: int, drained: bool) -> list[dict]:
    peers = []
    counts: dict[str, list[int]] = {}
    for (value,) in conn.execute(
        "SELECT value FROM settings WHERE key GLOB 'dispatch:*'"
    ):
        job = json.loads(value)
        pair = counts.setdefault(job["peer"], [0, 0])
        pair[0] += 1
        if job["phase"] not in ("RELEASED", "NOT_STARTED"):
            pair[1] += 1
    for (value,) in conn.execute(
        "SELECT value FROM settings WHERE key GLOB 'peer:*' ORDER BY key"
    ):
        peer = json.loads(value)
        seen = peer.get("last_seen")
        status = health.evaluate(seen, "OK", now=now, ttl_s=ttl_s)
        if peer.get("revoked"):
            status = "REVOKED"
        elif peer.get("draining") and status == "OK":
            status = "DRAINED"
        total, pending = counts.get(peer["id"], [0, 0])
        peers.append(
            {
                "id": peer["id"],
                "platform": peer["platform"],
                "health": status,
                "last_seen": seen,
                "attempts": total,
                "pending": pending,
                "eligible": int(
                    status == "OK"
                    and not pending
                    and not drained
                    and peer.get("free") is True
                ),
            }
        )
    return peers


def _ssh_target(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}@)?[A-Za-z0-9][A-Za-z0-9.-]{0,252}", value
    ):
        raise PeerError("Expected one reviewed SSH destination or host alias.")
    return value


def ssh(destination: str, request: dict) -> dict:
    """The remote command is constant. All protocol data goes through stdin."""
    argv = [
        "ssh",
        "-T",
        "-oBatchMode=yes",
        "-oStrictHostKeyChecking=yes",
        "-oForwardAgent=no",
        "-oClearAllForwardings=yes",
        "-oConnectTimeout=8",
        "--",
        _ssh_target(destination),
        'exec "$HOME/.local/roplu/current/bin/python" -I -B -m roplu.link_worker',
    ]
    proc = subprocess.run(
        argv,
        input=records.canonical(request) + b"\n",
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=240,
        check=False,
    )
    if proc.returncode or len(proc.stdout) > MAX_MESSAGE:
        raise RuntimeError("no confirmed response")
    result = json.loads(proc.stdout.decode(), object_pairs_hook=_object)
    if not isinstance(result, dict):
        raise ValueError("invalid reply")
    return result


def _verify(job: dict, reply: dict, peer: dict) -> dict:
    if (
        reply.get("absent") is True
        and reply.get("fenced_id") == job["id"]
        and job["phase"] == "PENDING"
    ):
        return {**job, "phase": "NOT_STARTED", "outcome": None}
    record = reply["record"]
    if not records.verify_record(record):
        raise ValueError("invalid record")
    a = record["attempt"]
    if (
        a["id"] != job["id"]
        or a["task_id"] != job["task"]
        or a["input_revision"] != job["revision"]
        or a["daemon_id"] != peer["daemon"]
        or a["node_id"] != peer["id"]
        or a["worker_id"] != "peer"
        or a["resource_id"] != "test-1"
        or a["image"] != IMAGE
    ):
        raise ValueError("unrelated record")
    if a["phase"] == "RELEASED" and (
        record["release"]["released"] is not True
        or record["artifact"]["verified"] is not True
    ):
        raise ValueError("incomplete release")
    verified = {}
    if record["artifact"] is not None:
        meta = record["artifact"]
        raw = base64.b64decode(reply["artifact_b64"], validate=True)
        if (
            meta["verified"] is not True
            or len(raw) != meta["size"]
            or "sha256:" + hashlib.sha256(raw).hexdigest() != meta["digest"]
        ):
            raise ValueError("remote artifact differs")
        verified["artifact_b64"] = reply["artifact_b64"]
    return {
        **job,
        "phase": a["phase"],
        "outcome": a["outcome"],
        "record": record,
        **verified,
    }


def exchange(
    db: Database,
    name: str,
    action: str,
    *,
    ttl_s: int = 120,
    platform: str | None = None,
    destination: str | None = None,
    task: str | None = None,
    operation: str | None = None,
    transport: Transport | None = None,
    revision: str | None = None,
) -> dict:
    """Stage before sending. A missing acknowledgement requires observation."""
    registry._validate_id(name)
    if action not in (
        "enroll",
        "heartbeat",
        "drain",
        "resume",
        "revoke",
        "run",
        "recover",
    ):
        raise ValueError("unknown action")
    key = "peer:" + name
    job: dict | None = None
    with db.write() as conn:
        if action == "enroll":
            if platform not in platforms.HOSTS or not destination:
                raise ValueError("unsupported host")
            _ssh_target(destination)
            try:
                peer = _get(conn, key)
            except KeyError:
                peer = {
                    "id": name,
                    "platform": platform,
                    "destination": destination,
                    "binding": uuid4().hex,
                }
            if (
                peer["platform"] != platform
                or peer["destination"] != destination
                or peer.get("revoked")
            ):
                raise PeerError("Existing enrollment differs or was revoked.")
        else:
            peer = _get(conn, key)
        if peer.get("revoked"):
            raise PeerError("Peer has been revoked.")
        if not peer.get("daemon") and action != "enroll":
            raise PeerError("Retry enrollment with the same destination first.")
        if peer.get("revoking") and action != "revoke":
            raise PeerError("Revocation pending. Retry revoke.")
        if action == "run":
            if not isinstance(task, str):
                raise ValueError("missing task")
            registry._validate_id(task)
            if is_drained(conn):
                raise PeerError("Global drain is active.")
            view = next(
                p for p in rows(conn, utcnow(), ttl_s, False) if p["id"] == name
            )
            if not view["eligible"]:
                raise PeerError(
                    "Peer unavailable. Inspect pending work and refresh heartbeat."
                )
            revision = revision or workload.revision(workload.demo())
            if not re.fullmatch("sha256:[0-9a-f]{64}", revision):
                raise ValueError("invalid input revision")
            for (value,) in conn.execute(
                "SELECT value FROM settings WHERE key GLOB 'dispatch:*'"
            ):
                old = json.loads(value)
                if old["task"] == task and old["phase"] != "NOT_STARTED":
                    raise PeerError(
                        "Task already submitted. Inspect its original dispatch."
                    )
            operation = uuid4().hex
            job = {
                "id": operation,
                "peer": name,
                "task": task,
                "revision": revision,
                "phase": "PENDING",
                "outcome": None,
                "created_at": utcnow(),
            }
            _put(conn, "dispatch:" + operation, job)
        elif action == "recover":
            if not operation or not re.fullmatch("[a-f0-9]{32}", operation):
                raise ValueError("invalid ID")
            job = _get(conn, "dispatch:" + operation)
            if job["peer"] != name:
                raise ValueError("wrong peer")
            if job["phase"] in ("RELEASED", "NOT_STARTED"):
                return checked_receipt(conn, operation)
        elif action == "revoke":
            if any(
                p["pending"]
                for p in rows(conn, utcnow(), ttl_s, False)
                if p["id"] == name
            ):
                raise PeerError("Recover all peer attempts before revocation.")
            peer["revoking"] = True
        nonce = uuid4().hex
        peer.update(
            nonce=nonce,
            sequence=peer.get("sequence", 0) + 1,
            free=False,
            last_seen=None,
        )
        _put(conn, key, peer)
    request = {
        "schema": SCHEMA,
        "binding": peer["binding"],
        "id": name,
        "nonce": nonce,
        "sequence": peer["sequence"],
        "action": action,
    }
    if job:
        request["job"] = {k: job[k] for k in ("id", "task", "revision")}
    try:
        reply = transport(request) if transport else ssh(peer["destination"], request)
        if (
            not isinstance(reply, dict)
            or any(
                reply[k] != request[k]
                for k in ("schema", "binding", "id", "nonce", "action", "sequence")
            )
            or type(reply["sequence"]) is not int
            or not isinstance(reply["daemon"], str)
            or not reply["daemon"]
            or peer.get("daemon", reply["daemon"]) != reply["daemon"]
            or any(type(reply[k]) is not bool for k in ("draining", "free", "revoked"))
            or reply["revoked"] != (action == "revoke")
            or (action == "drain" and not reply["draining"])
            or (action == "resume" and reply["draining"])
        ):
            raise ValueError("invalid observation")
        peer.update({k: reply[k] for k in ("daemon", "draining", "free", "revoked")})
        # Recovery verifies a receipt even when the runtime is unavailable.
        # Never grant new work on the strength of an old receipt.
        peer.update(last_seen=None if action == "recover" else utcnow())
        if job:
            job = _verify(job, reply, peer)
        with db.write() as conn:
            if _get(conn, key)["nonce"] != nonce:
                raise ValueError("newer observation")
            _put(conn, key, peer)
            if job:
                _put(conn, "dispatch:" + job["id"], job)
            current = next(
                p
                for p in rows(conn, utcnow(), ttl_s, is_drained(conn))
                if p["id"] == name
            )
            return job or current
    except (
        KeyError,
        ValueError,
        OSError,
        RuntimeError,
        TypeError,
        AttributeError,
        RecursionError,
        subprocess.SubprocessError,
    ):
        if action == "enroll":
            raise PeerError(
                "Reply unconfirmed. Retry enrollment with the same destination."
            ) from None
        if action not in ("recover", "run"):
            raise PeerError(
                f"Reply unconfirmed. Retry peer {action} for the same host."
            ) from None
        raise PeerError(
            "Reply unconfirmed. Inspect peer history and recover the original ID before retrying."
        ) from None


def history(conn: sqlite3.Connection) -> list[dict]:
    """All unresolved jobs remain discoverable, irrespective of other workers."""
    result = []
    closed = 0
    for (value,) in conn.execute(
        "SELECT value FROM settings WHERE key GLOB 'dispatch:*' ORDER BY rowid DESC"
    ):
        job = json.loads(value)
        if job["phase"] in ("RELEASED", "NOT_STARTED"):
            closed += 1
            if closed > 100:
                continue
        result.append(
            {
                k: job[k]
                for k in (
                    "id",
                    "peer",
                    "task",
                    "revision",
                    "created_at",
                    "phase",
                    "outcome",
                )
            }
        )
    return result


def checked_receipt(conn: sqlite3.Connection, operation: str) -> dict:
    job = _get(conn, "dispatch:" + operation)
    if job["id"] != operation:
        raise PeerError("Stored operation ID differs.")
    if job["phase"] not in ("PENDING", "NOT_STARTED"):
        peer = _get(conn, "peer:" + job["peer"])
        try:
            if _verify(job, job, peer) != job:
                raise ValueError
        except (ValueError, AttributeError, KeyError, TypeError, RecursionError):
            raise PeerError("Stored receipt failed verification.") from None
    return job


def parser(commands: Any) -> None:
    group = commands.add_parser(
        "peer", help="pair an existing Docker host over authenticated SSH"
    )
    actions = group.add_subparsers(dest="action", required=True)
    actions.add_parser("list")
    actions.add_parser("history")
    show = actions.add_parser("receipt")
    show.add_argument("operation")
    for name in ("enroll", "heartbeat", "drain", "resume", "revoke", "run", "recover"):
        sub = actions.add_parser(name)
        sub.add_argument("name")
        if name == "enroll":
            sub.add_argument("--platform", choices=platforms.HOSTS, required=True)
            sub.add_argument("--ssh", required=True)
        if name == "run":
            sub.add_argument("--task", required=True)
            sub.add_argument("--workload", type=Path)
        if name == "recover":
            sub.add_argument("operation")


def command(db: Database, args: argparse.Namespace, ttl_s: int) -> dict:
    with db.read() as conn:
        if args.action == "list":
            return {"peers": rows(conn, utcnow(), ttl_s, is_drained(conn))}
        if args.action == "receipt":
            return checked_receipt(conn, args.operation)
        if args.action == "history":
            return {"dispatches": history(conn)}
    revision = None
    if getattr(args, "workload", None):
        revision = workload.revision(workload.snapshot(args.workload))
    return exchange(
        db,
        args.name,
        args.action,
        ttl_s=ttl_s,
        revision=revision,
        platform=getattr(args, "platform", None),
        destination=getattr(args, "ssh", None),
        task=getattr(args, "task", None),
        operation=getattr(args, "operation", None),
    )
