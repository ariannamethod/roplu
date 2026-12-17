"""Offline activation of a trusted, preinstalled local Roplu version."""

import fcntl
import json
import os
import re
import secrets
import select
import signal
import sqlite3
import stat
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from roplu.state.db import Database
from roplu.state.maintenance import _require_idle

_TIMEOUT = 5
_MAX_OUTPUT = 8 * 1024 * 1024


@contextmanager
def _locked(directory: Path) -> Iterator[int]:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def _trusted(path: Path, *, executable: bool = False) -> None:
    info = path.lstat()
    expected = stat.S_ISREG if executable else stat.S_ISDIR
    if (
        not expected(info.st_mode)
        or info.st_uid not in (0, os.geteuid())
        or info.st_mode & 0o022
        or not os.access(path, os.X_OK)
    ):
        raise ValueError("untrusted installation path")


def _target(root: Path, version: str) -> str:
    if not isinstance(version, str) or not re.fullmatch(
        r"[0-9][0-9a-zA-Z]*(?:[.+_-][0-9a-zA-Z]+)*", version
    ):
        raise ValueError("invalid version")
    target = f"versions/{version}"
    _trusted(root / target)
    _trusted(root / target / "bin")
    _trusted(root / target / "bin/roplu", executable=True)
    return target


def _idle(db: Database) -> None:
    with db.read() as conn:
        if conn.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise ValueError("unsupported database")
        _require_idle(conn)


def _check(cli: Path, home: Path, version: str) -> None:
    deadline = time.monotonic() + _TIMEOUT
    output = bytearray()
    with subprocess.Popen(
        [cli, "--home", home, "--json", "status"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={
            "PATH": os.defpath,
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        cwd=cli.parent,
        start_new_session=True,
    ) as proc:
        assert proc.stdout is not None
        try:
            while True:
                left = deadline - time.monotonic()
                if left <= 0 or not select.select([proc.stdout], [], [], left)[0]:
                    raise RuntimeError("status timed out")
                block = os.read(proc.stdout.fileno(), 65536)
                if not block:
                    break
                output.extend(block)
                if len(output) > _MAX_OUTPUT:
                    raise RuntimeError("status output too large")
            if proc.wait(timeout=deadline - time.monotonic()) != 0:
                raise RuntimeError("status failed")
        except BaseException:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
            raise

    data = json.loads(output)
    if (
        not isinstance(data, dict)
        or data.get("schema") != "roplu.v1"
        or data.get("version") != version
        or data.get("drain") is not True
        or not isinstance(data.get("counts"), dict)
        or type(data["counts"].get("active")) is not int
        or data["counts"]["active"] != 0
    ):
        raise RuntimeError("unexpected status")


def _replace(current: Path, target: str) -> None:
    staged = current.with_name(".activate-" + secrets.token_hex(16))
    staged.symlink_to(target)
    try:
        os.replace(staged, current)
    finally:
        staged.unlink(missing_ok=True)


def activate(db: Database, root: Path, version: str) -> None:
    """Switch current atomically and leave admissions drained on either outcome."""
    if not isinstance(root, Path) or not root.is_absolute() or ".." in root.parts:
        raise ValueError("expected absolute installation root")
    try:
        _trusted(root)
        with _locked(root) as directory, _locked(db.home):
            _trusted(root / "versions")
            current = root / "current"
            previous = os.readlink(current)
            if previous != _target(root, Path(previous).name):
                raise ValueError("expected relative versions/<version> link")
            target = _target(root, version)
            _idle(db)
            try:
                _replace(current, target)
                os.fsync(directory)
                _check(current / "bin/roplu", db.home.resolve(strict=True), version)
                _idle(db)
            except BaseException as exc:
                try:
                    if os.readlink(current) != previous:
                        _replace(current, previous)
                        os.fsync(directory)
                except OSError as rollback:
                    raise RuntimeError(
                        "rollback uncertain, inspect current before resuming"
                    ) from rollback
                if isinstance(exc, Exception):
                    raise RuntimeError(
                        "activation failed, previous version retained"
                    ) from exc
                raise
    except (OSError, sqlite3.Error) as exc:
        raise RuntimeError("cannot access or lock installation and state") from exc
