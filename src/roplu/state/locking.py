"""Serialize operations on one attempt without blocking unrelated resources."""

import fcntl
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def exclusive(home: Path, attempt_id: str) -> Iterator[None]:
    """Raise BlockingIOError if another process still owns this attempt.

    Keep lock files between invocations. Removing them allows another contender
    to create a second inode while the first one is still locked.
    """
    if not re.fullmatch("[0-9a-f]{32}", attempt_id):
        raise ValueError("expected a local attempt identifier")
    locks = home / "locks"
    locks.mkdir(mode=0o700, exist_ok=True)
    if locks.is_symlink():
        raise ValueError("expected local lock directory")
    fd = os.open(locks / attempt_id, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)
