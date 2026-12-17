"""Run the remote helper under local Python with real Node. Never connect SSH."""

import fcntl
import os
import shutil
import subprocess
import sys

import pytest

from roplu.provisioning.drivers import replit as rp
from roplu.provisioning.core import Context, digest

APP = "c96b6ade-d5e4-4f7a-bc5b-52334509b2a3"


@pytest.fixture
def local(tmp_path, monkeypatch):
    source = tmp_path / "job.test.cjs"
    source.write_text("require('node:test')('ok', () => {});")
    host = APP + "-00-test.riker.replit.dev"
    ctx = Context(
        "replit",
        "roplu-" + "a" * 16,
        dict(runtime="ssh", app=APP, host=host),
        tmp_path,
        source,
        6,
        plan=dict(test_sha256=digest(source.read_bytes())),
    )
    remote = tmp_path / "remote"
    remote.mkdir()
    monkeypatch.setattr(
        rp, "_REMOTE", rp._REMOTE.replace('"/tmp/"', repr(str(remote) + "/"))
    )

    def transport(argv, *, stdin, timeout):
        assert argv[0] == "ssh" and argv[-2:] == [APP + "@" + host, "python3 -I -B -"]
        assert (
            "-oStrictHostKeyChecking=yes" in argv
            and "-oClearAllForwardings=yes" in argv
        )
        assert "-oBatchMode=yes" in argv and "-oUpdateHostKeys=no" in argv
        out = subprocess.run(
            [sys.executable, "-I", "-B", "-"],
            cwd=remote,
            input=stdin,
            timeout=timeout,
            capture_output=True,
            env={"PATH": os.environ["PATH"], "REPL_ID": APP},
        )
        if out.returncode:
            raise ValueError(out.stderr.decode())
        return out.stdout.decode()

    monkeypatch.setattr(ctx, "command", transport)
    return ctx, remote / ctx.name


@pytest.mark.parametrize(
    "key,value",
    [
        ("app", "other"),
        ("runtime", "local"),
        ("host", "a.replit.dev"),
        ("host", APP + "-a.c.replit.dev.example.com"),
        ("host", APP + "-a.c.replit.dev;echo"),
        ("public", True),
    ],
)
def test_no_generic_ssh(local, key, value):
    ctx, _ = local
    ctx.config[key] = value
    with pytest.raises(ValueError):
        rp.validate(ctx)


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for local runner")
@pytest.mark.parametrize(
    "source",
    ["require('node:test')('ok',()=>{})", "throw Error('failed')", "while(true){}"],
)
def test_local_job(local, source):
    ctx, root = local
    ctx.test.write_text(source)
    ctx.plan["test_sha256"] = digest(ctx.test.read_bytes())
    if "while" in source:
        ctx.timeout = 1
    rp.provision(ctx)
    if "ok" in source:
        rp.execute(ctx)
        assert ctx.state["termination"] == "passed"
    else:
        with pytest.raises(ValueError):
            rp.execute(ctx)
        assert ctx.state["termination"] == "failed"
    with pytest.raises(ValueError):
        rp.execute(ctx)
    rp.remove(ctx)
    rp.remove(ctx)
    assert not root.exists()


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for local runner")
def test_unconfirmed_work_stays_on_hold(local):
    ctx, root = local
    rp.provision(ctx)
    ctx.test.write_text("changed")
    with pytest.raises(ValueError):
        rp.execute(ctx)
    assert "dispatch_intent" not in ctx.state
    fd = os.open(root, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with pytest.raises(ValueError):
            rp.remove(ctx)
    finally:
        os.close(fd)
    ready = next(root.iterdir())
    ready.rename(ready.with_suffix(".active"))
    with pytest.raises(ValueError):
        rp.remove(ctx)
    assert not ctx.state.get("delete_intent")
    ready.with_suffix(".active").unlink()
    root.rmdir()
    with pytest.raises(ValueError):
        rp.remove(ctx)


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for local runner")
def test_lost_replies_and_late_execute(local, monkeypatch):
    ctx, root = local
    rp.provision(ctx)
    original = rp._call

    def lost(ctx, op, source=b""):
        reply = original(ctx, op, source)
        if op in ("execute", "remove"):
            raise ValueError("reply lost")
        return reply

    monkeypatch.setattr(rp, "_call", lost)
    with pytest.raises(ValueError, match="reply lost"):
        rp.execute(ctx)
    with pytest.raises(ValueError, match="reply lost"):
        rp.remove(ctx)
    assert ctx.state["termination"] == "passed" and ctx.state["delete_intent"]
    rp.remove(ctx)
    with pytest.raises(ValueError):
        original(ctx, "execute", ctx.test.read_bytes())
    assert not root.exists()


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for local runner")
def test_foreign_file_or_replaced_root_never_deleted(local):
    ctx, root = local
    rp.provision(ctx)
    foreign = root / "keep"
    foreign.write_text("foreign")
    with pytest.raises(ValueError):
        rp.remove(ctx)
    assert foreign.read_text() == "foreign"
    old = root.rename(root.with_name("previous"))
    root.symlink_to(old)
    with pytest.raises(ValueError):
        rp.remove(ctx)
    assert old.is_dir() and not ctx.state.get("delete_intent")


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for local runner")
def test_cleanup_before_dispatch_rejects_late_request(local):
    ctx, root = local
    rp.provision(ctx)
    rp.remove(ctx)
    assert ctx.state["termination"] == "ready"
    with pytest.raises(ValueError):
        rp._call(ctx, "execute", ctx.test.read_bytes())
    assert not root.exists()


def test_repl_id_mismatch_prevents_mutation(local, monkeypatch):
    ctx, root = local
    monkeypatch.setattr(
        rp, "_REMOTE", rp._REMOTE.replace('os.environ.get("REPL_ID")', '"other-app"')
    )
    with pytest.raises(ValueError):
        rp.provision(ctx)
    assert not root.exists()
    with pytest.raises(ValueError):
        rp.remove(ctx)


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for local runner")
def test_no_child_process_grant(local):
    ctx, root = local
    ctx.test.write_text(
        "require('node:test')('restricted',()=>require('node:assert').throws(()=>require('node:child_process').spawnSync(process.execPath,['--version']),{code:'ERR_ACCESS_DENIED'}))"
    )
    ctx.plan["test_sha256"] = digest(ctx.test.read_bytes())
    rp.provision(ctx)
    rp.execute(ctx)
    rp.remove(ctx)
    assert not root.exists()
