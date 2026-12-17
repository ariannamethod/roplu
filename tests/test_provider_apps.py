"""Synthetic native responses and real local Node processes. No gate opens a live account."""

import json
import shlex
import shutil
import subprocess

import pytest

from roplu.provisioning.drivers import apps as apps
from roplu.provisioning import profiles
from roplu.provisioning.core import Context, digest

IMAGE = "node@sha256:" + "1" * 64
CONFIG = {
    "fly": dict(app="qa", region="fra", image=IMAGE),
    "render": dict(service="srv-preview"),
    "pythonanywhere": dict(region="eu", username="example"),
    "pythonanywhere-always": dict(region="us", username="example"),
    "koyeb": dict(app="qa", region="fra", image=IMAGE),
    "railway": dict(project="qa", environment="preview"),
    "huggingface": dict(namespace="example", image=IMAGE, runtime="jobs"),
    "northflank": dict(project="qa", plan="nf-compute-20", image=IMAGE),
}


def context(path, p):
    source = path / "run.test.cjs"
    source.write_text('require("node:test")("hello",()=>{});')
    return Context(
        p,
        "roplu-" + "b" * 16,
        dict(CONFIG[p]),
        path,
        source,
        180,
        plan={
            "test_sha256": digest(source.read_bytes()),
            **profiles.resolve(p, CONFIG[p]),
        },
    )


@pytest.mark.parametrize("provider", apps.SUPPORTED)
def test_scoped_job(tmp_path, monkeypatch, provider):
    c = context(tmp_path, provider)
    apps.validate(c)
    jobs = {}
    history = []
    files = {}

    def api(ctx, method, path, data=None, *, absent=False, raw=False):
        assert ctx is c
        history.append((method, path))
        if raw:
            assert absent
            return files.get(path)
        if method == "DELETE":
            if path in files:
                return files.pop(path)
            assert path == "/v1/services/id" or path in (
                apps._path(c),
                apps._path(c) + "?force=true",
            )
            jobs.clear()
            return {}
        if method == "GET":
            if not jobs and absent:
                return None
            if path.endswith("/runs"):
                return dict(
                    data=dict(runs=[dict(id="run", active=0, status="SUCCESS")])
                )
            return jobs["job"]
        assert method == "POST"
        if path.endswith(".permit"):
            files[path] = data
            return {}
        if path.endswith("/start"):
            jobs["job"].update(
                state="stopped",
                events=[
                    dict(type="exit", request=dict(exit_event=dict(guest_exit_code=0)))
                ],
            )
            return {}
        if path.endswith("/runs"):
            return dict(data=dict(id="run"))
        assert path == apps._base(c) and not jobs
        if provider.startswith("pythonanywhere"):
            assert ("hour" in data) == (provider == "pythonanywhere")
            assert "os.link" in data["command"]
            files[apps._pa_path(c) + ".lock"] = files.pop(apps._pa_path(c) + ".permit")
            files[apps._pa_path(c) + ".result"] = (c.name + " 0").encode()
            row = dict(data, id=1)
        elif provider == "fly":
            assert data["skip_launch"] and data["config"]["restart"] == {"policy": "no"}
            row = dict(data, id="id", instance_id="version", state="created")
        elif provider == "northflank":
            assert data["settings"]["backoffLimit"] == 0
            row = dict(data=dict(id=c.name, uid="abc"))
        elif provider == "render":
            assert shlex.split(data["startCommand"]) == apps._node(c)
            row = dict(data, id="id", serviceId="srv-preview", status="succeeded")
        else:
            assert provider == "huggingface" and data["timeoutSeconds"] == 180
            row = dict(
                data,
                id="id",
                owner=dict(name="example"),
                status=dict(stage="COMPLETED"),
            )
        jobs["job"] = row
        return row

    def rail(ctx, *args, stdin=None):
        history.append(args)
        if args[0] == "create":
            jobs["job"] = dict(
                id="id",
                projectId="qa",
                environmentId="preview",
                createdAt="now",
                status="RUNNING",
            )
            return json.dumps(jobs["job"])
        if args[0] == "list":
            assert "--all" in args
            return json.dumps(list(jobs.values()))
        if args[0] == "exec":
            assert args[2] == "id" and stdin.startswith(b"exec node ")
            return f"roplu-node-v1 {c.name} {c.plan['test_sha256']}\n"
        elif args[0] == "destroy":
            assert args[1] == "id"
            jobs["job"]["status"] = "DESTROYED"
        else:
            pytest.fail()

    def koy(ctx, action):
        history.append(action)
        if action == "create":
            jobs["job"] = dict(service=dict(id="id", app_id="qa", name=c.name))
            return "id"
        assert action == "exec"
        return True

    monkeypatch.setattr(apps, "_request", api)
    monkeypatch.setattr(apps, "_rail", rail)
    monkeypatch.setattr(apps, "_koy", koy)
    monkeypatch.setattr(c, "command", lambda *a, **k: "")
    for _, token in apps._ENDPOINTS.values():
        monkeypatch.setenv(token, "fixture")
    monkeypatch.setenv("PYTHONANYWHERE_API_TOKEN", "fixture")
    apps.provision(c)
    apps.execute(c)
    with pytest.raises(ValueError):
        apps.execute(c)
    apps.remove(c)
    assert c.state["exit_code"] == 0 and c.state["removed"] and not files
    if provider == "railway":
        assert jobs["job"]["status"] == "DESTROYED"
    elif provider in apps._TERMINAL:
        assert c.state["terminal"] in ("COMPLETED", "succeeded")
    else:
        assert not jobs
    before = len(history)
    apps.remove(c)
    assert len(history) == before
    assert "fixture" not in (tmp_path / "journal.json").read_text()


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
@pytest.mark.parametrize("ok", [True, False])
def test_real_local_node(tmp_path, ok):
    c = context(tmp_path, "render")
    if not ok:
        c.test.write_text("require('node:test')('no',()=>{throw new Error('no')});")
    c.plan["test_sha256"] = digest(c.test.read_bytes())
    argv = apps._node(c)
    assert shlex.split(shlex.join(argv)) == argv
    result = subprocess.run(argv, capture_output=True, timeout=10, cwd=tmp_path)
    assert result.returncode == (0 if ok else 1)
    assert not result.stdout and not result.stderr


def test_unknown_creation_never_deleted(tmp_path, monkeypatch):
    c = context(tmp_path, "render")
    calls = []
    monkeypatch.setenv("RENDER_API_KEY", "fixture")

    def lost(*args, **kwargs):
        calls.append(args[1])
        raise ValueError("lost reply")

    monkeypatch.setattr(apps, "_request", lost)
    with pytest.raises(ValueError):
        apps.provision(c)
    with pytest.raises(ValueError):
        apps.remove(c)
    assert calls == ["POST"] and not c.state.get("removed")


def test_different_generation_held(tmp_path, monkeypatch):
    c = context(tmp_path, "northflank")
    c.save(resource=c.name, uid="v1", submitting=True)

    def stale(ctx, method, *args, **kwargs):
        assert method == "GET"
        return dict(data=dict(id=c.name, uid="v2"))

    monkeypatch.setattr(apps, "_request", stale)
    with pytest.raises(ValueError):
        apps.remove(c)
    assert not c.state.get("removed")


def test_cancel_verified_and_test_failure(tmp_path, monkeypatch):
    c = context(tmp_path, "render")
    c.save(
        resource="job",
        submitting=True,
        command_hash=digest(shlex.join(apps._node(c)).encode()),
    )
    calls = []

    def native(ctx, method, path, *args, **kwargs):
        calls.append((method, path))
        if method == "POST":
            assert path == "/v1/services/srv-preview/jobs/job/cancel"
            return {}
        assert path == "/v1/services/srv-preview/jobs/job"
        return dict(
            id="job",
            serviceId="srv-preview",
            startCommand=shlex.join(apps._node(c)),
            status="canceled" if len(calls) == 3 else "running",
        )

    monkeypatch.setattr(apps, "_request", native)
    apps.remove(c)
    assert c.state["terminal"] == "canceled"
    with pytest.raises(ValueError):
        apps._finish(c, {"status": "failed"})
    assert "exit_code" not in c.state


def test_stale_railway_list_does_not_confirm_cleanup(tmp_path, monkeypatch):
    c = context(tmp_path, "railway")
    c.save(resource="id", submitting=True)
    monkeypatch.setattr(apps, "_rail", lambda *args: "[]")
    with pytest.raises(ValueError):
        apps.remove(c)
    assert not c.state.get("removed")


def test_no_implicit_spaces_or_image_tags(tmp_path):
    c = context(tmp_path, "huggingface")
    c.config.update(runtime="spaces")
    with pytest.raises(ValueError):
        apps.validate(c)
    c.config.update(runtime="jobs", image="node:latest")
    with pytest.raises(ValueError):
        apps.validate(c)


def test_transport_never_follows_redirects_or_infers_absence_from_auth_failure(
    tmp_path, monkeypatch
):
    c = context(tmp_path, "fly")
    monkeypatch.setenv("FLY_API_TOKEN", "fixture")

    class Conn:
        def __init__(self, host, timeout):
            assert host == "api.machines.dev"

        def request(self, method, path, headers, body):
            assert headers["Authorization"] == "Bearer fixture"

        def getresponse(self):
            return self

        def read(self, size):
            return b"{}"

        def close(self):
            pass

    monkeypatch.setattr(apps.http.client, "HTTPSConnection", Conn)
    for status in (301, 403, 429, 500):
        Conn.status = status
        with pytest.raises(ValueError):
            apps._request(c, "GET", "/v1", absent=True)
    Conn.status = 404
    assert apps._request(c, "GET", "/v1", absent=True) is None


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_real_scheduled_worker_restart_does_not_repeat(tmp_path):
    c = context(tmp_path, "pythonanywhere-always")
    c.test.write_text(
        "require('node:test')('single-process',()=>require('node:assert').throws(()=>require('node:child_process').spawnSync(process.execPath,['--version']),{code:'ERR_ACCESS_DENIED'}));"
    )
    c.plan["test_sha256"] = digest(c.test.read_bytes())
    code = apps._pa_launch_file(c)
    c.save(permit_hash=digest(code))
    permit = tmp_path / ("." + c.name + ".permit")
    lock = permit.with_suffix(".lock")
    result = permit.with_suffix(".result")
    permit.write_bytes(code)
    command = apps._pa_command(c).replace("/home/example/", str(tmp_path) + "/")
    first = subprocess.run(["sh", "-c", command], capture_output=True, timeout=10)
    assert first.returncode == 0, first.stderr
    assert not permit.exists() and lock.read_bytes() == code
    assert result.read_text() == c.name + " 0"
    for _ in range(2):
        again = subprocess.run(["sh", "-c", command], capture_output=True, timeout=10)
        assert again.returncode != 0 and not permit.exists()
        lock.unlink(missing_ok=True)
        result.unlink(missing_ok=True)
    assert not lock.exists() and not result.exists()


def test_lost_reply_recovers_only_the_matching_machine(tmp_path, monkeypatch):
    c = context(tmp_path, "fly")
    c.save(submitting=True)
    row = dict(
        id="original",
        name=c.name,
        instance_id="current",
        config=dict(metadata=dict(roplu=c.name)),
    )
    requests = []

    def api(ctx, method, path, *, absent=False):
        requests.append((method, path))
        if path.endswith("metadata.roplu=" + c.name):
            return [row]
        if method == "DELETE":
            assert path.endswith("/original?force=true")
            return {}
        assert path.endswith("/original") and absent
        return row if len(requests) == 2 else None

    monkeypatch.setattr(apps, "_request", api)
    apps.remove(c)
    assert c.state["resource"] == "original"
    assert [m for m, p in requests] == ["GET", "GET", "DELETE", "GET"]


def test_nonzero_guest_or_repeated_exit_is_not_a_pass(tmp_path, monkeypatch):
    c = context(tmp_path, "fly")
    event = dict(type="exit", request=dict(exit_event=dict(guest_exit_code=1)))
    record = dict(state="stopped", events=[event])
    monkeypatch.setattr(apps, "_inspect", lambda ctx: record)
    with pytest.raises(ValueError):
        apps._fly_done(c)
    event["request"]["exit_event"]["guest_exit_code"] = 0
    record["events"].append(event)
    with pytest.raises(ValueError):
        apps._fly_done(c)


@pytest.mark.parametrize("provider", apps.SUPPORTED)
def test_approved_bytes_before_any_submit_or_start(tmp_path, monkeypatch, provider):
    c = context(tmp_path, provider)
    c.test.write_text("throw Error('changed')")
    monkeypatch.setattr(c, "command", lambda *_a, **_kw: pytest.fail("dispatched"))
    monkeypatch.setattr(apps, "_request", lambda *_a, **_kw: pytest.fail("dispatched"))
    with pytest.raises(ValueError, match="approved"):
        apps.provision(c)
    c.save(resource="id")
    with pytest.raises(ValueError, match="approved"):
        apps.execute(c)
    assert not c.state.get("started")


@pytest.mark.parametrize(
    "provider",
    ["fly", "koyeb", "northflank", "pythonanywhere", "pythonanywhere-always"],
)
def test_an_initial_404_never_proves_deletion(tmp_path, monkeypatch, provider):
    c = context(tmp_path, provider)
    c.save(submitting=True, resource="id")

    def missing(ctx, method, path, **kwargs):
        assert method == "GET" and kwargs["absent"]
        return None

    monkeypatch.setattr(apps, "_request", missing)
    with pytest.raises(ValueError, match="before owned deletion"):
        apps.remove(c)
    assert not c.state.get("removed") and not c.state.get("deleting")


def test_durable_delete_intent_recovers_lost_deletion_reply(tmp_path, monkeypatch):
    c = context(tmp_path, "northflank")
    c.save(resource=c.name, uid="first", submitting=True)
    deleted = False

    def lost(ctx, method, path, **kwargs):
        nonlocal deleted
        if method == "DELETE":
            assert (
                json.loads((ctx.directory / "journal.json").read_bytes())["body"][
                    "state"
                ]["deleting"]
                == path
            )
            deleted = True
            raise ValueError("lost reply")
        return None if deleted else dict(data=dict(id=c.name, uid="first"))

    monkeypatch.setattr(apps, "_request", lost)
    with pytest.raises(ValueError, match="lost reply"):
        apps.remove(c)
    assert not c.state.get("removed")
    apps.remove(c)
    assert c.state["removed"]


@pytest.mark.parametrize(
    "contents", [{".lock": b"runner"}, {}, {".result": b"unrelated"}]
)
def test_unconfirmed_process_cannot_release_files(tmp_path, monkeypatch, contents):
    c = context(tmp_path, "pythonanywhere")
    c.save(permit_hash=digest(b"runner"))
    monkeypatch.setattr(apps, "_pa_file", lambda ctx, suffix: contents.get(suffix))
    monkeypatch.setattr(
        apps, "_request", lambda *_a, **_kw: pytest.fail("unexpected deletion")
    )
    with pytest.raises(ValueError):
        apps._pa_cleanup_files(c)
    assert not c.state.get("removed")


def test_pa_revoke_before_execution(tmp_path, monkeypatch):
    c = context(tmp_path, "pythonanywhere")
    c.save(permit_hash=digest(b"runner"))
    files = {".permit": b"runner"}

    def revoke(ctx, method, path):
        assert method == "DELETE" and path == apps._pa_path(c) + ".permit"
        assert ctx.state["revoking"]
        files.clear()

    monkeypatch.setattr(apps, "_pa_file", lambda ctx, suffix: files.get(suffix))
    monkeypatch.setattr(apps, "_request", revoke)
    apps.remove(c)
    assert c.state["revoked"] and c.state["removed"]


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_pythonanywhere_timeout_waits_for_group_exit(tmp_path):
    c = context(tmp_path, "pythonanywhere-always")
    c.timeout = 1
    c.test.write_text("setInterval(()=>{},5000)")
    c.plan["test_sha256"] = digest(c.test.read_bytes())
    code = apps._pa_launch_file(c)
    c.save(permit_hash=digest(code))
    permit = tmp_path / ("." + c.name + ".permit")
    permit.write_bytes(code)
    command = apps._pa_command(c).replace("/home/example/", str(tmp_path) + "/")
    first = subprocess.run(["sh", "-c", command], capture_output=True, timeout=12)
    assert first.returncode == 0, first.stderr
    assert permit.with_suffix(".result").read_text() == c.name + " 1"


def test_shell_requires_one_result_for_this_run_and_input(tmp_path):
    c = context(tmp_path, "railway")
    expected = f"roplu-node-v1 {c.name} {c.plan['test_sha256']}"
    for output in (
        "",
        expected.replace(c.name, "roplu-" + "a" * 16),
        expected.replace(c.plan["test_sha256"], "0" * 64),
        expected + "\n" + expected,
        "unrelated\n" + expected,
    ):
        with pytest.raises(ValueError, match="execution result"):
            apps._confirm_shell(c, output)
        assert "node_result_sha256" not in c.state
    apps._confirm_shell(c, expected + "\r\n")
    assert c.state["node_result_sha256"] == digest(expected.encode())


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_shell_rejects_changed_payload_before_running_it(tmp_path):
    c = context(tmp_path, "railway")
    argv = apps._node(c, confirm=True)
    # A different base64-encoded file containing "1" would pass node --test.
    argv[-3] = "MQ=="
    child = subprocess.run(argv, capture_output=True, timeout=10, cwd=tmp_path)
    assert child.returncode == 2 and not child.stdout
