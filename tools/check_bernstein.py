"""Offline integration check. Run with PYTHONPATH=src python tools/check_bernstein.py.

Requires Bernstein 3.20.0, 4.0.0 or 4.0.4 in the operator's Python environment. All observations
are synthetic. The SQLite database and Bernstein evidence live in a fresh directory.
"""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

from roplu.execution import attempts
from roplu.integrations.bernstein import REPORT_VERSIONS
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.evidence.records import attempt_record, canonical, verify_record
from roplu.workers.registry import register


def synthetic_attempt(db: Database, task_id: str) -> str:
    register(db, "node", "worker", "slot")
    daemon = "fixture-daemon"
    attempt_id = attempts.reserve(
        db, task_id, "slot", "a" * 40, IMAGE, Config(db.home).limits(), daemon
    )
    identity = {"attempt_id": attempt_id, "daemon_id": daemon, "container_id": "b" * 64}
    attempts.starting(db, attempt_id)
    attempts.bind(db, attempt_id, identity["container_id"])
    attempts.running(db, attempt_id)
    terminal = identity | {"outcome": "SUCCEEDED", "exit_code": 0}
    attempts.stage(db, attempt_id, terminal, canonical(terminal))
    attempts.release(db, attempt_id, identity | {"absent": True})
    return attempt_id


def main() -> None:
    try:
        import bernstein
    except ModuleNotFoundError as exc:
        if exc.name != "bernstein":
            raise
        raise SystemExit(
            f"This optional check requires Bernstein {REPORT_VERSIONS}"
        ) from exc
    version = bernstein.__version__
    if version not in REPORT_VERSIONS:
        raise SystemExit(
            f"Expected Bernstein {REPORT_VERSIONS}, found {bernstein.__version__}"
        )

    from bernstein.core.evidence.run_artifacts import (
        ArtifactPayload,
        latest_versions,
        post_run_artifact,
        verify_run_artifacts,
    )
    from bernstein.core.tasks.models import Task, TaskStatus
    from roplu.evidence.artifacts import read_bytes
    from roplu.integrations.bernstein import (
        matches_snapshot,
        report,
        task_id,
        verify_receipt,
    )

    task = Task(
        id="T1",
        title="Offline report check",
        description="Synthetic local execution",
        role="tester",
        status=TaskStatus.IN_PROGRESS,
    ).to_dict()
    with TemporaryDirectory(dir=Path.cwd()) as directory:
        root = Path(directory)
        db = Database(root / "roplu")
        attempt_id = synthetic_attempt(db, task_id(task, version=version))
        record = attempt_record(db, attempt_id)
        if not verify_record(record):
            raise RuntimeError("Invalid synthetic execution record")
        envelope = report(task, record, version=version)
        if envelope["decision"] != "completed" or envelope["content"] != {
            "type": "report",
            "body": canonical(record).decode("utf-8"),
        }:
            raise RuntimeError("Report does not match the completed attempt")

        evidence = root / "evidence"
        evidence.mkdir()
        key = os.urandom(32)
        receipt = post_run_artifact(
            sdd_dir=evidence,
            task_id=task["id"],
            key=envelope["key"],
            payload=ArtifactPayload.report(envelope["content"]["body"]),
            actor="fixture",
            hmac_key=key,
        ).to_dict()
        if not verify_receipt(envelope, receipt, attempt_id=attempt_id):
            raise RuntimeError("Bernstein receipt does not match the execution report")
        results = verify_run_artifacts(evidence, task["id"], hmac_key=key)
        if len(results) != 1 or not results[0].ok:
            raise RuntimeError("Bernstein artifact verification failed")
        if not matches_snapshot(
            envelope,
            receipt,
            task_id=task["id"],
            attempt_id=attempt_id,
            latest=latest_versions(evidence, task["id"])[envelope["key"]].to_dict(),
            verdicts=results,
            artifact=read_bytes(db, attempt_id),
        ):
            raise RuntimeError("Bernstein head or local artifact differs")
        print(
            f"Bernstein {version} report and receipt verified. "
            f"Journal identity is separate ({results[0].journal_identity})."
        )


if __name__ == "__main__":
    main()
