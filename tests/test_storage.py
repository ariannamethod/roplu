"""Persistence contracts exercised against independent local SQLite connections."""

import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from uuid import uuid4

from roplu.state.config import IMAGE
from roplu.state.db import Database, utcnow


class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve() / "state"

    def test_concurrent_first_open_preserves_all_writes(self) -> None:
        barrier = Barrier(6, timeout=10)

        def initialize(index: int) -> None:
            barrier.wait()
            db = Database(self.home)
            with db.write() as conn:
                conn.execute(
                    "INSERT INTO nodes(id, created_at) VALUES (?, ?)",
                    (str(index), utcnow()),
                )

        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(initialize, range(6)))
        db = Database(self.home)
        self.assertEqual(db.home, self.home)
        self.assertEqual(db.path, self.home / "state.sqlite3")
        with db.read() as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 1)
            nodes = conn.execute("SELECT * FROM nodes ORDER BY id").fetchall()
            self.assertEqual([row["id"] for row in nodes], list("012345"))
            for row in nodes:
                self.assertIsInstance(row, sqlite3.Row)
                self.assertEqual(
                    datetime.fromisoformat(row["created_at"]).utcoffset(), timedelta(0)
                )

    def test_newer_schema_rejected_before_migration(self) -> None:
        self.home.mkdir()
        path = self.home / "state.sqlite3"
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("PRAGMA user_version = 2")
            conn.execute("CREATE TABLE future(payload TEXT)")
            conn.execute("INSERT INTO future VALUES ('preserve')")
        with self.assertRaises(ValueError):
            Database(self.home)
        with closing(sqlite3.connect(path)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(
                conn.execute("SELECT * FROM future").fetchall(), [("preserve",)]
            )
            self.assertEqual(
                conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall(),
                [("future",)],
            )

    def test_exception_rolls_back_whole_write_and_releases_lock(self) -> None:
        db = Database(self.home)
        with self.assertRaisesRegex(RuntimeError, "abort"):
            with db.write() as conn:
                self.assertTrue(conn.in_transaction)
                conn.execute(
                    "INSERT INTO nodes(id,created_at) VALUES ('test', ?)", (utcnow(),)
                )
                conn.execute("INSERT INTO settings(key,value) VALUES ('example','1')")
                raise RuntimeError("abort")
        with db.write() as conn:
            self.assertIsNone(
                conn.execute("SELECT * FROM settings WHERE key='example'").fetchone()
            )
            conn.execute(
                "INSERT INTO nodes(id,created_at) VALUES ('test', ?)", (utcnow(),)
            )
        with Database(self.home).read() as conn:
            self.assertEqual(
                conn.execute("SELECT count(*) FROM nodes").fetchone()[0], 1
            )

    def test_write_reserves_the_database_before_first_mutation(self) -> None:
        db = Database(self.home)
        with db.write(), closing(sqlite3.connect(db.path, timeout=0)) as contender:
            with self.assertRaises(sqlite3.OperationalError) as error:
                contender.execute("BEGIN IMMEDIATE")
            self.assertEqual(error.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)

    def test_orphan_resource_fails(self) -> None:
        db = Database(self.home)
        with self.assertRaises(sqlite3.IntegrityError), db.write() as conn:
            conn.execute(
                "INSERT INTO resources(id,worker_id,created_at) VALUES ('r','missing',?)",
                (utcnow(),),
            )

    def test_active_attempt_excludes_other_attempts_until_released(self) -> None:
        db = Database(self.home)
        first, second = uuid4().hex, uuid4().hex
        now = utcnow()
        insert = """
            INSERT INTO attempts(id,task_id,resource_id,phase,created_at,updated_at,
                                 input_revision,image,limits,daemon_id)
            VALUES (?, 'task', 'r', 'RESERVED', ?, ?, ?, ?, '{}', 'daemon')
        """
        values = (now, now, "a" * 40, IMAGE)
        with db.write() as conn:
            conn.execute("INSERT INTO nodes(id,created_at) VALUES ('n',?)", (now,))
            conn.execute(
                "INSERT INTO workers(id,node_id,backend,capabilities) VALUES ('w','n','docker','[]')"
            )
            for resource in ("r", "other"):
                conn.execute(
                    "INSERT INTO resources(id,worker_id,created_at) VALUES (?,'w',?)",
                    (resource, now),
                )
            conn.execute(insert, (first, *values))
        for change in (
            "id = 'other'",
            "task_id = 'other'",
            "resource_id = 'other'",
            "phase = 'INVALID'",
        ):
            with (
                self.subTest(change=change),
                self.assertRaises(sqlite3.IntegrityError),
                db.write() as conn,
            ):
                conn.execute(f"UPDATE attempts SET {change} WHERE id = ?", (first,))
        with db.write() as conn:
            conn.execute("UPDATE attempts SET phase='HOLD' WHERE id=?", (first,))
        with self.assertRaises(sqlite3.IntegrityError), db.write() as conn:
            conn.execute(insert, (second, *values))
        with db.write() as conn:
            conn.execute(
                "UPDATE attempts SET phase='RELEASED', released_at=? WHERE id=?",
                (utcnow(), first),
            )
        with self.assertRaises(sqlite3.IntegrityError), db.write() as conn:
            conn.execute(
                "UPDATE attempts SET phase='RESERVED', released_at=NULL WHERE id=?",
                (first,),
            )
        with db.write() as conn:
            conn.execute(insert, (second, *values))
