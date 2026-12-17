"""Prepare and reconcile provider evidence for a reviewed Yople/Org Kit stage."""

from pathlib import Path
from typing import Any
from roplu.integrations import workflow
from roplu.provisioning import output as provider_output, guest as provider_guest
from roplu.provisioning.core import Context, digest, verify_receipt
from roplu.evidence.records import canonical
from roplu.state.documents import load_object


def report(
    directory: Path,
    *,
    reviewed_plan_sha256: str,
    expected_run: str,
    assignment: dict[str, Any],
    reference: Path,
    expected_sha256: str,
    plan: dict,
    stage_id: str,
    accepted: set[str],
    task: dict,
    version: str,
) -> dict[str, Any]:
    """Build a Bernstein artifact from the local journal, never close a task."""
    ctx = Context.read(directory)
    raw = ctx.test.read_bytes()
    observed = load_object(directory / "receipt.json", 65536)
    fresh = workflow.prepare_assignment(
        reference,
        expected_sha256=expected_sha256,
        plan=plan,
        stage_id=stage_id,
        accepted=accepted,
        task=task,
        version=version,
        input_revision="sha256:" + digest(raw),
    )
    if not (
        ctx.name == expected_run
        and ctx.plan["key"] == fresh["task_id"]
        and ctx.plan["test_sha256"] == digest(raw)
        and digest(canonical(ctx.plan)) == reviewed_plan_sha256
        and canonical(fresh) == canonical(assignment)
        and ctx.plan["assignment_sha256"] == digest(canonical(fresh))
        and verify_receipt(observed, ctx.receipt())
    ):
        raise ValueError("provider run, assignment or cleanup mismatch")
    body: dict[str, Any] = {
        "schema": "roplu.provider-workflow.v1",
        "assignment": fresh,
        "receipt": observed,
        "approved": False,
    }
    if ctx.config.get("output") == "json":
        body["output"] = provider_output.verified(ctx)
        if ctx.config.get("mode") == provider_guest.MODE:
            provider_guest.verify(ctx, body["output"])
            if stage_id != body["output"]["stage"]:
                raise ValueError("agent stage differs")
            body["agent"] = ctx.plan["agent"]
    content = {"type": "report", "body": canonical(body).decode()}
    return dict(
        task_id=fresh["task_id"],
        key="provider-" + ctx.name,
        content=content,
        content_hash="sha256:" + digest(canonical(content)),
        size=len(canonical(content)),
        approved=False,
    )
