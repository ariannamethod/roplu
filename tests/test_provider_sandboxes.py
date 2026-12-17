"""Exercise sandbox adapters without any external account or real token."""

import json
import shutil
import subprocess
import sys

import pytest
from roplu.provisioning.drivers import sandboxes as sb
from roplu.provisioning.core import Context, digest


def context(tmp_path, p):
    path = tmp_path / "test.cjs"
    path.write_text("require('node:test')('works',()=>{});")
    config = (
        {"org": "my-org", "region": "ord"}
        if p == "deno"
        else {"project": "prj_one", "team": "team_preview"}
    )
    config["runtime"] = "sandbox"
    return Context(
        p,
        "roplu-" + "d" * 16,
        config,
        tmp_path,
        path,
        60,
        plan={"test_sha256": digest(path.read_bytes())},
    )


@pytest.mark.parametrize("p", sb.SUPPORTED)
def test_explicit_opt_in(tmp_path, p):
    c = context(tmp_path, p)
    sb.validate(c)
    c.config.pop("runtime")
    with pytest.raises(ValueError):
        sb.validate(c)


def test_deno_machine_readable_cli(tmp_path, monkeypatch):
    c = context(tmp_path, "deno")
    c.config["snapshot"] = "snp_abc"
    rows = []
    seen = []

    def command(argv, *, cwd, stdin=None):
        assert cwd == tmp_path and argv[3:6] == ["--org", "my-org", "--non-interactive"]
        op = argv[2]
        seen.append(op)
        doc = dict(org="my-org")
        if op == "exec":
            assert argv[6:] == ["--quiet", "sbx_ord_A", "sh"]
            assert stdin.startswith(b"exec node ")
            if shutil.which("node"):
                return subprocess.run(
                    ["sh"],
                    input=stdin,
                    cwd=cwd,
                    timeout=8,
                    check=True,
                    capture_output=True,
                ).stdout.decode()
            return f"roplu-node-v1 {c.name} {c.plan['test_sha256']}\n"
        assert "--json" in argv
        if op == "list":
            doc["items"] = rows
        elif op == "create":
            assert argv[-4:] == ["--timeout", "60s", "--root", "snp_abc"]
            doc["id"] = "sbx_ord_A"
            rows.append(
                dict(id=doc["id"], createdAt="now", status="running", region="ord")
            )
        elif op == "kill":
            assert argv[-1] == "sbx_ord_A"
            doc.update(id=argv[-1], killed=True)
            rows[0].update(status="stopped", stoppedAt="later")
        else:
            pytest.fail(op)
        return json.dumps(doc)

    monkeypatch.setenv("DENO_DEPLOY_TOKEN", "fixture")
    monkeypatch.setattr(c, "command", command)
    sb.provision(c)
    sb.execute(c)
    with pytest.raises(ValueError):
        sb.execute(c)
    sb.remove(c)
    sb.remove(c)
    assert seen == ["list", "create", "list", "list", "exec", "list", "kill", "list"]
    assert c.state["exit_code"] == 0 and c.state["removed"]


@pytest.mark.parametrize(
    "rows", [[], [dict(id="box", createdAt="other", status="running", region="ord")]]
)
def test_deno_ambiguous_listing(tmp_path, monkeypatch, rows):
    c = context(tmp_path, "deno")
    c.save(resource="box", created="initial", submitting=True)

    def read(ctx, action):
        assert action == "list"
        return dict(items=rows)

    monkeypatch.setattr(sb, "_deno", read)
    with pytest.raises(ValueError):
        sb.remove(c)
    assert not c.state.get("removed")


def test_vercel_uses_existing_session(tmp_path, monkeypatch):
    c = context(tmp_path, "vercel")
    actions = []

    def command(argv, *, cwd, stdin=None):
        assert argv[:3] == [sys.executable, "-I", "-c"]
        compile(argv[-1], "sdk-helper", "exec")
        if stdin is None:
            return ""
        data = json.loads(stdin)
        assert data["project"] == "prj_one" and data["team"] == "team_preview"
        assert b"fixture" not in stdin
        op = data["action"]
        actions.append(op)
        if op == "create":
            assert data["name"] == c.name
            return '{"created":1,"session":"session123"}'
        assert data["session"] == "session123" and data["created"] == 1
        if op == "execute":
            assert data["command"][0] == "node"
            return '{"session":"session123","exit":0}'
        if op == "destroy":
            return '{"requested":true}'
        assert op == "read"
        if "destroy" not in actions:
            return '{"created":1,"session":"session123"}'
        return '{"absent":true}'

    monkeypatch.setenv("VERCEL_TOKEN", "fixture")
    monkeypatch.setattr(c, "command", command)
    sb.provision(c)
    sb.execute(c)
    sb.remove(c)
    sb.remove(c)
    assert actions == ["create", "execute", "read", "destroy", "read"]
    assert c.state["removed"] and c.state["exit_code"] == 0


def test_vercel_cannot_accept_successor_reply(tmp_path, monkeypatch):
    c = context(tmp_path, "vercel")
    monkeypatch.setattr(c, "command", lambda *a, **kw: "")
    monkeypatch.setenv("VERCEL_TOKEN", "fixture")

    def sdk(ctx, action):
        if action == "create":
            return {"created": 123, "session": "first"}
        return {"session": "next", "exit": 0}

    monkeypatch.setattr(sb, "_vercel", sdk)
    sb.provision(c)
    with pytest.raises(ValueError):
        sb.execute(c)
    assert "exit_code" not in c.state


def test_vercel_lost_create_never_reissued(tmp_path, monkeypatch):
    c = context(tmp_path, "vercel")
    actions = []

    def sdk(ctx, action):
        actions.append(action)
        return {"absent": True}

    monkeypatch.setattr(sb, "_vercel", sdk)
    c.save(submitting=True)
    with pytest.raises(ValueError):
        sb.remove(c)
    assert actions == ["read"] and not c.state.get("removed")


@pytest.mark.parametrize("provider", sb.SUPPORTED)
def test_no_dispatch_of_modified_sources(tmp_path, monkeypatch, provider):
    c = context(tmp_path, provider)
    c.test.write_text("throw Error('unapproved')")
    monkeypatch.setattr(c, "command", lambda *_a, **_kw: pytest.fail("dispatched"))
    with pytest.raises(ValueError, match="approved"):
        sb.provision(c)
    c.save(resource="sid", input_hash=c.plan["test_sha256"])
    with pytest.raises(ValueError, match="approved"):
        sb.execute(c)
    assert not c.state.get("started")


def test_vercel_needs_persisted_owned_delete_before_absence(tmp_path, monkeypatch):
    c = context(tmp_path, "vercel")
    c.save(submitting=True, resource="sid", created=5)
    calls = []

    def missing(ctx, action):
        calls.append(action)
        return {"absent": True}

    monkeypatch.setattr(sb, "_vercel", missing)
    with pytest.raises(ValueError, match="before deletion"):
        sb.remove(c)
    assert calls == ["read"] and not c.state.get("removed")

    def lost(ctx, action):
        if action == "read":
            return {"session": "sid", "created": 5}
        assert action == "destroy"
        assert (
            json.loads((ctx.directory / "journal.json").read_bytes())["body"]["state"][
                "deleting"
            ]
            == "sid"
        )
        raise ValueError("lost")

    monkeypatch.setattr(sb, "_vercel", lost)
    with pytest.raises(ValueError, match="lost"):
        sb.remove(c)
    assert not c.state.get("removed")
    monkeypatch.setattr(sb, "_vercel", missing)
    sb.remove(c)
    assert c.state["removed"]
