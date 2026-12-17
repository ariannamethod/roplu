"""Exercise local admission, snapshot and recovery using only disposable state."""

import hashlib
import sqlite3
import unittest
from contextlib import AbstractContextManager, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.state.maintenance import backup, restore, set_drain
from roplu.workers.registry import register
from roplu.execution.reservations import reserve


class MaintenanceTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.db = Database(root / "live")
        self.dest = root / "backup"
        self.home = root / "restored"
        register(self.db, "node", "worker", "slot")

    def _reserve(self, db: Database) -> str:
        return reserve(
            db, "task", "slot", "a" * 40, IMAGE, Config(db.home).limits(), "daemon"
        )

    def _digest(self) -> str:
        return "sha256:" + hashlib.sha256(self.dest.read_bytes()).hexdigest()

    def test_wal_round_trip_and_drain(self) -> None:
        with closing(sqlite3.connect(self.db.path)) as live:
            live.execute("PRAGMA journal_mode=WAL")
            set_drain(self.db, True)
            digest = backup(self.db, self.dest)
        self.assertEqual(self._digest(), digest)
        self.assertEqual(self.dest.stat().st_mode & 0o777, 0o600)
        restored = restore(self.dest, digest, self.home)
        self.assertEqual(restored.path.read_bytes(), self.dest.read_bytes())
        with self.assertRaisesRegex(ValueError, "global drain"):
            self._reserve(restored)
        set_drain(restored, False)
        self.assertTrue(self._reserve(restored))

    def test_writer_is_fenced_during_backup(self) -> None:
        set_drain(self.db, True)
        original = self.db.read

        def checked_read() -> AbstractContextManager[sqlite3.Connection]:
            with closing(sqlite3.connect(self.db.path, timeout=0)) as writer:
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    writer.execute("BEGIN IMMEDIATE")
            return original()

        with patch.object(self.db, "read", checked_read):
            backup(self.db, self.dest)

    def test_refuses_active_or_undrained(self) -> None:
        with self.assertRaisesRegex(ValueError, "drain"):
            backup(self.db, self.dest)
        self._reserve(self.db)
        set_drain(self.db, True)
        with self.assertRaisesRegex(ValueError, "active"):
            backup(self.db, self.dest)
        self.assertFalse(self.dest.exists())
        with self.assertRaisesRegex(ValueError, "active"):
            restore(
                self.db.path,
                "sha256:" + hashlib.sha256(self.db.path.read_bytes()).hexdigest(),
                self.home,
            )
        self.assertFalse(self.home.exists())

    def test_never_overwrites(self) -> None:
        set_drain(self.db, True)
        digest = backup(self.db, self.dest)
        with self.assertRaises(FileExistsError):
            backup(self.db, self.dest)
        self.home.mkdir()
        with self.assertRaises(ValueError):
            restore(self.dest, digest, self.home)
        self.assertFalse(list(self.home.iterdir()))
        self.assertEqual(digest, self._digest())

    def test_standalone_only(self) -> None:
        set_drain(self.db, True)
        digest = backup(self.db, self.dest)
        alias = self.home.with_name("alias")
        alias.symlink_to(self.dest)
        with self.assertRaises(ValueError):
            restore(alias, digest, self.home)
        for suffix in ("-wal", "-shm", "-journal"):
            side = Path(str(self.dest) + suffix)
            side.touch()
            with self.assertRaises(ValueError):
                restore(self.dest, digest, self.home)
            side.unlink()
        self.assertFalse(self.home.exists())

    def test_invalid_snapshots_leave_no_home(self) -> None:
        set_drain(self.db, True)
        digest = backup(self.db, self.dest)
        with self.assertRaisesRegex(ValueError, "digest"):
            restore(self.dest, digest + "x", self.home)
        for sql in (
            "UPDATE settings SET value='0'",
            "PRAGMA user_version=2",
            "DELETE FROM nodes",
            "DROP TRIGGER retain_attempt",
        ):
            self.dest.write_bytes(self.db.path.read_bytes())
            with closing(sqlite3.connect(self.dest)) as conn:
                conn.execute("PRAGMA foreign_keys=OFF")
                conn.execute(sql)
                conn.commit()
            with self.assertRaises(ValueError):
                restore(self.dest, self._digest(), self.home)
            self.assertFalse(self.home.exists())
        self.dest.write_bytes(b"broken")
        with self.assertRaises(ValueError):
            restore(self.dest, self._digest(), self.home)
        self.assertFalse(self.home.exists())
