"""One private GitHub workload attached to an immutable, operator-reviewed tag."""

from __future__ import annotations
import base64
from functools import wraps
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any

from roplu.provisioning.core import Context
from roplu.state.documents import _object

SUPPORTED = ("github-actions", "github-codespaces")
WORKFLOW = "roplu-test.yml"
WORKFLOW_SHA256 = "2f404a18cbf0825360c706f667a9d7e9b0e4bf5befe0a3fef2ef436396ef0684"
FILE = ".github/workflows/" + WORKFLOW
DEVCONTAINER = ".devcontainer/devcontainer.json"
API = "2026-03-10"


def _need(value: Any) -> None:
    if not value:
        raise ValueError("GitHub identity, private scope or completion not confirmed")


def _positive(value: Any) -> int:
    _need(type(value) is int and value > 0)
    return value


def _boundary(fn):
    @wraps(fn)
    def checked(ctx: Context) -> None:
        try:
            fn(ctx)
        except (
            AttributeError,
            TypeError,
            KeyError,
            IndexError,
            OSError,
            ValueError,
        ) as exc:
            raise ValueError(
                "GitHub operation unconfirmed (" + type(exc).__name__ + ")"
            ) from None

    return checked


def _actions(ctx: Context) -> bool:
    return ctx.platform == "github-actions"


def _repo(ctx: Context) -> str:
    return "repos/" + ctx.config["repository"]


def _api(ctx: Context, path: str, method: str = "GET", body: dict | None = None) -> Any:
    cmd = [
        "gh",
        "api",
        "--hostname",
        "github.com",
        "-H",
        "X-GitHub-Api-Version: " + API,
        "--method",
        method,
        path,
    ]
    if body is not None:
        cmd += ["--input", "-"]
    text = ctx.command(
        cmd, stdin=json.dumps(body).encode() if body is not None else None, timeout=45
    )
    return json.loads(text, object_pairs_hook=_object) if text.strip() else None


def _get(ctx: Context, suffix: str) -> Any:
    return _api(ctx, _repo(ctx) + "/" + suffix)


def _digest(ctx: Context) -> str:
    _need(
        ctx.test.is_file()
        and not ctx.test.is_symlink()
        and 0 < ctx.test.stat().st_size <= 262144
    )
    digest = sha256(ctx.test.read_bytes()).hexdigest()
    _need(ctx.plan.get("test_sha256", digest) == digest)
    return digest


def validate(ctx: Context) -> None:
    cfg = ctx.config
    fields = {"repository", "repository_id", "tag", "commit"}
    if _actions(ctx):
        fields.add("free_minutes_confirmed")
        _need(cfg.get("free_minutes_confirmed") is True)
    else:
        fields |= {"machine", "devcontainer_sha256"}
        _need(
            isinstance(cfg.get("machine"), str)
            and re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", cfg["machine"])
        )
        _need(
            isinstance(cfg.get("devcontainer_sha256"), str)
            and re.fullmatch("[a-f0-9]{64}", cfg["devcontainer_sha256"])
        )
    _need(ctx.platform in SUPPORTED and set(cfg) == fields and 15 <= ctx.timeout <= 300)
    _need(re.fullmatch("roplu-[a-f0-9]{16}", ctx.name))
    _positive(cfg["repository_id"])
    for field, regex in {
        "repository": r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9][A-Za-z0-9._-]{0,99}",
        "tag": r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}",
        "commit": "[a-f0-9]{40}",
    }.items():
        _need(
            isinstance(cfg[field], str)
            and re.fullmatch(regex, cfg[field])
            and ".." not in cfg[field]
        )
    _digest(ctx)


def _owner(ctx: Context) -> int:
    _need(os.environ.get("GH_HOST", "github.com") == "github.com")
    repo = _api(ctx, _repo(ctx))
    _need(
        repo["id"] == ctx.config["repository_id"]
        and repo["private"] is True
        and repo["full_name"] == ctx.config["repository"]
    )
    owner = _positive(_api(ctx, "user")["id"])
    _need(ctx.state.get("gh_owner", owner) == owner)
    return owner


def _contents(ctx: Context, file: str, expected: str) -> None:
    row = _get(ctx, "contents/" + file + "?ref=" + ctx.config["commit"])
    _need(
        row["type"] == "file"
        and row["path"] == file
        and row["encoding"] == "base64"
        and not row.get("target")
    )
    raw = base64.b64decode("".join(row["content"].split()), validate=True)
    _need(sha256(raw).hexdigest() == expected)


def _target(ctx: Context) -> None:
    cfg = ctx.config
    tag = cfg["tag"]
    release = _get(ctx, "releases/tags/" + tag)
    _need(
        release["immutable"] is True
        and release["tag_name"] == tag
        and release["draft"] is False
    )
    ref = _get(ctx, "git/ref/tags/" + tag)
    _need(
        ref["ref"] == "refs/tags/" + tag
        and ref["object"]["type"] == "commit"
        and ref["object"]["sha"] == cfg["commit"]
    )
    _need(_get(ctx, "git/matching-refs/heads/" + tag) == [])
    _contents(ctx, "roplu.test.cjs", _digest(ctx))
    if _actions(ctx):
        _contents(ctx, FILE, WORKFLOW_SHA256)
    else:
        _contents(ctx, DEVCONTAINER, cfg["devcontainer_sha256"])


def _poll(fn, seconds: int):
    deadline = time.monotonic() + seconds
    while True:
        if result := fn():
            return result
        if time.monotonic() >= deadline:
            raise ValueError("GitHub resource did not settle")
        time.sleep(5)


def _title(ctx: Context) -> str:
    return "Roplu " + ctx.name + " " + ctx.state["gh_digest"]


def _run(ctx: Context) -> dict:
    run_id = ctx.state.get("gh_run_id")
    if run_id is None:
        workflow = _positive(ctx.state["gh_workflow_id"])
        payload = _get(
            ctx,
            f"actions/workflows/{workflow}/runs?event=workflow_dispatch&head_sha="
            + ctx.config["commit"]
            + "&per_page=100",
        )
        rows = payload["workflow_runs"]
        _need(len(rows) == payload["total_count"])
        matches = [r for r in rows if r["display_title"] == _title(ctx)]
        _need(len(matches) == 1)
        run_id = matches[0]["id"]
    row = _get(ctx, f"actions/runs/{_positive(run_id)}")
    _need(
        row["id"] == run_id
        and row["workflow_id"] == ctx.state["gh_workflow_id"]
        and row["display_title"] == _title(ctx)
    )
    _need(
        row["event"] == "workflow_dispatch"
        and row["run_attempt"] == 1
        and row["head_sha"] == ctx.config["commit"]
    )
    _need(
        row["actor"]["id"] == ctx.state["gh_owner"]
        and row["repository"]["id"] == ctx.config["repository_id"]
    )
    if "gh_run_id" not in ctx.state:
        ctx.save(gh_run_id=run_id)
    return row


def _run_done(ctx: Context) -> dict | None:
    run = _run(ctx)
    return run if run["status"] == "completed" else None


def _execute_actions(ctx: Context) -> None:
    cfg = ctx.config
    _target(ctx)
    workflow = _positive(ctx.state["gh_workflow_id"])
    payload = {
        "ref": cfg["tag"],
        "inputs": dict(
            run=ctx.name,
            digest=ctx.state["gh_digest"],
            commit=cfg["commit"],
            seconds=str(ctx.timeout),
        ),
    }
    ctx.save(gh_dispatched=True)
    answer = _api(
        ctx, _repo(ctx) + f"/actions/workflows/{workflow}/dispatches", "POST", payload
    )
    ctx.save(gh_run_id=_positive(answer["workflow_run_id"]))
    run = _poll(lambda: _run_done(ctx), ctx.timeout + 180)
    _need(run["conclusion"] == "success")
    listing = _get(ctx, f"actions/runs/{run['id']}/attempts/1/jobs")
    _need(listing["total_count"] == 1 and len(listing["jobs"]) == 1)
    job = listing["jobs"][0]
    _need(
        job["run_id"] == run["id"]
        and job["status"] == "completed"
        and job["conclusion"] == "success"
    )
    steps = [s for s in job["steps"] if s["name"] == "Run reviewed Roplu test"]
    _need(len(steps) == 1 and steps[0]["conclusion"] == "success")
    ctx.save(gh_job_id=_positive(job["id"]))


def _space(ctx: Context) -> dict | None:
    listing = _get(ctx, "codespaces?per_page=100")
    rows = listing["codespaces"]
    _need(isinstance(rows, list) and len(rows) == listing["total_count"])
    matches = [
        r
        for r in rows
        if r.get("display_name") == ctx.name
        or ("gh_space_id" in ctx.state and r["id"] == ctx.state["gh_space_id"])
    ]
    _need(len(matches) <= 1)
    if not matches:
        return None
    row = matches[0]
    _need(
        row["owner"]["id"] == ctx.state["gh_owner"]
        and row["repository"]["id"] == ctx.config["repository_id"]
    )
    _need(
        row["display_name"] == ctx.name
        and row["id"] == ctx.state.get("gh_space_id", row["id"])
    )
    _need(
        re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{1,127}", row["name"])
        and row["name"] == ctx.state.get("gh_space_name", row["name"])
    )
    return row


def _ready(ctx: Context) -> dict | None:
    row = _space(ctx)
    if row is None:
        return None
    _need(row["state"] not in ("Failed", "Deleted", "Shutdown", "Unavailable"))
    return row if row["state"] == "Available" else None


def _create_space(ctx: Context) -> None:
    _need(_space(ctx) is None)
    args = dict(
        ref="refs/tags/" + ctx.config["tag"],
        machine=ctx.config["machine"],
        display_name=ctx.name,
        devcontainer_path=DEVCONTAINER,
        multi_repo_permissions_opt_out=True,
        idle_timeout_minutes=10,
        retention_period_minutes=1,
    )
    ctx.save(gh_dispatched=True)
    row = _api(ctx, _repo(ctx) + "/codespaces", "POST", args)
    ctx.save(gh_space_id=_positive(row["id"]), gh_space_name=row["name"])
    _poll(lambda: _ready(ctx), 300)


# The remote command is fixed. Test source is already in the exact approved commit.
_REMOTE = """const fs = require('node:fs'), cp = require('node:child_process');
const plan = PLAN;
const cwd = '/workspaces/'+plan.repo;
const file = cwd+'/roplu.test.cjs';
if(cp.execFileSync('git',['rev-parse','HEAD'],{cwd,encoding:'utf8'}).trim()!==plan.commit
 || !fs.lstatSync(file).isFile()
 || require('node:crypto').createHash('sha256').update(fs.readFileSync(file)).digest('hex')!==plan.digest)
 process.exit(2);
const run = cp.spawnSync(process.execPath,['--test','roplu.test.cjs'],
 {cwd,env:{},stdio:'ignore',timeout:plan.timeout,killSignal:'SIGKILL'});
if (run.status!==0 || run.error) process.exit(1);
process.stdout.write(JSON.stringify({run:plan.run,digest:plan.digest}));
"""


def _execute_space(ctx: Context) -> None:
    space = _ready(ctx)
    if not space:
        raise ValueError("private workspace unavailable")
    data = dict(
        repo=ctx.config["repository"].split("/")[1],
        commit=ctx.config["commit"],
        run=ctx.name,
        digest=ctx.state["gh_digest"],
        timeout=1000 * ctx.timeout,
    )
    with tempfile.TemporaryDirectory(dir=ctx.directory) as td:
        key = str(Path(td) / "session")
        ctx.command(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], timeout=20
        )
        cmd = [
            "gh",
            "codespace",
            "ssh",
            "-c",
            space["name"],
            "--",
            "-T",
            "-i",
            key,
            "-o",
            "BatchMode=yes",
            "node -",
        ]
        answer = ctx.command(
            cmd,
            stdin=_REMOTE.replace("PLAN", json.dumps(data)).encode(),
            timeout=ctx.timeout + 90,
        )
        _need(
            json.loads(answer, object_pairs_hook=_object)
            == dict(run=ctx.name, digest=data["digest"])
        )


@_boundary
def provision(ctx: Context) -> None:
    validate(ctx)
    _need("gh_owner" not in ctx.state)
    actor = _owner(ctx)
    _target(ctx)
    ctx.save(gh_owner=actor, gh_digest=_digest(ctx))
    if _actions(ctx):
        workflow = _get(ctx, "actions/workflows/" + WORKFLOW)
        _need(workflow["state"] == "active" and workflow["path"] == FILE)
        ctx.save(gh_workflow_id=_positive(workflow["id"]))
    else:
        _create_space(ctx)


@_boundary
def execute(ctx: Context) -> None:
    _need(
        not ctx.state.get("gh_started")
        and not ctx.state.get("gh_removed")
        and ctx.state["gh_digest"] == _digest(ctx)
    )
    _owner(ctx)
    ctx.save(gh_started=True)
    if _actions(ctx):
        _execute_actions(ctx)
    else:
        _execute_space(ctx)
    ctx.save(gh_passed=True)


@_boundary
def remove(ctx: Context) -> None:
    if not ctx.state.get("gh_dispatched") or ctx.state.get("gh_removed"):
        return
    _owner(ctx)
    if _actions(ctx):
        run = _run(ctx)
        if run["status"] != "completed":
            _api(ctx, _repo(ctx) + f"/actions/runs/{run['id']}/cancel", "POST")
            run = _poll(lambda: _run_done(ctx), 180)
        ctx.save(gh_terminal=run["conclusion"])
    else:
        row = _space(ctx)
        if row is None:
            _need(ctx.state.get("gh_delete_requested"))
        else:
            ctx.save(
                gh_delete_requested=True,
                gh_space_id=_positive(row["id"]),
                gh_space_name=row["name"],
            )
            _api(ctx, "user/codespaces/" + row["name"], "DELETE")
            _poll(lambda: _space(ctx) is None, 180)
    ctx.save(gh_removed=True)
