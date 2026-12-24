"""Portable snapshots of local observations. A digest provides no authentication."""

import hashlib
import json
import re
import sqlite3
from datetime import datetime

from roplu.evidence import artifacts
from roplu.execution import attempts
from roplu.state.config import IMAGE, validate_limits
from roplu.state.db import Database
from roplu.workers.registry import _validate_id

_SCHEMA = "roplu.execution.v1"
_ATTEMPT_FIELDS = frozenset(
    "id task_id resource_id worker_id node_id phase outcome created_at updated_at "
    "input_revision image limits daemon_id container_id exit_code cancel_requested "
    "reason terminal artifact_digest cleanup released_at".split()
)
_REASONS = {
    "RESERVED": "Awaiting dispatch",
    "STARTING": "Dispatch in progress",
    "RUNNING": "Awaiting terminal evidence",
    "VERIFYING": "Awaiting verified cleanup",
    "RELEASED": "Terminal evidence, artifact and cleanup verified at release",
}


def canonical(body: dict) -> bytes:
    """Encode the supplied object verbatim, including any digest field."""
    return json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _digest(body: dict) -> str:
    return "sha256:" + hashlib.sha256(canonical(body)).hexdigest()


def _withdrawal_receipt(attempt: dict) -> dict:
    cid = attempt["container_id"]
    return {
        "attempt_id": attempt["id"],
        "daemon_id": attempt["daemon_id"],
        "container_id": cid,
        "outcome": "CANCELLED",
        "non_execution": "NOT_DISPATCHED" if cid is None else "NEVER_STARTED",
    }


def _withdrawal_artifact(attempt: dict) -> bytes:
    """Bind the non-execution receipt to the reserved work and its local slot."""
    fields = (
        "task_id",
        "resource_id",
        "worker_id",
        "node_id",
        "created_at",
        "input_revision",
        "image",
        "limits",
    )
    return canonical({k: attempt[k] for k in fields} | _withdrawal_receipt(attempt))


def _release(attempt: dict) -> dict:
    phase = attempt["phase"]
    reason = attempt["reason"] if phase == "HOLD" else _REASONS[phase]
    terminal = attempt["terminal"]
    if (
        phase == "RELEASED"
        and isinstance(terminal, dict)
        and "non_execution" in terminal
    ):
        reason = (
            "Reservation withdrawn before dispatch"
            if attempt["container_id"] is None
            else "Container never started and removal verified"
        )
    return {"released": phase == "RELEASED", "reason": reason}


def read_record(conn: sqlite3.Connection, attempt_id: str) -> dict:
    """Use the caller's snapshot for identity, history and artifact checks."""
    attempt = attempts._read(conn, attempt_id)
    binding = conn.execute(
        """SELECT r.worker_id, w.node_id FROM resources r
           JOIN workers w ON w.id = r.worker_id WHERE r.id = ?""",
        (attempt["resource_id"],),
    ).fetchone()
    if binding is None:
        raise ValueError("missing resource binding")
    attempt.update(binding)
    rows = conn.execute(
        """SELECT seq, kind, at, detail FROM events
           WHERE attempt_id = ? ORDER BY seq""",
        (attempt_id,),
    )
    body = {
        "schema": _SCHEMA,
        "attempt": attempt,
        "events": [dict(row) | {"detail": json.loads(row["detail"])} for row in rows],
        "artifact": artifacts.metadata(conn, attempt),
        "release": _release(attempt),
    }
    return body | {"record_digest": _digest(body)}


def attempt_record(db: Database, attempt_id: str) -> dict:
    with db.read() as conn:
        return read_record(conn, attempt_id)


_TRANSITIONS = {
    "STARTING": ({"RESERVED"}, {"phase"}),
    "BOUND": ({"STARTING", "HOLD"}, {"container_id"}),
    "RUNNING": ({"STARTING"}, {"phase"}),
    "VERIFYING": (
        {"RUNNING", "HOLD"},
        {"phase", "terminal", "exit_code", "outcome", "artifact_digest"},
    ),
    "WITHDRAWN": (
        {"RESERVED", "STARTING", "HOLD"},
        {"phase", "terminal", "outcome", "artifact_digest"},
    ),
    "HOLD": (
        {"RESERVED", "STARTING", "RUNNING", "VERIFYING", "HOLD"},
        {"phase", "reason"},
    ),
    "CANCEL_REQUESTED": (
        {"RESERVED", "STARTING", "RUNNING", "VERIFYING", "HOLD"},
        {"cancel_requested"},
    ),
    "RELEASED": ({"VERIFYING", "HOLD"}, {"phase", "cleanup", "released_at"}),
}


def _history_matches(events: list, attempt: dict) -> bool:
    """Cross-check recorded changes against the exported row, in sequence order."""
    if not isinstance(events, list) or not events:
        return False
    state = dict.fromkeys(
        (
            "container_id",
            "reason",
            "terminal",
            "exit_code",
            "outcome",
            "artifact_digest",
            "cleanup",
            "released_at",
        )
    )
    state.update(phase=None, cancel_requested=0)
    seq = 0
    dispatch: list[str] = []
    for event in events:
        if not isinstance(event, dict) or event.keys() != {
            "seq",
            "kind",
            "at",
            "detail",
        }:
            return False
        if type(event["seq"]) is not int or event["seq"] <= seq:
            return False
        kind, at, detail = event["kind"], event["at"], event["detail"]
        if datetime.fromisoformat(at).tzinfo is None or not isinstance(detail, dict):
            return False
        if not seq:
            if kind != "RESERVED" or detail or at != attempt["created_at"]:
                return False
            state["phase"] = kind
        else:
            if detail["from"] != state["phase"] or state["phase"] == "RELEASED":
                return False
            changes = detail.copy()
            del changes["from"]
            phases, fields = _TRANSITIONS[kind]
            if state["phase"] not in phases or changes.keys() != fields:
                return False
            if kind == "BOUND":
                if dispatch != ["STARTING"] or state["terminal"] is not None:
                    return False
                attempts._container_id(changes["container_id"])
            elif kind == "CANCEL_REQUESTED":
                if (
                    type(changes["cancel_requested"]) is not int
                    or changes["cancel_requested"] != 1
                    or state["cancel_requested"]
                ):
                    return False
            elif kind == "WITHDRAWN":
                expected = ["STARTING", "BOUND"] if state["container_id"] else []
                if (
                    dispatch != expected
                    or not state["cancel_requested"]
                    or changes["phase"] != "VERIFYING"
                    or attempt["terminal"] != _withdrawal_receipt(attempt)
                ):
                    return False
            elif changes["phase"] != kind:
                return False
            if kind == "HOLD" and (
                not isinstance(changes["reason"], str)
                or not changes["reason"].strip()
                or (
                    state["phase"] == "HOLD"
                    and not attempts._overrides(state, changes["reason"])
                )
            ):
                return False
            if state["terminal"] is not None:
                if kind in ("WITHDRAWN", "VERIFYING"):
                    return False
                if state["container_id"] is None and kind != "RELEASED":
                    return False
            if kind == "RUNNING" and state["container_id"] is None:
                return False
            if kind in ("STARTING", "RUNNING") and state["cancel_requested"]:
                return False
            if kind in ("STARTING", "BOUND", "RUNNING"):
                dispatch.append(kind)
            for field in ("terminal", "cleanup"):
                if field in changes:
                    value = attempt[field]
                    encoded = None if value is None else attempts._encode(value)
                    if changes[field] != encoded:
                        return False
                    changes[field] = value
            if kind == "VERIFYING":
                attempts._terminal(attempt, changes["terminal"])
            state.update(changes)
        seq = event["seq"]
    return at == attempt["updated_at"] and canonical(state) == canonical(
        {k: attempt[k] for k in state}
    )


def _evidence_matches(a: dict, artifact: dict | None) -> bool:
    if a["container_id"] is not None:
        attempts._container_id(a["container_id"])
    if a["phase"] == "RELEASED":
        if datetime.fromisoformat(a["released_at"]).tzinfo is None:
            return False
        if a["container_id"] is None:
            if a["cleanup"] is not None:
                return False
        elif (
            a["cleanup"] != {**attempts._identity(a), "absent": True}
            or a["cleanup"]["absent"] is not True
        ):
            return False
    elif a["cleanup"] is not None or a["released_at"] is not None:
        return False
    if a["terminal"] is None:
        return (
            a["phase"] not in ("VERIFYING", "RELEASED")
            and artifact is None
            and a["artifact_digest"] is a["exit_code"] is a["outcome"] is None
        )
    if not (
        a["phase"] in ("VERIFYING", "HOLD", "RELEASED")
        and isinstance(artifact, dict)
        and artifact.keys() == {"digest", "size", "verified"}
        and artifact["verified"] is True
        and type(artifact["size"]) is int
        and artifact["size"] > 0
        and artifact["digest"] == a["artifact_digest"]
        and re.fullmatch("sha256:[0-9a-f]{64}", artifact["digest"]) is not None
    ):
        return False
    if a["terminal"] == _withdrawal_receipt(a):
        body = _withdrawal_artifact(a)
        return (
            (a["container_id"] is not None or a["phase"] == "RELEASED")
            and a["exit_code"] is None
            and a["outcome"] == "CANCELLED"
            and artifact["digest"] == attempts._digest(body)
            and artifact["size"] == len(body)
        )
    attempts._terminal(a, a["terminal"])
    return (
        type(a["exit_code"]) is int
        and a["exit_code"] == a["terminal"]["exit_code"]
        and a["outcome"] == a["terminal"]["outcome"]
    )


def verify_record(record: dict) -> bool:
    """Check consistency of an export. Artifact bytes require a separate check."""
    if not isinstance(record, dict):
        return False
    try:
        body = record.copy()
        digest = body.pop("record_digest")
        if (
            body.keys() != {"schema", "attempt", "events", "release", "artifact"}
            or body["schema"] != _SCHEMA
            or digest != _digest(body)
        ):
            return False
        a = body["attempt"]
        for field in ("task_id", "resource_id", "worker_id", "node_id"):
            _validate_id(a[field])
        validate_limits(a["limits"])
        return (
            isinstance(a, dict)
            and a.keys() == _ATTEMPT_FIELDS
            and bool(re.fullmatch("[0-9a-f]{32}", a["id"]))
            and bool(
                re.fullmatch(
                    "(?:[0-9a-f]{40}|(?:sha256:)?[0-9a-f]{64})", a["input_revision"]
                )
            )
            and a["image"] == IMAGE
            and isinstance(a["daemon_id"], str)
            and bool(a["daemon_id"].strip())
            and a["daemon_id"].isprintable()
            and (a["reason"] is None or isinstance(a["reason"], str))
            and type(a["cancel_requested"]) is int
            and body["release"] == _release(a)
            and body["release"]["released"] is (a["phase"] == "RELEASED")
            and isinstance(body["release"]["reason"], str)
            and bool(body["release"]["reason"].strip())
            and _history_matches(body["events"], a)
            and _evidence_matches(a, body["artifact"])
        )
    except (KeyError, ValueError, TypeError, RecursionError, OverflowError):
        return False
