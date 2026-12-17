"""Build a real wheel and exercise the private ZIP with isolated, local state."""

import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

from roplu.execution import attempts
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.state.locking import exclusive
from roplu.state.maintenance import restore
from roplu.workers.registry import register
from roplu.api.views import overview
from tools import build_kit as kit


def checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class KitTests(unittest.TestCase):
    wheel: Path
    output: Path
    digest: str

    @classmethod
    def setUpClass(cls) -> None:
        base = Path(cls.enterClassContext(TemporaryDirectory())).resolve()
        cls.output = base / "release"
        cls.wheel = base / kit.WHEEL
        subprocess.run(
            [
                "uv",
                "build",
                "--offline",
                "--wheel",
                "--no-config",
                "--no-python-downloads",
                "--no-create-gitignore",
                "--out-dir",
                base,
                kit.ROOT,
            ],
            env=dict(os.environ, UV_CACHE_DIR=str(base / "cache")),
            check=True,
            timeout=120,
        )
        cls.digest = kit.build(cls.wheel, cls.output, checksum(cls.wheel))

    def setUp(self) -> None:
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.kit = self.base / kit.KIT
        self.root = self.base / "new preview"
        self.state = self.root / "state"
        self.app = self.root / "app"
        self.backups = self.root / "backups"
        self.zip = self.output / (kit.KIT + ".zip")
        with zipfile.ZipFile(self.zip) as archive:
            archive.extractall(self.base)
            for entry in archive.infolist():
                (self.base / entry.filename).chmod(entry.external_attr >> 16 & 0o777)

    def launch(self, *args: str, reject: bool = False, mac: bool = False) -> str:
        result = subprocess.run(
            [self.kit / ("Roplu.command" if mac else "roplu-kit"), *args],
            cwd=self.base,
            env={
                "HOME": str(self.base),
                "PATH": str(Path(sys.executable).parent) + os.pathsep + os.defpath,
                "TMPDIR": str(self.base),
                "PYTHONPATH": str(self.base / "unused"),
                "PIP_INDEX_URL": "https://unused.invalid/",
            },
            text=True,
            capture_output=True,
            timeout=120,
        )
        message = result.stdout + result.stderr
        self.assertEqual(result.returncode == 0, not reject, message)
        self.assertNotIn("Traceback", message)
        return result.stderr if reject else result.stdout

    def action(self, name: str, *, reject: bool = False) -> str:
        return self.launch("--root", str(self.root), name, reject=reject)

    def test_repeatable_and_scoped(self) -> None:
        out = self.base / "rebuilt"
        self.assertEqual(kit.build(self.wheel, out), self.digest)
        self.assertEqual(checksum(self.zip), self.digest)
        self.assertEqual(
            (out / "SHA256SUMS").read_text(), f"{self.digest}  {self.zip.name}\n"
        )
        files = {
            p.relative_to(self.kit).as_posix()
            for p in self.kit.rglob("*")
            if p.is_file()
        }
        self.assertEqual(
            files,
            {
                *kit.NOTICES,
                *kit.EXAMPLES,
                *kit.LAUNCHERS,
                kit.WHEEL,
                "SHA256SUMS",
                "README.md",
                "kit.py",
            },
        )
        self.assertIn(checksum(self.wheel), self.launch("verify"))
        with self.assertRaises(ValueError):
            kit.build(self.wheel, out)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            kit.build(self.wheel, self.base / "bad", "0" * 64)
        with zipfile.ZipFile(self.base / kit.WHEEL, "w") as archive:
            archive.writestr("unreviewed", b"")
        with self.assertRaisesRegex(ValueError, "wheel contents"):
            kit.build(self.base / kit.WHEEL, self.base / "bad")

    def test_bundled_credits_links(self) -> None:
        credits = (self.kit / "ATTRIBUTION.md").read_text()
        for link in re.findall(r"\]\(([^)]+)\)", credits):
            if not link.startswith("https://"):
                self.assertIn(link, kit.NOTICES)

    def test_documented_kit_only_download(self) -> None:
        guide = (self.kit / "README.md").read_text()
        check = (
            guide.split("## Verify\n", 1)[1].split("```sh\n", 1)[1].split("```", 1)[0]
        )
        (self.base / self.zip.name).write_bytes(self.zip.read_bytes())
        entry = f"{self.digest}  {self.zip.name}\n"
        other = "0" * 64 + "  roplu-source.zip\n"
        for text, ok in (
            (entry, True),
            (other + entry, True),
            (other, False),
            (entry * 2, False),
            (entry.replace(self.digest, "0" * 64), False),
            (entry.replace(self.zip.name, "other/" + self.zip.name), False),
        ):
            with self.subTest(manifest=text):
                (self.base / "SHA256SUMS").write_text(text)
                result = subprocess.run(
                    ["sh", "-c", check],
                    cwd=self.base,
                    env={"PATH": str(Path(sys.executable).parent) + ":" + os.defpath},
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode == 0, ok, result.stderr)
                if ok:
                    self.assertEqual(
                        result.stdout, f"{self.zip.name}: OK\n{self.digest}\n"
                    )

    def test_damaged_payload_even_with_rewritten_inner_manifest(self) -> None:
        sums = self.kit / "SHA256SUMS"
        original = sums.read_text()
        for name in (kit.WHEEL, "NOTICE", "licenses/yople/LICENSE", kit.EXAMPLES[-1]):
            with self.subTest(name=name):
                path = self.kit / name
                data = path.read_bytes()
                old = checksum(path)
                path.write_bytes(data + b"changed")
                sums.write_text(original.replace(old, checksum(path)))
                self.assertIn("SHA-256", self.action("install", reject=True))
                self.assertFalse(self.root.exists())
                path.write_bytes(data)
                sums.write_text(original)
        link = self.kit / "NOTICE"
        link.rename(self.base / "elsewhere")
        link.symlink_to(self.base / "elsewhere")
        self.action("install", reject=True)
        self.assertFalse(self.root.exists())

    def test_destination_and_ownership(self) -> None:
        self.root.mkdir()
        foreign = self.root / "app"
        foreign.mkdir()
        (foreign / "keep").write_text("retained")
        alias = self.base / "alias"
        alias.symlink_to(self.root)
        for path in (
            self.root,
            alias,
            alias / "nested",
            Path("relative"),
            self.kit / "child",
        ):
            with self.subTest(path=path):
                self.launch("--root", str(path), "install", reject=True)
                self.launch("--root", str(path), "uninstall", reject=True)
        self.assertEqual((foreign / "keep").read_text(), "retained")
        self.assertFalse((self.root / "nested").exists())

    def test_command_install_backup_remove_and_restore(self) -> None:
        self.root = self.base / ".roplu-preview"
        self.assertIn("self-test passed", self.launch(mac=True))
        self.assertIn("already exists", self.action("install", reject=True))
        self.assertEqual(json.loads(self.action("status"))["counts"]["active"], 0)
        state = self.root / "state"
        cli = self.root / "app/bin/roplu"
        subprocess.run(
            [cli, "--home", state, "register", "local", "worker", "slot"], check=True
        )
        self.assertIn("Verified backup", self.action("backup"))
        self.assertTrue(json.loads(self.action("status"))["drain"])
        self.assertIn("Verified backup", self.action("uninstall"))
        self.assertFalse((self.root / "app").exists())
        self.assertTrue((state / "state.sqlite3").is_file())
        backups = list((self.root / "backups").glob("*.sqlite3"))
        self.assertEqual(len(backups), 2)
        for i, backup in enumerate(backups):
            self.assertEqual(
                backup.with_suffix(".sha256").read_text(),
                f"{checksum(backup)}  {backup.name}\n",
            )
            db = restore(backup, "sha256:" + checksum(backup), self.base / f"test-{i}")
            self.assertTrue(overview(db)["drain"])
            self.assertEqual(overview(db)["resources"][0]["id"], "slot")
        self.action("uninstall", reject=True)

    def test_refuses_active_held_changed_locked_and_redirected_installations(
        self,
    ) -> None:
        self.action("install")
        extra = self.app / "user-data"
        extra.write_text("keep me")
        self.action("uninstall", reject=True)
        self.assertEqual(extra.read_text(), "keep me")
        extra.unlink()
        link = self.app / "unexpected"
        link.symlink_to(self.base)
        self.action("uninstall", reject=True)
        link.unlink()
        self.backups.rename(self.base / "real-backups")
        self.backups.symlink_to(self.base / "real-backups")
        self.action("uninstall", reject=True)
        self.backups.unlink()
        (self.base / "real-backups").rename(self.backups)
        fd = os.open(self.state, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.action("uninstall", reject=True)
        finally:
            os.close(fd)
        with exclusive(self.state, "3" * 32):
            self.action("uninstall", reject=True)
        db = Database(self.state)
        register(db, "local", "worker", "slot")
        key = attempts.reserve(
            db,
            "task",
            "slot",
            "sha256:" + "a" * 64,
            IMAGE,
            Config(self.state).limits(),
            "local",
        )
        for phase in ("RESERVED", "HOLD"):
            if phase == "HOLD":
                attempts.hold(db, key, "unresolved")
            for action in ("backup", "uninstall"):
                self.assertIn("Active or held", self.action(action, reject=True))
            self.assertEqual(attempts.fetch(db, key)["phase"], phase)
            self.assertFalse(overview(db)["drain"])
        self.assertTrue((self.app / "bin/roplu").is_file())
        self.assertEqual(list(self.backups.iterdir()), [])

    def test_pending_peer_blocks_backup_and_removal_before_drain(self) -> None:
        self.action("install")
        db = Database(self.state)
        with db.write() as conn:
            conn.execute(
                "INSERT INTO settings(key,value) VALUES (?,?)",
                ("dispatch:" + "b" * 32, '{"phase":"PENDING"}'),
            )
        for action in ("backup", "uninstall"):
            self.assertIn("Unresolved peer jobs", self.action(action, reject=True))
        self.assertTrue((self.app / "bin/roplu").is_file())
        self.assertEqual(list(self.backups.iterdir()), [])
        with db.read() as conn:
            self.assertIsNone(
                conn.execute(
                    "SELECT 1 FROM settings WHERE key='drain' AND value='1'"
                ).fetchone()
            )

    def test_failed_snapshot_validation_keeps_drained_app_and_history(self) -> None:
        self.action("install")
        db = Database(self.state)
        register(db, "local", "worker", "slot")
        with db.write() as conn:
            conn.execute("CREATE TABLE unknown_extension (payload TEXT)")
        self.assertIn(
            "unsupported database schema", self.action("uninstall", reject=True)
        )
        self.assertTrue((self.app / "bin/roplu").is_file())
        self.assertEqual(list(self.backups.iterdir()), [])
        self.assertTrue(overview(db)["drain"])
        self.assertEqual(overview(db)["counts"]["resources"], 1)
