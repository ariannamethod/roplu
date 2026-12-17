"""Private Cloudflare Workflow or a local-only edge integration test."""

import http.client
import json
import os
import re
import secrets
import shutil
import subprocess
import time
from typing import Any

from roplu.provisioning.core import source_root, Context, digest, write

SUPPORTED = ("cf-workers", "cf-pages", "netlify")


def require(ok: Any) -> None:
    if not ok:
        raise ValueError("unconfirmed edge operation")


def validate(ctx: Context) -> None:
    require(ctx.platform in SUPPORTED and ctx.test.stat().st_size <= 65536)
    if ctx.config == {"runtime": "local"}:
        source_root()
        return
    require(ctx.platform == "cf-workers" and ctx.config.get("runtime") == "workflow")
    require(
        set(ctx.config) == {"runtime", "account"}
        and re.fullmatch("[0-9a-f]{32}", ctx.config["account"])
    )


def _request(
    ctx: Context, method: str, path: str, body: Any = None, *, missing: bool = False
) -> Any:
    client = http.client.HTTPSConnection("api.cloudflare.com", timeout=25)
    token = os.environ["CLOUDFLARE_API_TOKEN"]
    headers = {"Authorization": "Bearer " + token}
    if isinstance(body, tuple):
        headers["Content-Type"], body = body
    elif body is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(body).encode()
    try:
        client.request(
            method,
            "/client/v4/accounts/" + ctx.config["account"] + path,
            body=body,
            headers=headers,
        )
        response = client.getresponse()
        raw = response.read(2 << 20)
        parsed = json.loads(raw)
        if missing and response.status == 404 and parsed.get("success") is False:
            return None
        require(response.status in (200, 201, 202) and parsed["success"] is True)
        return parsed["result"]
    finally:
        client.close()


def _upload(ctx: Context) -> tuple[str, bytes]:
    boundary = "Roplu" + secrets.token_hex(20)
    params = {
        "main_module": "index.js",
        "compatibility_date": "2025-09-01",
        "tags": [ctx.name],
        "bindings": [],
        "observability": {"enabled": False},
    }
    module = """import { WorkflowEntrypoint } from 'cloudflare:workers';
export class Probe extends WorkflowEntrypoint {
  async run(event, step) {
    return step.do('check',{retries:{limit:0,delay:'1 second'},timeout:'30 seconds'},
                   async()=>check(event.instanceId));
  }
}
export default {fetch(){return new Response(null,{status:404})}};
""" + ctx.test.read_bytes().decode("utf-8")
    form = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="metadata"\r\nContent-Type: application/json\r\n\r\n{json.dumps(params)}\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="index.js"; filename="index.js"\r\nContent-Type: application/javascript+module\r\n\r\n{module}\r\n--{boundary}--\r\n'
    )
    return "multipart/form-data; boundary=" + boundary, form.encode()


def _remote(ctx: Context) -> tuple[str, str, str]:
    prefix = "/workflows/" + ctx.name
    return "/workers/scripts/" + ctx.name, prefix, prefix + "/instances/" + ctx.name


def provision(ctx: Context) -> None:
    if ctx.config["runtime"] == "local":
        stage = ctx.directory / "edge"
        stage.mkdir(mode=0o700)
        write(stage / "test.js", ctx.test.read_bytes())
        return
    script, flow, _ = _remote(ctx)
    require(_request(ctx, "GET", flow, missing=True) is None)
    require(_request(ctx, "GET", script + "/settings", missing=True) is None)
    ctx.save(worker_intent=True)
    _request(ctx, "PUT", script, _upload(ctx))
    require(ctx.name in _request(ctx, "GET", script + "/settings")["tags"])
    ctx.save(worker_verified=True)
    status = _request(ctx, "GET", script + "/subdomain")
    require(status["enabled"] is False and not status.get("previews_enabled"))
    ctx.save(flow_intent=True)
    _request(ctx, "PUT", flow, {"script_name": ctx.name, "class_name": "Probe"})
    require(_request(ctx, "GET", flow)["script_name"] == ctx.name)


def execute(ctx: Context) -> None:
    if ctx.config["runtime"] == "local":
        stage = ctx.directory / "edge"
        harness = source_root() / "deployment/provider-edge/run.mjs"
        # Explicitly trusted source only. The bundler and local Node process inherit no account credentials.
        require(digest((stage / "test.js").read_bytes()) == ctx.plan["test_sha256"])
        proc = subprocess.run(
            ["node", str(harness), ctx.platform, str(stage), ctx.name],
            env={
                "PATH": os.environ["PATH"],
                "HOME": str(stage),
                "TMPDIR": str(stage),
                "NO_COLOR": "1",
            },
            cwd=stage,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=ctx.timeout,
        )
        require(
            proc.returncode == 0
            and json.loads(proc.stdout) == {"run": ctx.name, "result": "passed"}
        )
        ctx.save(local=True, result_sha256=digest(proc.stdout))
        return
    _, flow, instance = _remote(ctx)
    ctx.save(dispatch_intent=True)
    response = _request(
        ctx, "POST", flow + "/instances", {"id": ctx.name, "params": {}}
    )
    require(response["id"] == ctx.name)
    until = time.monotonic() + ctx.timeout
    while time.monotonic() < until:
        row = _request(ctx, "GET", instance)
        if row["status"] == "complete":
            require(row["output"] == ctx.name)
            ctx.save(result_sha256=digest(ctx.name.encode()))
            return
        require(row["status"] in ("queued", "running", "waiting", "pending"))
        time.sleep(2)
    raise ValueError("workflow timed out")


def remove(ctx: Context) -> None:
    if ctx.config["runtime"] == "local":
        stage = ctx.directory / "edge"
        if stage.exists():
            shutil.rmtree(stage)
        require(not stage.exists())
        return
    script, flow, instance = _remote(ctx)
    if not ctx.state.get("worker_intent"):
        return
    if ctx.state.get("flow_intent"):
        row = _request(ctx, "GET", flow, missing=True)
        if row is not None:
            require(row["script_name"] == ctx.name and row["class_name"] == "Probe")
            if ctx.state.get("dispatch_intent"):
                item = _request(ctx, "GET", instance, missing=True)
                if item is not None:
                    if item["status"] not in ("complete", "errored", "terminated"):
                        _request(
                            ctx, "PATCH", instance + "/status", {"status": "terminate"}
                        )
                    _request(ctx, "DELETE", instance)
                require(_request(ctx, "GET", instance, missing=True) is None)
            ctx.save(delete_flow=True)
            _request(ctx, "DELETE", flow)
        require(
            ctx.state.get("delete_flow")
            and _request(ctx, "GET", flow, missing=True) is None
        )
    settings = _request(ctx, "GET", script + "/settings", missing=True)
    if settings is not None:
        require(ctx.name in settings["tags"])
        ctx.save(delete_worker=True)
        _request(ctx, "DELETE", script)
    require(
        ctx.state.get("delete_worker")
        and _request(ctx, "GET", script + "/settings", missing=True) is None
    )
