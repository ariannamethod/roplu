"""Exercise a real, isolated local provider task against the optional Bernstein runtime."""

import argparse
import asyncio
import json
import os
from pathlib import Path

from roplu.provisioning import workflow as provider_workflow
from roplu import providers
from roplu.integrations import workflow
from roplu.provisioning.core import digest, write
from roplu.evidence.records import canonical


async def begin(root: Path):
    from bernstein.core.tasks.lifecycle import transition_task
    from bernstein.core.tasks.models import Task, TaskStatus
    from bernstein.core.server.server_models import TaskCreate
    from bernstein.core.tasks.task_store import TaskStore

    runtime = root / "runtime"
    runtime.mkdir(parents=True)
    tasks = TaskStore(runtime / "open.jsonl", root / "archive.jsonl")
    task = await tasks.create(
        TaskCreate(
            title="Check Docker slot recovery",
            role="tech-automations",
            description="Isolated provider exercise",
        )
    )
    claimed = await tasks.claim_by_id(
        task.id,
        expected_version=task.version,
        agent_role=task.role,
        claimed_by_session="local-pilot",
    )
    await tasks.flush_buffer()
    if claimed.status != TaskStatus.CLAIMED:
        raise ValueError("claim not confirmed")
    # Preserve the claim journal. Replay a separate in-progress fixture through the supported store.
    launched = Task.from_dict(claimed.to_dict())
    transition_task(
        launched,
        TaskStatus.IN_PROGRESS,
        actor="local-pilot",
        reason="Local recovery test",
    )
    path = runtime / "in-progress.jsonl"
    write(path, canonical(launched.to_dict()) + b"\n")
    observed = TaskStore(path, root / "archive.jsonl")
    observed.replay_jsonl()
    return observed.get_task(task.id).to_dict()


def main():
    from bernstein.core.evidence.run_artifacts import (
        ArtifactPayload,
        post_run_artifact,
        verify_run_artifacts,
        latest_versions,
    )
    from bernstein_org_kit.compiler import compile_workflow
    from bernstein_org_kit.kit import init_workspace
    from bernstein_role_pack.gate import RolePackAcceptanceGate
    import bernstein

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--reference", type=Path, required=True)
    p.add_argument("--sha256", required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    os.umask(0o077)
    root = args.out.resolve()
    root.mkdir(mode=0o700, exist_ok=False)
    init_workspace(root, preset="minimal")
    sdd = root / ".sdd"
    task = asyncio.run(begin(root / "fixture"))
    test = Path(__file__).resolve().parents[1] / "examples/providers/sum.test.cjs"
    inputs = dict(
        reference=args.reference,
        expected_sha256=args.sha256,
        plan=compile_workflow("code-review-merge", workspace=root),
        stage_id="run-tests",
        accepted={"draft-change"},
        task=task,
        version=bernstein.__version__,
    )
    assignment = workflow.prepare_assignment(
        **inputs, input_revision="sha256:" + digest(test.read_bytes())
    )
    write(root / "assignment.json", canonical(assignment))
    plan, data = providers.prepare("local", {}, test, 90, task["id"], assignment)
    pinned = digest(canonical(plan))
    # Automatic approval here is scoped to this local fixture, never a user or hosted workload.
    ctx = providers.launch(root / "runs", plan, {}, data, pinned)
    if (
        providers.launch(root / "runs", plan, {}, data, pinned).receipt()
        != ctx.receipt()
    ):
        raise ValueError("duplicate dispatch")
    envelope = provider_workflow.report(
        ctx.directory,
        assignment=assignment,
        **inputs,
        expected_run=ctx.name,
        reviewed_plan_sha256=pinned,
    )
    try:
        provider_workflow.report(
            ctx.directory,
            assignment=assignment,
            **inputs,
            expected_run="roplu-deadbeefdeadbeef",
            reviewed_plan_sha256=pinned,
        )
    except ValueError:
        pass
    else:
        raise ValueError("wrong successor accepted")
    hmac_key = os.urandom(32)
    result = post_run_artifact(
        sdd_dir=sdd,
        task_id=task["id"],
        key=envelope["key"],
        payload=ArtifactPayload.report(envelope["content"]["body"]),
        actor="local-pilot",
        hmac_key=hmac_key,
    ).to_dict()
    checks = verify_run_artifacts(sdd, task["id"], hmac_key=hmac_key)
    newest = latest_versions(sdd, task["id"])[envelope["key"]].to_dict()
    if (
        not checks
        or not all(c.ok for c in checks)
        or result != newest
        or any(
            result[k] != envelope[k] for k in ("task_id", "key", "size", "content_hash")
        )
    ):
        raise ValueError("evidence journal mismatch")
    write(root / "report.json", canonical(envelope["content"]))
    from bernstein_role_pack.config import load_config
    from bernstein_role_pack.ledger import Ledger

    home = sdd / "role-pack"
    ledger = Ledger(home, load_config(home))
    holder = task["role"] + "-1"
    if not ledger.deliver(task["id"], task["role"], task["title"]):
        raise ValueError("role not admitted")
    ledger.acknowledge(task["id"], holder)
    observed = ledger.report(task["id"], holder, ["report.json"], root)
    if "sha256:" + observed.reported["report.json"] != envelope["content_hash"]:
        raise ValueError("role report differs")
    gate = RolePackAcceptanceGate().run(
        ["report.json"], root, "Local provider exercise", "No independent acceptance"
    )
    if not gate.blocked or "no acceptance" not in gate.details:
        raise ValueError("missing approval must block")
    summary = dict(
        version=bernstein.__version__,
        task=task["id"],
        stage=assignment["stage"],
        workflow=assignment["workflow"],
        provider=ctx.receipt(),
        journal_match=True,
        blocked_without_review=True,
        successor_rejected=True,
        digest=envelope["content_hash"],
        task_fixture=True,
    )
    write(root / "result.json", canonical(summary))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
