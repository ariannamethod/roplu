"""Exercise the packager without a live Git repository, uv, or any network."""

import gzip
import io
import subprocess
import sys
import tarfile
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tools import package
from tools.verify_dist import verify

COMMIT = "1" * 40
EPOCH = "1700000000"


def snapshot(*, link: bool = False) -> bytes:
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        for name, content in [
            ("pyproject.toml", b'[project]\nversion="1.0.dev1"\n'),
            ("tools/sbom.py", b"# extracted script"),
        ]:
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
        if link:
            info = tarfile.TarInfo("alias")
            info.type = tarfile.SYMTYPE
            info.linkname = "pyproject.toml"
            archive.addfile(info)
    return data.getvalue()


def sdist(fmt: int = tarfile.PAX_FORMAT) -> bytes:
    # A short POSIX entry followed by a long path needing an extension.
    info = tarfile.TarInfo("roplu/PKG-INFO")
    info.size = 513
    first = info.tobuf(tarfile.PAX_FORMAT) + b"a" * 513 + bytes(511)
    second = tarfile.TarInfo("roplu/" + "a" * 120).tobuf(fmt)
    return gzip.compress(first + second + bytes(1024), mtime=0)


class PackageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.out = self.root / "new" / "dist"
        self.status = b""
        self.sdist = sdist()
        self.tar = snapshot()
        self.head = COMMIT
        self.builds: list[Path] = []
        self.enterContext(patch.object(package, "_git", side_effect=self.git))
        self.runner = self.enterContext(
            patch.object(subprocess, "run", side_effect=self.run_tool)
        )

    def git(self, *args: str) -> bytes:
        return {
            ("rev-parse", "--show-prefix"): b"\n",
            ("rev-parse", "--verify", "HEAD^{commit}"): self.head.encode(),
            (
                "status",
                "--porcelain",
                "--untracked-files=all",
                "--ignore-submodules=none",
            ): self.status,
            ("show", "-s", "--format=%ct", COMMIT): EPOCH.encode(),
            ("archive", "--format=tar", COMMIT): self.tar,
            ("archive", "--format=zip", "--prefix=roplu-1.0.dev1/", COMMIT): b"zip",
        }[args]

    def run_tool(
        self,
        args: list[str | Path],
        *,
        cwd: Path,
        env: dict[str, str],
        check: bool,
        timeout: int,
    ) -> None:
        self.assertTrue(check)
        self.assertGreater(timeout, 0)
        self.assertEqual(env["SOURCE_DATE_EPOCH"], EPOCH)
        self.assertNotIn("PYTHONPATH", env)
        self.assertEqual((cwd / "tools/sbom.py").read_bytes(), b"# extracted script")
        self.assertFalse((cwd / ".git").exists())
        if args[0] == "uv":
            self.assertEqual(args[1:3], ["build", "--offline"])
            self.builds.append(cwd)
            dist = Path(args[args.index("--out-dir") + 1])
            (dist / "roplu-1.0.dev1.whl").write_bytes(b"wheel")
            (dist / "roplu-1.0.dev1.tar.gz").write_bytes(self.sdist)
        else:
            self.assertEqual(args[0], sys.executable)
            self.assertEqual(args[-2], "tools/sbom.py")
            self.assertEqual(cwd, self.builds[-1])
            Path(args[-1]).write_bytes(b"{}")

    def test_repeats_clean_builds_and_verifies_both_kinds_of_output(self) -> None:
        for existing in (False, True):
            out = self.out if not existing else self.root / "empty"
            if existing:
                out.mkdir()
            digest = package.package(out)
            self.assertEqual(verify(out), digest)
            self.assertEqual(len(list(out.iterdir())), 5)
            self.assertEqual((out / "roplu-1.0.dev1.zip").read_bytes(), b"zip")
            self.assertEqual((out / "roplu-1.0.dev1.cdx.json").read_bytes(), b"{}")
        self.assertEqual(len(set(self.builds)), 4)
        self.assertTrue(all(not path.exists() for path in self.builds))

    def test_pax_extensions_preserve_the_builder_bytes(self) -> None:
        package.package(self.out)
        self.assertEqual((self.out / "roplu-1.0.dev1.tar.gz").read_bytes(), self.sdist)

    def test_late_gnu_header_fails_before_hashing(self) -> None:
        self.sdist = sdist(tarfile.GNU_FORMAT)
        with patch.object(
            package.hashlib, "sha256", wraps=package.hashlib.sha256
        ) as hash_file:
            with self.assertRaisesRegex(ValueError, "pax"):
                package.package(self.out)
            hash_file.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_rejects_nonzero_data_after_end_marker(self) -> None:
        self.sdist += gzip.compress(b"unexpected")
        with self.assertRaisesRegex(ValueError, "trailer"):
            package.package(self.out)
        self.assertFalse(self.out.exists())

    def test_rejects_unsafe_or_occupied_destinations_before_build(self) -> None:
        file = self.root / "keep"
        file.write_bytes(b"original")
        link = self.root / "link"
        empty = self.root / "empty"
        empty.mkdir()
        link.symlink_to(empty)
        dangling = self.root / "dangling"
        dangling.symlink_to(self.out)
        for path in [
            Path("relative"),
            self.root,
            file,
            link,
            link / "child",
            dangling,
            empty / ".." / "other",
            empty / ".git" / "dist",
        ]:
            with self.subTest(out=path), self.assertRaises((ValueError, OSError)):
                package.package(path)
        self.assertEqual(file.read_bytes(), b"original")
        self.assertEqual(list(empty.iterdir()), [])
        self.assertFalse(self.out.exists())
        self.runner.assert_not_called()

    def test_dirty_worktree_index_or_untracked_file(self) -> None:
        for status in (b" M README.md", b"M  README.md", b"?? file"):
            self.status = status
            with self.assertRaisesRegex(ValueError, "clean Git"):
                package.package(self.out)
        self.runner.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_links_in_git_archive(self) -> None:
        self.tar = snapshot(link=True)
        with self.assertRaisesRegex(ValueError, "Git archive entry"):
            package.package(self.out)
        self.runner.assert_not_called()

    def test_failed_build_leaves_output_absent(self) -> None:
        self.runner.side_effect = subprocess.CalledProcessError(1, "uv")
        with self.assertRaises(subprocess.CalledProcessError):
            package.package(self.out)
        self.assertFalse(self.out.exists())

    def test_inconsistent_repeat_leaves_output_absent(self) -> None:
        def varying(*args, **kwargs) -> None:
            self.run_tool(*args, **kwargs)
            if args[0][0] == sys.executable:
                Path(args[0][-1]).write_text(str(len(self.builds)))

        self.runner.side_effect = varying
        with self.assertRaisesRegex(ValueError, "builds differ"):
            package.package(self.out)
        self.assertFalse(self.out.exists())

    def test_changed_head_leaves_output_absent(self) -> None:
        def changed(*args, **kwargs) -> None:
            self.run_tool(*args, **kwargs)
            self.head = "2" * 40

        self.runner.side_effect = changed
        with self.assertRaisesRegex(ValueError, "HEAD changed"):
            package.package(self.out)
        self.assertFalse(self.out.exists())

    def test_late_writer_is_not_overwritten(self) -> None:
        marker = self.out / "SHA256SUMS"

        def occupied(*args, **kwargs) -> None:
            self.run_tool(*args, **kwargs)
            if not self.out.exists():
                self.out.mkdir(parents=True)
                marker.write_bytes(b"keep")

        self.runner.side_effect = occupied
        with self.assertRaisesRegex(ValueError, "empty or absent"):
            package.package(self.out)
        self.assertEqual(list(self.out.iterdir()), [marker])
        self.assertEqual(marker.read_bytes(), b"keep")
