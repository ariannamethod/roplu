#!/bin/sh
set -eu
umask 077
exec python3 -I - "$@" <<'PY'
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

if len(sys.argv) != 4:
    sys.exit("Usage: sh deployment/install.sh WHEEL SHA256 /absolute/new-venv")
if sys.version_info < (3, 12):
    sys.exit("Use Python 3.12 or later.")
wheel, expected, target = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
if not wheel.is_file() or not re.fullmatch(r"roplu-[\w.+-]+\.whl", wheel.name):
    sys.exit("Supply a single local Roplu wheel file.")
if not re.fullmatch(r"[a-fA-F0-9]{64}", expected):
    sys.exit("Expected a 64-digit SHA-256 hex digest.")
if not target.is_absolute() or ".." in target.parts or not target.parent.is_dir():
    sys.exit("Use an absolute new environment path under an existing directory.")

with tempfile.TemporaryDirectory() as tmp:
    # Install the private copy whose bytes were verified.
    staged = Path(tmp) / wheel.name
    shutil.copyfile(wheel, staged)
    with staged.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected.lower():
            sys.exit("Wheel SHA-256 mismatch.")
    try:
        target.mkdir(mode=0o700)
    except FileExistsError:
        sys.exit("Target already exists. Choose a new environment directory.")

    os.environ.clear()
    os.environ.update(HOME=tmp, PATH=os.defpath, PIP_CONFIG_FILE=os.devnull)
    venv.EnvBuilder(with_pip=True).create(target)
    python = target / "bin" / "python"
    subprocess.run(
        [
            python,
            "-I",
            "-m",
            "pip",
            "--isolated",
            "--disable-pip-version-check",
            "install",
            "--no-index",
            "--no-deps",
            "--no-cache-dir",
            staged,
        ],
        check=True,
        cwd=tmp,
    )
    cli = target / "bin" / "roplu"
    subprocess.run([cli, "--version"], cwd=tmp, check=True)
    subprocess.run(
        [
            python,
            "-I",
            "-c",
            """
import json
from http.client import HTTPConnection
from pathlib import Path
from roplu import __version__
from roplu.state.db import Database
from roplu.api.server import make_server

with make_server(Database(Path.cwd() / "state"), port=0) as server:
    server.timeout = 5
    client = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    client.request("GET", "/healthz")
    server.handle_request()
    response = client.getresponse()
    if response.status != 200 or json.load(response) != {"status": "ok", "version": __version__}:
        raise SystemExit("Roplu health check failed.")
    client.close()
""",
        ],
        cwd=tmp,
        check=True,
        timeout=15,
    )
    print(f"Health check passed. Installed {cli}")
PY
