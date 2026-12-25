"""Check the worker deadline even when the host gives the attach more time."""

import os
import unittest
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

from fake_engine import worker_line
from roplu.execution import workload
from roplu.execution.docker import Docker
from roplu.execution.local_engine import LocalEngine

QUOTAS = {"memory_mb": 128, "cpus": 0.5, "pids": 48}


class DeadlineTests(unittest.TestCase):
    def test_only_validated_values_enter_the_container(self) -> None:
        with (
            patch.dict(os.environ, {"ROPLU_TIMEOUT_S": "999", "ROPLU_ATTEMPT": "x"}),
            patch.object(LocalEngine, "__init__", return_value=None),
            patch.object(LocalEngine, "verify"),
            patch.object(LocalEngine, "command", return_value="c" * 64) as command,
        ):
            for limits, expected in (
                (QUOTAS, 30),
                (dict(QUOTAS, timeout_s=1), 1),
                (dict(QUOTAS, timeout_s=3600), 3600),
            ):
                with self.subTest(expected=expected):
                    key = uuid4().hex
                    Docker().create(key, limits)
                    args = command.call_args.args
                    env = [arg for arg in args if arg.startswith(("--env", "-e="))]
                    self.assertEqual(
                        env,
                        [
                            f"--env=ROPLU_TIMEOUT_S={expected}",
                            f"--env=ROPLU_ATTEMPT={key}",
                        ],
                    )

    def test_invalid_timeout_rejected_before_docker(self) -> None:
        with (
            patch.object(LocalEngine, "__init__", return_value=None),
            patch.object(LocalEngine, "command") as command,
        ):
            for value in (True, False, None, "1", 1.0, 0, -1, 3601):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    Docker().create(uuid4().hex, dict(QUOTAS, timeout_s=value))
            command.assert_not_called()


@unittest.skipUnless(os.environ.get("ROPLU_DOCKER") == "1", "set ROPLU_DOCKER=1")
class LiveWorkerDeadlineTests(unittest.TestCase):
    def test_slow_test_exits_before_host_timeout(self) -> None:
        # The test file must start before the deadline, on a busy host too.
        files = {"slow.test.cjs": "setTimeout(() => {}, 30000);"}
        self.check_deadline(workload.encode(files), 124, timeout_s=5)

    def test_open_stdin_exits_before_host_timeout(self) -> None:
        # No test ran, so the code must not look like a timed-out test.
        self.check_deadline(None, 2, timeout_s=1)

    def check_deadline(
        self, payload: bytes | None, code: int, *, timeout_s: int
    ) -> None:
        engine = Docker()
        engine.preflight()
        key = uuid4().hex
        cid = engine.create(key, dict(QUOTAS, timeout_s=timeout_s))
        self.addCleanup(self.cleanup_worker, engine, key, cid)
        started = monotonic()
        if payload is None:
            # --interactive at create keeps stdin open without an input attachment.
            state = engine.inspect(key, cid)
            self.assertTrue(state is not None and state["status"] == "created")
            engine.command(
                "container", "start", "--attach", cid, timeout=12, attach=True
            )
        else:
            engine.start(cid, payload, timeout_s=12)
        elapsed = monotonic() - started
        state = engine.inspect(key, cid)
        self.assertTrue(state is not None and state["status"] == "exited")
        self.assertEqual(state["exit_code"], code)
        # An input that never completed cannot be named, so there is no line.
        line = b"" if payload is None else worker_line(key, payload, code)
        self.assertEqual(engine.read_log(cid), line)
        self.assertGreaterEqual(elapsed, timeout_s)
        self.assertLess(elapsed, 12)

    def cleanup_worker(self, engine: Docker, key: str, cid: str) -> None:
        state = engine.inspect(key, cid)
        if state is not None and state["status"] == "running":
            engine.stop(key, cid)
        # remove independently verifies ownership and observed exit.
        engine.remove(key, cid)
        self.assertTrue(engine.inspect(key, cid) is None, f"container remains: {cid}")
        self.assertTrue(engine.inspect(key, None) is None, f"name remains for {key}")
