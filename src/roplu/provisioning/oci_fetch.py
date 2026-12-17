"""Bounded Ubuntu boot-time download. Never expose transient URLs or responses."""

import errno
from pathlib import Path
import runpy
import socket
import ssl
import sys
import time
from urllib.error import HTTPError, URLError


def classify(exc: Exception) -> int:
    if isinstance(exc, HTTPError):
        return {401: 54, 403: 54, 429: 55}.get(exc.code, 56)
    if isinstance(exc, URLError):
        if isinstance(exc.reason, socket.gaierror):
            return 51
        if isinstance(exc.reason, ssl.SSLError):
            return 52
        if isinstance(exc.reason, TimeoutError):
            return 44
        return 53
    if isinstance(exc, TimeoutError):
        return 44
    if isinstance(exc, OSError):
        return 59 if exc.errno == errno.ENOSPC else 57
    if isinstance(exc, ValueError):
        return 46
    return 58


def fetch(module: dict) -> None:
    for attempt in range(2):
        try:
            module["download"]()
            return
        except Exception as exc:
            code = classify(exc)
            temporary = code in {51, 53, 44} or (
                isinstance(exc, HTTPError) and 500 <= exc.code <= 599
            )
            if attempt or not temporary:
                raise SystemExit(code) from None
            # Only the three pinned inputs inside our private temporary directory.
            for name in ("model.gguf", "llama.tar.gz", "gomp.deb"):
                try:
                    Path(name).unlink(missing_ok=True)
                except OSError as error:
                    raise SystemExit(classify(error)) from None
            time.sleep(6)


if __name__ == "__main__":
    fetch(runpy.run_path(sys.argv[1]))
