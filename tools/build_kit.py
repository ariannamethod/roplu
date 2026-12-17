"""Build the offline installation ZIP from a reviewed controller wheel and checkout."""

import argparse
import hashlib
import io
import os
import stat
import tomllib
import zipfile
from email.parser import BytesParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
STEM = f"roplu-{VERSION}"
WHEEL = f"{STEM}-py3-none-any.whl"
KIT = f"{STEM}-kit"
NOTICES = (
    "LICENSE",
    "NOTICE",
    "ATTRIBUTION.md",
    "licenses/bernstein/LICENSE",
    "licenses/bernstein/NOTICE",
    "licenses/bernstein/TRADEMARKS.md",
    "licenses/yople/LICENSE",
    "licenses/yople/NOTICE",
    "licenses/yople/NOTICE-org-kit",
    "licenses/yople/ATTRIBUTION.md",
)
EXAMPLES = (
    "examples/device.json",
    "examples/roplu.toml",
    "examples/workload/capacity.cjs",
    "examples/workload/capacity.test.cjs",
)
LAUNCHERS = ("roplu-kit", "Roplu.command")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected a regular input file: {path.name}")
    return path.read_bytes()


def check_wheel(data: bytes, notices: dict[str, bytes]) -> None:
    """Limit wheel contents to the exact local package, notices and metadata."""
    info = f"{STEM}.dist-info/"
    expected = {info + "licenses/" + k: v for k, v in notices.items()}
    for path in (ROOT / "src/roplu").rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts:
            expected[path.relative_to(ROOT / "src").as_posix()] = read(path)
    expected[info + "entry_points.txt"] = (
        b"[console_scripts]\nroplu = roplu.cli:main\nroplu-admin = roplu.admin:main\n\n"
    )
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        files = set(expected) | {info + k for k in ("METADATA", "WHEEL", "RECORD")}
        entries = archive.infolist()
        if (
            len(entries) != len(set(archive.namelist()))
            or {e.filename for e in entries if not e.is_dir()} != files
            or any(
                stat.S_ISLNK(e.external_attr >> 16)
                or (e.is_dir() and not any(f.startswith(e.filename) for f in files))
                for e in entries
            )
        ):
            raise ValueError("Unexpected wheel contents")
        for name, content in expected.items():
            if archive.read(name) != content:
                raise ValueError(f"Wheel differs from checkout: {name}")
        meta = BytesParser().parsebytes(archive.read(info + "METADATA"))
        if (
            meta["Name"] != "roplu"
            or meta["Version"] != VERSION
            or meta.get_all("Requires-Dist")
            or set(meta.get_all("License-File", [])) != set(NOTICES)
        ):
            raise ValueError("Wrong wheel metadata")


def manifest(files: dict[str, bytes]) -> bytes:
    return "".join(f"{sha(files[n])}  {n}\n" for n in sorted(files)).encode()


def build(wheel: Path, out: Path, wheel_sha256: str | None = None) -> str:
    if wheel.name != WHEEL:
        raise ValueError(f"Use {WHEEL}")
    data = read(wheel)
    if wheel_sha256 is not None and sha(data) != wheel_sha256:
        raise ValueError("Wheel SHA-256 mismatch")
    notices = {n: read(ROOT / n) for n in NOTICES}
    check_wheel(data, notices)
    quick = ROOT / "deployment/quickstart"
    files = {
        WHEEL: data,
        "README.md": read(ROOT / "docs/kit.md"),
        **notices,
        **{n: read(ROOT / n) for n in EXAMPLES},
        **{n: read(quick / n) for n in LAUNCHERS},
    }
    # Bind the payload to the reviewed script even if the inner checksum file changes.
    script = read(quick / "kit.py")
    if script.count(b"@MANIFEST@") != 1 or script.count(b"@VERSION@") != 1:
        raise ValueError("Expected one payload digest and one version placeholder")
    files["kit.py"] = script.replace(b"@VERSION@", VERSION.encode()).replace(
        b"@MANIFEST@", sha(manifest(files)).encode()
    )
    files["SHA256SUMS"] = manifest(files)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, content in sorted(files.items()):
            # Fixed metadata and stored entries avoid compressor and umask differences.
            entry = zipfile.ZipInfo(f"{KIT}/{name}", (1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = (0o100755 if name in LAUNCHERS else 0o100644) << 16
            archive.writestr(entry, content)
    result = buf.getvalue()
    if (
        not out.is_absolute()
        or ".." in out.parts
        or ".git" in out.parts
        or out.resolve() != out
    ):
        raise ValueError("Choose an absolute output directory without symlinks")
    out.mkdir(mode=0o700, exist_ok=True)
    if any(out.iterdir()):
        raise ValueError("Output directory must be empty")
    name = KIT + ".zip"
    with (out / name).open("xb") as target:
        target.write(result)
    if read(out / name) != result:
        raise ValueError("Output ZIP differs from build")
    with (out / "SHA256SUMS").open("xb") as sums:
        sums.write(manifest({name: result}))
    return sha(result)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("out", type=Path, help="new or empty absolute directory")
    parser.add_argument("--wheel-sha256", help="independently trusted wheel digest")
    args = parser.parse_args()
    try:
        print(build(args.wheel, args.out, args.wheel_sha256))
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        parser.error(str(error))
