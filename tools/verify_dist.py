# Adapted from Yople scripts/verify_dist.py under Apache-2.0. See NOTICE.
# Roplu verifies local Python archives and metadata instead of a hosted catalog.
"""Require one of each release artifact and exact checksums for all files."""

import argparse
import hashlib
from pathlib import Path


def verify(root: Path) -> str:
    """Bind each packaged file to exactly one manifest line. Return the manifest digest."""
    if not root.is_dir() or root.is_symlink():
        raise ValueError("Expected a distribution directory")
    actual = {}
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        name = relative.as_posix()
        if path.is_symlink():
            raise ValueError(f"Links are not distributable: {name}")
        for part in relative.parts:
            if part.startswith("."):
                raise ValueError(f"Unexpected hidden path: {name}")
        if path.is_dir():
            continue
        if not path.is_file() or any(c in name for c in "\n\r\\"):
            raise ValueError(f"Unsupported archive entry: {name!r}")
        if name != "SHA256SUMS":
            actual[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    for suffix in (".whl", ".tar.gz", ".zip", ".cdx.json"):
        if sum(name.endswith(suffix) for name in actual) != 1:
            raise ValueError(f"Expected exactly one {suffix} file")
    sums = (root / "SHA256SUMS").read_bytes()
    expected = {}
    for line in sums.decode("utf-8").splitlines():
        digest, _, name = line.partition("  ")
        if not name or name in expected:
            raise ValueError(f"Invalid or duplicate checksum entry: {name!r}")
        expected[name] = digest
    if extras := expected.keys() ^ actual.keys():
        raise ValueError(f"Manifest and archive disagree: {sorted(extras)}")
    for name, digest in actual.items():
        if expected[name] != digest:
            raise ValueError(f"Checksum mismatch: {name}")

    return hashlib.sha256(sums).hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, nargs="?", default=Path("dist"))
    print(verify(parser.parse_args().directory))
