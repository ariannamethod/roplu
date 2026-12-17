"""Single-use managed jobs. A submitted request alone never proves cleanup."""

from __future__ import annotations

import base64
from functools import wraps
import hashlib
import http.client
import json
import re
import secrets
import tempfile
import time
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from roplu.state.documents import _object

if TYPE_CHECKING:
    from roplu.provisioning.core import Context

_FIELDS = {
    "aws-ecs": "account region cluster definition subnet security_group",
    "aws-lambda": "account region role",
    "gcp-run": "project region identity image",
    "gcp-services": "project region identity image invoker",
    "azure-jobs": "subscription group location environment image",
    "azure-functions": "subscription group app",
}
SUPPORTED = tuple(_FIELDS)
_LIMIT = 4096
_ID = r"[a-zA-Z0-9][A-Za-z0-9_-]{0,62}"
_PATTERNS = {
    "account": r"[0-9]{12}",
    "region": r"[a-z][a-z0-9-]{2,25}[0-9]",
    "role": r"arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9_+=,.@/-]{1,500}",
    "definition": r"arn:aws:ecs:[a-z0-9-]+:[0-9]{12}:task-definition/[A-Za-z0-9_-]+:[1-9][0-9]*",
    "subnet": r"subnet-[0-9a-f]{8,17}",
    "security_group": r"sg-[0-9a-f]{8,17}",
    "project": r"[a-z][a-z0-9-]{4,28}[a-z0-9]",
    "identity": r"[a-z][a-z0-9-]{5,29}@[a-z0-9-]+\.iam\.gserviceaccount\.com",
    "image": r"[a-z0-9][a-z0-9./_-]{1,220}@sha256:[0-9a-f]{64}",
    "subscription": r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}",
    "app": r"[a-z0-9][a-z0-9-]{1,58}[a-z0-9]",
}
_PATTERNS["invoker"] = _PATTERNS["identity"]


def _need(ok: Any) -> None:
    if not ok:
        raise ValueError("managed resource, ownership or execution not confirmed")


def _json(text: str | bytes) -> Any:
    return json.loads(text, object_pairs_hook=_object)


def _payload(ctx: Context) -> str:
    with ctx.test.open("rb") as f:
        data = f.read(_LIMIT + 1)
    _need(0 < len(data) <= _LIMIT)
    if "test_sha256" in ctx.plan:
        _need(hashlib.sha256(data).hexdigest() == ctx.plan["test_sha256"])
    data.decode("utf8")
    return base64.b64encode(data).decode("ascii")


def validate(ctx: Context) -> None:
    cfg = ctx.config
    _need(ctx.platform in _FIELDS and set(cfg) == set(_FIELDS[ctx.platform].split()))
    for key, value in cfg.items():
        _need(isinstance(value, str) and re.fullmatch(_PATTERNS.get(key, _ID), value))
    _need(
        1 <= ctx.timeout <= (210 if ctx.platform == "azure-functions" else 300)
        and re.fullmatch("roplu-[0-9a-f]{16}", ctx.name)
    )
    if "definition" in cfg:
        _need(
            cfg["definition"].startswith(
                "arn:aws:ecs:" + cfg["region"] + ":" + cfg["account"] + ":"
            )
        )
    if "role" in cfg:
        _need(cfg["role"].split(":")[4] == cfg["account"])
    if "identity" in cfg:
        _need(
            cfg["identity"].endswith("@" + cfg["project"] + ".iam.gserviceaccount.com")
        )
    _payload(ctx)


def _scope(ctx: Context) -> str:
    raw = json.dumps([ctx.platform, ctx.name, ctx.config], sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def _check_scope(ctx: Context) -> None:
    _need(ctx.state.get("cloud_scope") == _scope(ctx))
    _need(re.fullmatch("[0-9a-f]{32}", ctx.state.get("cloud_claim", "")))


def _wait(probe, seconds: int = 90):
    finish = time.monotonic() + seconds
    while True:
        result = probe()
        if result:
            return result
        if time.monotonic() >= finish:
            raise ValueError("managed resource did not settle before the deadline")
        time.sleep(2)


# Keep test text out of process arguments and raw worker output out of receipts.
# Only reviewed code is accepted. Cloud permissions live outside the Node child.
_TEST = """const fs=require('node:fs'),os=require('node:os'),path=require('node:path');
function test(source){
 const dir=fs.mkdtempSync(path.join(os.tmpdir(),'roplu-'));
 try {
  fs.writeFileSync(path.join(dir,'run.test.cjs'),Buffer.from(source,'base64'),{mode:384});
  const r=require('node:child_process').spawnSync(process.execPath,
    ['--test','--test-isolation=none','run.test.cjs'],
    {env:{},cwd:dir,stdio:'ignore',timeout:TIMEOUT,killSignal:'SIGKILL'});
  return r.status===0 && !r.error;
 } finally {fs.rmSync(dir,{recursive:true,force:true});}
}
"""
_JOB = "process.exitCode=test(process.env.ROPLU_CJS)?0:1;"
_SERVICE = """let done=false;
require('node:http').createServer((req,res)=>{
 if(req.url!=='/CLAIM' || req.method!=='POST'||done){res.writeHead(404).end();return;}
 done=true;
 res.setHeader('Content-Type','application/json');
 res.end(JSON.stringify({run:'RUN',passed:test(process.env.ROPLU_CJS)}));
}).listen(Number(process.env.PORT));
"""
_LAMBDA = """exports.handler=async event=>({run:'RUN',passed:test(event.source)});"""
_FUNCTION = """module.exports=async function(context,req){
 context.res={status:200,body:{run:'RUN',passed:test(req.body.source)}};
};"""


def _script(ctx: Context, tail: str) -> str:
    return (
        (_TEST + tail)
        .replace("TIMEOUT", str(ctx.timeout * 1000))
        .replace("RUN", ctx.name)
        .replace("CLAIM", ctx.state["cloud_claim"])
        .replace("\n", " ")
    )


def _result(ctx: Context, data: Any) -> None:
    _need(
        isinstance(data, dict)
        and data.get("run") == ctx.name
        and data.get("passed") is True
    )


def _post(
    ctx: Context, host: str, path: str, header: dict[str, str], body: dict
) -> None:
    conn = http.client.HTTPSConnection(host, timeout=ctx.timeout + 15)
    try:
        conn.request(
            "POST",
            path,
            json.dumps(body),
            {"Content-Type": "application/json", **header},
        )
        response = conn.getresponse()
        _need(response.status == 200)
        data = response.read(4097)
        _need(len(data) <= 4096)
        _result(ctx, _json(data))
    finally:
        conn.close()


def _aws(ctx: Context, *args: str, timeout: int = 60) -> Any:
    text = ctx.command(
        [
            "aws",
            *args,
            "--region",
            ctx.config["region"],
            "--no-cli-pager",
            "--output",
            "json",
        ],
        timeout=timeout,
    )
    return _json(text) if text.strip() else {}


def _account(ctx: Context) -> None:
    _need(_aws(ctx, "sts", "get-caller-identity")["Account"] == ctx.config["account"])


def _lambda_arn(ctx: Context) -> str:
    return f"arn:aws:lambda:{ctx.config['region']}:{ctx.config['account']}:function:{ctx.name}"


def _lambda_present(ctx: Context) -> bool:
    match = _aws(
        ctx,
        "lambda",
        "list-functions",
        "--query",
        f"Functions[?FunctionName=='{ctx.name}'].FunctionArn",
    )
    _need(match in ([], [_lambda_arn(ctx)]))
    if not match:
        return False
    tags = _aws(ctx, "lambda", "list-tags", "--resource", _lambda_arn(ctx))["Tags"]
    _need(tags.get("roplu") == ctx.state["cloud_claim"])
    return True


def _lambda_create(ctx: Context, work: Path) -> None:
    archive = work / "function.zip"
    with zipfile.ZipFile(archive, "x") as bundle:
        bundle.writestr("index.js", _script(ctx, _LAMBDA))
    row = _aws(
        ctx,
        "lambda",
        "create-function",
        "--function-name",
        ctx.name,
        "--runtime",
        ctx.plan["service"]["runtime"],
        "--handler",
        "index.handler",
        "--role",
        ctx.config["role"],
        "--zip-file",
        "fileb://" + str(archive),
        "--timeout",
        str(ctx.timeout + 5),
        "--memory-size",
        str(ctx.plan["service"]["memory_mb"]),
        "--tags",
        "roplu=" + ctx.state["cloud_claim"],
    )
    _need(row["FunctionArn"] == _lambda_arn(ctx))
    ctx.save(cloud_created=True)
    _aws(
        ctx,
        "lambda",
        "wait",
        "function-active-v2",
        "--function-name",
        ctx.name,
        timeout=150,
    )


def _lambda_execute(ctx: Context, work: Path) -> None:
    _need(_lambda_present(ctx))
    payload = work / "input.json"
    payload.write_text(json.dumps({"source": _payload(ctx)}))
    reply = work / "result.json"
    answer = _aws(
        ctx,
        "lambda",
        "invoke",
        "--function-name",
        _lambda_arn(ctx),
        "--invocation-type",
        "RequestResponse",
        "--payload",
        "fileb://" + str(payload),
        "--cli-read-timeout",
        str(ctx.timeout + 10),
        str(reply),
        timeout=ctx.timeout + 20,
    )
    _need(answer.get("StatusCode") == 200 and "FunctionError" not in answer)
    _result(ctx, _json(reply.read_bytes()))


def _ecs_check(ctx: Context) -> None:
    c = ctx.config
    definition = _aws(
        ctx, "ecs", "describe-task-definition", "--task-definition", c["definition"]
    )["taskDefinition"]
    containers = definition["containerDefinitions"]
    _need(
        definition["taskDefinitionArn"] == c["definition"]
        and definition.get("networkMode") == "awsvpc"
    )
    _need(
        "FARGATE" in definition["compatibilities"] and not definition.get("taskRoleArn")
    )
    _need(len(containers) == 1 and containers[0].get("name") == "worker")
    item = containers[0]
    _need(re.fullmatch(_PATTERNS["image"], item["image"]))
    _need(
        not any(
            item.get(k)
            for k in (
                "entryPoint",
                "portMappings",
                "secrets",
                "mountPoints",
                "environment",
                "environmentFiles",
                "restartPolicy",
            )
        )
    )


def _stopped_task(ctx: Context) -> str:
    """A quick task can stop before an interrupted RunTask is reconciled.

    ECS requires startedBy to be the only filter, and defaults ListTasks
    to RUNNING. Search one bounded STOPPED history, never start another job.
    """
    c = ctx.config
    claim = ctx.state["cloud_claim"]
    history = _aws(
        ctx,
        "ecs",
        "list-tasks",
        "--cluster",
        c["cluster"],
        "--desired-status",
        "STOPPED",
        "--max-items",
        "100",
    )
    ids = history["taskArns"]
    _need(isinstance(ids, list) and 0 < len(ids) <= 100)
    _need(not history.get("NextToken") and not history.get("nextToken"))
    prefix = f"arn:aws:ecs:{c['region']}:{c['account']}:task/{c['cluster']}/"
    _need(
        len(set(ids)) == len(ids)
        and all(
            arn.startswith(prefix) and re.fullmatch("[0-9a-f]{32}", arn[len(prefix) :])
            for arn in ids
        )
    )
    # Project only identity fields. Task overrides can contain test payloads.
    result = _aws(
        ctx,
        "ecs",
        "describe-tasks",
        "--cluster",
        c["cluster"],
        "--tasks",
        *ids,
        "--query",
        "{failures:failures,tasks:tasks[].{taskArn:taskArn,startedBy:startedBy,taskDefinitionArn:taskDefinitionArn}}",
    )
    rows = result["tasks"]
    _need(not result.get("failures") and len(rows) == len(ids))
    _need({item["taskArn"] for item in rows} == set(ids))
    matches = [item for item in rows if item.get("startedBy") == claim]
    _need(len(matches) == 1 and matches[0]["taskDefinitionArn"] == c["definition"])
    return matches[0]["taskArn"]


def _task(ctx: Context) -> dict:
    c = ctx.config
    claim = ctx.state["cloud_claim"]
    arn = ctx.state.get("cloud_task")
    if not arn:
        ids = _aws(
            ctx, "ecs", "list-tasks", "--cluster", c["cluster"], "--started-by", claim
        )["taskArns"]
        _need(isinstance(ids, list) and len(ids) <= 1)
        arn = ids[0] if ids else _stopped_task(ctx)
    expected = f"arn:aws:ecs:{c['region']}:{c['account']}:task/{c['cluster']}/"
    _need(
        arn.startswith(expected) and re.fullmatch("[0-9a-f]{32}", arn[len(expected) :])
    )
    record = _aws(
        ctx, "ecs", "describe-tasks", "--cluster", c["cluster"], "--tasks", arn
    )
    _need(len(record["tasks"]) == 1 and not record.get("failures"))
    task = record["tasks"][0]
    _need(
        task["taskArn"] == arn
        and task["startedBy"] == claim
        and task["taskDefinitionArn"] == c["definition"]
    )
    if "cloud_task" not in ctx.state:
        ctx.save(cloud_task=arn)
    return task


def _ecs_execute(ctx: Context, work: Path) -> None:
    c = ctx.config
    claim = ctx.state["cloud_claim"]
    overrides = work / "overrides.json"
    args = {
        "containerOverrides": [
            {
                "name": "worker",
                "command": ["node", "-e", _script(ctx, _JOB)],
                "environment": [{"name": "ROPLU_CJS", "value": _payload(ctx)}],
            }
        ]
    }
    data = json.dumps(args)
    _need(len(data) <= 8192)
    overrides.write_text(data)
    network = {
        "awsvpcConfiguration": {
            "subnets": [c["subnet"]],
            "securityGroups": [c["security_group"]],
            "assignPublicIp": "DISABLED",
        }
    }
    ctx.save(cloud_submitted=True)
    r = _aws(
        ctx,
        "ecs",
        "run-task",
        "--cluster",
        c["cluster"],
        "--task-definition",
        c["definition"],
        "--launch-type",
        "FARGATE",
        "--network-configuration",
        json.dumps(network),
        "--overrides",
        "file://" + str(overrides),
        "--count",
        "1",
        "--started-by",
        claim,
        "--client-token",
        claim,
    )
    _need(len(r["tasks"]) == 1 and not r.get("failures"))
    ctx.save(cloud_task=r["tasks"][0]["taskArn"])

    def finished():
        task = _task(ctx)
        return task if task["lastStatus"] == "STOPPED" else None

    task = _wait(finished, ctx.timeout + 120)
    rows = task["containers"]
    _need(
        task.get("stopCode") == "EssentialContainerExited"
        and len(rows) == 1
        and rows[0]["name"] == "worker"
        and rows[0].get("exitCode") == 0
    )


def _ecs_remove(ctx: Context) -> None:
    if not ctx.state.get("cloud_submitted"):
        return
    task = _task(ctx)
    if task["lastStatus"] != "STOPPED":
        _aws(
            ctx,
            "ecs",
            "stop-task",
            "--cluster",
            ctx.config["cluster"],
            "--task",
            task["taskArn"],
        )
        _wait(lambda: _task(ctx)["lastStatus"] == "STOPPED", 180)


def _google(ctx: Context, *args: str, timeout: int = 60) -> Any:
    result = ctx.command(
        [
            "gcloud",
            "run",
            *args,
            "--region=" + ctx.config["region"],
            "--project=" + ctx.config["project"],
            "--quiet",
            "--format=json",
        ],
        timeout=timeout,
    )
    return _json(result) if result.strip() else None


def _google_row(ctx: Context) -> dict | None:
    kind = "jobs" if ctx.platform == "gcp-run" else "services"
    rows = _google(ctx, kind, "list", "--filter=metadata.name=" + ctx.name)
    _need(isinstance(rows, list) and len(rows) <= 1)
    if not rows:
        return None
    row = rows[0]
    meta = row["metadata"]
    _need(
        meta["name"] == ctx.name and meta["labels"]["roplu"] == ctx.state["cloud_claim"]
    )
    uid = meta["uid"]
    _need(isinstance(uid, str) and uid and uid == ctx.state.get("cloud_uid", uid))
    return row


def _google_create(ctx: Context, work: Path) -> None:
    job = ctx.platform == "gcp-run"
    env = work / "env.yaml"
    env.write_text(json.dumps({"ROPLU_CJS": _payload(ctx)}))
    args = [
        "--image=" + ctx.config["image"],
        "--service-account=" + ctx.config["identity"],
        "--command=node",
        "--args=^~^--eval=" + _script(ctx, _JOB if job else _SERVICE),
        "--env-vars-file=" + str(env),
        "--labels=roplu=" + ctx.state["cloud_claim"],
    ]
    if job:
        _google(
            ctx,
            "jobs",
            "create",
            ctx.name,
            *args,
            "--max-retries=0",
            "--parallelism=1",
            "--tasks=1",
            "--task-timeout=" + str(ctx.timeout + 10) + "s",
            timeout=240,
        )
    else:
        _google(
            ctx,
            "deploy",
            ctx.name,
            *args,
            "--ingress=internal",
            "--no-allow-unauthenticated",
            "--max-instances=1",
            "--min-instances=0",
            "--concurrency=1",
            "--timeout=" + str(ctx.timeout + 10) + "s",
            timeout=300,
        )
    row = _wait(lambda: _google_row(ctx))
    ctx.save(cloud_created=True, cloud_uid=row["metadata"]["uid"])


def _google_execute(ctx: Context) -> None:
    row = _google_row(ctx)
    _need(row)
    if ctx.platform == "gcp-run":
        # Capture the identity from this submission. A different, older
        # success under the same job name cannot satisfy this receipt.
        submitted = _google(
            ctx, "jobs", "execute", ctx.name, "--wait", timeout=ctx.timeout + 180
        )
        metadata = submitted["metadata"]
        name = metadata["name"]
        uid = metadata["uid"]
        _need(re.fullmatch(ctx.name + "-[a-z0-9-]+", name))
        _need(isinstance(uid, str) and uid)
        _need(metadata["labels"]["run.googleapis.com/job"] == ctx.name)
        ctx.save(cloud_execution=name, cloud_execution_uid=uid)
        run = _google(ctx, "jobs", "executions", "describe", name)
        observed = run["metadata"]
        _need(observed["name"] == name and observed["uid"] == uid)
        _need(observed["labels"]["run.googleapis.com/job"] == ctx.name)
        # Cloud Run does not guarantee ownerReferences. Verify the original
        # job's UID and ownership label again after execution instead.
        current = _google_row(ctx)
        _need(current and current["metadata"]["uid"] == ctx.state["cloud_uid"])
        for meta in (metadata, observed):
            labels = meta["labels"]
            if "roplu" in labels:
                _need(labels["roplu"] == ctx.state["cloud_claim"])
            if "run.googleapis.com/jobUid" in labels:
                _need(labels["run.googleapis.com/jobUid"] == ctx.state["cloud_uid"])
        executions = _google(ctx, "jobs", "executions", "list", "--job=" + ctx.name)
        _need(isinstance(executions, list) and len(executions) == 1)
        listed = executions[0]["metadata"]
        _need(listed["name"] == name and listed["uid"] == uid)
        status = run["status"]
        _need(status.get("succeededCount") == 1 and not status.get("failedCount"))
        _need(
            any(
                item.get("type") == "Completed" and item.get("status") == "True"
                for item in status["conditions"]
            )
        )
        return
    if row is None:
        raise ValueError("missing private service")
    annotations = row["metadata"]["annotations"]
    _need(annotations.get("run.googleapis.com/ingress") == "internal")
    _need(
        annotations.get("run.googleapis.com/invoker-iam-disabled", "false") == "false"
    )
    url = row["status"]["url"]
    _need(re.fullmatch(r"https://" + ctx.name + r"-[a-z0-9.-]+\.run\.app", url))
    token = ctx.command(
        [
            "gcloud",
            "auth",
            "print-identity-token",
            "--impersonate-service-account=" + ctx.config["invoker"],
            "--audiences=" + url,
            "--quiet",
        ],
        timeout=45,
    ).strip()
    _need(token and not re.search(r"\s", token))
    _post(
        ctx,
        url[8:],
        "/" + ctx.state["cloud_claim"],
        {"Authorization": "Bearer " + token},
        {},
    )


def _az(ctx: Context, *args: str, timeout: int = 90) -> Any:
    raw = ctx.command(
        [
            "az",
            *args,
            "--subscription",
            ctx.config["subscription"],
            "--output",
            "json",
            "--only-show-errors",
        ],
        timeout=timeout,
    )
    return _json(raw) if raw.strip() else None


def _group(ctx: Context) -> str:
    return f"/subscriptions/{ctx.config['subscription']}/resourceGroups/{ctx.config['group']}/providers/"


def _azure_job(ctx: Context, *args: str, timeout: int = 90) -> Any:
    return _az(
        ctx,
        "containerapp",
        "job",
        *args,
        "--resource-group",
        ctx.config["group"],
        "--name",
        ctx.name,
        timeout=timeout,
    )


def _azure_present(ctx: Context) -> bool:
    rows = _az(
        ctx,
        "containerapp",
        "job",
        "list",
        "--resource-group",
        ctx.config["group"],
        "--query",
        f"[?name=='{ctx.name}'].{{id:id,tags:tags}}",
    )
    _need(isinstance(rows, list) and len(rows) <= 1)
    if not rows:
        return False
    _need(
        rows[0]["id"].lower()
        == (_group(ctx) + "Microsoft.App/jobs/" + ctx.name).lower()
    )
    _need(rows[0]["tags"]["roplu"] == ctx.state["cloud_claim"])
    return True


def _azure_create(ctx: Context, work: Path) -> None:
    path = work / "job.yaml"
    container = dict(
        name="worker",
        image=ctx.config["image"],
        command=["node"],
        args=["-e", _script(ctx, _JOB)],
        env=[dict(name="ROPLU_CJS", value=_payload(ctx))],
        resources=dict(
            cpu=ctx.plan["service"]["cpu"], memory=ctx.plan["service"]["memory"]
        ),
    )
    config = dict(
        triggerType="Manual",
        replicaTimeout=ctx.timeout + 10,
        replicaRetryLimit=0,
        manualTriggerConfig=dict(parallelism=1, replicaCompletionCount=1),
    )
    doc = dict(
        name=ctx.name,
        location=ctx.config["location"],
        tags={"roplu": ctx.state["cloud_claim"]},
        properties=dict(
            environmentId=_group(ctx)
            + "Microsoft.App/managedEnvironments/"
            + ctx.config["environment"],
            configuration=config,
            template=dict(containers=[container]),
        ),
    )
    path.write_text(json.dumps(doc))
    row = _azure_job(ctx, "create", "--yaml", str(path), timeout=240)
    _need(row["name"] == ctx.name and row["tags"]["roplu"] == ctx.state["cloud_claim"])
    ctx.save(cloud_created=True)


def _azure_execute(ctx: Context) -> None:
    _need(_azure_present(ctx))
    name = _azure_job(ctx, "start")["name"]
    _need(re.fullmatch(ctx.name + "-[a-z0-9-]+", name))
    ctx.save(cloud_execution=name)

    def finished():
        row = _azure_job(ctx, "execution", "show", "--job-execution-name", name)
        _need(row["name"] == name)
        status = row["properties"]["status"]
        _need(status in ("Processing", "Pending", "Running", "Succeeded"))
        return status == "Succeeded"

    _wait(finished, ctx.timeout + 180)


def _app(ctx: Context) -> str:
    return _group(ctx) + "Microsoft.Web/sites/" + ctx.config["app"]


def _app_call(ctx: Context, method: str, child: str, *extra: str) -> Any:
    uri = "https://management.azure.com" + _app(ctx) + child + "?api-version=2025-03-01"
    return _az(ctx, "rest", "--method", method, "--url", uri, *extra)


def _app_host(ctx: Context) -> str:
    site = _app_call(ctx, "get", "")
    _need(site["id"].lower() == _app(ctx).lower())
    props = site["properties"]
    _need(props.get("publicNetworkAccess") == "Disabled" and props["httpsOnly"] is True)
    host = props["defaultHostName"]
    _need(
        re.fullmatch(ctx.config["app"] + r"(?:-[a-z0-9.-]+)?\.azurewebsites\.net", host)
    )
    return host


def _function_route(ctx: Context) -> str:
    return ctx.name + "/" + ctx.state["cloud_claim"]


def _function_present(ctx: Context) -> bool:
    listing = _app_call(ctx, "get", "/functions")
    _need(not listing.get("nextLink") and isinstance(listing["value"], list))
    matches = [
        r
        for r in listing["value"]
        if r["id"].lower() == (_app(ctx) + "/functions/" + ctx.name).lower()
    ]
    _need(len(matches) <= 1)
    if not matches:
        return False
    triggers = matches[0]["properties"]["config"]["bindings"]
    _need(
        any(
            b.get("type") == "httpTrigger"
            and b.get("route") == _function_route(ctx)
            and b.get("authLevel") == "function"
            for b in triggers
        )
    )
    return True


def _function_create(ctx: Context, work: Path) -> None:
    path = work / "handler.json"
    config = dict(
        scriptFile="index.js",
        bindings=[
            dict(
                type="httpTrigger",
                name="req",
                direction="in",
                methods=["post"],
                authLevel="function",
                route=_function_route(ctx),
            ),
            dict(type="http", name="res", direction="out"),
        ],
    )
    path.write_text(
        json.dumps(
            dict(
                properties=dict(
                    config=config, files={"index.js": _script(ctx, _FUNCTION)}
                )
            )
        )
    )
    _app_call(ctx, "put", "/functions/" + ctx.name, "--body", "@" + str(path))
    _wait(lambda: _function_present(ctx))
    ctx.save(cloud_created=True)


def _function_execute(ctx: Context) -> None:
    host = _app_host(ctx)
    _need(_function_present(ctx))
    keys = _app_call(ctx, "post", "/functions/" + ctx.name + "/listkeys")
    key = keys.get("properties", keys)["default"]
    _need(isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_=+-]+", key))
    _post(
        ctx,
        host,
        "/api/" + _function_route(ctx),
        {"x-functions-key": key},
        {"source": _payload(ctx)},
    )


def _present(ctx: Context) -> bool:
    if ctx.platform == "aws-lambda":
        return _lambda_present(ctx)
    if ctx.platform.startswith("gcp-"):
        return _google_row(ctx) is not None
    if ctx.platform == "azure-functions":
        return _function_present(ctx)
    _need(ctx.platform == "azure-jobs")
    return _azure_present(ctx)


def _boundary(fn):
    @wraps(fn)
    def checked(ctx: Context) -> None:
        try:
            fn(ctx)
        except (
            KeyError,
            AttributeError,
            IndexError,
            TypeError,
            OSError,
            http.client.HTTPException,
            ValueError,
        ) as exc:
            raise ValueError(
                "managed cloud operation unconfirmed (" + type(exc).__name__ + ")"
            ) from None

    return checked


@_boundary
def provision(ctx: Context) -> None:
    validate(ctx)
    _need("cloud_claim" not in ctx.state)
    if ctx.platform.startswith("aws-"):
        _account(ctx)
    if ctx.platform == "aws-ecs":
        _ecs_check(ctx)
    else:
        if ctx.platform == "azure-functions":
            _app_host(ctx)
        _need(not _present(ctx))
    ctx.save(cloud_claim=secrets.token_hex(16), cloud_scope=_scope(ctx))
    if ctx.platform == "aws-ecs":
        return  # RunTask creates and starts the single-use task atomically.
    create = {
        "aws-lambda": _lambda_create,
        "gcp-run": _google_create,
        "gcp-services": _google_create,
        "azure-functions": _function_create,
        "azure-jobs": _azure_create,
    }
    with tempfile.TemporaryDirectory(dir=ctx.directory) as tmp:
        create[ctx.platform](ctx, Path(tmp))


@_boundary
def execute(ctx: Context) -> None:
    _check_scope(ctx)
    _need(
        not ctx.state.get("cloud_execution_requested")
        and not ctx.state.get("cloud_removed")
    )
    _need(ctx.platform == "aws-ecs" or ctx.state.get("cloud_created"))
    if ctx.platform.startswith("aws-"):
        _account(ctx)
    ctx.save(cloud_execution_requested=True)
    if ctx.platform.startswith("aws-"):
        with tempfile.TemporaryDirectory(dir=ctx.directory) as tmp:
            handler = _ecs_execute if ctx.platform == "aws-ecs" else _lambda_execute
            handler(ctx, Path(tmp))
    elif ctx.platform.startswith("gcp-"):
        _google_execute(ctx)
    elif ctx.platform == "azure-functions":
        _function_execute(ctx)
    else:
        _azure_execute(ctx)
    ctx.save(cloud_passed=True)


@_boundary
def remove(ctx: Context) -> None:
    if "cloud_claim" not in ctx.state or ctx.state.get("cloud_removed"):
        return
    _check_scope(ctx)
    if ctx.platform.startswith("aws-"):
        _account(ctx)
    if ctx.platform == "aws-ecs":
        _ecs_remove(ctx)
    elif _present(ctx):
        ctx.save(cloud_delete_requested=True)
        if ctx.platform == "aws-lambda":
            _aws(ctx, "lambda", "delete-function", "--function-name", _lambda_arn(ctx))
        elif ctx.platform.startswith("gcp-"):
            kind = "jobs" if ctx.platform == "gcp-run" else "services"
            _google(ctx, kind, "delete", ctx.name, timeout=180)
        elif ctx.platform == "azure-functions":
            _app_call(ctx, "delete", "/functions/" + ctx.name)
        else:
            _azure_job(ctx, "delete", "--yes", timeout=240)
        _wait(lambda: not _present(ctx))
    else:
        # A missing row just after an unacknowledged create is not proof of deletion.
        _need(ctx.state.get("cloud_delete_requested"))
    ctx.save(cloud_removed=True)
