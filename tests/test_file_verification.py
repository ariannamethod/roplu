"""Verify transferred synthetic evidence through the public CLI without state."""

import io
import json
import stat
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

import pytest

from fake_engine import FakeEngine
from roplu import cli
from roplu.evidence import artifacts, records, verification
from roplu.execution import runner, workload
from roplu.state.config import Config
from roplu.state.db import Database
from roplu.workers.registry import register


@pytest.fixture
def state(tmp_path):
    cfg = Config(tmp_path.resolve() / "producer")
    db = Database(cfg.home)
    register(db, "node", "worker", "slot")
    return db, cfg


def saved_record(state, tmp_path, *, exit_code=0, hold=False, no_artifact=False):
    db, cfg = state
    engine = FakeEngine(exit_code=exit_code)
    method = "inspect" if no_artifact else "remove"
    replacement = {"side_effect": RuntimeError("unavailable")} if no_artifact else {}
    with (
        patch.object(engine, method, **replacement)
        if hold
        else patch.object(engine, "remove", wraps=engine.remove)
    ):
        row = runner.submit(db, engine, cfg, "task", "slot", workload.demo())
    record = records.attempt_record(db, row["id"])
    path = tmp_path / "record.json"
    path.write_bytes(records.canonical(record))
    artifact = tmp_path / "artifact.json"
    if record["artifact"]:
        artifacts.export(db, row["id"], artifact)
    return record, path, artifact


def command(*args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(["--json", *map(str, args)])
    return code, out.getvalue(), err.getvalue()


@pytest.mark.parametrize("exit_code,hold", [(0, False), (1, False), (0, True)])
def test_file_pair_verifies_without_controller_or_config(
    state, tmp_path, exit_code, hold
):
    record, path, artifact = saved_record(
        state, tmp_path, exit_code=exit_code, hold=hold
    )
    consumer = tmp_path / "absent-consumer"
    before = state[0].path.read_bytes()
    with (
        patch.object(
            cli, "load_config", side_effect=AssertionError("configuration opened")
        ),
        patch.object(cli, "Database", side_effect=AssertionError("database opened")),
        patch.object(cli, "Docker", side_effect=AssertionError("Docker contacted")),
    ):
        code, out, err = command(
            "--home",
            consumer,
            "--config",
            tmp_path / "absent.toml",
            "verify-record",
            path,
            "--attempt-id",
            record["attempt"]["id"],
            "--artifact",
            artifact,
        )
    assert (code, err) == (0, "")
    result = json.loads(out)
    assert result == {
        "valid": True,
        "claim": "record_and_artifact_consistency",
        "attempt_id": record["attempt"]["id"],
        "record_digest": record["record_digest"],
        "artifact_digest": record["artifact"]["digest"],
        "artifact_checked": True,
        "phase": record["attempt"]["phase"],
        "outcome": record["attempt"]["outcome"],
        "released": record["release"]["released"],
    }
    assert not consumer.exists() and state[0].path.read_bytes() == before


@pytest.mark.parametrize(
    "change", ["same-size-edit", "short", "extra", "missing", "wrong-id"]
)
def test_pair_mismatches_fail_without_output(state, tmp_path, change):
    record, path, artifact = saved_record(state, tmp_path)
    key = record["attempt"]["id"]
    body = artifact.read_bytes()
    if change == "same-size-edit":
        artifact.write_bytes(bytes([body[0] ^ 1]) + body[1:])
    elif change == "short":
        artifact.write_bytes(body[:-1])
    elif change == "extra":
        artifact.write_bytes(body + b"\n")
    elif change == "wrong-id":
        key = "0" * 32
    args = [] if change == "missing" else ["--artifact", artifact]
    code, out, err = command("verify-record", path, "--attempt-id", key, *args)
    assert code == 2 and not out and "Evidence does not match" in err


def test_record_without_artifact_preserves_hold_and_refuses_extra_file(state, tmp_path):
    record, path, artifact = saved_record(state, tmp_path, hold=True, no_artifact=True)
    assert record["artifact"] is None
    result = verification.verify_files(path, record["attempt"]["id"])
    assert result["valid"] is True and result["phase"] == "HOLD"
    assert result["outcome"] is None and result["artifact_checked"] is False
    artifact.write_bytes(b"unrelated")
    with pytest.raises(ValueError):
        verification.verify_files(path, record["attempt"]["id"], artifact)


@pytest.mark.parametrize(
    "contents",
    [b"[]", b"{", b'{"schema":1,"schema":2}', b"x" * (verification.MAX_FILE_BYTES + 1)],
)
def test_bad_or_oversized_record_is_rejected_without_state(tmp_path, contents):
    path = tmp_path / "record.json"
    path.write_bytes(contents)
    code, out, err = command(
        "--home", tmp_path / "absent", "verify-record", path, "--attempt-id", "0" * 32
    )
    assert code == 2 and not out and "Evidence does not match" in err
    assert not (tmp_path / "absent").exists()


def test_cli_exports_exact_private_bytes_without_overwriting(state, tmp_path):
    record, _, artifact = saved_record(state, tmp_path)
    destination = tmp_path / "export.json"
    key = record["attempt"]["id"]
    before = state[0].path.read_bytes()
    with patch.object(cli, "Docker", side_effect=AssertionError("Docker contacted")):
        code, out, err = command(
            "--home", state[1].home, "artifact", key, "--output", destination
        )
    assert (code, err) == (0, "")
    assert json.loads(out) == {"attempt_id": key, "exported": True}
    assert destination.read_bytes() == artifact.read_bytes()
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    code, out, err = command(
        "--home", state[1].home, "artifact", key, "--output", destination
    )
    assert code == 3 and not out and "new output filename" in err
    assert (
        destination.read_bytes() == artifact.read_bytes()
        and state[0].path.read_bytes() == before
    )
    code, out, err = command("--home", state[1].home, "artifact", key)
    assert (code, err) == (0, "") and json.loads(out) == json.loads(
        artifact.read_bytes()
    )


def test_modified_record_and_symlink_are_refused(state, tmp_path):
    record, path, artifact = saved_record(state, tmp_path)
    link = tmp_path / "link.json"
    link.symlink_to(artifact)
    with pytest.raises(ValueError):
        verification.verify_files(path, record["attempt"]["id"], link)
    record["release"]["released"] = False
    path.write_bytes(records.canonical(record))
    with pytest.raises(ValueError):
        verification.verify_files(path, record["attempt"]["id"], artifact)
