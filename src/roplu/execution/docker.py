"""Run a single-use, isolated Node test container on the pinned local engine."""

import json
import re
from importlib.resources import files
from typing import Any

from roplu.execution.local_engine import LocalEngine
from roplu.execution.preflight import PreflightError, PreflightTimeout
from roplu.execution.workload import MAX_BYTES
from roplu.state.config import AMD64_CONFIG, IMAGE, MIN_PIDS

_CONTAINER = re.compile("[a-f0-9]{64}")
_ATTEMPT = re.compile("[a-f0-9]{32}")
# Request only the identity and state fields needed to make an observation.
_PROJECTION = (
    '[{{json .Id}},{{json .Name}},{{json (index .Config.Labels "roplu.attempt")}},'
    "{{json .Config.Image}},{{json .State.Status}},{{json .State.ExitCode}},"
    "{{json .State.Running}},{{json .State.Error}}]"
)


def _name(attempt_id: str) -> str:
    if not _ATTEMPT.fullmatch(attempt_id):
        raise ValueError("invalid attempt ID")
    return f"roplu-{attempt_id}"


def _quotas(limits: dict[str, int | float]) -> tuple[str, ...]:
    memory, cpus, pids = (limits.get(key) for key in ("memory_mb", "cpus", "pids"))
    timeout = limits.get("timeout_s", 30)
    if not (
        type(memory) is int
        and 16 <= memory <= 8192
        and type(cpus) is float
        and 0.01 <= cpus <= 8
        and type(pids) is int
        and MIN_PIDS <= pids <= 1024
        and type(timeout) is int
        and 1 <= timeout <= 3600
    ):
        raise ValueError("invalid container quotas")
    return (
        f"--memory={memory}m",
        f"--memory-swap={memory}m",
        f"--cpus={cpus}",
        f"--pids-limit={pids}",
        f"--env=ROPLU_TIMEOUT_S={timeout}",
    )


class Docker(LocalEngine):
    """Only the creating client may dispatch, once. Recovery can observe and stop."""

    def __init__(self) -> None:
        super().__init__()
        self._reference = IMAGE
        self._pending: dict[str, str] = {}

    def preflight(self) -> str:
        """Confirm the engine and exact local image before occupying a slot."""
        self.verify_supported()
        return self._confirm_image()

    def observe(self) -> str:
        """Confirm the engine and image where no container will start, as in a drain."""
        self.verify()
        return self._confirm_image()

    def _confirm_image(self) -> str:
        reference = IMAGE
        try:
            platform = self._image_metadata("{{.Os}}/{{.Architecture}}", reference)
        except RuntimeError:
            try:
                local = self._image_metadata(
                    "{{.Os}}/{{.Architecture}} {{.Id}}", AMD64_CONFIG
                )
            except RuntimeError:
                local = ""
            if local != "linux/amd64 " + AMD64_CONFIG:
                raise PreflightError(
                    "worker_image_unverified",
                    f"cache the worker image first: docker pull {IMAGE}",
                ) from None
            platform = "linux/amd64"
            reference = AMD64_CONFIG
        self.verify()
        if platform not in {"linux/arm64", "linux/amd64"}:
            raise PreflightError(
                "worker_image_platform_unsupported",
                "worker needs a Linux ARM64 or AMD64 image",
            )
        self._reference = reference
        return platform

    def _image_metadata(self, projection: str, reference: str) -> str:
        try:
            return self.command("image", "inspect", "--format", projection, reference)
        except TimeoutError:
            raise PreflightTimeout(
                "worker_image_unverified",
                "Worker image observation exceeded time limit",
            ) from None
        except UnicodeError:
            raise PreflightError(
                "worker_image_unverified", "Worker image observation unavailable"
            ) from None

    def create(self, attempt_id: str, limits: dict[str, int | float]) -> str:
        name = _name(attempt_id)
        quotas = _quotas(limits)
        script = files("roplu").joinpath("worker.cjs").read_text(encoding="utf-8")
        self.verify()
        cid = self.command(
            "container",
            "create",
            "--pull=never",
            "--restart=no",
            f"--name={name}",
            f"--label=roplu.attempt={attempt_id}",
            "--network=none",
            "--ipc=private",
            "--read-only",
            "--user=1000:1000",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777",
            "--workdir=/tmp",
            # Room for the worker's own line. A host default of compress=true
            # would keep a container with a single log file from starting.
            "--log-driver=json-file",
            "--log-opt=max-size=16k",
            "--log-opt=max-file=1",
            "--log-opt=compress=false",
            "--interactive",
            "--init",
            *quotas,
            f"--env=ROPLU_ATTEMPT={attempt_id}",
            "--entrypoint",
            "node",
            self._reference,
            "-e",
            script,
        )
        if not _CONTAINER.fullmatch(cid):
            raise RuntimeError("missing full container ID")
        self.verify()
        self._pending[cid] = attempt_id
        return cid

    def start(self, container_id: str, payload: bytes, timeout_s: int) -> None:
        if not (
            type(timeout_s) is int
            and 1 <= timeout_s <= 3600
            and 0 < len(payload) <= MAX_BYTES
        ):
            raise ValueError("invalid dispatch budget")
        owner = self._pending.pop(container_id, None)
        if owner is None:
            raise RuntimeError("container not pending dispatch")
        try:
            state = self.inspect(owner, container_id)
        except TimeoutError:
            raise RuntimeError("pre-start verification timed out") from None
        if state is None or state["status"] != "created":
            raise RuntimeError("unverified creation")
        self.command(
            "container",
            "start",
            "--attach",
            "--interactive",
            container_id,
            payload=payload,
            timeout=timeout_s,
            attach=True,
        )

    def inspect(
        self, attempt_id: str, container_id: str | None
    ) -> dict[str, Any] | None:
        name = _name(attempt_id)
        if container_id is not None and not _CONTAINER.fullmatch(container_id):
            raise ValueError("invalid container ID")
        selector = f"id={container_id}" if container_id else f"name=^/{name}$"
        self.verify()
        found = self.command(
            "container",
            "ls",
            "-a",
            "--no-trunc",
            "--filter",
            selector,
            "--format",
            "{{.ID}}",
        )
        self.verify()
        if found == "":
            return None
        if not _CONTAINER.fullmatch(found) or (container_id and found != container_id):
            raise RuntimeError("ambiguous container lookup")
        raw = self.command("container", "inspect", "--format", _PROJECTION, found)
        self.verify()
        try:
            fields = json.loads(raw)
        except (ValueError, RecursionError):
            raise RuntimeError("malformed container inspection") from None
        if (
            not isinstance(fields, list)
            or len(fields) != 8
            or fields[:3] != [found, f"/{name}", attempt_id]
            or fields[3] not in (IMAGE, AMD64_CONFIG)
        ):
            raise RuntimeError("container identity mismatch")
        status, code, running, error = fields[4:]
        if (
            status not in ("created", "running", "exited")
            or type(code) is not int
            or not 0 <= code <= 255
            or running is not (status == "running")
            or error != ""
        ):
            raise RuntimeError("unverified container state")
        return dict(
            container_id=found,
            status=status,
            exit_code=code,
            attempt_id=attempt_id,
            daemon_id=self.daemon_id,
        )

    def read_log(self, container_id: str) -> bytes:
        """Return the worker's stdout. Raise if there is a log but no answer."""
        if not _CONTAINER.fullmatch(container_id):
            raise ValueError("invalid container ID")
        try:
            log = self.output("container", "logs", container_id)
        except RuntimeError:
            driver = self.command(
                "container",
                "inspect",
                "--format",
                "{{.HostConfig.LogConfig.Type}}",
                container_id,
            )
            # Releases up to 0.3.2 created their containers without a log.
            if driver != "none":
                raise
            log = b""
        self.verify()
        return log

    def verify_created(self, attempt_id: str, container_id: str) -> None:
        state = self.inspect(attempt_id, container_id)
        if state is None or state["status"] != "created" or state["exit_code"] != 0:
            raise RuntimeError("not an unstarted container")
        start = self.command(
            "container",
            "inspect",
            "--format",
            "{{.State.Status}} {{.State.StartedAt}}",
            container_id,
        )
        self.verify()
        if start != "created 0001-01-01T00:00:00Z":
            raise RuntimeError("cannot rule out prior execution")

    def discard_created(self, attempt_id: str, container_id: str) -> None:
        self.verify_created(attempt_id, container_id)
        self._pending.pop(container_id, None)
        self.command("container", "rm", container_id)

    def stop(self, attempt_id: str, container_id: str) -> None:
        state = self.inspect(attempt_id, container_id)
        if state is not None and state["status"] == "exited":
            return
        if state is None or state["status"] != "running":
            raise RuntimeError("cannot stop unverified container")
        self.command("container", "stop", "--timeout=2", container_id)

    def remove(self, attempt_id: str, container_id: str) -> None:
        state = self.inspect(attempt_id, container_id)
        if state is None or state["status"] != "exited":
            raise RuntimeError("cannot remove without verified exit")
        self.command("container", "rm", container_id)
