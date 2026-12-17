"""Read a small operator-supplied JSON object without ambiguous field names."""

import json
from hashlib import sha256
from pathlib import Path
from typing import Any


def _object(fields: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(fields)
    if len(obj) != len(fields):
        raise ValueError("duplicate key")
    return obj


def load_object(
    path: Path, max_bytes: int, *, expected_sha256: str | None = None
) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise ValueError("regular file required")
    with path.open("rb") as stream:
        raw = stream.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError("document too large")
    if expected_sha256 is not None and sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("document differs from reviewed bytes")
    try:
        spec = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    except RecursionError:
        raise ValueError("excessive nesting") from None
    if not isinstance(spec, dict):
        raise ValueError("expected a JSON object")
    return spec
