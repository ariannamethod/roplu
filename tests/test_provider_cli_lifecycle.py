"""Offline end-to-end operator CLI tests. No patching of Roplu process calls."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import venv

import pytest

ROOT = Path(__file__).resolve().parents[1]
SIMULATOR = ROOT / "deployment/provider-sandboxes/offline.py"
PROVIDERS = {
    "deno": dict(
        runtime="sandbox", org="org_fixture", region="ord", snapshot="snp_fixture"
    ),
    "railway": dict(project="prj_fixture", environment="env_fixture"),
    "vercel": dict(runtime="sandbox", project="prj_fixture", team="team_fixture"),
}
# This exact file is encoded and sent through the real adapters, including
# their shell quoting. Only the Node test can create the execution witness.
JS = r"""
const fs = require("node:fs");
const crypto = require("node:crypto");
require("node:test")("quoted $HOME ' ☁", () => {
  const sha = crypto.createHash("sha256").update(fs.readFileSync(__filename)).digest("hex");
  fs.appendFileSync("../ran.log", sha + "\n");
  if (process.env.DENO_DEPLOY_TOKEN || process.env.VERCEL_TOKEN) throw Error("unexpected env");
  if (SHOULD_FAIL) throw Error("expected failure");
});
"""
BOOT = (
    "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); "
    "runpy.run_module('roplu.providers',run_name='__main__')"
)


@pytest.fixture(scope="module")
def runtime(tmp_path_factory):
    """Keep -I imports isolated, including the SDK helper's second interpreter."""
    node = shutil.which("node")
    if not node:
        pytest.skip("requires Node for offline provider workloads")
    root = tmp_path_factory.mktemp("offline-operator")
    venv.EnvBuilder(with_pip=False, symlinks=True).create(root)
    tools = root / "bin"
    python = tools / "python"
    (tools / "node").symlink_to(node)
    (tools / "sh").symlink_to("/bin/sh")
    # PATH never includes the caller's provider commands.
    for name in ("railway", "deno"):
        launcher = tools / name
        launcher.write_text(
            '#!/bin/sh\nexec "$OFFLINE_PYTHON" -I "$OFFLINE_SIMULATOR" '
            + name
            + ' "$@"\n'
        )
        launcher.chmod(0o700)
    site = Path(
        subprocess.check_output(
            [
                str(python),
                "-I",
                "-c",
                "import sysconfig; print(sysconfig.get_path('purelib'))",
            ],
            env={"PATH": str(tools)},
            text=True,
            timeout=10,
        ).strip()
    )
    assert site.resolve().is_relative_to(root.resolve())
    package = site / "vercel/sandbox"
    package.mkdir(parents=True)
    (package.parent / "__init__.py").touch()
    shutil.copyfile(SIMULATOR, package / "__init__.py")
    (package / "client.py").write_text("from . import SandboxClient\n")
    (site / "sitecustomize.py").write_text(
        "import sys\n"
        "def offline(event,args):\n"
        "    if event in ('socket.connect', 'socket.bind', 'socket.getaddrinfo'):\n"
        "        raise RuntimeError('offline fixture')\n"
        "sys.addaudithook(offline)\n"
    )
    return python


class Operator:
    def __init__(self, root, python, platform, mode):
        self.root = root
        self.python = python
        self.env = {
            "HOME": str(root),
            "PATH": str(python.parent),
            "TMPDIR": str(root),
            "OFFLINE_PYTHON": str(python),
            "OFFLINE_SIMULATOR": str(SIMULATOR),
            "ROPLU_OFFLINE_ROOT": str(root),
            "ROPLU_OFFLINE_MODE": mode,
        }
        if platform in ("deno", "vercel"):
            key = "DENO_DEPLOY_TOKEN" if platform == "deno" else "VERCEL_TOKEN"
            self.env[key] = "offline-fixture"
        (root / "compute").mkdir()
        (root / "input.json").write_text(json.dumps(PROVIDERS[platform]))
        self.test = root / "reviewed test.cjs"
        self.test.write_text(JS.replace("SHOULD_FAIL", json.dumps(mode == "failure")))
        args = [
            platform,
            "--config",
            "input.json",
            "--test",
            self.test.name,
            "--timeout",
            "15",
        ]
        plan = self.invoke("plan", *args)
        assert plan["test_sha256"] == hashlib.sha256(self.test.read_bytes()).hexdigest()
        self.expected = plan["test_sha256"]
        self.run_args = ["run", *args, "--approve", plan["approve"]]
        assert not self.calls

    @property
    def calls(self):
        log = self.root / "calls"
        return log.read_text().splitlines() if log.exists() else []

    @property
    def run(self):
        return next((self.root / "home").glob("*.run")).read_text()

    def invoke(self, *args, rc=0):
        result = subprocess.run(
            [
                str(self.python),
                "-I",
                "-B",
                "-c",
                BOOT,
                str(ROOT / "src"),
                "--home",
                "home",
                *args,
            ],
            env=self.env,
            cwd=self.root,
            text=True,
            capture_output=True,
            timeout=35,
        )
        assert result.returncode == rc, (result.stderr, result.stdout, self.calls)
        assert "offline-fixture" not in result.stdout + result.stderr
        if rc == 2:
            assert not result.stdout
            return {}
        return json.loads(result.stdout)

    def assert_job(self, count):
        compute = self.root / "compute"
        log = compute / "ran.log"
        observed = log.read_text().splitlines() if log.exists() else []
        assert observed == [self.expected] * count
        assert self.calls.count("execute") == count
        assert not list(compute.glob("roplu-*"))

    def assert_removed(self):
        assert self.calls.count("terminate") == 1
        assert self.calls[-1] == "lookup"
        assert self.calls.index("terminate") < len(self.calls) - 1
        row = json.loads((self.root / "record.json").read_text())
        assert row is None or row["status"] in ("stopped", "DESTROYED")
        journal = (self.root / "home" / self.run / "journal.json").read_text()
        assert "offline-fixture" not in journal
        assert json.loads(journal)["body"]["state"]["removed"] is True


@pytest.mark.parametrize("platform", PROVIDERS)
@pytest.mark.parametrize("mode", ["pass", "failure", "lose-exec"])
def test_result_and_exactly_one_dispatch(tmp_path, runtime, platform, mode):
    op = Operator(tmp_path, runtime, platform, mode)
    rc = 0 if mode == "pass" else 1
    receipt = op.invoke(*op.run_args, rc=rc)
    assert receipt["run"] == op.run and receipt["test_sha256"] == op.expected
    assert receipt["approved"] is False and receipt["cleanup"] == "confirmed"
    assert (receipt["result"] == "passed") is (rc == 0)
    before = op.calls
    assert op.invoke(*op.run_args, rc=rc) == receipt
    assert op.invoke("cleanup", op.run) == receipt
    assert op.calls == before and before.count("create") == 1
    op.assert_job(1)
    op.assert_removed()


@pytest.mark.parametrize("platform", PROVIDERS)
def test_cleanup_recovers_lost_ack_in_a_new_process(tmp_path, runtime, platform):
    op = Operator(tmp_path, runtime, platform, "lose-delete")
    op.invoke(*op.run_args, rc=2)
    held = op.invoke("show", op.run, rc=1)
    assert held["phase"] == "hold" and held["cleanup"] == "unconfirmed"
    assert not (tmp_path / "home" / op.run / "receipt.json").exists()
    assert op.calls[-1] == "terminate"
    final = op.invoke("cleanup", op.run)
    assert final["cleanup"] == "confirmed" and final["result"] == "passed"
    op.assert_job(1)
    op.assert_removed()


@pytest.mark.parametrize("platform", PROVIDERS)
def test_changed_generation_keeps_hold_without_termination(tmp_path, runtime, platform):
    op = Operator(tmp_path, runtime, platform, "replace")
    op.invoke(*op.run_args, rc=2)
    op.invoke("cleanup", op.run, rc=2)
    held = op.invoke("show", op.run, rc=1)
    assert held["phase"] == "hold" and held["cleanup"] == "unconfirmed"
    assert "terminate" not in op.calls
    op.assert_job(1)


@pytest.mark.parametrize("platform", PROVIDERS)
def test_lost_create_only_reconciles_with_ownership(tmp_path, runtime, platform):
    op = Operator(tmp_path, runtime, platform, "lose-create")
    if platform == "vercel":
        receipt = op.invoke(*op.run_args, rc=1)
        assert receipt["result"] == "unknown" and receipt["cleanup"] == "confirmed"
        op.assert_removed()
    else:
        op.invoke(*op.run_args, rc=2)
        op.invoke("cleanup", op.run, rc=2)
        assert op.invoke("show", op.run, rc=1)["phase"] == "hold"
        assert "terminate" not in op.calls
    count = op.calls
    op.invoke(*op.run_args, rc=1)
    assert op.calls == count and count.count("create") == 1
    op.assert_job(0)


@pytest.mark.parametrize("platform", ["deno", "railway"])
def test_empty_shell_input_cannot_count_as_success(tmp_path, runtime, platform):
    op = Operator(tmp_path, runtime, platform, "drop-stdin")
    receipt = op.invoke(*op.run_args, rc=1)
    assert receipt["result"] == "unknown" and receipt["cleanup"] == "confirmed"
    assert op.calls.count("execute") == 1
    assert not (tmp_path / "compute" / "ran.log").exists()
    op.assert_removed()
