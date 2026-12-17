"""Experimental one-shot application workers. No inventory object is a lease."""

import base64
import http.client
import json
import os
import re
import shlex
import sys
from functools import wraps
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from roplu.provisioning.core import Context, NAME, digest
from roplu.state.documents import _object

_FIELDS = {
    "fly": {"app", "region", "image"},
    "render": {"service"},
    "huggingface": {"namespace", "image", "runtime"},
    "northflank": {"project", "plan", "image"},
    "pythonanywhere": {"region", "username"},
    "pythonanywhere-always": {"region", "username"},
    "koyeb": {"app", "image", "region"},
    "railway": {"project", "environment"},
}
SUPPORTED = tuple(_FIELDS)
_ENDPOINTS = {
    "koyeb": ("app.koyeb.com", "KOYEB_API_TOKEN"),
    "fly": ("api.machines.dev", "FLY_API_TOKEN"),
    "render": ("api.render.com", "RENDER_API_KEY"),
    "huggingface": ("huggingface.co", "HF_TOKEN"),
    "northflank": ("api.northflank.com", "NORTHFLANK_API_TOKEN"),
}
_TERMINAL = {
    "render": {"succeeded", "failed", "canceled", "cancelled"},
    "huggingface": {"COMPLETED", "CANCELED", "ERROR", "DELETED"},
}


def _check(ok: object, msg="provider evidence missing or mismatched"):
    if not ok:
        raise ValueError(msg)


def _id(s):
    _check(isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", s))
    return s


def validate(ctx: Context) -> None:
    c = ctx.config
    _check(
        NAME.fullmatch(ctx.name)
        and ctx.platform in SUPPORTED
        and set(c) == _FIELDS[ctx.platform],
        "expected exact application provider settings",
    )
    for k, v in c.items():
        _check(isinstance(v, str))
        if k == "image":
            _check(
                re.fullmatch(r"[a-z0-9][a-z0-9._/-]{0,200}@sha256:[a-f0-9]{64}", v),
                "pin the approved image digest",
            )
        else:
            _id(v)
    if ctx.platform.startswith("pythonanywhere"):
        _check(
            c["region"] in ("us", "eu")
            and re.fullmatch(r"[A-Za-z0-9_]+", c["username"])
        )
        if ctx.platform == "pythonanywhere":
            _check(ctx.timeout >= 150, "allow 150 seconds for the scheduled time")
    if ctx.platform == "huggingface":
        _check(
            c["runtime"] == "jobs", "Hugging Face execution requires Jobs, not Spaces"
        )
    _check(
        0 < ctx.test.stat().st_size <= 16384,
        "application workers support up to 16 KiB of reviewed test code",
    )


def _request(ctx, method, path, data=None, *, absent=False, raw=False):
    pa = ctx.platform.startswith("pythonanywhere")
    if pa:
        host = ("www" if ctx.config["region"] == "us" else "eu") + ".pythonanywhere.com"
        token = "PYTHONANYWHERE_API_TOKEN"
    else:
        host, token = _ENDPOINTS[ctx.platform]
    secret = os.environ.get(token)
    _check(secret, "provider authentication unavailable")
    body = None
    headers = {"Authorization": ("Token " if pa else "Bearer ") + secret}
    upload = isinstance(data, bytes)
    if upload:
        _check(pa and method == "POST" and path.endswith(".permit"))
        boundary = "roplu_" + ctx.name
        headers["Content-Type"] = "multipart/form-data; boundary=" + boundary
        body = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="content"; filename="job"\r\n\r\n'.encode()
            + data
            + f"\r\n--{boundary}--\r\n".encode()
        )
    elif data is not None:
        headers["Content-Type"] = (
            "application/x-www-form-urlencoded" if pa else "application/json"
        )
        body = (urlencode(data) if pa else json.dumps(data)).encode()
    conn = http.client.HTTPSConnection(host, timeout=min(ctx.timeout, 12))
    try:
        conn.request(method, path, body=body, headers=headers)
        res = conn.getresponse()
        data = res.read(2**20 + 1)
        _check(len(data) <= 2**20, "provider response exceeded limit")
        if absent and res.status == 404:
            return None
        _check(200 <= res.status < 300, "provider operation rejected")
        if upload:
            _check(res.status == 201, "task file creation not confirmed")
            return {}
        if raw:
            return data
        if method != "GET" and not data:
            return {}
        obj = json.loads(data, object_pairs_hook=_object)
        _check(isinstance(obj, (list, dict)))
        return obj
    except (OSError, http.client.HTTPException, UnicodeError, json.JSONDecodeError):
        raise ValueError("provider response unavailable") from None
    finally:
        conn.close()


def _poll(ctx, read, seconds=None):
    deadline = time.monotonic() + (ctx.timeout if seconds is None else seconds)
    while True:
        got = read()
        if got:
            return got
        remaining = deadline - time.monotonic()
        _check(remaining > 0, "provider completion unconfirmed")
        time.sleep(min(remaining, 2))


def _approved(ctx):
    _check(not ctx.test.is_symlink() and ctx.test.is_file(), "nonregular job input")
    with ctx.test.open("rb") as stream:
        source = stream.read(16385)
    _check(
        0 < len(source) <= 16384 and digest(source) == ctx.plan.get("test_sha256"),
        "test differs from approved input",
    )
    return source


def _node(ctx, *, confirm=False):
    # Keep untrusted source out of command grammar. Always use node --test.
    payload = base64.b64encode(_approved(ctx)).decode()
    script = (
        'const fs=require("node:fs"),dir=fs.mkdtempSync(require("node:os").tmpdir()+"/roplu-");'
        'try{fs.writeFileSync(dir+"/run.test.cjs",Buffer.from(process.argv[1],"base64"));'
        'const r=require("node:child_process").spawnSync(process.execPath,["--test","run.test.cjs"],'
        '{cwd:dir,env:{},stdio:"ignore",killSignal:"SIGKILL",timeout:'
        + str(ctx.timeout * 1000)
        + "});"
        "process.exitCode=r.status===0?0:1}finally{fs.rmSync(dir,{recursive:true,force:true})}"
    )
    if confirm:
        # A shell with an empty stdin exits zero without ever starting Node.
        # Check the received bytes before running, then report only after cleanup.
        script = (
            'const actual=require("node:crypto").createHash("sha256")'
            '.update(Buffer.from(process.argv[1],"base64")).digest("hex");'
            "if(actual!==process.argv[3])process.exit(2);"
            + script
            + 'if(process.exitCode===0)console.log("roplu-node-v1",process.argv[2],actual)'
        )
        return ["node", "-e", script, "--", payload, ctx.name, ctx.plan["test_sha256"]]
    return ["node", "-e", script, "--", payload, ctx.name]


def _shell_input(ctx):
    return ("exec " + shlex.join(_node(ctx, confirm=True)) + "\n").encode()


def _confirm_shell(ctx, output):
    expected = f"roplu-node-v1 {ctx.name} {ctx.plan['test_sha256']}"
    _check(
        output in (expected, expected + "\n", expected + "\r\n"),
        "missing or mismatched Node execution result",
    )
    ctx.save(node_result_sha256=digest(expected.encode()))


def _base(ctx):
    c = ctx.config
    if ctx.platform == "fly":
        return "/v1/apps/" + c["app"] + "/machines"
    if ctx.platform == "render":
        return "/v1/services/" + c["service"] + "/jobs"
    if ctx.platform == "huggingface":
        return "/api/jobs/" + c["namespace"]
    if ctx.platform == "northflank":
        return "/v1/projects/" + c["project"] + "/jobs"
    return (
        "/api/v0/user/"
        + c["username"]
        + ("/schedule/" if ctx.platform == "pythonanywhere" else "/always_on/")
    )


def _path(ctx):
    return (
        _base(ctx)
        + ("" if ctx.platform.startswith("pythonanywhere") else "/")
        + _id(ctx.state["resource"])
        + ("/" if ctx.platform.startswith("pythonanywhere") else "")
    )


def _owned(ctx, obj):
    _check(isinstance(obj, dict))
    if ctx.platform == "northflank":
        obj = obj["data"]
        _check(ctx.state["uid"] == obj["uid"])
    _check(str(obj["id"]) == ctx.state["resource"])
    if ctx.platform == "fly":
        _check(
            obj["name"] == ctx.name
            and obj["config"]["metadata"]["roplu"] == ctx.name
            and obj["instance_id"] == ctx.state["version"]
        )
    elif ctx.platform == "render":
        _check(
            obj["serviceId"] == ctx.config["service"]
            and digest(obj["startCommand"].encode()) == ctx.state["command_hash"]
        )
    elif ctx.platform == "huggingface":
        _check(
            isinstance(obj["command"], list)
            and digest(shlex.join(obj["command"]).encode()) == ctx.state["command_hash"]
            and obj["owner"]["name"] == ctx.config["namespace"]
        )
    elif ctx.platform.startswith("pythonanywhere"):
        _check(obj["description"] == ctx.name and obj["command"] == _pa_command(ctx))
    return obj


def _inspect(ctx, absent=False):
    obj = _request(ctx, "GET", _path(ctx), absent=absent)
    return None if obj is None else _owned(ctx, obj)


def _pa_path(ctx):
    home = "/home/" + ctx.config["username"] + "/." + ctx.name
    return "/api/v0/user/" + ctx.config["username"] + "/files/path" + home


def _pa_launch_file(ctx):
    """One-use task runner. Emit a receipt only after the entire group has ended."""
    # One in-process test runner with no child-process or worker permission.
    payload = base64.b64encode(_approved(ctx)).decode()
    return (
        f"""import base64, os, pathlib, shutil, subprocess, tempfile
with tempfile.TemporaryDirectory() as work:
    directory=pathlib.Path(work).resolve()
    (directory/"run.test.cjs").write_bytes(base64.b64decode({payload!r}))
    child=subprocess.Popen([shutil.which("node"),"--permission","--allow-fs-read="+str(directory),
        "--test","--test-isolation=none","run.test.cjs"],start_new_session=True,
        cwd=directory,env={{}},stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        rc=child.wait(timeout={ctx.timeout})
    except subprocess.TimeoutExpired:
        os.killpg(child.pid,9)
        child.wait(timeout=10)
        rc=124
    try:
        os.killpg(child.pid,0)
    except ProcessLookupError:
        pass
    else:
        raise RuntimeError("process group still running")
with open(base+".result","x") as stream:
    stream.write({ctx.name!r}+" "+str(0 if rc==0 else 1))
"""
    ).encode()


def _pa_command(ctx):
    # Taking an exclusive link, then consuming its source, stays single-use
    # even if a delayed provider restart arrives after both files are deleted.
    home = "/home/" + ctx.config["username"] + "/." + ctx.name
    code = (
        f'import hashlib,os;base={home!r};os.umask(63);p=base+".permit";l=base+".lock";'
        'os.link(p,l);os.unlink(p);code=open(l,"rb").read();'
        f"hashlib.sha256(code).hexdigest()=={ctx.state['permit_hash']!r} or exit(1);exec(code)"
    )
    return shlex.join(["python3", "-I", "-c", code])


def _pa_file(ctx, suffix):
    return _request(ctx, "GET", _pa_path(ctx) + suffix, absent=True, raw=True)


def _pa_body(ctx):
    for suffix in (".lock", ".result", ".permit"):
        _check(_pa_file(ctx, suffix) is None, "task file already exists")
    content = _pa_launch_file(ctx)
    ctx.save(permit_hash=digest(content))
    _request(ctx, "POST", _pa_path(ctx) + ".permit", content)
    _check(_pa_file(ctx, ".permit") == content, "unconfirmed task permit")
    body = {"command": _pa_command(ctx), "description": ctx.name, "enabled": "true"}
    if ctx.platform == "pythonanywhere":
        when = datetime.now(UTC) + timedelta(minutes=2)
        body.update(interval="daily", hour=str(when.hour), minute=str(when.minute))
    return body


def _pa_cleanup_files(ctx):
    # Revoke an unconsumed permit first. If a task consumed it instead, we
    # require both the lock and a receipt attesting process-group termination.
    for suffix in (".permit", ".lock"):
        content = _pa_file(ctx, suffix)
        if content is not None:
            _check(digest(content) == ctx.state["permit_hash"], "different task file")
            if suffix == ".permit":
                ctx.save(revoking=True)
                _request(ctx, "DELETE", _pa_path(ctx) + suffix)
                ctx.save(revoked=True)
            else:
                ctx.save(lock_seen=True)
    _check(_pa_file(ctx, ".permit") is None)
    if not ctx.state.get("lock_seen"):
        _check(ctx.state.get("revoked"), "unable to confirm permit revocation")
        _check(_pa_file(ctx, ".result") is None)
        return
    result = _pa_file(ctx, ".result")
    if result is not None:
        _check(
            result in ((ctx.name + " 0").encode(), (ctx.name + " 1").encode()),
            "unconfirmed process exit",
        )
        ctx.save(result_seen=True)
        _request(ctx, "DELETE", _pa_path(ctx) + ".result")
    _check(ctx.state.get("result_seen"), "no confirmation that the task exited")
    _check(_pa_file(ctx, ".result") is None)
    lock = _pa_file(ctx, ".lock")
    if lock is not None:
        _check(digest(lock) == ctx.state["permit_hash"])
        ctx.save(unlocking=True)
        _request(ctx, "DELETE", _pa_path(ctx) + ".lock")
    _check(
        ctx.state.get("unlocking") and _pa_file(ctx, ".lock") is None,
        "task lock removal unconfirmed",
    )


def _delete_owned(ctx, path, present):
    if present():
        ctx.save(deleting=path)
        _request(ctx, "DELETE", path)
        _poll(ctx, lambda: not present())
    else:
        _check(
            ctx.state.get("deleting") == path, "missing resource before owned deletion"
        )


def _create(ctx):
    p, c = ctx.platform, ctx.config
    command = _node(ctx)
    if p == "fly":
        body = {
            "name": ctx.name,
            "region": c["region"],
            "skip_launch": True,
            "config": {
                "image": c["image"],
                "init": {"exec": command},
                "metadata": {"roplu": ctx.name},
                "guest": {
                    k: ctx.plan["service"][k] for k in ("cpu_kind", "cpus", "memory_mb")
                },
                "restart": {"policy": "no"},
                "services": [],
            },
        }
    elif p == "render":
        body = {"startCommand": shlex.join(command)}
    elif p == "huggingface":
        body = {
            "command": command,
            "arguments": [],
            "environment": {},
            "flavor": ctx.plan["service"]["flavor"],
            "dockerImage": c["image"],
            "timeoutSeconds": ctx.timeout,
        }
    elif p == "northflank":
        body = {
            "name": ctx.name,
            "description": ctx.name,
            "billing": {"deploymentPlan": c["plan"]},
            "deployment": {
                "external": {"imagePath": c["image"]},
                "docker": {
                    "configType": "customEntrypointCustomCommand",
                    "customEntrypoint": "node",
                    "customCommand": shlex.join(command[1:]),
                },
            },
            "settings": {
                "backoffLimit": 0,
                "activeDeadlineSeconds": ctx.timeout,
                "runOnSourceChange": "never",
            },
        }
    else:
        body = _pa_body(ctx)
    ctx.save(submitting=True, command_hash=digest(shlex.join(command).encode()))
    obj = _request(ctx, "POST", _base(ctx), body)
    extra = {}
    row = obj
    if p == "fly":
        extra["version"] = _id(row["instance_id"])
    elif p == "northflank":
        row = obj["data"]
        if "uid" not in row:
            row = _request(ctx, "GET", _base(ctx) + "/" + ctx.name)["data"]
            _check(row["description"] == ctx.name)
            obj = {"data": row}
        extra["uid"] = _id(row["uid"])
        _check(row["id"] == ctx.name)
    resource = row["id"]
    _check(type(resource) in (str, int))
    ctx.save(resource=_id(str(resource)), **extra)
    if not p.startswith("pythonanywhere"):
        _owned(ctx, obj)
    _inspect(ctx)


def _finish(ctx, obj):
    if ctx.platform == "render":
        status = obj["status"]
        success = "succeeded"
    else:
        status = obj["status"]["stage"]
        success = "COMPLETED"
    if status not in _TERMINAL[ctx.platform]:
        return False
    ctx.save(terminal=status)
    _check(status == success, "job failed or was canceled")
    return True


def _fly_done(ctx):
    machine = _inspect(ctx)
    if machine["state"] != "stopped":
        return False
    events = [
        e["request"]["exit_event"] for e in machine["events"] if e["type"] == "exit"
    ]
    _check(len(events) == 1, "expected one machine exit")
    event = events[0]
    _check(
        not any(
            event.get(k)
            for k in ("oom_killed", "requested_stop", "signal", "guest_signal")
        )
    )
    code = event["guest_exit_code"]
    _check(type(code) is int and code == 0, "machine did not exit successfully")
    return True


def _nf_done(ctx):
    _inspect(ctx)
    runs = _request(ctx, "GET", _path(ctx) + "/runs")["data"]["runs"]
    if not runs:
        return False
    _check(len(runs) == 1 and runs[0]["id"] == ctx.state["run_id"])
    status = runs[0]["status"]
    if status == "RUNNING":
        return False
    _check(status == "SUCCESS" and runs[0]["active"] == 0, "job failed")
    return True


def _rail(ctx, *args, stdin=None):
    c = ctx.config
    return ctx.command(
        [
            "railway",
            "sandbox",
            "--project",
            c["project"],
            "--environment",
            c["environment"],
            *args,
        ],
        stdin=stdin,
        cwd=ctx.directory,
    )


def _rail_status(ctx):
    # The provider truncates a list at 100. An empty page cannot prove deletion.
    rows = json.loads(_rail(ctx, "list", "--all", "--json"), object_pairs_hook=_object)
    _check(isinstance(rows, list))
    matches = [r for r in rows if r["id"] == ctx.state["resource"]]
    _check(len(matches) == 1, "no unique Railway sandbox record")
    entry = matches[0]
    _check(entry["createdAt"] == ctx.state["created_at"])
    return entry["status"]


# Keep optional SDK imports and output in a bounded subprocess. Never delete an app.
_KOYEB = r"""
import json,sys
from koyeb import Sandbox
msg=json.load(sys.stdin)
common=dict(app_id=msg["app"],name=msg["name"],host="https://app.koyeb.com")
if msg["action"]=="create":
    s=Sandbox.create(**common,image=msg["image"],region=msg["region"],wait_ready=False,
        block_network=True,enable_mesh=False,delete_after_delay=max(300,msg["timeout"]+120))
    print(json.dumps(s.id))
else:
    matches=[s for s in Sandbox.list(**common) if msg["resource"] is None or s.id==msg["resource"]]
    if msg["action"]=="list":
        print(json.dumps([s.id for s in matches]))
    else:
        if len(matches)!=1:
            raise ValueError("missing sandbox")
        s=Sandbox.get_from_id(msg["resource"],host=common["host"])
        s.wait_ready(timeout=msg["timeout"])
        result=s.exec(msg["command"],timeout=msg["timeout"],stream=False)
        print(json.dumps(result.success))
"""


def _koy(ctx, action):
    msg = dict(
        ctx.config,
        action=action,
        name=ctx.name,
        timeout=ctx.timeout,
        resource=ctx.state.get("resource"),
    )
    if action == "exec":
        msg["command"] = shlex.join(_node(ctx))
    return json.loads(
        ctx.command(
            [sys.executable, "-I", "-c", _KOYEB],
            stdin=json.dumps(msg).encode(),
            cwd=ctx.directory,
        )
    )


def _koy_present(ctx):
    resource = _id(ctx.state["resource"])
    body = _request(ctx, "GET", "/v1/services/" + resource, absent=True)
    if body is None:
        return False
    service = body["service"]
    _check(
        service["id"] == resource
        and service["app_id"] == ctx.config["app"]
        and service["name"] == ctx.name
    )
    return True


def _evidence(fn):
    @wraps(fn)
    def guard(ctx):
        try:
            return fn(ctx)
        except (
            KeyError,
            IndexError,
            TypeError,
            AttributeError,
            UnicodeError,
            json.JSONDecodeError,
        ) as exc:
            raise ValueError("unexpected provider response") from exc

    return guard


@_evidence
def provision(ctx: Context) -> None:
    p = ctx.platform
    _check(
        not ctx.state.get("submitting") and not ctx.state.get("permit_hash"),
        "submission already attempted",
    )
    _approved(ctx)
    if p == "railway":
        ctx.save(submitting=True)
        row = json.loads(
            _rail(ctx, "create", "--no-wait", "--idle-timeout-minutes", "10", "--json"),
            object_pairs_hook=_object,
        )
        _check(
            row["projectId"] == ctx.config["project"]
            and row["environmentId"] == ctx.config["environment"]
        )
        ctx.save(resource=_id(row["id"]), created_at=row["createdAt"])
    elif p == "koyeb":
        _check(os.environ.get("KOYEB_API_TOKEN"), "Koyeb authentication required")
        ctx.command([sys.executable, "-I", "-c", "from koyeb import Sandbox"])
        ctx.save(submitting=True)
        ctx.save(resource=_id(_koy(ctx, "create")))
        _check(_koy_present(ctx))
    else:
        token = (
            "PYTHONANYWHERE_API_TOKEN"
            if p.startswith("pythonanywhere")
            else _ENDPOINTS[p][1]
        )
        _check(os.environ.get(token), "provider authentication unavailable")
        _create(ctx)


@_evidence
def execute(ctx: Context) -> None:
    p = ctx.platform
    _check(
        ctx.state.get("resource")
        and not ctx.state.get("removed")
        and not ctx.state.get("started"),
        "no fresh resource to start",
    )
    _approved(ctx)
    ctx.save(started=True)
    if p == "fly":
        machine = _inspect(ctx)
        _check(
            machine["state"] in {"created", "stopped"}
            and not any(event["type"] == "exit" for event in machine.get("events", []))
        )
        _request(ctx, "POST", _path(ctx) + "/start")
        _poll(ctx, lambda: _fly_done(ctx))
    elif p in _TERMINAL:
        _poll(ctx, lambda: _finish(ctx, _inspect(ctx)))
    elif p == "northflank":
        _inspect(ctx)
        run = _request(ctx, "POST", _path(ctx) + "/runs", {})["data"]
        ctx.save(run_id=_id(run["id"]))
        _poll(ctx, lambda: _nf_done(ctx))
    elif p == "railway":

        def ready():
            status = _rail_status(ctx)
            _check(status in ("RUNNING", "CREATING"))
            return status == "RUNNING"

        _poll(ctx, ready)
        output = _rail(
            ctx,
            "exec",
            "--id",
            _id(ctx.state["resource"]),
            "--timeout",
            str(ctx.timeout),
            "--",
            "sh",
            "-s",
            stdin=_shell_input(ctx),
        )
        _confirm_shell(ctx, output)
    elif p == "koyeb":
        _check(
            _koy_present(ctx) and _koy(ctx, "exec") is True, "sandbox test unsuccessful"
        )
    else:
        result = _poll(ctx, lambda: _pa_file(ctx, ".result"))
        _check(
            result == (ctx.name + " 0").encode(),
            "PythonAnywhere result did not show success",
        )
    ctx.save(exit_code=0)


@_evidence
def remove(ctx: Context) -> None:
    if ctx.state.get("removed"):
        return
    if not ctx.state.get("submitting"):
        if ctx.state.get("permit_hash") and ctx.platform.startswith("pythonanywhere"):
            _pa_cleanup_files(ctx)
            ctx.save(removed=True)
        return
    p = ctx.platform
    if not ctx.state.get("resource") and p == "fly":
        rows = _request(ctx, "GET", _base(ctx) + "?metadata.roplu=" + ctx.name)
        _check(len(rows) == 1 and rows[0]["name"] == ctx.name)
        ctx.save(resource=_id(rows[0]["id"]), version=_id(rows[0]["instance_id"]))
    if not ctx.state.get("resource") and p == "northflank":
        row = _request(ctx, "GET", _base(ctx) + "/" + ctx.name)["data"]
        _check(row["description"] == ctx.name and row["id"] == ctx.name)
        ctx.save(resource=ctx.name, uid=_id(row["uid"]))
    if not ctx.state.get("resource") and p == "koyeb":
        matches = _koy(ctx, "list")
        _check(isinstance(matches, list) and len(matches) == 1)
        ctx.save(resource=_id(matches[0]))
    if not ctx.state.get("resource") and p.startswith("pythonanywhere"):
        rows = [
            r
            for r in _request(ctx, "GET", _base(ctx))
            if r.get("description") == ctx.name and r.get("command") == _pa_command(ctx)
        ]
        _check(len(rows) == 1, "task submission remains unconfirmed")
        ctx.save(resource=_id(str(rows[0]["id"])))
    _check(
        ctx.state.get("resource"),
        "lost submission response, review provider history before closing",
    )
    if p == "railway":
        status = _rail_status(ctx)
        if status not in ("DESTROYED", "DESTROYING"):
            ctx.save(deleting=ctx.state["resource"])
            _rail(ctx, "destroy", _id(ctx.state["resource"]))
        _poll(ctx, lambda: _rail_status(ctx) == "DESTROYED")
    elif p == "koyeb":
        _delete_owned(
            ctx, "/v1/services/" + _id(ctx.state["resource"]), lambda: _koy_present(ctx)
        )
    elif p.startswith("pythonanywhere"):
        _delete_owned(ctx, _path(ctx), lambda: _inspect(ctx, True) is not None)
        _pa_cleanup_files(ctx)
    elif p in _TERMINAL:

        def stage():
            obj = _inspect(ctx)
            status = obj["status"] if p == "render" else obj["status"]["stage"]
            return status if status in _TERMINAL[p] else None

        if not stage():
            ctx.save(canceling=ctx.state["resource"])
            _request(ctx, "POST", _path(ctx) + "/cancel")
        ctx.save(terminal=_poll(ctx, stage))
    else:
        _delete_owned(
            ctx,
            _path(ctx) + ("?force=true" if p == "fly" else ""),
            lambda: _inspect(ctx, True) is not None,
        )
    ctx.save(removed=True)
