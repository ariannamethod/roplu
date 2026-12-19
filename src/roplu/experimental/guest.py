"""One trusted macOS guest attempt. Reconciliation only reads local evidence.

No Docker reservations, Backend v1 handles or automatic release operations.
The harness owns VM slots, guest creation and teardown.
"""

import fcntl
import json
import os
import re
import shlex
import stat
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

SCHEMA = "roplu.experimental.guest.v1"
_RUN_ID = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}")
_INFRA = {
    "invalid_request": 64,
    "backend_unavailable": 69,
    "infra_error": 70,
    "transport_timeout": 71,
    "busy": 75,
    "configuration_error": 78,
    "cancelled": 130,
    "dispatcher_timeout": 71,
}


def _need(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _relative(name: str) -> bool:
    return (
        bool(re.fullmatch(r"[a-zA-Z0-9_./-]+", name))
        and not name.startswith(("/", "-"))
        and ".." not in name
        and all(part.lower() not in ("", ".", ".git") for part in name.split("/"))
    )


def _validate_url(repo: str) -> None:
    _need(
        not any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in repo)
        and not any(s in repo for s in ("?", "#", "\\", "..")),
        "unsafe clone URL",
    )
    if repo.startswith(("https://", "ssh://")):
        url = urlsplit(repo)
        _need(
            url.hostname
            and not url.hostname.startswith("-")
            and url.path
            and url.password is None
            and (url.scheme != "https" or url.username is None)
            and not (url.username or "").startswith("-"),
            "expected a credential-free HTTPS or SSH clone URL",
        )
    else:
        _need(
            re.fullmatch(r"[\w.][\w.-]*@[\w.][\w.-]*:[\w./-]+", repo, re.ASCII),
            "only HTTPS and SSH clone URLs are supported",
        )


@dataclass(frozen=True)
class GuestRequest:
    repo: str
    ref: str
    script: str
    artifacts: tuple[str, ...] = ()
    timeout: int = 900

    def __post_init__(self) -> None:
        _validate_url(self.repo)
        _need(re.fullmatch(r"[0-9a-fA-F]{7,40}", self.ref), "expected a commit SHA")
        _need(_relative(self.script), "unsafe test script path")
        _need(
            isinstance(self.artifacts, tuple)
            and len(set(self.artifacts)) == len(self.artifacts)
            and all(_relative(item) for item in self.artifacts),
            "invalid artifact list",
        )
        _need(
            type(self.timeout) is int and 1 <= self.timeout <= 86400, "bad test timeout"
        )

    def identity(self) -> dict:
        return {
            "repo": self.repo,
            "requested_ref": self.ref,
            "script": self.script,
            "timeout_seconds": self.timeout,
        }


def _regular(path: Path) -> Path:
    info = path.lstat()
    _need(
        stat.S_ISREG(info.st_mode)
        and info.st_nlink == 1
        and path.resolve(strict=True) == path,
        "expected a regular file without links",
    )
    return path


def _config_allows(config: Path, repo: str) -> None:
    # The dispatcher also validates the complete config before allocating a VM.
    allowed = None
    for line in config.read_text(encoding="utf-8").splitlines():
        key, sep, raw = line.strip().partition("=")
        if sep and key.strip() == "MACOS_RUN_ALLOWED_REPOS":
            values = shlex.split(raw, comments=True)
            _need(allowed is None and len(values) == 1, "ambiguous repo allowlist")
            allowed = values[0].split()
    _need(allowed and repo in allowed, "clone URL absent from the exact allowlist")


def _save(path: Path, record: dict) -> None:
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(record, out, sort_keys=True, allow_nan=False)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temp).unlink(missing_ok=True)


@contextmanager
def _lock(attempt: Path, mode: int) -> Iterator[None]:
    fd = os.open(attempt, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _unique(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    _need(len(result) == len(pairs), "duplicate JSON key")
    return result


def _read(path: Path) -> dict:
    _need(_regular(path).stat().st_size <= 32 * 1024 * 1024, "oversize evidence")
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    _need(isinstance(data, dict), "expected a JSON object")
    return data


def _stop(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def _invoke(
    attempt: Path, harness: Path, config: Path, job: GuestRequest, deadline: int
) -> dict:
    argv = [
        str(harness),
        "run",
        "--repo",
        job.repo,
        "--ref",
        job.ref,
        "--script",
        job.script,
        "--timeout",
        str(job.timeout),
        "--artifacts",
        " ".join(job.artifacts),
    ]
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "LANG": "C",
        "LC_ALL": "C",
        "PYTHONDONTWRITEBYTECODE": "1",
        "MACOS_RUN_CONFIG": str(config),
        "MACOS_RUN_RESULTS_DIR": str(attempt / "results"),
    }
    with (
        (attempt / "dispatcher.out").open("xb") as out,
        (attempt / "dispatcher.err").open("xb") as err,
    ):
        proc = subprocess.Popen(
            argv,
            cwd=attempt,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            start_new_session=True,
        )
        try:
            proc.wait(timeout=deadline)
        except subprocess.TimeoutExpired:
            if proc.poll() is None:
                _stop(proc)
                return {"state": "deadline_exceeded", "returncode": proc.returncode}
        except KeyboardInterrupt:
            _stop(proc)
            return {"state": "cancelled", "returncode": proc.returncode}
    return {"state": "exited", "returncode": proc.returncode}


def run_guest(
    attempt: Path,
    request: GuestRequest,
    *,
    harness: Path,
    config: Path,
    deadline: int = 3600,
) -> dict:
    """Create an exclusive attempt directory and dispatch exactly once."""
    _need(type(deadline) is int and 1 <= deadline <= 172800, "bad dispatcher deadline")
    _need(harness.is_absolute() and config.is_absolute(), "use absolute owner paths")
    _need(os.access(_regular(harness), os.X_OK), "harness is not executable")
    _config_allows(_regular(config), request.repo)
    _need(attempt.is_absolute() and attempt.resolve() == attempt, "unsafe attempt path")
    attempt.mkdir(mode=0o700, exist_ok=False)
    _save(
        attempt / "request.json",
        {
            "schema": SCHEMA,
            **request.identity(),
            "requested_artifacts": list(request.artifacts),
            "deadline": deadline,
        },
    )
    with _lock(attempt, fcntl.LOCK_EX):
        try:
            outcome = _invoke(attempt, harness, config, request, deadline)
        except (OSError, subprocess.SubprocessError):
            outcome = {"state": "dispatcher_error", "returncode": None}
        _save(attempt / "supervisor.json", outcome)
    receipt = recover_guest(attempt)
    _save(attempt / "receipt.json", receipt)
    return receipt


def _held(reason: str, status: str = "unknown") -> dict:
    return {
        "schema": SCHEMA,
        "status": status,
        "exit_code": _INFRA.get(status, 70),
        "held": True,
        "cleanup_confirmed": False,
        "reason": reason,
    }


def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    _need(parsed.utcoffset() == timedelta(0), "expected UTC timestamps")
    return parsed


def _check_proof(directory: Path, data: dict, job: GuestRequest) -> list:
    proof = _read(directory / "doctor.json")
    result = _read(directory / "result.json")
    guard = _read(directory / "vm.json")
    metrics = guard["metrics"]
    _need(
        guard["event"] == "finished"
        and guard["run_id"] == directory.name
        and guard["error"] is None
        and guard["cleanup"]["complete"] is True
        and guard["cleanup"] == data["cleanup"]
        and metrics["vm_stop_reason"] == "requested"
        and type(metrics["qemu_exit_code"]) is int
        and _timestamp(metrics["qemu_started_at"])
        <= _timestamp(data["timestamps"]["ended_at"])
        and all(data["metrics"][k] == v for k, v in metrics.items()),
        "missing or inconsistent VM guardian report",
    )
    _need(result == data["worker_result"], "inconsistent worker result")
    for doc in (data, proof, result):
        _need(
            type(doc["protocol"]) is int
            and doc["protocol"] == 1
            and doc["evidence_kind"] == "live_worker",
            "live worker evidence required",
        )
        facts = doc["worker"]
        _need(
            facts["uname_s"] == "Darwin"
            and facts["arch"] == "x86_64"
            and facts["uname_a"].startswith("Darwin ")
            and facts["sw_vers"]["product_version"]
            and facts["sw_vers"]["build_version"],
            "missing Darwin x86_64 facts",
        )
        _need(facts["sw_vers"] == data["worker"]["sw_vers"], "guest OS changed")
    _need(
        proof["status"] == "ready"
        and proof["checks"]
        and data["checks"]
        and all(c["ok"] is True for c in (*proof["checks"], *data["checks"])),
        "guest doctor did not pass",
    )
    for key in (
        *job.identity(),
        "run_id",
        "status",
        "exit_code",
        "test_exit_code",
        "resolved_sha",
        "worker",
        "artifacts",
    ):
        _need(result[key] == data[key], "worker and dispatcher disagree")
    _need(
        data["metrics"]["accelerator"] == "tcg"
        and result["cleanup"]["complete"] is True
        and type(result["exit_code"]) is int
        and type(result["test_exit_code"]) is type(data["test_exit_code"])
        and type(data["worker_transport_exit_code"]) is int
        and data["worker_transport_exit_code"] == 0,
        "incomplete guest transport or cleanup proof",
    )
    sha = data["resolved_sha"]
    _need(
        re.fullmatch("[0-9a-f]{40}", sha) and sha.startswith(job.ref.lower()),
        "resolved SHA mismatch",
    )
    for name in ("stdout.log", "stderr.log", "infra.log", "transport.log"):
        _regular(directory / name)
    artifacts, missing = result["artifacts"], result["missing_artifacts"]
    _need(
        data["requested_artifacts"] == list(job.artifacts)
        and isinstance(artifacts, list)
        and isinstance(missing, list)
        and all(path in job.artifacts for path in missing)
        and (data["status"] != "ok" or not missing),
        "inconsistent artifact request or manifest",
    )
    seen = set()
    for item in artifacts:
        name, size = item["path"], item["size_bytes"]
        _need(
            _relative(name)
            and name not in seen
            and any(name == p or name.startswith(p + "/") for p in job.artifacts)
            and type(size) is int
            and _regular(directory / "artifacts" / name).stat().st_size == size,
            "unsafe, missing or mismatched artifact",
        )
        seen.add(name)
    if data["status"] == "ok":
        for path in job.artifacts:
            _need(
                any(name == path or name.startswith(path + "/") for name in seen),
                "successful test missing a requested artifact",
            )
    return artifacts


def _recover(attempt: Path) -> dict:
    info = attempt.lstat()
    _need(
        attempt.is_absolute()
        and attempt.resolve(strict=True) == attempt
        and stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and not info.st_mode & 0o077,
        "expected a private owned attempt directory",
    )
    req = _read(attempt / "request.json")
    _need(
        req["schema"] == SCHEMA and isinstance(req["requested_artifacts"], list),
        "unsupported request",
    )
    job = GuestRequest(
        req["repo"],
        req["requested_ref"],
        req["script"],
        tuple(req["requested_artifacts"]),
        req["timeout_seconds"],
    )
    # A disconnected caller may never save the subprocess result. Durable
    # dispatcher and guest evidence can still reconcile the original request.
    supervisor = attempt / "supervisor.json"
    code = None
    if os.path.lexists(supervisor):
        observation = _read(supervisor)
        if observation["state"] == "cancelled":
            return _held("dispatcher cancelled", "cancelled")
        if observation["state"] == "deadline_exceeded":
            return _held("dispatcher deadline exceeded", "dispatcher_timeout")
        if observation["state"] != "exited":
            return _held("dispatcher did not exit normally")
        code = observation["returncode"]
        _need(type(code) is int and 0 <= code <= 255, "invalid dispatcher code")
    results = attempt / "results"
    _need(results.is_dir() and not results.is_symlink(), "unsafe result directory")
    runs = [p for p in results.iterdir() if p.name != ".retention.lock"]
    _need(len(runs) == 1, "expected exactly one guest run")
    directory = runs[0]
    _need(
        _RUN_ID.fullmatch(directory.name)
        and not directory.is_symlink()
        and directory.is_dir()
        and not os.path.lexists(directory / ".active"),
        "active or invalid run directory",
    )
    data = _read(directory / "metadata.json")
    _need(
        type(data["protocol"]) is int
        and data["protocol"] == 1
        and data["mode"] == "run"
        and data["backend"] == "qemu-tcg"
        and data["run_id"] == directory.name
        and all(data[k] == v for k, v in job.identity().items())
        and type(data["timeout_seconds"]) is int,
        "dispatcher request mismatch",
    )
    stamps = data["timestamps"]
    _need(
        _timestamp(stamps["ended_at"]) >= _timestamp(stamps["started_at"]),
        "bad timestamps",
    )
    status, rc = data["status"], data["exit_code"]
    _need(type(rc) is int and (code is None or code == rc), "dispatcher exit mismatch")
    if status in _INFRA and rc == _INFRA[status]:
        return _held("no completed guest test", status)
    _need(data["cleanup"]["complete"] is True, "VM teardown unconfirmed")
    test_rc = data["test_exit_code"]
    _need(
        (status == "ok" and rc == 0 and type(test_rc) is int and test_rc == 0)
        or (
            status == "test_failed"
            and 1 <= rc <= 255
            and type(test_rc) is int
            and test_rc == rc
        )
        or (status == "timeout" and rc == 124 and test_rc is None),
        "inconsistent test outcome",
    )
    artifacts = _check_proof(directory, data, job)
    return {
        "schema": SCHEMA,
        "status": status,
        "exit_code": rc,
        "test_exit_code": test_rc,
        "held": False,
        "cleanup_confirmed": True,
        "run_id": directory.name,
        "evidence_kind": "live_worker",
        "resolved_sha": data["resolved_sha"],
        "artifacts": artifacts,
        **job.identity(),
    }


def recover_guest(attempt: Path) -> dict:
    """Re-read the original evidence without dispatching or releasing anything."""
    try:
        with _lock(attempt, fcntl.LOCK_SH):
            return _recover(attempt)
    except (
        OSError,
        KeyError,
        ValueError,
        TypeError,
        AttributeError,
        RecursionError,
        RuntimeError,
    ):
        return _held("incomplete, unsafe or inconsistent attempt evidence")
