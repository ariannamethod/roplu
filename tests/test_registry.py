"""Local worker admission, health, drain and inventory contracts."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from uuid import uuid4

from roplu.state.config import IMAGE
from roplu.state.db import Database, utcnow
from roplu.workers.inventory import read_inventory, snapshot
from roplu.workers.registry import drain, heartbeat, register


class RegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Database(Path(folder.name).resolve() / "state")

    def test_concurrent_registration_creates_one_binding(self) -> None:
        barrier = Barrier(6, timeout=10)

        def admit() -> None:
            barrier.wait()
            register(self.db, "node", "worker", "slot")

        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(admit) for _ in range(6)]
            for future in futures:
                future.result()

        inventory = snapshot(self.db)
        (node,) = inventory["nodes"]
        (worker,) = inventory["workers"]
        (slot,) = inventory["resources"]
        self.assertEqual(node["id"], "node")
        self.assertEqual(worker["node_id"], node["id"])
        self.assertEqual(worker["id"], "worker")
        self.assertEqual(worker["backend"], "docker")
        self.assertEqual(worker["capabilities"], ["node-test"])
        self.assertEqual(worker["health"], "OK")
        self.assertIsNotNone(worker["heartbeat_at"])
        self.assertEqual(slot["worker_id"], worker["id"])
        self.assertEqual(slot["id"], "slot")
        self.assertEqual(slot["state"], "FREE")
        self.assertIsNone(slot["attempt_id"])

    def test_rebinding_rolls_back_even_new_parents(self) -> None:
        register(self.db, "node", "worker", "slot")
        before = snapshot(self.db)
        for args in (("other", "worker", "new"), ("other", "new", "slot")):
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    register(self.db, *args)
                self.assertEqual(snapshot(self.db), before)

    def test_invalid_identifiers_leave_registry_empty(self) -> None:
        before = snapshot(self.db)
        for index in range(3):
            for invalid in ("", ".hidden", "a/b", "a\n", "a" * 65):
                args = ["node", "worker", "slot"]
                args[index] = invalid
                with self.subTest(args=args):
                    with self.assertRaises(ValueError):
                        register(self.db, *args)
                    self.assertEqual(snapshot(self.db), before)

    def test_health_updates_survive_reopening(self) -> None:
        register(self.db, "node", "worker", "slot")
        for health in ("UNKNOWN", "UNHEALTHY", "OK"):
            with self.subTest(health=health):
                heartbeat(self.db, "worker", health)
                (worker,) = snapshot(Database(self.db.home))["workers"]
                self.assertEqual(worker["health"], health)
                self.assertIsNotNone(worker["heartbeat_at"])
                if health == "UNHEALTHY":
                    self.assertIsNotNone(worker["unhealthy_since"])
                elif health == "OK":
                    self.assertIsNone(worker["unhealthy_since"])

    def test_repeated_drain_survives_heartbeat_and_registration(self) -> None:
        register(self.db, "node", "worker", "slot")
        for enabled in (True, True, False, False):
            with self.subTest(enabled=enabled):
                drain(self.db, "worker", enabled)
                heartbeat(self.db, "worker")
                register(self.db, "node", "worker", "slot")
                (worker,) = snapshot(Database(self.db.home))["workers"]
                self.assertEqual(worker["draining"], int(enabled))

    def test_inventory_counts_only_current_attempts_in_same_transaction(self) -> None:
        for slot in ("first", "second", "third"):
            register(self.db, "node", "worker", slot)
        first, second = uuid4().hex, uuid4().hex
        now = utcnow()
        with self.db.write() as conn:
            for attempt, slot, phase in (
                (uuid4().hex, "first", "RELEASED"),
                (first, "first", "RESERVED"),
                (second, "second", "HOLD"),
            ):
                conn.execute(
                    """INSERT INTO attempts
                       (id, task_id, resource_id, phase, created_at, updated_at,
                        input_revision, image, limits, daemon_id, released_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{"cpus":0.5,"memory_mb":128}', 'daemon', ?)""",
                    (
                        attempt,
                        attempt,
                        slot,
                        phase,
                        now,
                        now,
                        "a" * 40,
                        IMAGE,
                        now if phase == "RELEASED" else None,
                    ),
                )
            inventory = read_inventory(conn)
        self.assertEqual(snapshot(self.db), inventory)
        self.assertEqual(inventory["workers"][0]["active_cpus"], 1.0)
        self.assertEqual(inventory["workers"][0]["active_memory_mb"], 256)
        self.assertEqual(
            inventory["capacity"], {"total": 3, "free": 1, "leased": 1, "held": 1}
        )
        self.assertCountEqual(
            [(r["id"], r["state"], r["attempt_id"]) for r in inventory["resources"]],
            [
                ("first", "LEASED", first),
                ("second", "HOLD", second),
                ("third", "FREE", None),
            ],
        )
