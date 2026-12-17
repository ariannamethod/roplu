"""Exercise artifact integrity and exclusive publication with local SQLite."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from roplu.evidence import artifacts
from roplu.execution import attempts
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.workers.registry import register

BODY = b"\x00result\xff\r\n"
DIGEST = "sha256:" + sha256(BODY).hexdigest()


class ExportTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.dest = root / "result.bin"
        self.db = Database(root / "state")
        register(self.db, "node", "worker", "slot")
        self.key = attempts.reserve(
            self.db,
            "task",
            "slot",
            "a" * 40,
            IMAGE,
            Config(self.db.home).limits(),
            "local",
        )
        attempts.starting(self.db, self.key)
        attempts.bind(self.db, self.key, "b" * 64)
        attempts.running(self.db, self.key)
        terminal = {
            "attempt_id": self.key,
            "daemon_id": "local",
            "container_id": "b" * 64,
            "exit_code": 0,
            "outcome": "SUCCEEDED",
        }
        attempts.stage(self.db, self.key, terminal, BODY)

    def info(self) -> dict | None:
        with self.db.read() as conn:
            attempt = dict(conn.execute("SELECT * FROM attempts").fetchone())
            return artifacts.metadata(conn, attempt)

    def test_exact_bytes(self) -> None:
        self.assertEqual(
            self.info(), {"digest": DIGEST, "size": len(BODY), "verified": True}
        )
        self.assertEqual(artifacts.read_bytes(self.db, self.key), BODY)
        artifacts.export(self.db, self.key, self.dest)
        self.assertEqual(self.dest.read_bytes(), BODY)
        self.assertEqual(self.dest.stat().st_mode & 0o077, 0)

    def test_missing(self) -> None:
        with self.db.write() as conn:
            conn.execute("DELETE FROM artifacts")
        self.assertIsNone(self.info())
        for key in (self.key, "unknown"):
            with self.assertRaises(KeyError):
                artifacts.export(self.db, key, self.dest)
        self.assertFalse(self.dest.exists())

    def test_bad_body_or_digest(self) -> None:
        for value in (b"changed", b"", "text", 42):
            with self.subTest(value=value):
                with self.db.write() as conn:
                    conn.execute("UPDATE artifacts SET body = ?", (value,))
                self.assertFalse(self.info()["verified"])
                with self.assertRaises(ValueError):
                    artifacts.export(self.db, self.key, self.dest)
                self.assertFalse(self.dest.exists())
        with self.db.write() as conn:
            conn.execute("UPDATE artifacts SET body = ?, digest = 'wrong'", (BODY,))
        self.assertFalse(self.info()["verified"])
        with self.assertRaises(ValueError):
            artifacts.read_bytes(self.db, self.key)

    def test_rehashed_substitution_conflicts_with_attempt(self) -> None:
        other = b"replacement"
        with self.db.write() as conn:
            conn.execute(
                "UPDATE artifacts SET body = ?, digest = ?",
                (other, "sha256:" + sha256(other).hexdigest()),
            )
        self.assertFalse(self.info()["verified"])
        with self.assertRaises(ValueError):
            artifacts.export(self.db, self.key, self.dest)
        self.assertFalse(self.dest.exists())

    def test_refuse_existing_file_and_dangling_link(self) -> None:
        self.dest.write_bytes(b"keep")
        link = self.dest.with_suffix(".link")
        target = self.dest.with_suffix(".missing")
        link.symlink_to(target)
        before = set(self.dest.parent.iterdir())
        for path in (self.dest, link):
            with self.assertRaises(FileExistsError):
                artifacts.export(self.db, self.key, path)
        self.assertEqual(self.dest.read_bytes(), b"keep")
        self.assertTrue(link.is_symlink())
        self.assertFalse(target.exists())
        self.assertEqual(set(self.dest.parent.iterdir()), before)

    def test_competing_exports_publish_once(self) -> None:
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [
                pool.submit(artifacts.export, self.db, self.key, self.dest)
                for _ in range(2)
            ]
        self.assertCountEqual(
            [type(job.exception()) for job in jobs], [type(None), FileExistsError]
        )
        self.assertEqual(self.dest.read_bytes(), BODY)
