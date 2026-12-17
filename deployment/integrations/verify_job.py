"""One read-only batch task. Verify a mounted export and emit a compact receipt."""

import argparse
import sys
from hashlib import sha256
from pathlib import Path

from roplu.state.documents import load_object
from roplu.workers.profiles import DigestReference
from roplu.evidence.records import canonical, verify_record


def verify(folder: Path, attempt_id: str, record_digest: str) -> bytes:
    DigestReference(record_digest)
    record = load_object(folder / "record.json", 1 << 20)
    if not verify_record(record) or record["record_digest"] != record_digest:
        raise ValueError("incorrect execution record")
    row = record["attempt"]
    if (
        row["id"] != attempt_id
        or row["phase"] != "RELEASED"
        or row["outcome"] != "SUCCEEDED"
    ):
        raise ValueError("expected the released, successful attempt")
    # Compare the actual original bytes, including the terminal identity.
    body = canonical(
        {
            "task_id": row["task_id"],
            "input_revision": row["input_revision"],
            "image": row["image"],
            **row["terminal"],
        }
    )
    artifact = folder / "artifact.json"
    if artifact.is_symlink() or not artifact.is_file():
        raise ValueError("regular artifact required")
    with artifact.open("rb") as stream:
        if stream.read(len(body) + 1) != body:
            raise ValueError("unexpected artifact bytes")
    if (
        record["artifact"]["size"] != len(body)
        or "sha256:" + sha256(body).hexdigest() != row["artifact_digest"]
    ):
        raise ValueError("artifact digest mismatch")
    return canonical(
        {
            "schema": "roplu.verified-test.v1",
            "record_digest": record_digest,
            "artifact_digest": row["artifact_digest"],
            "outcome": "SUCCEEDED",
            "released": True,
        }
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--attempt", required=True)
    parser.add_argument("--expect", required=True)
    args = parser.parse_args()
    try:
        data = verify(args.folder, args.attempt, args.expect)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        print("evidence check failed", file=sys.stderr)
        return 1
    sys.stdout.buffer.write(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
