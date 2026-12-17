"""Cancel a real Docker worker while the submitting controller is attached."""

import json
import os
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from roplu.evidence import artifacts
from roplu.execution import attempts, recovery, runner, workload
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.execution.docker import Docker
from roplu.workers.inventory import snapshot
from roplu.workers.registry import register


@unittest.skipUnless(os.environ.get("ROPLU_DOCKER") == "1", "set ROPLU_DOCKER=1")
class LiveCancellation(unittest.TestCase):
    def wait_running(
        self, db: Database, peer: Docker, owner: Future, deadline: float
    ) -> tuple[str, str]:
        # The ledger enters RUNNING before the attached Docker command starts.
        while monotonic() < deadline:
            if owner.done():
                self.fail(f"submit ended early in {owner.result()['phase']}")
            slot = snapshot(db)["resources"][0]
            key = slot["attempt_id"]
            attempt = attempts.fetch(db, key) if key else None
            if attempt and attempt["phase"] == "RUNNING":
                cid = attempt["container_id"]
                state = peer.inspect(key, cid)
                if state is not None and state["status"] == "running":
                    self.assertEqual(slot["state"], "LEASED")
                    return key, cid
            sleep(0.05)
        self.fail("no running container observed before cancellation deadline")

    def test_cancel_while_attached(self) -> None:
        tmp = self.enterContext(TemporaryDirectory())
        cfg = Config(Path(tmp).resolve() / "state", timeout_s=30)
        db = Database(cfg.home)
        register(db, "node", "worker", "slot")
        controller = Database(cfg.home)
        engine, peer = Docker(), Docker()
        self.assertTrue(engine.daemon_id == peer.daemon_id)
        payload = workload.encode({"slow.test.cjs": "setTimeout(() => {}, 60000);"})

        # A request alone can yield CANCELLED even after a timeout. Require
        # the attach to return well before either timeout or natural completion.
        with ThreadPoolExecutor(max_workers=1) as pool:
            deadline = monotonic() + 15
            owner = pool.submit(runner.submit, db, engine, cfg, "slow", "slot", payload)
            key, cid = self.wait_running(controller, peer, owner, deadline)
            self.assertFalse(owner.done())
            request = recovery.cancel(controller, peer, key)
            self.assertTrue(request["cancel_requested"])
            result = owner.result(timeout=max(0, deadline - monotonic()))
            self.assertLess(monotonic(), deadline)

        self.assertTrue(peer.inspect(key, cid) is None, f"container remains: {cid}")
        self.assertTrue(peer.inspect(key, None) is None, f"name remains for {key}")
        reopened = Database(cfg.home)
        row = attempts.fetch(reopened, key)
        self.assertTrue(row == result, "durable attempt differs from submit result")
        self.assertEqual((row["phase"], row["outcome"]), ("RELEASED", "CANCELLED"))
        self.assertIsNotNone(row["released_at"])
        self.assertEqual(snapshot(reopened)["capacity"]["free"], 1)
        self.assertIn(row["exit_code"], range(1, 256))
        identity = {"attempt_id": key, "container_id": cid, "daemon_id": peer.daemon_id}
        terminal = {**identity, "exit_code": row["exit_code"], "outcome": "CANCELLED"}
        self.assertTrue(row["terminal"] == terminal, "invalid terminal receipt")
        self.assertTrue(
            row["cleanup"] == {**identity, "absent": True}, "invalid cleanup"
        )
        body = artifacts.read_bytes(reopened, key)
        expected = {
            **terminal,
            "task_id": "slow",
            "input_revision": workload.revision(payload),
            "image": IMAGE,
        }
        self.assertTrue(json.loads(body) == expected, "artifact mismatch")
        self.assertEqual(row["artifact_digest"], "sha256:" + sha256(body).hexdigest())
