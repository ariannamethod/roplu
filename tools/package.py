"""Build and verify reproducible local development artifacts from a clean Git HEAD."""

import argparse
import gzip
import hashlib
import io
import os
import re
import subprocess
import sys
import tarfile
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__:
    from .verify_dist import verify
else:
    from verify_dist import verify

ROOT = Path(__file__).resolve().parents[1]


def _git(*args: str) -> bytes:
    """Read only the checkout containing this tool. Never fetch missing objects."""
    return subprocess.check_output(
        [
            "git",
            "--no-optional-locks",
            "--no-replace-objects",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            *args,
        ],
        cwd=ROOT,
        env={
            "PATH": os.environ["PATH"],
            "TZ": "UTC",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_ALLOW_PROTOCOL": "",
            "GIT_NO_LAZY_FETCH": "1",
        },
        timeout=60,
    )


def _clean_head() -> str:
    if _git("rev-parse", "--show-prefix").strip():
        raise ValueError("Run the packager from a Git checkout of Roplu")
    commit = _git("rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    if _git(
        "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"
    ):
        raise ValueError("Packaging requires a clean Git checkout")
    return commit


def _extract(commit: str, source: Path) -> None:
    data = _git("archive", "--format=tar", commit)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for member in archive:
            path = Path(member.name)
            if (
                not (member.isfile() or member.isdir())
                or path.is_absolute()
                or ".." in path.parts
                or ".git" in path.parts
            ):
                raise ValueError(f"Unexpected Git archive entry: {member.name!r}")
        archive.extractall(source, filter="data")


def _check_sdist(path: Path) -> None:
    """Check physical headers, including extensions hidden by TarFile iteration."""
    block = tarfile.BLOCKSIZE
    with gzip.open(path, "rb") as stream:
        header = stream.read(block)
        if not header.strip(b"\0"):
            raise ValueError("Empty source distribution")
        while header != bytes(block):
            member = tarfile.TarInfo.frombuf(header, "utf-8", "strict")
            # Short paths need no extension. Both kinds use POSIX magic.
            if header[257:265] != tarfile.POSIX_MAGIC or member.type not in (
                tarfile.REGTYPE,
                tarfile.DIRTYPE,
                tarfile.XHDTYPE,
                tarfile.XGLTYPE,
            ):
                raise ValueError("Expected pax headers in the source distribution")
            if member.size < 0:
                raise ValueError("Negative source archive member size")
            padded_size = (member.size + block - 1) // block * block
            stream.seek(padded_size, os.SEEK_CUR)
            header = stream.read(block)
        if stream.read(block) != bytes(block) or stream.read().strip(b"\0"):
            raise ValueError("Invalid source distribution trailer")


def _build(work: Path, commit: str, epoch: str) -> Path:
    source = work / "source"
    dist = work / "dist"
    dist.mkdir(parents=True)
    _extract(commit, source)
    with (source / "pyproject.toml").open("rb") as config:
        version = tomllib.load(config)["project"]["version"]
    if not isinstance(version, str) or not re.fullmatch(
        r"[0-9][a-zA-Z0-9.+!_-]*", version
    ):
        raise ValueError("Invalid project version")
    stem = f"roplu-{version}"
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(work),
        "TMPDIR": str(work),
        "TZ": "UTC",
        "SOURCE_DATE_EPOCH": epoch,
        "UV_CACHE_DIR": str(work / "cache"),
    }
    subprocess.run(
        [
            "uv",
            "build",
            "--offline",
            "--no-config",
            "--no-python-downloads",
            "--no-create-gitignore",
            "--out-dir",
            dist,
        ],
        check=True,
        cwd=source,
        env=env,
        timeout=120,
    )
    with (dist / f"{stem}.zip").open("xb") as stream:
        stream.write(_git("archive", "--format=zip", f"--prefix={stem}/", commit))
    subprocess.run(
        [sys.executable, "-I", "-B", "tools/sbom.py", dist / f"{stem}.cdx.json"],
        check=True,
        cwd=source,
        env=env,
        timeout=60,
    )
    files = sorted(dist.iterdir())
    if len(files) != 4 or any(f.is_symlink() or not f.is_file() for f in files):
        raise ValueError("Expected exactly four regular development artifacts")
    _check_sdist(dist / f"{stem}.tar.gz")
    with (dist / "SHA256SUMS").open("x", encoding="utf-8") as manifest:
        for file in files:
            digest = hashlib.sha256(file.read_bytes()).hexdigest()
            manifest.write(f"{digest}  {file.name}\n")
    return dist


def _destination(out: Path, *, create: bool) -> int | None:
    """Check each component without following links. Caller owns the directory fd."""
    if not out.is_absolute() or ".." in out.parts or ".git" in out.parts:
        raise ValueError("Use an absolute output directory without '..' or '.git'")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(out.anchor, flags)
    try:
        for part in out.parts[1:]:
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    os.close(fd)
                    return None
                os.mkdir(part, mode=0o700, dir_fd=fd)
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        if os.listdir(fd):
            raise ValueError("Output directory must be empty or absent")
        return fd
    except BaseException:
        os.close(fd)
        raise


def package(out: Path) -> str:
    """Compare two clean builds, copy exclusively, then return the verified digest."""
    existing = _destination(out, create=False)
    if existing is not None:
        os.close(existing)
    commit = _clean_head()
    epoch = _git("show", "-s", "--format=%ct", commit).decode().strip()
    with TemporaryDirectory(prefix="roplu-package-") as temp:
        work = Path(temp).resolve()
        dist = _build(work / "first", commit, epoch)
        digest = verify(dist)
        if verify(_build(work / "repeat", commit, epoch)) != digest:
            raise ValueError("Fresh builds differ")
        if _clean_head() != commit:
            raise ValueError("Git HEAD changed during packaging")
        fd = _destination(out, create=True)
        assert fd is not None
        try:
            # Write the manifest last. Never replace files added by another writer.
            for path in sorted(dist.iterdir(), key=lambda p: p.name == "SHA256SUMS"):
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                with os.fdopen(os.open(path.name, flags, 0o600, dir_fd=fd), "wb") as f:
                    f.write(path.read_bytes())
            if not os.path.samestat(os.fstat(fd), out.lstat()) or verify(out) != digest:
                raise ValueError("Output changed during packaging")
        finally:
            os.close(fd)
    return digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="empty or absent absolute directory")
    try:
        print(package(parser.parse_args().out))
    except (
        OSError,
        KeyError,
        ValueError,
        subprocess.SubprocessError,
        tarfile.TarError,
    ) as error:
        parser.error(str(error))
