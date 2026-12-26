"""Exercise offline image identity and never-started recovery on a local engine."""

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from roplu.execution import attempts, recovery
from roplu.evidence import records
from roplu.state.config import Config, IMAGE
from roplu.state.db import Database
from roplu.execution.docker import AMD64_CONFIG, Docker
from roplu.execution.local_engine import LocalEngine
from roplu.execution.preflight import PreflightError
from roplu.workers.registry import register


class OfflineImage(unittest.TestCase):
    def setUp(self):
        self.cmd = self.enterContext(
            patch.object(LocalEngine, "command", return_value="daemon")
        )
        self.enterContext(
            patch("roplu.execution.local_engine.shutil.which", return_value="/docker")
        )
        self.enterContext(patch.object(Path, "is_socket", return_value=True))
        self.enterContext(
            patch.dict(os.environ, {"DOCKER_HOST": "unix:///local"}, clear=True)
        )
        self.engine = Docker()

    def test_cache_uses_only_exact_platform_config(self):
        self.cmd.side_effect = [
            '["daemon","29.10.1"]',
            RuntimeError(),
            "linux/amd64 " + AMD64_CONFIG,
            "daemon",
        ]
        self.assertEqual(self.engine.preflight(), "linux/amd64")
        self.cmd.side_effect = ["daemon", "a" * 64, "daemon"]
        self.engine.create("b" * 32, Config(Path("/state")).limits())
        self.assertEqual(self.cmd.call_args_list[-2].args[-3], AMD64_CONFIG)
        record = [
            "a" * 64,
            "/roplu-" + "b" * 32,
            "b" * 32,
            AMD64_CONFIG,
            "created",
            0,
            False,
            "",
        ]
        self.cmd.side_effect = [
            "daemon",
            "a" * 64,
            "daemon",
            json.dumps(record),
            "daemon",
        ]
        self.assertEqual(self.engine.inspect("b" * 32, "a" * 64)["status"], "created")

    def test_no_platform_or_tag_substitution(self):
        for result in [
            "linux/arm64 " + AMD64_CONFIG,
            "linux/amd64 node:22",
            "linux/amd64 sha256:" + "f" * 64,
            RuntimeError(),
        ]:
            with self.subTest(result=result):
                self.cmd.side_effect = [
                    '["daemon","29.10.1"]',
                    RuntimeError(),
                    result,
                ]
                with self.assertRaises(PreflightError) as caught:
                    self.engine.preflight()
                self.assertEqual(caught.exception.code, "worker_image_unverified")

    def test_started_timestamp_refuses_removal(self):
        with patch.object(
            self.engine, "inspect", return_value={"status": "created", "exit_code": 0}
        ):
            self.cmd.side_effect = ["created 2026-06-01T00:00:00Z", "daemon"]
            with self.assertRaises(RuntimeError):
                self.engine.discard_created("a" * 32, "b" * 64)
        self.assertFalse(any("rm" in c.args for c in self.cmd.call_args_list))


@unittest.skipUnless(os.environ.get("ROPLU_DOCKER") == "1", "set ROPLU_DOCKER=1")
class LiveWithdrawal(unittest.TestCase):
    def test_lost_create_response_never_started(self):
        with TemporaryDirectory() as tmp:
            cfg = Config(Path(tmp).resolve() / "state")
            db = Database(cfg.home)
            register(db, "node", "worker", "slot")
            engine = Docker()
            engine.preflight()
            key = attempts.reserve(
                db,
                "job",
                "slot",
                "sha256:" + "c" * 64,
                IMAGE,
                cfg.limits(),
                engine.daemon_id,
            )
            attempts.starting(db, key)
            cid = engine.create(key, cfg.limits())
            try:
                attempts.hold(db, key, "dispatch unconfirmed")
                row = recovery.withdraw(Database(cfg.home), key, Docker)
                self.assertEqual(row["phase"], "RELEASED")
                self.assertEqual(row["terminal"]["non_execution"], "NEVER_STARTED")
                self.assertEqual(row["container_id"], cid)
                self.assertIsNone(row["exit_code"])
                self.assertTrue(records.verify_record(records.attempt_record(db, key)))
                self.assertIsNone(Docker().inspect(key, cid))
            finally:
                if engine.inspect(key, cid) is not None:
                    engine.discard_created(key, cid)
