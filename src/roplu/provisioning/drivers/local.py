"""Single-use Docker slots, optionally dispatched by a local ephemeral Prefect flow."""

import importlib
import os
import secrets
from roplu.execution import runner, workload, recovery, attempts
from roplu.evidence import records
from roplu.workers import registry
from roplu.provisioning.core import Context, write
from roplu.state.db import Database
from roplu.state.config import Config
from roplu.execution.docker import Docker

SUPPORTED = ("local", "prefect")


def validate(ctx: Context) -> None:
    if ctx.config:
        raise ValueError("local adapters take no configuration")
    workload.encode({"job.test.cjs": ctx.test.read_bytes().decode("utf-8")})


def provision(ctx: Context) -> None:
    engine = Docker()
    engine.preflight()
    db = Database(ctx.directory / "worker")
    registry.register(db, "local", ctx.name, "single")
    ctx.save(attempt=secrets.token_hex(16), daemon=engine.daemon_id)


def _run(ctx: Context) -> None:
    cfg = Config(ctx.directory / "worker", timeout_s=ctx.timeout)
    db = Database(cfg.home, initialize=False)
    engine = Docker()
    if engine.daemon_id != ctx.state["daemon"]:
        raise ValueError("different Docker engine")
    payload = workload.encode({"job.test.cjs": ctx.test.read_bytes().decode("utf-8")})
    ctx.save(submitting=True)
    result = runner.submit(
        db,
        engine,
        cfg,
        ctx.plan["key"],
        "single",
        payload,
        operation_id=ctx.state["attempt"],
    )
    if result["outcome"] != "SUCCEEDED" or result["phase"] != "RELEASED":
        if result["outcome"] == "FAILED":
            ctx.result = "failed"
        raise ValueError("test not confirmed")


def execute(ctx: Context) -> None:
    if ctx.platform == "local":
        return _run(ctx)
    if os.environ.get("PREFECT_API_URL") or os.environ.get("PREFECT_API_KEY"):
        raise ValueError("the local flow requires an isolated environment")
    if os.environ.get("PREFECT_SERVER_ANALYTICS_ENABLED") != "false":
        raise ValueError("disable Prefect analytics before a local flow")
    prefect = importlib.import_module("prefect")
    harness = importlib.import_module("prefect.testing.utilities").prefect_test_harness
    with harness():

        def job() -> None:
            ctx.save(flow_run=str(prefect.runtime.flow_run.id))
            _run(ctx)

        prefect.flow(name=ctx.name, retries=0, persist_result=False)(job)()
    ctx.save(flow_stopped=True)


def remove(ctx: Context) -> None:
    if "attempt" not in ctx.state:
        return
    db = Database(ctx.directory / "worker", initialize=False)
    op = ctx.state["attempt"]
    with db.read() as conn:
        seen = conn.execute("SELECT 1 FROM attempts WHERE id=?", (op,)).fetchone()
    if not seen:
        if ctx.result == "passed" or ctx.state.get("submitting"):
            raise ValueError("missing attempt after submission")
        registry.drain(db, ctx.name, True)
        return
    state = attempts.fetch(db, op)
    engine = Docker()
    if engine.daemon_id != ctx.state["daemon"]:
        raise ValueError("cannot confirm original engine")
    if state["phase"] != "RELEASED":
        recovery.mark_lost(db, ctx.name)
        state = recovery.reconcile(db, engine, op)
    if state["phase"] != "RELEASED" or (
        state["container_id"] and engine.inspect(op, state["container_id"]) is not None
    ):
        raise ValueError("still occupied")
    record = records.attempt_record(db, op)
    if not records.verify_record(record):
        raise ValueError("invalid record")
    write(ctx.directory / "execution.json", records.canonical(record))
    registry.drain(db, ctx.name, True)
    ctx.save(record_digest=record["record_digest"], absent=True)
