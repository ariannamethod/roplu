"""Link evidence to a reviewed Yople view of a trusted Org Kit plan, offline."""

import json
import re
from hashlib import sha256
from pathlib import Path

from roplu.integrations import bernstein
from roplu.state.documents import load_object
from roplu.evidence.records import canonical

_FIELDS = ("id", "role", "depends_on", "timeout_seconds", "approval_gates")


def _matches_hash(document: dict, name: str) -> bool:
    body = {k: v for k, v in document.items() if k != name}
    raw = json.dumps(
        body, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return sha256(raw.encode("ascii")).hexdigest() == document.get(name)


def _projection(rows: list) -> bytes:
    return canonical({"stages": [{key: row[key] for key in _FIELDS} for row in rows]})


def prepare_assignment(
    reference: Path,
    *,
    expected_sha256: str,
    plan: dict,
    stage_id: str,
    accepted: set[str],
    task: dict,
    input_revision: str,
    version: str,
) -> dict:
    """Pin the stage, task, plan and test input before submitting the workload."""
    if version != "4.0.0":
        raise ValueError("workflow link requires the tested Bernstein 4.0.0 projection")
    if not isinstance(expected_sha256, str):
        raise ValueError("reviewed Yople digest required")
    view = load_object(reference, 1 << 20, expected_sha256=expected_sha256)
    identifier = bernstein.task_id(task, version=version)
    if not isinstance(input_revision, str) or not re.fullmatch(
        r"(?:[0-9a-f]{40}|(?:sha256:)?[0-9a-f]{64})", input_revision
    ):
        raise ValueError("expected input revision")
    try:
        if (
            view["mode"] != "reference-only"
            or view["kind"] != "graph"
            or type(view["version"]) is not int
            or view["version"] != 1
            or plan["schema"] != "bernstein.org-kit.workflow-plan.v1"
            or plan["workflow"] != view["id"]
            or plan["plan_hash"] != view["plan_hash"]
            or plan["completion_nodes"] != view["completion_nodes"]
            or not _matches_hash(plan, "plan_hash")
            or _projection(plan["stages"]) != _projection(view["stages"])
        ):
            raise ValueError("workflow and plan differ")
        rows = plan["stages"]
        ids = [row["id"] for row in rows]
        if not ids or len(set(ids)) != len(rows) or ids != plan["execution_order"]:
            raise ValueError("ambiguous stage order")
        if (
            not isinstance(accepted, set)
            or not accepted <= set(ids)
            or stage_id in accepted
        ):
            raise ValueError("invalid stage selection")
        earlier: set[str] = set()
        for row in rows:
            deps = set(row["depends_on"])
            if not deps <= earlier or not _matches_hash(row, "stage_sha256"):
                raise ValueError("invalid stage or dependency order")
            if (
                row["id"] in accepted or row["id"] == stage_id
            ) and not deps <= accepted:
                raise ValueError("unaccepted prerequisite")
            earlier.add(row["id"])
        stage = rows[ids.index(stage_id)]
        if stage["role_known"] is not True or stage["role"] != task["role"]:
            raise ValueError("task role differs from stage")
    except (TypeError, KeyError, IndexError, RecursionError, AttributeError):
        raise ValueError("invalid workflow or task") from None
    return {
        "schema": "roplu.assignment.v1",
        "workflow": plan["workflow"],
        "plan_hash": plan["plan_hash"],
        "reference_sha256": expected_sha256,
        "mode": "reference-only",
        "stage": stage_id,
        "stage_sha256": stage["stage_sha256"],
        "role": stage["role"],
        "approval_gates": list(stage["approval_gates"]),
        "accepted_predecessors": sorted(stage["depends_on"]),
        "task_id": identifier,
        "input_revision": input_revision,
    }


def link_report(
    reference: Path,
    *,
    expected_sha256: str,
    plan: dict,
    stage_id: str,
    accepted: set[str],
    task: dict,
    saved_assignment: dict,
    record: dict,
    input_revision: str,
    attempt_id: str,
    version: str,
) -> dict:
    """Compare with a trusted submission snapshot. Never schedule or approve."""
    current = prepare_assignment(
        reference,
        expected_sha256=expected_sha256,
        plan=plan,
        stage_id=stage_id,
        accepted=accepted,
        task=task,
        input_revision=input_revision,
        version=version,
    )
    if not isinstance(saved_assignment, dict) or canonical(
        saved_assignment
    ) != canonical(current):
        raise ValueError("task assignment changed since submission")
    envelope = bernstein.report(task, record, version=version)
    if (
        envelope["attempt_id"] != attempt_id
        or record["attempt"]["input_revision"] != input_revision
    ):
        raise ValueError("wrong attempt or input revision")
    return {
        **current,
        "schema": "roplu.workflow-link.v1",
        "assignment_sha256": sha256(canonical(current)).hexdigest(),
        "attempt_id": attempt_id,
        "record_digest": record["record_digest"],
        "report_key": envelope["key"],
        "content_hash": envelope["content_hash"],
        "decision": envelope["decision"],
        "approved": False,
    }
