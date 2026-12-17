"""Build and smoke-test the offline installer with temporary state and no Docker."""

import hashlib
import json
import os
import re
import select
import subprocess
import tarfile
import tomllib
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "deployment/install.sh"
SOURCE = ROOT / "src/roplu"


def check_docs(archive: Path) -> None:
    """Check that the source distribution actually carries the operator docs."""
    prefix = archive.name.removesuffix(".tar.gz")
    with tarfile.open(archive) as package:
        for path in [ROOT / "README.md", *sorted((ROOT / "docs").rglob("*"))]:
            if path.is_file() and path.suffix in {".md", ".json"}:
                name = path.relative_to(ROOT)
                stream = package.extractfile(f"{prefix}/{name}")
                if stream is None or stream.read() != path.read_bytes():
                    raise RuntimeError(f"Incorrect packaged documentation: {name}")


def get(port: int, path: str) -> bytes:
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"{path} returned HTTP {response.status}")
        return response.read()
    finally:
        connection.close()


def check_server(cli: list[str], root: Path, env: dict[str, str], version: str) -> None:
    with subprocess.Popen(
        [*cli, "serve", "--port", "0"], cwd=root, env=env, stdout=subprocess.PIPE
    ) as server:
        try:
            if not server.stdout or not select.select([server.stdout], [], [], 10)[0]:
                raise RuntimeError("No startup message from roplu serve")
            startup = json.loads(os.read(server.stdout.fileno(), 4096))
            match = re.fullmatch(r"http://127\.0\.0\.1:(\d+)/", startup["url"])
            if not match:
                raise RuntimeError("Expected a loopback dashboard URL")
            port = int(match[1])
            health = json.loads(get(port, "/healthz"))
            if health.get("status") != "ok" or health.get("version") != version:
                raise RuntimeError("Unexpected health response")
            status = json.loads(get(port, "/api/v1/status"))
            if status["resources"][0]["id"] != "slot":
                raise RuntimeError("API did not report the CLI registration")
            for route, asset in (
                ("/", "static/index.html"),
                ("/app.js", "static/app.js"),
                ("/style.css", "static/style.css"),
                ("/openapi.json", "openapi.json"),
            ):
                if get(port, route) != (SOURCE / asset).read_bytes():
                    raise RuntimeError(f"Incorrect installed asset: {asset}")
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()


def check_install(root: Path) -> None:
    env = dict(
        os.environ,
        UV_OFFLINE="1",
        UV_CACHE_DIR=str(root / "cache"),
        PYTHONNOUSERSITE="1",
        TMPDIR=str(root),
    )
    for key in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"):
        env.pop(key, None)

    def run(*args: str | Path, reject: bool = False) -> str:
        result = subprocess.run(
            args,
            cwd=root,
            env=env,
            stdout=subprocess.PIPE,
            text=True,
            check=not reject,
            timeout=90,
        )
        if reject and result.returncode == 0:
            raise RuntimeError("Installer accepted invalid input")
        return result.stdout.strip()

    dist = root / "dist"
    run("uv", "build", "--offline", "--out-dir", dist, ROOT)
    (archive,) = dist.glob("*.tar.gz")
    (wheel,) = dist.glob("*.whl")
    check_docs(archive)
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    target = root / "venv"
    invalid = ("1" if digest[0] == "0" else "0") + digest[1:]
    run("sh", INSTALLER, wheel, invalid, target, reject=True)
    if target.exists() or target.is_symlink():
        raise RuntimeError("Failed digest check left an installation behind")

    occupied = root / "occupied"
    occupied.mkdir()
    marker = occupied / "preserve"
    marker.write_bytes(b"original")
    run("sh", INSTALLER, wheel, digest, occupied, reject=True)
    if list(occupied.iterdir()) != [marker] or marker.read_bytes() != b"original":
        raise RuntimeError("Installer modified an existing directory")

    run("sh", INSTALLER, wheel, digest, target)
    for relative in (
        "worker.cjs",
        "state/worker.toml",
        "provisioning/profiles-v1.toml",
    ):
        (resource,) = target.glob("lib/python*/site-packages/roplu/" + relative)
        if resource.read_bytes() != (SOURCE / relative).read_bytes():
            raise RuntimeError(f"Incorrect installed resource {relative}")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    cli = [str(target / "bin/roplu"), "--home", str(root / "state"), "--json"]
    if json.loads(run(*cli, "version"))["version"] != version:
        raise RuntimeError("Installed version differs from project metadata")
    run(*cli, "register", "node", "worker", "slot")
    check_server(cli, root, env, version)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="roplu-install-") as directory:
        check_install(Path(directory).resolve())
    print("Offline installation, CLI and loopback dashboard passed.")
