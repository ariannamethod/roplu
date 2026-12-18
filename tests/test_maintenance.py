"""Offline maintenance contracts with real SQLite and two local CLI stand-ins."""

import errno
import json
import shlex
import sqlite3
import unittest
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fake_engine import FakeEngine
from roplu.execution import attempts
from roplu import admin, link_worker
from roplu.workers import peers
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.state.maintenance import backup, restore, set_drain
from roplu.workers.registry import register
from roplu.state.upgrade import activate
from roplu.api.views import overview

OLD = "0.1.0.dev1"
NEW = "0.1.0"
HEALTH = {"schema": "roplu.v1", "version": NEW, "drain": True, "counts": {"active": 0}}
REFUSED = (RuntimeError, ValueError)


def digest(path: Path) -> str:
    return "sha256:" + sha256(path.read_bytes()).hexdigest()


class MaintenanceTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.db = Database(self.base / "live state")
        register(self.db, "node", "worker", "slot")
        self.archive = self.base / "backup.sqlite3"
        self.target = self.base / "restored"
        self.root = self.base / "install"
        self.current = self.root / "current"
        self.log = self.base / "probe.log"
        self.install(OLD, "exit 42")
        self.install(NEW, self.reply(HEALTH))
        self.current.symlink_to(Path("versions") / OLD)

    def reserve(self) -> str:
        return attempts.reserve(
            self.db,
            "task",
            "slot",
            "sha256:" + "a" * 64,
            IMAGE,
            Config(self.db.home).limits(),
            "local",
        )

    def reply(self, data: dict) -> str:
        return "printf '%s\\n' " + shlex.quote(json.dumps(data))

    def install(self, version: str, script: str) -> None:
        cli = self.root / "versions" / version / "bin" / "roplu"
        cli.parent.mkdir(parents=True, exist_ok=True)
        cli.write_text(
            "#!/bin/sh\nset -eu\n"
            f"{{ /usr/bin/readlink {shlex.quote(str(self.current))}\n"
            f'printf \'%s\\n\' "$0" "$@"\n}} >> {shlex.quote(str(self.log))}\n'
            f"{script}\n"
        )
        cli.chmod(0o700)

    def assert_probe(self) -> None:
        self.assertEqual(
            self.log.read_text().splitlines(),
            [
                f"versions/{NEW}",
                str(self.current / "bin/roplu"),
                "--home",
                str(self.db.home),
                "--json",
                "status",
            ],
        )

    def assert_blocked(self) -> None:
        with self.assertRaises(REFUSED):
            backup(self.db, self.archive)
        self.assertFalse(self.archive.exists())
        with self.assertRaises(REFUSED):
            activate(self.db, self.root, NEW)
        self.assertEqual(self.current.readlink(), Path("versions") / OLD)
        self.assertFalse(self.log.exists())

    def test_drain_blocks_admission_until_explicit_resume(self) -> None:
        self.assert_blocked()
        set_drain(self.db, True)
        with self.assertRaisesRegex(ValueError, "global drain"):
            self.reserve()
        set_drain(self.db, False)
        self.assertFalse(overview(Database(self.db.home))["drain"])
        self.reserve()

    def test_reserved_and_held_attempts_block_maintenance(self) -> None:
        key = self.reserve()
        set_drain(self.db, True)
        self.assert_blocked()
        attempts.hold(self.db, key, "pending reconciliation")
        self.assert_blocked()
        self.archive.write_bytes(self.db.path.read_bytes())
        self.archive.chmod(0o600)
        with self.assertRaises(REFUSED):
            restore(self.archive, digest(self.archive), self.target)
        self.assertFalse((self.target / "state.sqlite3").exists())
        self.assertEqual(attempts.fetch(self.db, key)["phase"], "HOLD")

    def test_lost_peer_reply_blocks_maintenance_until_recovered(self) -> None:
        remote = Database(self.base / "peer")
        engine = FakeEngine()

        def transport(request):
            reply = link_worker.respond(remote, engine, request)
            if request["action"] == "run":
                raise TimeoutError("lost reply")
            return reply

        peers.exchange(
            self.db,
            "host",
            "enroll",
            platform="debian",
            destination="worker.invalid",
            transport=transport,
        )
        with self.assertRaises(peers.PeerError):
            peers.exchange(self.db, "host", "run", task="once", transport=transport)
        set_drain(self.db, True)
        state = overview(self.db)
        self.assertEqual(state["counts"]["active"], 0)
        self.assertEqual(state["peers"][0]["pending"], 1)
        self.assert_blocked()
        raw = self.base / "pending.sqlite3"
        raw.write_bytes(self.db.path.read_bytes())
        with self.assertRaisesRegex(ValueError, "Unresolved peer jobs"):
            restore(raw, digest(raw), self.target)
        self.assertFalse(self.target.exists())
        job = peers.exchange(
            self.db,
            "host",
            "recover",
            operation=state["dispatches"][0]["id"],
            transport=transport,
        )
        self.assertEqual(job["phase"], "RELEASED")
        self.assertEqual(engine.calls.count("start"), 1)
        backup(self.db, self.archive)
        activate(self.db, self.root, NEW)
        self.assert_probe()

    def test_every_peer_job_must_have_a_closed_phase(self) -> None:
        set_drain(self.db, True)
        key = "dispatch:" + "a" * 32
        for raw in (
            '{"phase":"HOLD","outcome":"SUCCEEDED"}',
            '{"phase":"VERIFYING"}',
            "{}",
            "null",
            "bad JSON",
        ):
            with self.subTest(raw=raw):
                with self.db.write() as conn:
                    conn.execute(
                        "INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)",
                        (key, raw),
                    )
                self.assert_blocked()
        with self.db.write() as conn:
            peers._put(conn, key, {"phase": "NOT_STARTED"})
        backup(self.db, self.archive)
        activate(self.db, self.root, NEW)
        self.assert_probe()

    def test_snapshot_retains_drain_and_is_independent_of_live_state(self) -> None:
        set_drain(self.db, True)
        checksum = backup(self.db, self.archive)
        self.assertEqual(checksum, digest(self.archive))
        self.assertEqual(self.archive.stat().st_mode & 0o077, 0)
        self.assertFalse(list(self.base.glob("backup.sqlite3-*")))
        set_drain(self.db, False)
        key = self.reserve()
        restored = restore(self.archive, checksum, self.target)
        self.assertEqual(restored.home, self.target)
        state = overview(restored)
        self.assertTrue(state["drain"])
        self.assertEqual(state["counts"]["active"], 0)
        self.assertEqual(state["resources"][0]["id"], "slot")
        self.assertEqual(attempts.fetch(self.db, key)["phase"], "RESERVED")
        self.assertFalse(overview(self.db)["drain"])

    def test_no_clobber_of_backup_or_existing_home(self) -> None:
        set_drain(self.db, True)
        checksum = backup(self.db, self.archive)
        register(self.db, "node", "worker", "another")
        before = digest(self.db.path)
        with self.assertRaises((*REFUSED, FileExistsError)):
            backup(self.db, self.archive)
        with self.assertRaises((*REFUSED, FileExistsError)):
            restore(self.archive, checksum, self.db.home)
        self.assertEqual(digest(self.archive), checksum)
        self.assertEqual(digest(self.db.path), before)

    def test_admin_restore_can_retry_after_failed_publication(self) -> None:
        set_drain(self.db, True)
        checksum = backup(self.db, self.archive)
        args = ["--home", str(self.target), "restore", str(self.archive), checksum]
        with patch("os.link", side_effect=OSError(errno.ENOSPC, "no space")) as link:
            self.assertEqual(admin.main(args), 1)
            link.assert_called_once()
        left_home = self.target.exists()
        self.assertEqual(admin.main(args), 0)
        self.assertFalse(left_home)
        self.assertTrue(overview(Database(self.target))["drain"])
        self.assertEqual(digest(self.archive), checksum)

    def test_restore_failure_keeps_replacement_or_populated_home(self) -> None:
        set_drain(self.db, True)
        checksum = backup(self.db, self.archive)
        for scenario in ("replaced", "populated"):
            target = self.base / scenario
            failure = OSError(errno.ENOSPC, "no space")

            def interrupt(*args):
                if scenario == "replaced":
                    target.rename(self.base / "moved")
                    target.mkdir()
                else:
                    (target / "other").write_text("keep")
                raise failure

            with (
                self.subTest(scenario=scenario),
                patch("os.link", side_effect=interrupt),
            ):
                with self.assertRaises(OSError) as caught:
                    restore(self.archive, checksum, target)
                self.assertIs(caught.exception, failure)
                self.assertTrue(target.is_dir())
                if scenario == "populated":
                    self.assertEqual((target / "other").read_text(), "keep")

    def test_restore_sync_error_keeps_published_database(self) -> None:
        set_drain(self.db, True)
        checksum = backup(self.db, self.archive)
        with patch("roplu.state.maintenance._sync_dir", side_effect=OSError):
            with self.assertRaises(OSError):
                restore(self.archive, checksum, self.target)
        self.assertEqual(digest(self.target / "state.sqlite3"), checksum)

    def test_restore_requires_digest_and_valid_database(self) -> None:
        set_drain(self.db, True)
        backup(self.db, self.archive)
        with self.assertRaises(REFUSED):
            restore(self.archive, "sha256:" + "0" * 64, self.target)
        self.assertFalse((self.target / "state.sqlite3").exists())
        self.archive.write_bytes(b"corrupt snapshot")
        other = self.base / "from-corrupt"
        with self.assertRaises(REFUSED):
            restore(self.archive, digest(self.archive), other)
        self.assertFalse((other / "state.sqlite3").exists())

    def test_restore_rejects_future_schema_or_broken_foreign_keys(self) -> None:
        set_drain(self.db, True)
        for index, sql in enumerate(("PRAGMA user_version = 2", "DELETE FROM nodes")):
            with self.subTest(sql=sql):
                source = self.base / f"invalid-{index}.sqlite3"
                backup(self.db, source)
                with closing(sqlite3.connect(source)) as conn, conn:
                    conn.execute("PRAGMA foreign_keys = OFF")
                    conn.execute(sql)
                target = self.base / f"target-{index}"
                with self.assertRaises(REFUSED):
                    restore(source, digest(source), target)
                self.assertFalse((target / "state.sqlite3").exists())

    def test_restore_requires_standalone_regular_file(self) -> None:
        set_drain(self.db, True)
        checksum = backup(self.db, self.archive)
        link = self.base / "link.sqlite3"
        link.symlink_to(self.archive)
        with self.assertRaises(REFUSED):
            restore(link, checksum, self.target)
        for suffix in ("-wal", "-shm", "-journal"):
            with self.subTest(suffix=suffix):
                sidecar = self.base / (self.archive.name + suffix)
                sidecar.touch()
                target = self.base / ("target" + suffix)
                with self.assertRaises(REFUSED):
                    restore(self.archive, checksum, target)
                self.assertFalse((target / "state.sqlite3").exists())
                sidecar.unlink()

    def test_activation_probes_current_and_stays_drained(self) -> None:
        set_drain(self.db, True)
        activate(self.db, self.root, NEW)
        self.assert_probe()
        self.assertEqual(self.current.readlink(), Path("versions") / NEW)
        self.assertTrue(overview(self.db)["drain"])

    def test_failed_health_rolls_back_after_one_probe(self) -> None:
        set_drain(self.db, True)
        for script in (
            self.reply(HEALTH) + "\nexit 7",
            "echo malformed",
            self.reply(HEALTH | {"version": OLD}),
            self.reply(HEALTH | {"drain": False}),
            self.reply(HEALTH | {"counts": {"active": 1}}),
        ):
            with self.subTest(script=script):
                self.install(NEW, script)
                self.log.unlink(missing_ok=True)
                with self.assertRaises(REFUSED):
                    activate(self.db, self.root, NEW)
                self.assert_probe()
                self.assertEqual(self.current.readlink(), Path("versions") / OLD)
                self.assertTrue(overview(self.db)["drain"])
