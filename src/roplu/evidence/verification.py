"""Check a portable record and its exact bytes without opening local state."""

from hashlib import sha256
from pathlib import Path
from typing import Any

from roplu.evidence.records import verify_record
from roplu.state.documents import load_object

MAX_FILE_BYTES = 1 << 20


def verify_files(
    record_path: Path, attempt_id: str, artifact_path: Path | None = None
) -> dict[str, Any]:
    """Check consistency, not producer identity or acceptance of the task."""
    record = load_object(record_path, MAX_FILE_BYTES)
    if not verify_record(record) or record["attempt"]["id"] != attempt_id:
        raise ValueError("invalid record or unexpected attempt")
    metadata = record["artifact"]
    if metadata is None:
        if artifact_path is not None:
            raise ValueError("record does not describe an artifact")
    else:
        if (
            artifact_path is None
            or metadata["size"] > MAX_FILE_BYTES
            or artifact_path.is_symlink()
            or not artifact_path.is_file()
        ):
            raise ValueError("expected a bounded regular artifact file")
        with artifact_path.open("rb") as stream:
            body = stream.read(MAX_FILE_BYTES + 1)
        if (
            len(body) != metadata["size"]
            or "sha256:" + sha256(body).hexdigest() != metadata["digest"]
        ):
            raise ValueError("artifact bytes do not match the record")
    attempt = record["attempt"]
    return {
        "valid": True,
        "claim": "record_and_artifact_consistency",
        "attempt_id": attempt_id,
        "record_digest": record["record_digest"],
        "artifact_digest": metadata["digest"] if metadata else None,
        "artifact_checked": metadata is not None,
        "phase": attempt["phase"],
        "outcome": attempt["outcome"],
        "released": record["release"]["released"],
    }
