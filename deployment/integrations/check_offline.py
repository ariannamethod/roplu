"""Exercise a real Prefect context, local worker, batch verifier and Worker in isolation."""

import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which("node")


def guard(event, args):
    if event in {
        "socket.connect",
        "socket.bind",
        "socket.getaddrinfo",
        "socket.sendto",
    }:
        raise RuntimeError("network disabled for this check")


def run_check(scratch: Path):
    sys.addaudithook(guard)
    sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "tests")]
    import prefect
    from prefect.client.orchestration import SyncPrefectClient
    from prefect.client.schemas.objects import FlowRun
    from prefect.context import FlowRunContext
    from prefect.results import ResultStore
    from fake_engine import FakeEngine
    from roplu.evidence import artifacts, records
    from roplu.workers import registry
    from roplu.state.db import Database
    from deployment.integrations import prefect_schedule as adapter

    class LocalWorker(FakeEngine):
        def start(self, container_id, payload, timeout_s):
            result = subprocess.run(
                [NODE, ROOT / "src/roplu/worker.cjs"],
                input=payload,
                cwd=scratch,
                timeout=timeout_s + 5,
                env={"ROPLU_TIMEOUT_S": str(timeout_s)},
            )
            self.exit_code = result.returncode
            super().start(container_id, payload, timeout_s)

    engine = LocalWorker()
    state = scratch / "state"
    db = Database(state)
    registry.register(db, "node", "worker", "slot")
    folder = ROOT / "examples/workload"
    deployment_id = uuid4()
    policy = scratch / "prefect.json"
    policy.write_text(
        json.dumps(
            {
                "deployment_id": str(deployment_id),
                "home": str(state),
                "schedule": "offline-probe",
                "slot": "slot",
                "directory": str(folder),
                "input_revision": "sha256:ac8cf712e48e76009173c4fc4053f96c4be7101e56b42cd8806ee632aabaa346",
            }
        )
    )
    flow = adapter.reviewed_check
    spec = flow.to_deployment(name="offline-probe", cron="0 8 * * *", paused=True)
    if (
        not spec.paused
        or spec.entrypoint
        != "deployment/integrations/prefect_schedule.py:reviewed_check"
    ):
        raise RuntimeError("unexpected local deployment definition")
    # No API client request is issued and this definition is never applied.
    client = SyncPrefectClient(api="http://127.0.0.1:9/api")
    flow_id = uuid4()

    def invoke(**changes):
        fields = dict(
            flow_id=flow_id,
            deployment_id=deployment_id,
            auto_scheduled=True,
            expected_start_time=datetime(2030, 1, 2, 8, tzinfo=UTC),
        )
        actual = FlowRun(**(fields | changes))
        with FlowRunContext(
            flow=flow,
            flow_run=actual,
            client=client,
            task_runner=flow.task_runner,
            result_store=ResultStore(),
        ):
            return flow.fn()

    with (
        patch.object(adapter, "POLICY", policy),
        patch.object(adapter, "Docker", return_value=engine),
    ):
        for rejected in (
            {"auto_scheduled": False},
            {"deployment_id": uuid4()},
            {"expected_start_time": None},
        ):
            try:
                invoke(**rejected)
            except ValueError:
                continue
            raise RuntimeError("manual, foreign or untimed dispatch accepted")
        receipt = invoke()
        if invoke() != receipt or engine.calls.count("start") != 1:
            raise RuntimeError("duplicate execution")
    key = receipt["attempt_id"]
    record = records.attempt_record(db, key)
    (scratch / "record.json").write_bytes(records.canonical(record))
    artifacts.export(db, key, scratch / "artifact.json")
    summary = subprocess.check_output(
        [
            sys.executable,
            "-B",
            "-m",
            "deployment.integrations.verify_job",
            "--folder",
            scratch,
            "--attempt",
            key,
            "--expect",
            receipt["record_digest"],
        ],
        env={"PYTHONPATH": str(ROOT / "src"), "HOME": str(scratch)},
        cwd=ROOT,
        timeout=15,
    )
    if json.loads(summary)["artifact_digest"] != receipt["artifact_digest"]:
        raise RuntimeError("batch/worker artifact mismatch")
    script = """
import worker from './deployment/integrations/worker.mjs';
import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
const data = readFileSync(0);
const digest = createHash("sha256").update(data).digest("hex");
const req = new Request("https://offline.invalid/v1/receipts/" + digest);
const res = await worker.fetch(req, {RECEIPTS: {get(key, type) {
  if (key !== digest || type !== "arrayBuffer") throw Error();
  return Uint8Array.from(data).buffer;
}}});
if (res.status !== 200 || await res.text() !== data.toString()) throw Error();
"""
    subprocess.run(
        [NODE, "--input-type=module", "-e", script],
        check=True,
        input=summary,
        cwd=ROOT,
        timeout=15,
    )
    print(
        f"PASS Prefect {prefect.__version__} scheduled context twice, one local Node execution, batch verification, Worker response. Docker and KV simulated."
    )


if __name__ == "__main__":
    if NODE is None or not sys.flags.isolated or not sys.dont_write_bytecode:
        raise SystemExit("Use python -I -B with Node 22+ on PATH")
    with TemporaryDirectory() as folder:
        scratch = Path(folder).resolve()
        os.environ.clear()
        os.environ.update(
            {
                "HOME": str(scratch),
                "PATH": str(Path(NODE).parent) + ":/usr/bin:/bin",
                "PREFECT_HOME": str(scratch / "prefect"),
                "PREFECT_SERVER_ANALYTICS_ENABLED": "false",
                "PREFECT_LOGGING_TO_API_ENABLED": "false",
            }
        )
        os.chdir(ROOT)
        run_check(scratch)
