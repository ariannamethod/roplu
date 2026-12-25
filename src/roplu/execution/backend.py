"""Contract for an explicitly admitted local execution backend."""

from typing import Any, Protocol


class Backend(Protocol):
    """Protocol v1. Failed observations must raise, never masquerade as absence.

    A backend can confirm a test result only if it also has
    read_log(container_id) -> bytes, which returns the worker's exact stdout.
    """

    @property
    def daemon_id(self) -> str: ...
    def create(self, attempt_id: str, limits: dict[str, int | float]) -> str: ...
    def start(self, container_id: str, payload: bytes, timeout_s: int) -> None: ...
    def inspect(
        self, attempt_id: str, container_id: str | None
    ) -> dict[str, Any] | None: ...
    def stop(self, attempt_id: str, container_id: str) -> None: ...
    def remove(self, attempt_id: str, container_id: str) -> None: ...
