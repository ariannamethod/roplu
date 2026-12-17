"""Offline checks of the fixed diagnostic vocabulary, from launcher to journal."""

import json
import os
import runpy
import sqlite3
import subprocess
import sys
from unittest.mock import Mock

import pytest

from roplu.provisioning import guest_agent as agent
from roplu.provisioning import guest as guest
from roplu.provisioning.drivers import island as island
from roplu.provisioning import output as provider_output
from roplu.provisioning.core import Context, digest


@pytest.mark.parametrize(
    "failure,expected",
    [
        (subprocess.CalledProcessError(-4, "private"), 41),
        (subprocess.CalledProcessError(-9, "private"), 42),
        (subprocess.CalledProcessError(127, "private"), 43),
        (subprocess.CalledProcessError(46, "private"), 48),
        (subprocess.TimeoutExpired("private", 1), 44),
        (TimeoutError("private"), 44),
        (sqlite3.OperationalError("private"), 45),
        (ValueError("private"), 46),
        (OSError("private"), 47),
        (RuntimeError("private"), 48),
    ],
)
def test_launcher_returns_category_only(failure, expected, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", [agent.__file__, "run"])
    monkeypatch.setattr(os, "getuid", lambda: 1000)
    # Raise before calling the agent or opening any database.
    monkeypatch.setattr(json, "load", Mock(side_effect=failure))
    with pytest.raises(SystemExit) as exited:
        runpy.run_path(agent.__file__, run_name="__main__")
    assert exited.value.code == expected
    assert capsys.readouterr() == ("", "")


def context(tmp_path, platform="aws-ec2"):
    path = tmp_path / "task"
    # Reserve room for a full 2 KiB prior report plus the mission envelope.
    path.write_bytes(b"x" * 2304)
    plan = dict(test_sha256=digest(path.read_bytes()), agent=guest.profile(platform))
    config = dict(mode=guest.MODE, output="json")
    return Context(
        platform, "roplu-" + "a" * 16, config, tmp_path, path, 550, plan=plan
    )


@pytest.mark.parametrize("platform", island.SUPPORTED)
def test_script_bounds_and_shell_syntax(tmp_path, platform):
    boot = island.script(context(tmp_path, platform))
    assert len(boot) <= 16384
    subprocess.run(["/bin/sh", "-n"], input=boot, check=True, timeout=5)


@pytest.mark.parametrize(
    "fetch,run,cleanup,expected",
    [
        (124, 0, 0, "download 44"),
        (47, 0, 0, "download 47"),
        (193, 0, 0, "download 48"),
        (0, 132, 0, "inference 41"),
        (0, 137, 0, "inference 42"),
        (0, 43, 0, "inference 43"),
        (0, 45, 0, "inference 45"),
        (0, 46, 0, "inference 46"),
        (0, 49, 0, "inference 48"),
        (0, 0, 1, "inference 47"),
        (0, 0, 0, "inference"),
    ],
)
def test_shell_status_survives_errexit(tmp_path, fetch, run, cleanup, expected):
    ctx = context(tmp_path)
    marker = island.marker(ctx)
    boot = island.script(ctx).decode()
    # Exercise the actual conditional logic in isolation. No bootstrap, shutdown,
    # hardware device, model or command beyond shell builtins is used.
    _, start, tail = boot.partition("status=FAIL\n")
    assert start and "trap " not in tail and "systemctl" not in tail
    tail = tail.replace(provider_output.emit(marker), "").replace(
        ">/dev/ttyS0", ">>serial"
    )
    (tmp_path / "job").mkdir()
    harness = f"""set -eu
worker=unused
job=job
timeout() {{
  printf 'private' >&2
  case "$*" in
    *fetch) return {fetch} ;;
    *run) return {run} ;;
    *) return 17 ;;
  esac
}}
rm() {{ return {cleanup}; }}
"""
    result = subprocess.run(
        ["/bin/sh"],
        input=harness + start + tail,
        cwd=tmp_path,
        env={"PATH": "/nonexistent"},
        text=True,
        capture_output=True,
        check=True,
        timeout=5,
    )
    assert result.stderr == result.stdout == ""
    outcome = "FAIL" if fetch or run or cleanup else "PASS"
    console = (tmp_path / "serial").read_text()
    assert console == f"{marker} STEP {expected}\n{marker} {outcome}\n"
    if outcome == "FAIL":
        with pytest.raises(ValueError, match="guest test failed"):
            island.observe(ctx, console)
        phase, code = expected.split()
        assert ctx.state["guest_step"] == phase
        assert ctx.state["guest_code"] == int(code)
        assert ctx.result == "failed" and ctx.state["guest"] == "FAIL"
        assert "private" not in (tmp_path / "journal.json").read_text()


@pytest.mark.parametrize(
    "details,legacy",
    [
        (["download"], "download"),
        (["inference"], "inference"),
        (["download 49"], None),
        (["inference 41 private"], None),
        (["inference 41", "download 47"], None),
        (["inference 41", "inference 42"], None),
        (["unknown 44"], None),
    ],
)
def test_only_unambiguous_diagnostics_for_this_run(tmp_path, details, legacy):
    ctx = context(tmp_path)
    marker = island.marker(ctx)
    steps = [f"serial: {marker} STEP {detail}" for detail in details]
    foreign = marker.replace(ctx.name, "roplu-" + "b" * 16)
    console = "\n".join([*steps, f"{foreign} STEP download 44", f"{marker} FAIL"])
    with pytest.raises(ValueError, match="guest test failed"):
        island.observe(ctx, console)
    assert ctx.state.get("guest_step") == legacy
    assert "guest_code" not in ctx.state
    assert ctx.state["guest"] == "FAIL"
