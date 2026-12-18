"""Validate CI reports against real lifecycle records without external services."""

import io
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from unittest.mock import patch
from xml.etree import ElementTree

import pytest

from roplu import cli
from roplu.evidence import records
from roplu.execution import attempts
from roplu.integrations.exporters import JUnitExporter
from roplu.integrations.extensions import Exporter, export_record
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.workers.registry import register


@pytest.fixture
def state(tmp_path):
    cfg = Config(tmp_path.resolve() / "state")
    db = Database(cfg.home)
    register(db, "node", "worker", "slot")
    return db, cfg


def make_record(state, phase="RELEASED", outcome="SUCCEEDED", *, reason="held"):
    db, cfg = state
    key = attempts.reserve(
        db, "ci-test", "slot", "a" * 40, IMAGE, cfg.limits(), "private-daemon"
    )
    if phase != "RESERVED":
        attempts.starting(db, key)
        if phase != "STARTING":
            attempts.bind(db, key, "b" * 64)
            attempts.running(db, key)
            if phase != "RUNNING":
                identity = {
                    "attempt_id": key,
                    "daemon_id": "private-daemon",
                    "container_id": "b" * 64,
                }
                if outcome is not None:
                    if outcome == "CANCELLED":
                        attempts.cancel(db, key)
                    terminal = {
                        **identity,
                        "outcome": outcome,
                        "exit_code": 0 if outcome in ("SUCCEEDED", "UNKNOWN") else 1,
                    }
                    attempts.stage(db, key, terminal, records.canonical(terminal))
                if phase == "HOLD":
                    attempts.hold(db, key, reason)
                elif phase == "RELEASED":
                    attempts.release(db, key, {**identity, "absent": True})
    record = records.attempt_record(db, key)
    assert records.verify_record(record)
    return record


def command(home, *args):
    out, err = io.StringIO(), io.StringIO()
    with (
        redirect_stdout(out),
        redirect_stderr(err),
        patch.object(cli, "Docker") as docker,
    ):
        code = cli.main(["--home", str(home), *args])
    docker.assert_not_called()
    return code, out.getvalue(), err.getvalue()


@pytest.mark.parametrize(
    "phase,outcome,tag,code",
    [
        ("RELEASED", "SUCCEEDED", None, 0),
        ("RELEASED", "FAILED", "failure", 1),
        ("RELEASED", "CANCELLED", "error", 1),
        ("RELEASED", "TIMEOUT", "error", 1),
        ("RELEASED", "UNKNOWN", "error", 3),
        ("HOLD", "SUCCEEDED", "error", 3),
        ("HOLD", "FAILED", "error", 3),
        ("HOLD", None, "error", 3),
        ("RESERVED", None, "error", 3),
        ("STARTING", None, "error", 3),
        ("RUNNING", None, "error", 3),
        ("VERIFYING", "SUCCEEDED", "error", 3),
    ],
)
def test_lifecycle_report_and_cli_status(state, phase, outcome, tag, code):
    db, cfg = state
    record = make_record(state, phase, outcome)
    before = db.path.read_bytes()
    exporter = JUnitExporter()
    assert isinstance(exporter, Exporter)
    encoded = export_record(record, exporter)
    root = ElementTree.fromstring(encoded)
    cases = root.findall("./testsuite/testcase")
    assert len(cases) == 1
    case = cases[0]
    assert case.attrib == {"classname": "roplu.execution", "name": "ci-test"}
    assert case.find("skipped") is None
    for element in (root, root.find("testsuite")):
        assert element.get("tests") == "1"
        assert element.get("failures") == str(int(tag == "failure"))
        assert element.get("errors") == str(int(tag == "error"))
        assert element.get("skipped") == "0"
        assert "time" not in element.attrib
    for candidate in ("failure", "error"):
        assert (case.find(candidate) is not None) is (candidate == tag)
    summary = case.findtext("system-out")
    assert f"attempt_id={record['attempt']['id']}" in summary
    assert f"record_digest={record['record_digest']}" in summary
    assert f"phase={phase}" in summary
    assert f"released={'true' if phase == 'RELEASED' else 'false'}" in summary
    result, output, error = command(cfg.home, "junit-report", record["attempt"]["id"])
    assert (result, error) == (code, "")
    assert output.encode("utf-8") == encoded
    assert records.attempt_record(db, record["attempt"]["id"]) == record
    assert db.path.read_bytes() == before


def test_free_text_and_host_details_are_excluded(state):
    reason = 'private /srv/secret <failure message="fake">&\x00\x1b\uffff' * 10000
    record = make_record(state, "HOLD", None, reason=reason)
    encoded = export_record(record, JUnitExporter())
    assert len(encoded) < 2048
    for private in (b"private", b"/srv/secret", b"\x00", b"\x1b", b"fake"):
        assert private not in encoded
    case = ElementTree.fromstring(encoded).find("./testsuite/testcase")
    assert len(case.findall("error")) == 1
    assert case.find("failure") is None
    assert case.find("error").get("type") == "roplu.unreleased"


@pytest.mark.parametrize("rehash", [False, True])
def test_inconsistent_record_is_rejected(state, rehash):
    record = make_record(state)
    record["release"]["released"] = False
    if rehash:
        del record["record_digest"]
        record["record_digest"] = (
            "sha256:" + sha256(records.canonical(record)).hexdigest()
        )
    with pytest.raises(ValueError, match="invalid execution record"):
        export_record(record, JUnitExporter())


@pytest.mark.parametrize("task", ['name<&"', "name\x00", "a" * 65])
def test_unsafe_or_oversized_identity_is_rejected(state, task):
    record = make_record(state)
    record["attempt"]["task_id"] = task
    del record["record_digest"]
    record["record_digest"] = "sha256:" + sha256(records.canonical(record)).hexdigest()
    with pytest.raises(ValueError, match="invalid execution record"):
        export_record(record, JUnitExporter())


def test_corrupt_local_artifact_emits_no_xml(state):
    db, cfg = state
    record = make_record(state)
    with db.write() as conn:
        conn.execute("UPDATE artifacts SET body=?", (b"altered",))
    code, output, error = command(cfg.home, "junit-report", record["attempt"]["id"])
    assert code == 2
    assert output == ""
    assert "execution record and artifact" in error


def test_unknown_attempt_emits_no_xml(state):
    _, cfg = state
    code, output, error = command(cfg.home, "junit-report", "0" * 32)
    assert code == 2
    assert output == ""
    assert "not found" in error


def test_missing_home_is_not_initialized(tmp_path):
    home = tmp_path / "absent"
    code, output, error = command(home, "junit-report", "0" * 32)
    assert code == 3
    assert output == ""
    assert error
    assert not home.exists()


def test_json_switch_cannot_change_the_xml_contract(tmp_path):
    home = tmp_path / "absent"
    code, output, error = command(home, "--json", "junit-report", "0" * 32)
    assert code == 2
    assert output == ""
    assert "without --json" in error
    assert not home.exists()


def test_module_entrypoint_preserves_failure_status(state):
    _, cfg = state
    record = make_record(state, outcome="FAILED")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "roplu",
            "--home",
            str(cfg.home),
            "junit-report",
            record["attempt"]["id"],
        ],
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 1
    assert result.stderr == b""
    assert (
        ElementTree.fromstring(result.stdout).find("./testsuite/testcase/failure")
        is not None
    )
