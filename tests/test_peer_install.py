"""Peer activation uses private temporary homes and mocked helper processes."""

import fcntl
import hashlib
import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from deployment.peer import install as peer


class PeerInstallTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home)}))
        self.wheel = self.home / "roplu-0.1.0-py3-none-any.whl"
        self.wheel.write_bytes(b"fixture wheel")
        self.digest = hashlib.sha256(self.wheel.read_bytes()).hexdigest()
        self.base = self.home / ".local/roplu"
        self.current = self.base / "current"
        self.release = self.base / "releases" / self.digest
        self.commands = []
        self.fail_at = None
        self.during_doctor = None
        self.enterContext(
            patch.object(peer.subprocess, "run", side_effect=self.run_fixture)
        )

    def run_fixture(self, command, *, env, check):
        self.assertTrue(check)
        self.assertEqual(env["HOME"], str(self.home))
        self.assertNotIn("PYTHONPATH", env)
        if command[0] == "sh":
            self.assertEqual(
                command,
                [
                    "sh",
                    Path(__file__).resolve().parents[1] / "deployment/install.sh",
                    self.wheel,
                    self.digest,
                    self.release,
                ],
            )
            stage = "install"
            (self.release / "bin").mkdir(parents=True)
            (self.release / "bin/python").touch()
            (self.release / "bin/roplu").touch()
        elif command[0] == self.release / "bin/python":
            self.assertEqual(
                command[1:], ["-I", "-B", "-c", "import roplu.link_worker"]
            )
            stage = "import"
        else:
            self.assertEqual(command, [self.release / "bin/roplu", "doctor"])
            stage = "doctor"
            if self.during_doctor:
                self.during_doctor()
        self.commands.append(stage)
        if self.fail_at == stage:
            raise subprocess.CalledProcessError(1, command)
        return subprocess.CompletedProcess(command, 0)

    def activate(self):
        return peer.install(self.wheel, self.digest.upper())

    def old(self, relative="build-abcdef123456/app", absolute=False):
        old = self.base / relative
        old.mkdir(parents=True)
        (old / "preserve").write_text("original")
        self.current.symlink_to(old if absolute else relative)
        return old

    def test_first_install_selects_relative_release_after_checks(self):
        self.during_doctor = lambda: self.assertFalse(self.current.is_symlink())
        self.assertEqual(self.activate(), self.release)
        self.assertEqual(self.commands, ["install", "import", "doctor"])
        self.assertEqual(os.readlink(self.current), "releases/" + self.digest)
        self.assertEqual(self.current.resolve(), self.release)

    def test_legacy_relative_trial_stays_usable_during_check(self):
        prior = self.old()
        self.during_doctor = lambda: self.assertEqual(self.current.resolve(), prior)
        self.activate()
        self.assertEqual(os.readlink(self.current), "releases/" + self.digest)
        self.assertEqual((prior / "preserve").read_text(), "original")

    def test_legacy_absolute_trial_in_this_home_can_be_replaced(self):
        prior = self.old(absolute=True)
        self.activate()
        self.assertEqual(self.current.resolve(), self.release)
        self.assertEqual((prior / "preserve").read_text(), "original")

    def test_previous_release_stays_selected_on_failed_doctor_then_clean_retry(self):
        prior = self.old("releases/" + "a" * 64)
        self.fail_at = "doctor"
        with self.assertRaisesRegex(ValueError, "Candidate preserved"):
            self.activate()
        self.assertEqual(self.current.resolve(), prior)
        self.assertFalse(self.release.exists())
        (failed,) = self.release.parent.glob(".failed-*/candidate")
        self.assertTrue((failed / "bin/roplu").is_file())
        self.fail_at = None
        self.activate()
        self.assertEqual(self.current.resolve(), self.release)
        self.assertEqual((prior / "preserve").read_text(), "original")
        self.assertTrue(failed.is_dir())
        self.assertEqual(self.commands.count("install"), 2)

    def test_missing_peer_module_never_reaches_doctor(self):
        self.fail_at = "import"
        with self.assertRaisesRegex(ValueError, "Candidate preserved"):
            self.activate()
        self.assertEqual(self.commands, ["install", "import"])
        self.assertFalse(self.current.is_symlink())
        self.assertFalse(self.release.exists())

    def test_partial_install_preserved_and_never_reused(self):
        prior = self.old()
        self.fail_at = "install"
        with self.assertRaises(subprocess.CalledProcessError):
            self.activate()
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.activate()
        self.assertEqual(self.commands, ["install"])
        self.assertEqual(self.current.resolve(), prior)
        self.assertTrue((self.release / "bin/python").is_file())

    def test_bad_digest_does_not_create_any_release(self):
        for digest in ("a" * 64, "../bad", "c" * 63):
            with self.assertRaises(ValueError):
                peer.install(self.wheel, digest)
        self.assertFalse(self.base.exists())
        self.assertEqual(self.commands, [])

    def test_existing_current_file_and_unrelated_links_are_preserved(self):
        self.base.mkdir(parents=True)
        self.current.write_text("unrelated")
        with self.assertRaises(ValueError):
            self.activate()
        self.assertEqual(self.current.read_text(), "unrelated")
        self.current.unlink()
        for path in (
            "../elsewhere",
            "build-not-hex/app",
            "/other/build-abcdef123456/app",
            "releases/" + self.digest,
        ):
            self.current.symlink_to(path)
            with self.assertRaises(ValueError):
                self.activate()
            self.assertEqual(os.readlink(self.current), path)
            self.current.unlink()
        self.assertEqual(self.commands, [])

    def test_dangling_release_symlink_is_never_followed(self):
        self.release.parent.mkdir(parents=True)
        self.release.symlink_to("other")
        with self.assertRaises(ValueError):
            self.activate()
        self.assertEqual(os.readlink(self.release), "other")
        self.assertEqual(self.commands, [])

    def test_base_directory_symlink_is_never_followed(self):
        (self.home / ".local").mkdir()
        unrelated = self.home / "unrelated"
        unrelated.mkdir()
        self.base.symlink_to(unrelated)
        with self.assertRaises(ValueError):
            self.activate()
        self.assertEqual(list(unrelated.iterdir()), [])
        self.assertEqual(self.commands, [])

    def test_concurrent_installer_cannot_claim_same_home(self):
        self.base.mkdir(parents=True)
        fd = os.open(self.base, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with self.assertRaises(BlockingIOError):
            self.activate()
        self.assertEqual(self.commands, [])

    def test_current_changed_during_doctor_is_never_overwritten(self):
        self.old()

        def changed():
            self.current.unlink()
            self.current.write_text("new owner")

        self.during_doctor = changed
        with self.assertRaises(ValueError):
            self.activate()
        self.assertEqual(self.current.read_text(), "new owner")
