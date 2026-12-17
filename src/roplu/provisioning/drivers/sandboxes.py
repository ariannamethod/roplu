"""Explicit Deno Sandbox and Vercel Sandbox workers, separate from site inventory."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time

from roplu.state.documents import _object
from roplu.provisioning.drivers.apps import (
    _approved,
    _confirm_shell,
    _node,
    _shell_input,
)
from roplu.provisioning.core import Context, NAME

SUPPORTED = ("deno", "vercel")


def _check(condition, reason="sandbox ownership or lifecycle unconfirmed"):
    if not condition:
        raise ValueError(reason)


def _identifier(value):
    _check(
        isinstance(value, str)
        and re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,127}", value)
    )
    return value


def validate(ctx: Context) -> None:
    _check(ctx.platform in SUPPORTED and NAME.fullmatch(ctx.name))
    keys = (
        {"runtime", "org", "region"}
        if ctx.platform == "deno"
        else {"runtime", "project", "team"}
    )
    if ctx.platform == "deno" and "snapshot" in ctx.config:
        keys.add("snapshot")
    _check(
        set(ctx.config) == keys and ctx.config.get("runtime") == "sandbox",
        "explicit sandbox configuration required",
    )
    for value in ctx.config.values():
        _identifier(value)
    _check(0 < ctx.test.stat().st_size <= 16384, "sandbox inputs limited to 16 KiB")


def _deno(ctx, action, *args, stdin=None):
    _check(os.environ.get("DENO_DEPLOY_TOKEN"), "Deno organization token required")
    argv = ["deno", "sandbox", action, "--org", ctx.config["org"], "--non-interactive"]
    if action != "exec":
        argv.append("--json")
    else:
        argv.append("--quiet")
    output = ctx.command(argv + list(args), stdin=stdin, cwd=ctx.directory)
    if action == "exec":
        _confirm_shell(ctx, output)
        return {}
    doc = json.loads(output, object_pairs_hook=_object)
    _check(isinstance(doc, dict))
    if action != "kill":
        _check(doc.get("org") == ctx.config["org"])
    return doc


def _deno_state(ctx):
    rows = _deno(ctx, "list").get("items")
    _check(isinstance(rows, list))
    found = [
        row
        for row in rows
        if isinstance(row, dict) and row.get("id") == ctx.state["resource"]
    ]
    _check(len(found) == 1, "Deno sandbox record missing or ambiguous")
    row = found[0]
    created = row.get("createdAt")
    _check(
        row.get("region") == ctx.config["region"]
        and isinstance(created, str)
        and created
    )
    _check(row.get("status") in ("running", "stopped"))
    if "created" not in ctx.state:
        ctx.save(created=created)
    _check(created == ctx.state["created"])
    if row["status"] == "stopped":
        _check(row.get("stoppedAt"))
    return row["status"]


# The optional SDK runs in a separate process. It sees the token in its
# environment. The child reads the bounded workload only for the execute step.
_VERCEL = r"""
import asyncio, json, os, sys
from vercel import sandbox as sdk
from vercel.sandbox.client import SandboxClient

msg=json.load(sys.stdin)
async def credentials():
    return sdk.SandboxCredentials(os.environ["VERCEL_TOKEN"], msg["team"], msg["project"])

async def run(client):
    name=msg["name"]
    tags={"roplu":name,"test":msg["test"]}
    action=msg["action"]
    if action=="create":
        box=await client.create_sandbox(
            name=name,tags=tags,execution_time_limit=msg["timeout"],persistent=False,
            network_policy=sdk.NetworkPolicy.deny_all(),ports=[])
    else:
        try:
            box=await client.get_sandbox(name=name)
        except sdk.SandboxApiError as exc:
            if action in ("read","destroy") and exc.status_code==404:
                return {"absent":True}
            raise
    if box.project_id!=msg["project"] or box.name!=name or box.tags!=tags:
        raise ValueError("sandbox identity changed")
    if box.created_at is None or msg["created"] not in (None,box.created_at):
        raise ValueError("sandbox generation changed")
    if msg["session"] is not None and msg["session"]!=box.current_session_id:
        raise ValueError("session changed")
    if action=="execute":
        session=box.current_session
        if box.status!=sdk.SandboxStatus.RUNNING or session is None or session.id!=msg["session"]:
            raise ValueError("session unavailable")
        cmd=msg["command"]
        result=await session.run_command(cmd[0],cmd[1:],kill_after=msg["timeout"],check=True)
        if result.session_id!=msg["session"] or result.returncode!=0:
            raise ValueError("execution unconfirmed")
        return {"session":session.id,"exit":result.returncode}
    if action=="destroy":
        await box.destroy(delete_orphan_snapshots=True)
        return {"requested":True}
    return {"session":box.current_session_id,"created":box.created_at}

async def main():
    options=sdk.SandboxServiceOptions(credentials_factory=credentials)
    client=SandboxClient.create(options=options)
    try:
        print(json.dumps(await run(client)))
    finally:
        await client.aclose()

asyncio.run(main())
"""


def _vercel(ctx, action):
    _check(os.environ.get("VERCEL_TOKEN"), "Vercel token required")
    payload = dict(
        ctx.config,
        name=ctx.name,
        action=action,
        session=ctx.state.get("resource"),
        created=ctx.state.get("created"),
        timeout=ctx.timeout,
        test=ctx.state["input_hash"],
    )
    if action == "execute":
        payload["command"] = _node(ctx)
    out = ctx.command(
        [sys.executable, "-I", "-c", _VERCEL],
        stdin=json.dumps(payload).encode(),
        cwd=ctx.directory,
    )
    doc = json.loads(out, object_pairs_hook=_object)
    _check(isinstance(doc, dict))
    return doc


def provision(ctx: Context) -> None:
    validate(ctx)
    _approved(ctx)
    _check(not ctx.state.get("submitting"), "never replay sandbox creation")
    if ctx.platform == "deno":
        _deno(ctx, "list")
    else:
        _check(os.environ.get("VERCEL_TOKEN"), "Vercel token required")
        ctx.command(
            [
                sys.executable,
                "-I",
                "-c",
                "from vercel.sandbox.client import SandboxClient",
            ],
            cwd=ctx.directory,
        )
    ctx.save(submitting=True, input_hash=hashlib.sha256(_approved(ctx)).hexdigest())
    if ctx.platform == "deno":
        row = _deno(
            ctx,
            "create",
            "--region",
            ctx.config["region"],
            "--timeout",
            str(ctx.timeout) + "s",
            *(["--root", ctx.config["snapshot"]] if "snapshot" in ctx.config else []),
        )
        ctx.save(resource=_identifier(row.get("id")))
        _check(_deno_state(ctx) == "running")
    else:
        row = _vercel(ctx, "create")
        _check(type(row.get("created")) is int)
        ctx.save(resource=_identifier(row.get("session")), created=row["created"])


def execute(ctx: Context) -> None:
    resource = _identifier(ctx.state.get("resource"))
    _check(not ctx.state.get("started") and not ctx.state.get("removed"))
    _check(ctx.state["input_hash"] == hashlib.sha256(_approved(ctx)).hexdigest())
    ctx.save(started=True)
    if ctx.platform == "deno":
        _check(_deno_state(ctx) == "running")
        _deno(
            ctx,
            "exec",
            resource,
            "sh",
            stdin=_shell_input(ctx),
        )
    else:
        output = _vercel(ctx, "execute")
        _check(
            output.get("session") == resource
            and type(output.get("exit")) is int
            and output["exit"] == 0
        )
    ctx.save(exit_code=0)


def remove(ctx: Context) -> None:
    if ctx.state.get("removed") or not ctx.state.get("submitting"):
        return
    deadline = time.monotonic() + ctx.timeout
    if ctx.platform == "deno":
        resource = _identifier(ctx.state.get("resource"))
        if _deno_state(ctx) == "running":
            ctx.save(deleting=resource)
            ack = _deno(ctx, "kill", resource)
            _check(ack.get("id") == resource and ack.get("killed") is True)

        def done():
            return _deno_state(ctx) == "stopped"
    else:
        row = _vercel(ctx, "read")
        if row.get("absent") is True:
            _check(
                ctx.state.get("resource")
                and ctx.state.get("deleting") == ctx.state["resource"],
                "missing sandbox before deletion",
            )
        else:
            _check(type(row.get("created")) is int, "cannot reconcile sandbox creation")
            if "resource" not in ctx.state:
                ctx.save(
                    resource=_identifier(row.get("session")), created=row["created"]
                )
            _check(
                row["created"] == ctx.state["created"]
                and row.get("session") == ctx.state["resource"]
            )
            ctx.save(deleting=ctx.state["resource"])
            _vercel(ctx, "destroy")

        def done():
            return _vercel(ctx, "read").get("absent") is True

    while not done():
        _check(time.monotonic() < deadline, "sandbox termination unconfirmed")
        time.sleep(1)
    ctx.save(removed=True)
