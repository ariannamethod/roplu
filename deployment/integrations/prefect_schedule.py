"""Optional Prefect integration. Importing this module registers nothing."""

from pathlib import Path
from uuid import UUID

from prefect import flow
from prefect.context import FlowRunContext

from roplu.state.config import Config
from roplu.execution.docker import Docker
from roplu.state.documents import load_object
from roplu.workers.scheduling import ReviewedTest, run_occurrence

POLICY = Path.home() / ".config/roplu/prefect.json"


def local_job(deployment_id: UUID) -> tuple[Config, ReviewedTest]:
    """Require the current operator's fixed deployment and local job policy."""
    data = load_object(POLICY, 16384)
    if data.keys() != {
        "deployment_id",
        "home",
        "schedule",
        "slot",
        "directory",
        "input_revision",
    } or not all(isinstance(value, str) for value in data.values()):
        raise ValueError("expected a complete local scheduling policy")
    if data["deployment_id"] != str(deployment_id):
        raise ValueError("deployment not approved locally")
    cfg = Config(Path(data["home"]))
    job = ReviewedTest(
        data["schedule"], data["slot"], Path(data["directory"]), data["input_revision"]
    )
    return cfg, job


@flow(name="roplu-reviewed-test", retries=0, persist_result=False, log_prints=False)
def reviewed_check():
    """Use only the scheduler's expected UTC minute, never a retry's wall clock."""
    ctx = FlowRunContext.get()
    run = ctx.flow_run if ctx else None
    if (
        run is None
        or not run.auto_scheduled
        or run.deployment_id is None
        or run.expected_start_time is None
    ):
        raise ValueError("a scheduled deployment occurrence is required")
    cfg, job = local_job(run.deployment_id)
    record = run_occurrence(cfg, Docker(), job, run.expected_start_time)
    attempt = record["attempt"]
    if attempt["phase"] != "RELEASED" or attempt["outcome"] != "SUCCEEDED":
        raise RuntimeError("inspect original Roplu attempt " + attempt["id"])
    return {
        "attempt_id": attempt["id"],
        "record_digest": record["record_digest"],
        "artifact_digest": attempt["artifact_digest"],
    }
