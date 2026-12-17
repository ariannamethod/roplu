"""Passive device metadata supplied by the caller."""

import re
from dataclasses import dataclass
from datetime import datetime

_DEVICE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_OBSERVED_AT = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}:[0-5][0-9])"
)


@dataclass(frozen=True, slots=True)
class DeviceObservation:
    """A single report. A missing connection reading is distinct from False."""

    device_id: str
    connected: bool | None
    observed_at: str
    health: str

    def __post_init__(self) -> None:
        if not isinstance(self.device_id, str) or not _DEVICE_ID.fullmatch(
            self.device_id
        ):
            raise ValueError("invalid device_id")
        if self.connected is not None and not isinstance(self.connected, bool):
            raise ValueError("connected must be a boolean or null")
        if not isinstance(self.observed_at, str) or not _OBSERVED_AT.fullmatch(
            self.observed_at
        ):
            raise ValueError("observed_at requires a timestamp with Z or a UTC offset")
        try:
            datetime.fromisoformat(self.observed_at)
        except ValueError as exc:
            raise ValueError("invalid observed_at date, time or offset") from exc
        if not isinstance(self.health, str) or self.health not in (
            "OK",
            "UNKNOWN",
            "UNHEALTHY",
        ):
            raise ValueError("invalid device health")

    def to_dict(self) -> dict[str, str | bool | None]:
        return {
            "schema": "roplu.device.v1",
            "device_id": self.device_id,
            "connected": self.connected,
            "observed_at": self.observed_at,
            "health": self.health,
        }
