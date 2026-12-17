"""Exercise the local Docker, Yople and Bernstein handoff on a synthetic task."""

import argparse
import json
import os
from pathlib import Path

from roplu.evidence import artifacts, records
from roplu.integrations import bernstein, workflow
from roplu.workers import fleet
from roplu.execution import runner, workload
from roplu.state.config import Config
from roplu.state.db import Database
from roplu.execution.docker import Docker


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise RuntimeError(reason)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--sha256", required=True, help="Reviewed raw workflow SHA-256")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="New private directory")
    args = parser.parse_args()

    import bernstein as host
    import bernstein_org_kit
    import bernstein_role_pack
    from bernstein.core.evidence.run_artifacts import (
        ArtifactPayload,
        latest_versions,
        post_run_artifact,
        verify_run_artifacts,
    )
    from bernstein.core.tasks.models import Task, TaskStatus
    from bernstein_org_kit.compiler import compile_workflow
    from bernstein_org_kit.kit import init_workspace
    from bernstein_role_pack.config import load_config
    from bernstein_role_pack.gate import RolePackAcceptanceGate
    from bernstein_role_pack.ledger import Ledger

    versions = [
        host.__version__,
        bernstein_org_kit.__version__,
        bernstein_role_pack.__version__,
    ]
    require(versions == ["4.0.0", "0.2.0", "0.1.0"], "Check host and add-on versions")
    os.umask(0o077)
    root = args.out.resolve()
    root.mkdir(mode=0o700, exist_ok=False)
    init_workspace(root, preset="minimal")
    task = Task(
        id="fixture-1",
        title="Local test",
        description="Offline handoff",
        role="tech-automations",
        status=TaskStatus.IN_PROGRESS,
    ).to_dict()
    source = Path(__file__).resolve().parents[1] / "examples/workload"
    payload = workload.snapshot(source)
    context = dict(
        reference=args.reference,
        expected_sha256=args.sha256,
        plan=compile_workflow("code-review-merge", workspace=root),
        stage_id="run-tests",
        accepted={"draft-change"},
        task=task,
        version=host.__version__,
        input_revision=workload.revision(payload),
    )
    assignment = workflow.prepare_assignment(**context)
    saved = root / "assignment.json"
    saved.write_bytes(records.canonical(assignment))
    cfg = Config(root / "roplu")
    db = Database(cfg.home)
    engine = Docker()
    review = fleet.reconcile(db, args.manifest, engine, cfg.heartbeat_ttl_s)
    # This check only applies an exact sample inventory to a new, disposable home.
    require(
        review["desired"]
        == {
            "schema": "roplu.fleet.v1",
            "backend": "local-docker",
            "profile": "node-test",
            "node_id": "dev-mac",
            "max_slots": 2,
            "workers": [
                {"id": "node", "slots": ["test-1", "test-2"], "draining": False}
            ],
        },
        "Expected the unchanged existing-mac sample",
    )
    fleet.reconcile(
        db, args.manifest, engine, cfg.heartbeat_ttl_s, expect=review["digest"]
    )
    attempt = runner.submit(db, engine, cfg, task["id"], "test-1", payload)
    identifier = attempt["id"]
    (root / "attempt-id").write_text(identifier + "\n")
    require(
        attempt["phase"] == "RELEASED" and attempt["outcome"] == "SUCCEEDED",
        "Inspect the saved attempt before any retry",
    )
    record = records.attempt_record(db, identifier)
    link = workflow.link_report(
        **context,
        saved_assignment=json.loads(saved.read_bytes()),
        record=record,
        attempt_id=identifier,
    )
    envelope = bernstein.report(task, record, version=host.__version__)
    require(link["content_hash"] == envelope["content_hash"], "Workflow report differs")
    content = records.canonical(envelope["content"])
    (root / "report.json").write_bytes(content)
    (root / "link.json").write_bytes(records.canonical(link))
    store = root / "evidence"
    store.mkdir()
    ephemeral = os.urandom(32)
    receipt = post_run_artifact(
        sdd_dir=store,
        task_id=task["id"],
        key=envelope["key"],
        payload=ArtifactPayload.report(envelope["content"]["body"]),
        actor="local-fixture",
        hmac_key=ephemeral,
    ).to_dict()
    verdicts = verify_run_artifacts(store, task["id"], hmac_key=ephemeral)
    require(
        bernstein.matches_snapshot(
            envelope,
            receipt,
            task_id=task["id"],
            attempt_id=identifier,
            latest=latest_versions(store, task["id"])[envelope["key"]].to_dict(),
            verdicts=verdicts,
            artifact=artifacts.read_bytes(db, identifier),
        ),
        "Stored report or artifact differs",
    )

    home = root / ".sdd/role-pack"
    ledger = Ledger(home, load_config(home))
    holder = task["role"] + "-1"
    require(
        ledger.deliver(task["id"], task["role"], task["title"]), "Unexpected task role"
    )
    ledger.acknowledge(task["id"], holder)
    files = ["report.json", "link.json"]
    observed = ledger.report(task["id"], holder, files, root)
    require(
        "sha256:" + observed.reported["report.json"] == link["content_hash"],
        "Reviewer received other bytes",
    )
    gate = RolePackAcceptanceGate().run(
        files, root, "Local test", "No independent acceptance"
    )
    require(
        gate.blocked and "no acceptance" in gate.details, "Missing approval must block"
    )
    result = {
        "host_org_kit_role_pack": versions,
        "attempt_id": identifier,
        "stage": link["stage"],
        "phase": attempt["phase"],
        "outcome": attempt["outcome"],
        "cleanup_absent": attempt["cleanup"]["absent"],
        "digest": link["content_hash"],
        "matched": True,
        "journal_identity": verdicts[-1].journal_identity,
        "approval_blocked": gate.blocked,
        "task_fixture": True,
    }
    (root / "result.json").write_bytes(records.canonical(result))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
