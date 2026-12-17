"""Local Compose rehearsal of a Defang one-off service. No hosted deployment."""

import base64
import json
import re
from typing import Any
from roplu.state.config import IMAGE
from roplu.execution.docker import Docker
from roplu.provisioning.core import Context, write

SUPPORTED = ("defang",)


def validate(ctx: Context) -> None:
    if ctx.config != {"runtime": "compose-local"} or ctx.test.stat().st_size > 65536:
        raise ValueError("expected compose-local and at most 64 KiB")


def _service(ctx: Context) -> dict[str, Any]:
    payload = base64.b64encode(ctx.test.read_bytes()).decode("ascii")
    code = (
        "require('node:fs').writeFileSync('/tmp/job.test.cjs',"
        f"Buffer.from('{payload}','base64'),{{flag:'wx'}});"
        "const r=require('node:child_process').spawnSync(process.execPath,"
        "['--test','/tmp/job.test.cjs'],{stdio:'ignore',timeout:"
        + str(1000 * ctx.timeout)
        + ",killSignal:'SIGKILL'});process.exit(r.status??125)"
    )
    return {
        "image": IMAGE,
        "container_name": ctx.name,
        "command": ["node", "-e", code],
        "labels": {"roplu.job": ctx.name},
        "restart": "no",
        "network_mode": "none",
        "read_only": True,
        "tmpfs": ["/tmp:size=32m,mode=1777"],
        "user": "1000:1000",
        **{k: ctx.plan["service"][k] for k in ("pids_limit", "mem_limit", "cpus")},
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
    }


def _lookup(engine: Docker, ctx: Context) -> str:
    engine.verify()
    return engine.command(
        "ps", "-aq", "--no-trunc", "--filter", "name=^/" + ctx.name + "$"
    )


def _check(engine: Docker, ctx: Context, cid: str) -> dict[str, Any]:
    if not re.fullmatch("[a-f0-9]{64}", cid) or ctx.state.get("cid", cid) != cid:
        raise ValueError("unexpected compose container")
    projection = "[{{json .Name}},{{json .Config.Image}},{{json .Config.Labels}},{{json .State}}]"
    name, image, labels, status = json.loads(
        engine.command("inspect", "--type", "container", "--format", projection, cid)
    )
    if (
        name != "/" + ctx.name
        or image != IMAGE
        or labels.get("roplu.job") != ctx.name
        or labels.get("com.docker.compose.project") != ctx.name
        or labels.get("com.docker.compose.service") != "test"
    ):
        raise ValueError("unconfirmed compose identity")
    return status


def _empty(engine: Docker, ctx: Context) -> None:
    engine.verify()
    label = "label=com.docker.compose.project=" + ctx.name
    for command in (("ps", "-aq"), ("network", "ls", "-q"), ("volume", "ls", "-q")):
        if engine.command(*command, "--filter", label):
            raise ValueError("compose project occupied")


def provision(ctx: Context) -> None:
    engine = Docker()
    engine.preflight()
    _empty(engine, ctx)
    if _lookup(engine, ctx):
        raise ValueError("reserved name already occupied")
    file = ctx.directory / "compose.json"
    write(file, json.dumps({"services": {"test": _service(ctx)}}).encode())
    args = (
        "compose",
        "--env-file",
        "/dev/null",
        "--project-name",
        ctx.name,
        "-f",
        str(file.absolute()),
    )
    engine.command(*args, "config", "--quiet")
    ctx.save(daemon=engine.daemon_id, creating=True)
    engine.verify()
    engine.command(
        *args, "create", "--no-build", "--pull", "never", timeout=ctx.timeout
    )
    cid = _lookup(engine, ctx)
    if _check(engine, ctx, cid)["Status"] != "created":
        raise ValueError("unexpected compose state")
    ctx.save(cid=cid)


def _engine(ctx: Context) -> Docker:
    engine = Docker()
    if engine.daemon_id != ctx.state["daemon"]:
        raise ValueError("different Docker engine")
    return engine


def execute(ctx: Context) -> None:
    engine = _engine(ctx)
    cid = ctx.state["cid"]
    if _check(engine, ctx, cid)["Status"] != "created":
        raise ValueError("unexpected compose state")
    engine.verify()
    engine.command("start", cid)
    code = engine.command("wait", cid, timeout=ctx.timeout + 5)
    status = _check(engine, ctx, cid)
    if (
        status["Status"] != "exited"
        or str(status["ExitCode"]) != code
        or status["Error"]
    ):
        raise ValueError("unconfirmed exit")
    ctx.save(exit_code=int(code))
    if code != "0":
        if code == "1" and not status["OOMKilled"]:
            ctx.result = "failed"
        raise ValueError("test did not pass")


def remove(ctx: Context) -> None:
    if not ctx.state.get("creating"):
        return
    engine = _engine(ctx)
    cid = _lookup(engine, ctx)
    if cid:
        _check(engine, ctx, cid)
        ctx.save(cid=cid, deleting=True)
        engine.verify()
        engine.command("rm", "-f", cid)
    elif not ctx.state.get("deleting"):
        raise ValueError("ambiguous create or missing container")
    _empty(engine, ctx)
    if _lookup(engine, ctx):
        raise ValueError("compose container still present")
    ctx.save(absent=True)
