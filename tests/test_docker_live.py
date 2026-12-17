"""Opt in with ROPLU_DOCKER=1 on a local engine with the pinned image cached."""

import json
import os
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from roplu.execution import attempts, runner, workload
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.workers.inventory import snapshot
from roplu.execution.local_engine import LocalEngine
from roplu.workers.registry import register


@unittest.skipUnless(os.environ.get("ROPLU_DOCKER") == "1", "set ROPLU_DOCKER=1")
class LiveDockerTests(unittest.TestCase):
    def test_demo(self) -> None:
        self.check_run(workload.demo(), "SUCCEEDED")

    def test_failing_assertion(self) -> None:
        payload = workload.encode(
            {"fail.test.cjs": "require('node:assert/strict').equal(1, 2);"}
        )
        self.check_run(payload, "FAILED")

    def test_timeout(self) -> None:
        payload = workload.encode({"slow.test.cjs": "setTimeout(() => {}, 30000);"})
        self.check_run(payload, "TIMEOUT", timeout_s=2)

    def check_run(self, payload: bytes, outcome: str, timeout_s: int = 30) -> None:
        from roplu.execution.docker import Docker

        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        cfg = Config(Path(folder.name).resolve() / "state", timeout_s=timeout_s)
        db = Database(cfg.home)
        engine = Docker()
        register(db, "node", "worker", "slot")
        submitted = runner.submit(db, engine, cfg, "task", "slot", payload)
        key = submitted["id"]
        row = attempts.fetch(Database(cfg.home), key)
        cid = row["container_id"]

        # Use a fresh CLI transport, independent of Docker.inspect and its filters.
        observer = LocalEngine()
        self.assertTrue(observer.daemon_id == engine.daemon_id == row["daemon_id"])
        self.assertRegex(key, r"^[a-f0-9]{32}$")
        filters = [f"name=^/roplu-{key}$"]
        if cid is not None:
            self.assertRegex(cid, r"^[a-f0-9]{64}$")
            filters.append(f"id={cid}")
        for selector in filters:
            remaining = observer.command(
                "container",
                "ls",
                "-a",
                "--no-trunc",
                "--filter",
                selector,
                "--format",
                "{{.ID}}",
            )
            self.assertEqual(remaining, "", f"container remains for attempt {key}")
        observer.verify()

        self.assertEqual(row["phase"], "RELEASED", row["reason"])
        self.assertIsNotNone(cid)
        self.assertIsNotNone(row["released_at"])
        self.assertEqual(snapshot(db)["capacity"]["free"], 1)
        self.assertEqual(row["outcome"], outcome)
        code = row["exit_code"]
        self.assertIs(type(code), int)
        if outcome == "SUCCEEDED":
            self.assertEqual(code, 0)
        elif outcome == "FAILED":
            self.assertEqual(code, 1)
        else:
            # The engine can terminate the worker with different signals.
            self.assertIn(code, range(1, 256))

        identity = {
            "daemon_id": engine.daemon_id,
            "attempt_id": key,
            "container_id": cid,
        }
        terminal = {**identity, "exit_code": code, "outcome": outcome}
        self.assertTrue(
            row["terminal"] == terminal, "terminal identity or result changed"
        )
        self.assertTrue(
            row["cleanup"] == {**identity, "absent": True}, "invalid cleanup"
        )
        expected = {
            **terminal,
            "task_id": "task",
            "image": IMAGE,
            "input_revision": workload.revision(payload),
        }
        with db.read() as conn:
            artifact = conn.execute(
                "SELECT digest, body FROM artifacts WHERE attempt_id = ?", (key,)
            ).fetchone()
        self.assertIsNotNone(artifact)
        self.assertTrue(json.loads(artifact["body"]) == expected, "artifact mismatch")
        digest = "sha256:" + sha256(artifact["body"]).hexdigest()
        self.assertEqual(artifact["digest"], digest)
        self.assertEqual(row["artifact_digest"], digest)
