"""Verify, install and maintain a single-operator Roplu installation."""

import argparse
import fcntl
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

VERSION = "@VERSION@"
PAYLOAD_SHA256 = "@MANIFEST@"
WHEEL = f"roplu-{VERSION}-py3-none-any.whl"
HERE = Path(__file__).resolve().parent
RECEIPT = ".roplu-install.json"


def sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def verify() -> bytes:
    """Recompute the entire payload manifest before creating any installation."""
    hashes: dict[str, str] = {}
    wheel = b""
    for path in HERE.rglob("*"):
        name = path.relative_to(HERE).as_posix()
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError("Use a fresh ZIP extraction without links")
        if path.is_dir() or path.name == ".DS_Store" or name == "SHA256SUMS":
            continue
        data = path.read_bytes()
        hashes[name] = f"{sha(data)}  {name}\n"
        if name == WHEEL:
            wheel = data
    payload = "".join(hashes[n] for n in sorted(hashes) if n != "kit.py")
    manifest = "".join(hashes[n] for n in sorted(hashes))
    if (
        not wheel
        or sha(payload.encode()) != PAYLOAD_SHA256
        or (HERE / "SHA256SUMS").read_bytes() != manifest.encode()
    ):
        raise ValueError("Kit SHA-256 mismatch. Verify the ZIP and extract it again.")
    return wheel


def trusted_path(root: Path) -> None:
    if (
        not root.is_absolute()
        or ".." in root.parts
        or root.resolve() != root
        or Path.home().resolve().is_relative_to(root)
        or HERE.is_relative_to(root)
        or root.is_relative_to(HERE)
        or not root.parent.is_dir()
    ):
        raise ValueError("Choose a separate, absolute path without links or '..'")
    for parent in root.parents:
        info = parent.lstat()
        if info.st_uid not in (0, os.geteuid()) or (
            info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX
        ):
            raise ValueError("Choose a trusted local parent directory")


def private(path: Path, *, directory: bool = False) -> tuple[int, int]:
    info = path.lstat()
    if (
        info.st_uid != os.geteuid()
        or info.st_mode & 0o077
        or (directory and not stat.S_ISDIR(info.st_mode))
        or (not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1))
    ):
        raise ValueError(f"Expected a private managed path: {path.name}")
    return info.st_dev, info.st_ino


def app_digest(app: Path) -> str:
    """Refuse to remove a tree with extra, altered or replaced files."""
    files = []
    for path in sorted(app.rglob("*")):
        info = path.lstat()
        name = path.relative_to(app).as_posix()
        if info.st_uid != os.geteuid() or info.st_dev != app.stat().st_dev:
            raise ValueError("Unmanaged installation contents")
        if stat.S_ISLNK(info.st_mode):
            # venv adds a relative library alias on 64-bit Linux.
            if name != "lib64" or os.readlink(path) != "lib":
                raise ValueError("Unexpected installation link")
            value = "lib"
        elif info.st_mode & 0o022:
            raise ValueError("Unsafe installation permissions")
        elif stat.S_ISDIR(info.st_mode):
            value = "directory"
        elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            value = sha(path.read_bytes())
        else:
            raise ValueError("Unexpected installation file")
        files.append((name, info.st_mode, info.st_ino, value))
    return sha(json.dumps(files).encode())


def receipt(root: Path, wheel: Path) -> bytes:
    dirs = {
        d: private(root / d, directory=True) for d in (".", "app", "state", "backups")
    }
    data = {
        "root": str(root),
        "directories": dirs,
        "database": private(root / "state/state.sqlite3"),
        "version": VERSION,
        "wheel": sha(wheel.read_bytes()),
        "application": app_digest(root / "app"),
    }
    return (json.dumps(data, sort_keys=True) + "\n").encode()


def managed(root: Path, wheel: Path) -> None:
    private(root, directory=True)
    private(root / RECEIPT)
    if (root / RECEIPT).read_bytes() != receipt(root, wheel):
        raise ValueError(
            "Managed installation changed. Preserve it and inspect it first."
        )
    # Database() can initialize an empty file. Refuse truncated state before opening it.
    db = root / "state/state.sqlite3"
    if db.stat().st_size == 0:
        raise ValueError("State is empty. Preserve it and inspect your backups.")
    for path in (root / "state").iterdir():
        if path.name == "locks":
            private(path, directory=True)
            for lock in path.iterdir():
                private(lock)
        elif path.name != "state.sqlite3":
            raise ValueError(
                "Unexpected state or open database files. Stop writers first."
            )


@contextmanager
def locked(path: Path) -> Iterator[None]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def run(root: Path, *command: str | Path) -> str:
    return subprocess.check_output(
        command,
        cwd=root,
        env={
            "PATH": os.defpath,
            "HOME": str(root),
            "PIP_CONFIG_FILE": os.devnull,
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        stdin=subprocess.DEVNULL,
        timeout=120,
        text=True,
    )


def status(root: Path) -> str:
    return run(
        root, root / "app/bin/roplu", "--home", root / "state", "--json", "status"
    )


def install(root: Path, wheel: Path) -> None:
    if os.path.lexists(root):
        raise ValueError(
            "Destination already exists. Check status or use a new --root."
        )
    run(
        wheel.parent,
        sys.executable,
        "-I",
        "-B",
        "-c",
        "import sqlite3, venv, ensurepip",
    )
    root.mkdir(mode=0o700)
    app = root / "app"
    with locked(root):
        (root / "backups").mkdir(mode=0o700)
        run(wheel.parent, sys.executable, "-I", "-B", "-m", "venv", "--copies", app)
        run(
            wheel.parent,
            app / "bin/python",
            "-I",
            "-B",
            "-m",
            "pip",
            "--isolated",
            "--disable-pip-version-check",
            "install",
            "--no-index",
            "--no-cache-dir",
            "--no-deps",
            wheel,
        )
        # venv may copy group-writable activation scripts from a system Python.
        for script in (app / "bin").iterdir():
            if not script.is_symlink() and script.is_file():
                script.chmod(script.stat().st_mode & 0o700)
        check = json.loads(status(root))
        if (
            check.get("schema") != "roplu.v1"
            or check.get("version") != VERSION
            or check["counts"]["resources"] != 0
            or check["counts"]["active"] != 0
        ):
            raise ValueError("Installed CLI self-test failed")
        with (root / RECEIPT).open("xb") as file:
            file.write(receipt(root, wheel))
    print(f"Roplu {VERSION} self-test passed. Zero slots, zero active attempts.")
    print(f"Controller: {app / 'bin/roplu'}\nState: {root / 'state'}")
    print("For Docker tests, inspect the pinned Node image first. See README.md.")


def maintain(root: Path, wheel: Path, *, uninstall: bool) -> None:
    # Import the verified temporary wheel, so no process needs the app during removal.
    sys.path.insert(0, str(wheel))
    from roplu.state.db import Database
    from roplu.state.maintenance import (
        _require_idle,
        _require_no_pending,
        backup,
        restore,
        set_drain,
    )

    state = root / "state"
    # A live owner can still be finishing a release after writing its final record.
    locks = state / "locks"
    if locks.exists():
        for lock in locks.iterdir():
            fd = os.open(lock, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)
    with closing(
        sqlite3.connect((state / "state.sqlite3").as_uri() + "?mode=ro", uri=True)
    ) as conn:
        if conn.execute("PRAGMA user_version").fetchone() != (1,):
            raise ValueError(
                "Unsupported or incomplete state. Preserve it for recovery."
            )
        _require_no_pending(conn)
    db = Database(state)
    set_drain(db, True)
    print("Admissions drained. Resume explicitly after maintenance.", flush=True)
    dest = root / "backups" / f"state-{secrets.token_hex(8)}.sqlite3"
    with locked(state), closing(sqlite3.connect(db.path)) as monitor:
        before = monitor.execute("PRAGMA data_version").fetchone()
        digest = backup(db, dest)
        # Restore into a new temporary home to verify digest, schema, integrity and idle state.
        restore(dest, digest, wheel.parent / "restore-test")
        with dest.with_suffix(".sha256").open("x") as file:
            file.write(f"{digest.removeprefix('sha256:')}  {dest.name}\n")
            file.flush()
            os.fsync(file.fileno())
        print(f"Verified backup: {dest}\n{digest}", flush=True)
        if uninstall:
            with db.write() as fence:
                _require_idle(fence)
                if before != monitor.execute("PRAGMA data_version").fetchone():
                    raise ValueError(
                        "State changed during backup. Keep the installation."
                    )
                managed(root, wheel)
                if not shutil.rmtree.avoids_symlink_attacks:
                    raise ValueError("This platform lacks safe directory removal")
                shutil.rmtree(root / "app")
            print(
                f"Removed only the managed app. Kept state in {state} and all backups."
            )


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(prog="roplu-kit", description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.home() / ".roplu-preview")
    parser.add_argument(
        "action", choices=("verify", "install", "status", "backup", "uninstall")
    )
    args = parser.parse_args()
    data = verify()
    if args.action == "verify":
        print(f"Kit verified. {WHEEL} SHA-256 {sha(data)}")
        return
    root = args.root
    trusted_path(root)
    with TemporaryDirectory(prefix="roplu-kit-") as tmp:
        wheel = Path(tmp).resolve() / WHEEL
        wheel.write_bytes(data)
        if sha(wheel.read_bytes()) != sha(data):
            raise ValueError("Staged wheel SHA-256 mismatch")
        if args.action == "install":
            install(root, wheel)
            return
        private(root, directory=True)
        with locked(root):
            managed(root, wheel)
            if args.action == "status":
                print(status(root), end="")
            else:
                maintain(root, wheel, uninstall=args.action == "uninstall")


if __name__ == "__main__":
    try:
        main()
    except subprocess.SubprocessError as exc:
        sys.exit(
            f"Command failed ({type(exc).__name__}). Check Python 3.12+, SQLite, venv and ensurepip. Preserve partial installs."
        )
    except (OSError, RuntimeError, ValueError, sqlite3.Error, ImportError) as exc:
        sys.exit(f"Roplu kit stopped. {exc}")
