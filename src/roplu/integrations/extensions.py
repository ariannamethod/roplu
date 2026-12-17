"""Explicit, in-process export of verified execution records."""

from copy import deepcopy
from typing import Protocol, runtime_checkable

from roplu.evidence.records import verify_record
from roplu.workers.registry import _validate_id

MAX_EXPORT_BYTES = 1024 * 1024


@runtime_checkable
class Exporter(Protocol):
    """A trusted v1 encoder. The caller owns storage and delivery."""

    api_version: int = 1
    name: str

    def encode(self, record: dict) -> bytes: ...


def export_record(record: dict, exporter: Exporter) -> bytes:
    """Pass a private copy to a single encoder and propagate encoder failures."""
    if not verify_record(record):
        raise ValueError("invalid execution record")
    if not isinstance(exporter, Exporter) or not callable(exporter.encode):
        raise ValueError("invalid exporter")
    version = exporter.api_version
    if type(version) is not int or version != 1:
        raise ValueError("unsupported exporter API version")
    _validate_id(exporter.name)
    data = exporter.encode(deepcopy(record))
    if type(data) is not bytes or not 0 < len(data) <= MAX_EXPORT_BYTES:
        raise ValueError("expected 1 to 1048576 bytes from exporter")
    return data
