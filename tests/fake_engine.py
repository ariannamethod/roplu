"""In-memory Backend with explicit observations and no external processes."""

from collections.abc import Callable
from hashlib import sha256
from typing import Any


def worker_line(attempt_id: str, payload: bytes, code: int) -> bytes:
    """Spell out the line of worker.cjs, independently of its writer and reader."""
    digest = sha256(payload).hexdigest()
    return (
        f'{{"roplu":1,"attempt":"{attempt_id}",'
        f'"input":"sha256:{digest}","exit":{code}}}\n'
    ).encode()


class FakeEngine:
    def __init__(self, *, exit_code: int = 0, timeout: bool = False) -> None:
        self.daemon_id = "test-daemon"
        self.exit_code = exit_code
        self.timeout = timeout
        # None leaves the worker's own line. Bytes replace the whole log.
        self.log: bytes | None = None
        self.logs: dict[str, bytes] = {}
        self.containers: dict[str, dict[str, Any]] = {}
        self.calls: list[str] = []
        self.on_start: Callable[[str], None] | None = None

    def create(self, attempt_id: str, limits: dict[str, int | float]) -> str:
        self.calls.append("create")
        container_id = sha256(attempt_id.encode()).hexdigest()
        if container_id in self.containers:
            raise RuntimeError("duplicate container")
        self.containers[container_id] = {
            "attempt_id": attempt_id,
            "daemon_id": self.daemon_id,
            "container_id": container_id,
            "status": "created",
            "exit_code": 0,
        }
        return container_id

    def _owned(self, attempt_id: str, container_id: str) -> dict[str, Any]:
        row = self.containers.get(container_id)
        if (
            row is None
            or row["container_id"] != container_id
            or row["daemon_id"] != self.daemon_id
            or row["attempt_id"] != attempt_id
        ):
            raise RuntimeError("container identity mismatch")
        return row

    def start(self, container_id: str, payload: bytes, timeout_s: int) -> None:
        self.calls.append("start")
        row = self.containers[container_id]
        if row["status"] != "created" or row["daemon_id"] != self.daemon_id:
            raise RuntimeError("invalid start")
        row["status"] = "running"
        if self.on_start:
            self.on_start(row["attempt_id"])
        if self.timeout:
            raise TimeoutError
        row.update(status="exited", exit_code=self.exit_code)
        line = worker_line(row["attempt_id"], payload, self.exit_code)
        self.logs[container_id] = line if self.log is None else self.log

    def read_log(self, container_id: str) -> bytes:
        self.calls.append("read_log")
        return self.logs.get(container_id, b"")

    def inspect(
        self, attempt_id: str, container_id: str | None
    ) -> dict[str, Any] | None:
        self.calls.append("inspect")
        if container_id is None:
            container_id = sha256(attempt_id.encode()).hexdigest()
        if container_id not in self.containers:
            return None
        return self._owned(attempt_id, container_id).copy()

    def stop(self, attempt_id: str, container_id: str) -> None:
        self.calls.append("stop")
        row = self._owned(attempt_id, container_id)
        if row["status"] == "running":
            row.update(status="exited", exit_code=137)

    def remove(self, attempt_id: str, container_id: str) -> None:
        self.calls.append("remove")
        row = self._owned(attempt_id, container_id)
        if row["status"] != "exited":
            raise RuntimeError("missing terminal status")
        del self.containers[container_id]
        self.logs.pop(container_id, None)
