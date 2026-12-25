"""Interrupt the controller at named boundaries, keeping a real Docker executor."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from roplu.execution import attempts, recovery, runner, workload
from roplu.state.config import Config, IMAGE
from roplu.state.db import Database
from roplu.execution.docker import Docker
from roplu.workers.inventory import snapshot
from roplu.workers.registry import heartbeat, register


class LostReply(Docker):
    lost_after: str = "start"

    def start(self, container_id, payload, timeout_s):
        super().start(container_id, payload, timeout_s)
        if self.lost_after == "start":
            raise ConnectionError("lost worker reply")

    def remove(self, attempt_id, container_id):
        super().remove(attempt_id, container_id)
        if self.lost_after == "remove":
            raise ConnectionError("lost cleanup reply")


@unittest.skipUnless(os.environ.get("ROPLU_DOCKER") == "1", "set ROPLU_DOCKER=1")
class DockerRecovery(unittest.TestCase):
    def test_loss_after_execution(self):
        self.reproduce("start")

    def test_loss_after_removal(self):
        self.reproduce("remove")

    def reproduce(self, after):
        with TemporaryDirectory() as tmp:
            cfg = Config(Path(tmp).resolve() / "state")
            db = Database(cfg.home)
            register(db, "host", "worker", "slot")
            engine = LostReply()
            engine.lost_after = after
            old = runner.submit(db, engine, cfg, "old", "slot", workload.demo())
            self.assertEqual(old["phase"], "HOLD")
            key = old["id"]
            self.assertEqual(bool(old["terminal"]), after == "remove")
            db = Database(cfg.home)
            self.assertEqual(snapshot(db)["capacity"]["held"], 1)
            with self.assertRaises(ValueError):
                attempts.reserve(
                    db, "new", "slot", "a" * 40, IMAGE, cfg.limits(), engine.daemon_id
                )
            recovery.mark_lost(db, "worker")
            fresh = Docker()
            closed = recovery.reconcile(db, fresh, key)
            self.assertEqual(closed["phase"], "RELEASED")
            # The worker finished, so its line proves the result without a reply.
            self.assertEqual(closed["outcome"], "SUCCEEDED")
            self.assertIsNone(fresh.inspect(key, closed["container_id"]))
            self.assertEqual(recovery.reconcile(db, fresh, key), closed)
            heartbeat(db, "worker")
            new = attempts.reserve(
                db, "new", "slot", "a" * 40, IMAGE, cfg.limits(), engine.daemon_id
            )
            # Replaying the old evidence twice cannot release the new reservation.
            for _ in range(2):
                attempts.release(db, key, closed["cleanup"])
            self.assertEqual(snapshot(db)["resources"][0]["attempt_id"], new)
            self.assertEqual(attempts.fetch(db, new)["phase"], "RESERVED")
