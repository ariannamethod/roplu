"""Test-only provider substitutes. Copied into an isolated environment by pytest."""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

# Never install the substitutes globally. Every process must share this fixture.
ROOT = Path(os.environ["ROPLU_OFFLINE_ROOT"])
STORE = ROOT / "record.json"
MODE = os.environ["ROPLU_OFFLINE_MODE"]
IDENTITY = "sbx_ord_test1"
TIME = "2026-01-01T12:00:00Z"
PROJECT = "prj_fixture"
ORG = "org_fixture"


def journal():
    return json.loads(Path("journal.json").read_text())["body"]


def record(operation):
    with (ROOT / "calls").open("a") as stream:
        print(operation, file=stream)


def read():
    record("lookup")
    return json.loads(STORE.read_text()) if STORE.exists() else None


def create(row):
    record("create")
    assert journal()["state"]["submitting"] is True
    with STORE.open("x") as stream:
        json.dump(row, stream)
    if MODE == "lose-create":
        raise SystemExit(70)


def terminate(row):
    record("terminate")
    assert journal()["state"]["deleting"] == IDENTITY
    STORE.write_text(json.dumps(row))
    if MODE == "lose-delete":
        raise SystemExit(71)


def execute(argv, *, stdin=None):
    record("execute")
    assert journal()["state"]["started"] is True
    # A real shell reads the adapter's stdin for both CLIs. The SDK takes argv.
    child = subprocess.run(
        argv,
        input=b"" if MODE == "drop-stdin" else (stdin or b""),
        cwd=ROOT / "compute",
        env={"PATH": os.environ["PATH"], "TMPDIR": str(ROOT / "compute")},
        capture_output=True,
        timeout=15,
    )
    if MODE == "replace":
        row = read()
        row["createdAt"] = (
            row["createdAt"] + 1
            if isinstance(row["createdAt"], int)
            else "2026-01-02T12:00:00Z"
        )
        STORE.write_text(json.dumps(row))
    if MODE == "lose-exec":
        raise SystemExit(72)
    if stdin is not None:
        sys.stdout.buffer.write(child.stdout)
    return child.returncode


def deno(argv):
    assert os.environ["DENO_DEPLOY_TOKEN"] == "offline-fixture"
    action, *args = argv
    assert args[:3] == ["--org", ORG, "--non-interactive"]
    tail = args[3:]
    if action == "create":
        assert tail == [
            "--json",
            "--region",
            "ord",
            "--timeout",
            "15s",
            "--root",
            "snp_fixture",
        ]
        create(dict(id=IDENTITY, createdAt=TIME, status="running", region="ord"))
        return dict(org=ORG, id=IDENTITY)
    row = read()
    if action == "list":
        assert tail == ["--json"]
        return dict(org=ORG, items=[] if row is None else [row])
    assert row["status"] == "running"
    if action == "exec":
        assert tail == ["--quiet", IDENTITY, "sh"]
        raise SystemExit(execute(["sh"], stdin=sys.stdin.buffer.read()))
    assert action == "kill" and tail == ["--json", IDENTITY]
    terminate(dict(row, status="stopped", stoppedAt="2026-01-01T12:00:05Z"))
    return dict(id=IDENTITY, killed=True)


def railway(argv):
    assert argv[:4] == ["--project", PROJECT, "--environment", "env_fixture"]
    action, *args = argv[4:]
    if action == "create":
        assert args == ["--no-wait", "--idle-timeout-minutes", "10", "--json"]
        row = dict(
            id=IDENTITY, createdAt=TIME, projectId=PROJECT, environmentId="env_fixture"
        )
        create(dict(row, status="RUNNING"))
        return dict(row, status="CREATING")
    row = read()
    if action == "list":
        assert args == ["--all", "--json"]
        return [row]
    assert row["status"] == "RUNNING"
    if action == "exec":
        assert args == ["--id", IDENTITY, "--timeout", "15", "--", "sh", "-s"]
        raise SystemExit(execute(["sh", "-s"], stdin=sys.stdin.buffer.read()))
    assert action == "destroy" and args == [IDENTITY]
    terminate(dict(row, status="DESTROYED"))
    return {"id": IDENTITY}


# The public surface used by the isolated Vercel helper.
SandboxStatus = SimpleNamespace(RUNNING="running")
NetworkPolicy = SimpleNamespace(deny_all=lambda: "deny-all")


class SandboxApiError(Exception):
    status_code = 404


class SandboxServiceOptions:
    def __init__(self, *, credentials_factory):
        self.credentials_factory = credentials_factory


class SandboxCredentials:
    def __init__(self, token, team, project):
        assert (token, team, project) == ("offline-fixture", "team_fixture", PROJECT)


class Session:
    id = IDENTITY

    async def run_command(self, command, args, *, kill_after, check):
        assert command == "node" and kill_after == 15 and check is True
        status = execute([command, *args])
        if check and status:
            raise subprocess.CalledProcessError(status, command)
        return SimpleNamespace(session_id=self.id, returncode=status)


class Box:
    def __init__(self, row):
        self.project_id = PROJECT
        self.name = row["name"]
        self.tags = row["tags"]
        self.created_at = row["createdAt"]
        self.current_session = Session()
        self.current_session_id = self.current_session.id
        self.status = SandboxStatus.RUNNING

    async def destroy(self, *, delete_orphan_snapshots):
        assert delete_orphan_snapshots is True
        terminate(None)


class SandboxClient:
    @classmethod
    def create(cls, *, options):
        client = cls()
        client.options = options
        return client

    async def create_sandbox(
        self, *, name, tags, execution_time_limit, persistent, network_policy, ports
    ):
        await self.options.credentials_factory()
        body = journal()
        assert name == body["name"]
        assert tags == {"roplu": name, "test": body["plan"]["test_sha256"]}
        assert execution_time_limit == 15 and persistent is False
        assert network_policy == "deny-all" and ports == []
        row = dict(name=name, tags=tags, createdAt=1767268800000)
        create(row)
        return Box(row)

    async def get_sandbox(self, *, name):
        await self.options.credentials_factory()
        row = read()
        if row is None:
            raise SandboxApiError
        assert row["name"] == name
        return Box(row)

    async def aclose(self):
        pass


if __name__ == "__main__":
    program, verb, *args = sys.argv[1:]
    assert verb == "sandbox"
    print(json.dumps({"deno": deno, "railway": railway}[program](args)))
