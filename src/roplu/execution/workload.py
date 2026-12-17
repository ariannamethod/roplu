"""Create a bounded input from explicitly selected local CommonJS test sources."""

import hashlib
import json
import os
import re
import stat
from pathlib import Path

MAX_BYTES = 256 * 1024
MAX_FILES = 32
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,93}\.cjs")


def encode(files: dict[str, str]) -> bytes:
    if not 1 <= len(files) <= MAX_FILES or any(not _NAME.fullmatch(x) for x in files):
        raise ValueError("expected 1 to 32 simple .cjs filenames")
    if not any(x.endswith(".test.cjs") for x in files):
        raise ValueError("include at least one *.test.cjs file")
    data = json.dumps(
        files, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    if len(data) > MAX_BYTES:
        raise ValueError("encoded test snapshot exceeds 256 KiB")
    return data


def snapshot(path: Path) -> bytes:
    """Admit top-level sources only, using one directory descriptor throughout."""
    files: dict[str, str] = {}
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        remaining = MAX_BYTES
        with os.scandir(directory) as entries:
            for i, entry in enumerate(entries):
                if i >= 256:
                    raise ValueError("too many entries in workload directory")
                if not entry.name.endswith(".cjs"):
                    continue
                if not _NAME.fullmatch(entry.name) or not entry.is_file(
                    follow_symlinks=False
                ):
                    raise ValueError(
                        "expected regular .cjs sources with simple filenames"
                    )
                fd = os.open(
                    entry.name,
                    os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW,
                    dir_fd=directory,
                )
                with os.fdopen(fd, "rb") as stream:
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise ValueError("expected unlinked regular source files")
                    raw = stream.read(remaining + 1)
                    remaining -= len(raw)
                    if remaining < 0 or len(files) >= MAX_FILES:
                        raise ValueError("workload exceeds admission budget")
                    files[entry.name] = raw.decode("utf-8")
    finally:
        os.close(directory)
    return encode(files)


def revision(payload: bytes) -> str:
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def demo() -> bytes:
    return encode(
        {
            "sum.test.cjs": """const test = require('node:test');
const assert = require('node:assert/strict');
test('sum of worker slots', () => {
  assert.equal([1, 2, 3].reduce((a, b) => a + b, 0), 6);
});
"""
        }
    )
