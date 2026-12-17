"""Exercise telemetry against synthetic SQLite lifecycle observations."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from roplu.execution import attempts
from roplu.api import metrics
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.workers.registry import register


class MetricsTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Database(Path(folder.name).resolve())

    def reserve(self, slot: str) -> str:
        register(self.db, "node", "private-worker", slot)
        return attempts.reserve(
            self.db,
            f"task-{slot}",
            slot,
            "a" * 40,
            IMAGE,
            Config(self.db.home).limits(),
            "private-daemon",
        )

    def test_fixed_dimensions_and_read_only_health(self) -> None:
        empty = metrics.render(self.db)
        self.assertTrue(empty.endswith("\n"))
        key = self.reserve("first")
        attempts.hold(self.db, key, "private-reason")
        self.reserve("second")
        register(self.db, "node", "private-worker", "third")
        with self.db.write() as conn:
            conn.execute("UPDATE workers SET heartbeat_at='2000-01-01T00:00:00Z'")
        output = metrics.render(self.db)
        self.assertNotIn(key, output)
        self.assertNotIn("private", output)
        self.assertEqual(
            [line.rsplit(" ", 1)[0] for line in empty.splitlines()],
            [line.rsplit(" ", 1)[0] for line in output.splitlines()],
        )
        for line in (
            'roplu_workers{health="STALE"} 1',
            'roplu_slots{state="FREE"} 1',
            'roplu_slots{state="LEASED"} 1',
            'roplu_slots{state="HOLD"} 1',
            'roplu_attempts{phase="RESERVED"} 1',
            'roplu_attempts{phase="HOLD"} 1',
            "roplu_committed_cpus 1.0",
            "roplu_committed_memory_bytes 268435456",
        ):
            self.assertIn(line, output.splitlines())
        with self.db.read() as conn:
            self.assertEqual(
                conn.execute("SELECT health FROM workers").fetchone()[0], "OK"
            )

    def test_every_metric_family_has_one_help_text_before_type(self) -> None:
        lines = metrics.render(self.db).splitlines()
        types = [line for line in lines if line.startswith("# TYPE ")]
        help_rows = [line for line in lines if line.startswith("# HELP ")]
        self.assertEqual(len(types), 6)
        self.assertEqual(len(help_rows), len(types))
        for row, help_row in zip(types, help_rows, strict=True):
            name = row.split()[2]
            self.assertTrue(help_row.startswith(f"# HELP {name} "))
            self.assertGreater(len(help_row.split()), 3)
            self.assertLess(lines.index(help_row), lines.index(row))

    def test_outcome_remains_after_commitment_ends(self) -> None:
        key = self.reserve("first")
        identity = {
            "attempt_id": key,
            "container_id": "b" * 64,
            "daemon_id": "private-daemon",
        }
        attempts.starting(self.db, key)
        attempts.bind(self.db, key, identity["container_id"])
        attempts.running(self.db, key)
        attempts.stage(
            self.db,
            key,
            identity | {"exit_code": 0, "outcome": "SUCCEEDED"},
            b"private-log",
        )
        attempts.release(self.db, key, identity | {"absent": True})
        output = metrics.render(self.db)
        self.assertIn('roplu_outcomes{outcome="SUCCEEDED"} 1', output)
        self.assertIn("roplu_committed_memory_bytes 0\n", output)
        page = metrics.events(self.db)
        self.assertEqual(page[-2]["detail"]["exit_code"], 0)
        self.assertNotIn("private", json.dumps(page))

    def test_cursor_and_sensitive_fields(self) -> None:
        key = self.reserve("first")
        attempts.starting(self.db, key)
        attempts.hold(self.db, key, "private-reason")
        page = metrics.events(self.db, limit=2)
        self.assertEqual([event["seq"] for event in page], [1, 2])
        self.assertEqual(page[0]["attempt_id"], key)
        tail = metrics.events(self.db, after=page[-1]["seq"])
        self.assertEqual(len(tail), 1)
        self.assertEqual(tail[0]["detail"], {"from": "STARTING", "phase": "HOLD"})
        self.assertNotIn("private", json.dumps(tail))
        self.assertEqual(metrics.events(self.db, after=tail[0]["seq"]), [])

    def test_bounds(self) -> None:
        for cursor in (-1, 2**63, True):
            with self.assertRaises(ValueError):
                metrics.events(self.db, after=cursor)
        for limit in (0, -1, 101, True):
            with self.assertRaises(ValueError):
                metrics.events(self.db, limit=limit)
        key = self.reserve("first")
        attempts.hold(self.db, key, "a" * 9000)
        self.assertEqual(metrics.events(self.db)[-1]["detail"], {})
