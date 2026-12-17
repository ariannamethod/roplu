"""Select a verified local Roplu wheel for the current user's paired host."""

import argparse
import fcntl
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

INSTALLER = Path(__file__).resolve().parents[1] / "install.sh"


def _directory(path: Path) -> None:
    path.mkdir(mode=0o700, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise ValueError("Use ordinary directories for the peer installation.")


def _current(link: Path):
    try:
        info = link.lstat()
    except FileNotFoundError:
        return None
    if not link.is_symlink():
        raise ValueError("Refusing to replace a non-link current entry.")
    target = os.readlink(link)
    relative = target.removeprefix(str(link.parent) + "/")
    if not re.fullmatch(r"releases/[a-f0-9]{64}|build-[a-fA-F0-9]{12}/app", relative):
        raise ValueError("Unrecognized current link. Preserve and review it.")
    return info.st_dev, info.st_ino, target


def install(wheel: Path, digest: str) -> Path:
    if sys.version_info < (3, 12):
        raise ValueError("Use Python 3.12 or later.")
    if (
        wheel.is_symlink()
        or not wheel.is_file()
        or not re.fullmatch(r"roplu-[\w.+-]+\.whl", wheel.name)
        or not re.fullmatch("[0-9a-fA-F]{64}", digest)
    ):
        raise ValueError("Expected a regular local Roplu wheel and a SHA-256 digest.")
    digest = digest.lower()
    with wheel.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("Wheel SHA-256 mismatch.")
    home = Path.home()
    if not home.is_absolute() or home == Path("/") or not home.is_dir():
        raise ValueError("Use an existing operator home.")
    base = home / ".local" / "roplu"
    releases = base / "releases"
    for path in (base.parent, base, releases):
        _directory(path)
    link = base / "current"
    target = releases / digest
    fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        previous = _current(link)
        if target.is_symlink() or target.exists():
            raise ValueError("Release path already exists. Inspect it before retrying.")
        if previous and (base / previous[2]) == target:
            raise ValueError("The current link points to a missing release.")
        env = {
            k: v
            for k, v in os.environ.items()
            if k
            in (
                "HOME",
                "PATH",
                "TMPDIR",
                "DOCKER_HOST",
                "DOCKER_CONTEXT",
                "DOCKER_CONFIG",
            )
        }
        env["PATH"] = (
            str(Path(sys.executable).parent)
            + os.pathsep
            + os.environ.get("PATH", os.defpath)
        )
        subprocess.run(
            ["sh", INSTALLER, wheel.absolute(), digest, target], env=env, check=True
        )
        if target.is_symlink() or not target.is_dir():
            raise ValueError("Installer did not produce a release directory.")
        created = target.stat()
        try:
            subprocess.run(
                [target / "bin/python", "-I", "-B", "-c", "import roplu.link_worker"],
                env=env,
                check=True,
            )
            subprocess.run([target / "bin/roplu", "doctor"], env=env, check=True)
        except (OSError, subprocess.CalledProcessError) as error:
            if (
                not target.is_symlink()
                and os.path.samestat(created, target.stat())
                and _current(link) == previous
            ):
                failed = Path(mkdtemp(prefix=".failed-", dir=releases)) / "candidate"
                target.rename(failed)
                raise ValueError(
                    f"Peer checks failed. Candidate preserved at {failed}. Fix the cause and retry."
                ) from error
            raise ValueError(
                "Installation changed during checks. Inspect before retrying."
            ) from error
        if target.is_symlink() or not os.path.samestat(created, target.stat()):
            raise ValueError("Release changed during checks.")
        relative = target.relative_to(base)
        if previous is None:
            link.symlink_to(relative)
        else:
            with TemporaryDirectory(dir=base) as tmp:
                staged = Path(tmp) / "current"
                staged.symlink_to(relative)
                if _current(link) != previous:
                    raise ValueError(
                        "Current link changed during checks. Inspect before retrying."
                    )
                os.replace(staged, link)
        return target
    finally:
        os.close(fd)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("sha256")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        result = install(args.wheel, args.sha256)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    except (OSError, subprocess.CalledProcessError):
        print(
            "Installation incomplete. Inspect current and releases before retrying.",
            file=sys.stderr,
        )
        return 1
    print(f"Selected {result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
