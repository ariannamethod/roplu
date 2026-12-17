# Credits Yople tests/test_ci_archive.py under Apache-2.0. Modified fixtures and cases.
"""Check the release manifest against a synthetic distribution directory."""

import hashlib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.verify_dist import verify


class DistributionTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.manifest = self.root / "SHA256SUMS"
        self.files = {
            "example.whl": b"wheel\x00",
            "example.tar.gz": b"source",
            "bundle.zip": b"bundle",
            "example.cdx.json": b"{}\n",
        }
        for name, data in self.files.items():
            (self.root / name).write_bytes(data)
        self.write_manifest()

    def write_manifest(self) -> None:
        self.manifest.write_bytes(
            "".join(
                f"{hashlib.sha256(data).hexdigest()}  {name}\n"
                for name, data in self.files.items()
            ).encode()
        )

    def test_returns_digest_of_exact_manifest_bytes(self) -> None:
        self.assertEqual(
            verify(self.root), hashlib.sha256(self.manifest.read_bytes()).hexdigest()
        )

    def test_changed_bytes(self) -> None:
        (self.root / "example.whl").write_bytes(b"wheel\x01")
        with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
            verify(self.root)

    def test_repeated_identical_entry(self) -> None:
        original = self.manifest.read_bytes()
        self.manifest.write_bytes(original + original.splitlines(keepends=True)[0])
        with self.assertRaisesRegex(ValueError, "duplicate checksum"):
            verify(self.root)

    def test_unlisted_file(self) -> None:
        (self.root / "extra.txt").write_bytes(b"extra")
        with self.assertRaisesRegex(ValueError, "Manifest and archive disagree"):
            verify(self.root)

    def test_manifest_lists_absent_file(self) -> None:
        self.files["missing.txt"] = b"missing"
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "Manifest and archive disagree"):
            verify(self.root)

    def test_missing_artifact_even_with_matching_manifest(self) -> None:
        del self.files["example.cdx.json"]
        (self.root / "example.cdx.json").unlink()
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "Expected exactly one"):
            verify(self.root)

    def test_extra_artifact_even_with_matching_manifest(self) -> None:
        self.files["second.tar.gz"] = b"another"
        (self.root / "second.tar.gz").write_bytes(self.files["second.tar.gz"])
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "Expected exactly one"):
            verify(self.root)

    def test_symlink_with_matching_digest(self) -> None:
        self.files["alias"] = self.files["bundle.zip"]
        (self.root / "alias").symlink_to("bundle.zip")
        self.write_manifest()
        with self.assertRaisesRegex(ValueError, "Links are not distributable"):
            verify(self.root)

    def test_old_catalog_exceptions_are_hidden_paths(self) -> None:
        for name in (".nojekyll", ".well-known"):
            with self.subTest(name=name):
                path = self.root / name
                path.touch()
                with self.assertRaisesRegex(ValueError, "Unexpected hidden path"):
                    verify(self.root)
                path.unlink()
