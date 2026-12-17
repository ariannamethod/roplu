"""Offline task and report mapping for Bernstein 3.20.0, 4.0.0 and 4.0.4.

A match checks report consistency only. The caller independently verifies
lineage, authenticates the receipt and controls task acceptance.
"""

import json
from hashlib import sha256

from roplu.evidence.artifact_uri import is_canonical_artifact_key
from roplu.evidence.records import canonical, verify_record
from roplu.workers.registry import _validate_id

_VERSION = "3.20.0"
REPORT_VERSIONS = (_VERSION, "4.0.0", "4.0.4")
_MAX_BYTES = 1 << 20  # Default Bernstein evidence blob limit.


def task_id(task: dict, *, version: str = _VERSION) -> str:
    """Read a Task.to_dict() snapshot without translating legacy aliases."""
    if version not in REPORT_VERSIONS:
        raise ValueError("unsupported Bernstein version")
    if not isinstance(task, dict) or task.get("status") != "in_progress":
        raise ValueError("expected an in_progress Bernstein task")
    if "taskId" in task or "task_id" in task:
        raise ValueError("ambiguous task identifier")
    identifier = task.get("id")
    if not isinstance(identifier, str):
        raise ValueError("missing task id")
    _validate_id(identifier)
    return identifier


def _decision(attempt: dict) -> str:
    if attempt["phase"] != "RELEASED":
        return "hold"
    if attempt["outcome"] == "SUCCEEDED":
        return "completed"
    if attempt["outcome"] == "UNKNOWN":
        return "unknown"
    return "failed"


def _envelope(record: dict) -> dict:
    if not verify_record(record):
        raise ValueError("invalid execution record")
    attempt = record["attempt"]
    key = "execution-" + attempt["id"]
    if not is_canonical_artifact_key(key):
        raise ValueError("invalid report key")
    content = {"type": "report", "body": canonical(record).decode("utf-8")}
    payload = canonical(content)
    if len(payload) > _MAX_BYTES:
        raise ValueError("report exceeds the evidence blob limit")
    return {
        "schema": "roplu.bernstein.report.v1",
        "attempt_id": attempt["id"],
        "task_id": attempt["task_id"],
        "key": key,
        "content": content,
        "size": len(payload),
        "content_hash": "sha256:" + sha256(payload).hexdigest(),
        "decision": _decision(attempt),
    }


def report(task: dict, record: dict, *, version: str = _VERSION) -> dict:
    """Bind an execution export to a task without dispatching or changing it."""
    identifier = task_id(task, version=version)
    envelope = _envelope(record)
    if envelope["task_id"] != identifier:
        raise ValueError("execution belongs to a different task")
    return envelope


def verify_receipt(envelope: dict, receipt: dict, *, attempt_id: str) -> bool:
    """Match the report fields of a receipt to an independently known attempt.

    The receipt's version is a per-key revision. Journal and spine metadata
    remain outside this check.
    """
    if not isinstance(envelope, dict) or not isinstance(receipt, dict):
        return False
    revision = receipt.get("version")
    content = envelope.get("content")
    if (
        type(revision) is not int
        or revision < 1
        or type(receipt.get("size")) is not int
        or type(envelope.get("size")) is not int
        or not isinstance(attempt_id, str)
        or attempt_id != envelope.get("attempt_id")
        or not isinstance(content, dict)
    ):
        return False
    body = content.get("body")
    if not isinstance(body, str) or len(body) > _MAX_BYTES:
        return False
    try:
        # Exact reserialization rejects noncanonical JSON and duplicate keys.
        expected = _envelope(json.loads(body))
    except (ValueError, TypeError, OverflowError, RecursionError):
        return False
    return (
        envelope == expected
        and receipt.get("artifact_type") == "report"
        and all(
            receipt.get(field) == expected[field]
            for field in ("task_id", "key", "size", "content_hash")
        )
    )


class ReportExporter:
    """Encode the canonical report payload via the Roplu v1 exporter API."""

    name = "bernstein-report"
    api_version = 1

    def __init__(self, task: dict, *, version: str) -> None:
        self._id = task_id(task, version=version)
        self._version = version

    def encode(self, record: dict) -> bytes:
        task = {"id": self._id, "status": "in_progress"}
        return canonical(report(task, record, version=self._version)["content"])


def matches_snapshot(
    envelope: dict,
    receipt: dict,
    *,
    task_id: str,
    attempt_id: str,
    latest: dict,
    verdicts: list,
    artifact: bytes,
) -> bool:
    """Match an independently read Bernstein head, verified history and artifact.

    Pass real verify_run_artifacts results for this task. A match is only
    about bytes at an observed head. Journal identity and approval are separate.
    """
    if not verify_receipt(envelope, receipt, attempt_id=attempt_id):
        return False
    if (
        not isinstance(latest, dict)
        or receipt["task_id"] != task_id
        or type(receipt.get("journal_index")) is not int
        or receipt["journal_index"] < 0
        or not isinstance(artifact, bytes)
        or not isinstance(verdicts, list)
    ):
        return False
    try:
        if canonical(receipt) != canonical(latest):
            return False
    except (ValueError, TypeError, RecursionError):
        return False
    meta = json.loads(envelope["content"]["body"])["artifact"]
    if (
        not isinstance(meta, dict)
        or meta.get("verified") is not True
        or len(artifact) != meta.get("size")
        or "sha256:" + sha256(artifact).hexdigest() != meta.get("digest")
    ):
        return False
    count = 0
    previous_index = -1
    for row in verdicts:
        if getattr(row, "task_id", None) != task_id:
            return False
        if getattr(row, "key", None) != receipt["key"]:
            continue
        revision = getattr(row, "version", None)
        index = getattr(row, "journal_index", None)
        if (
            getattr(row, "ok", None) is not True
            or type(revision) is not int
            or revision != count + 1
            or type(index) is not int
            or index <= previous_index
        ):
            return False
        if revision == receipt["version"] and (
            index != receipt["journal_index"]
            or getattr(row, "content_hash", None) != receipt["content_hash"]
        ):
            return False
        count += 1
        previous_index = index
    return count == receipt["version"]
