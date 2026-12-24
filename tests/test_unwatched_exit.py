"""Close real SQLite attempts through the Docker backend after a lost engine.

Only the Docker CLI is simulated. The scripted engine answers like one that lost
track of a container in a crash, or that dropped the controller's connection.
"""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fake_engine import worker_line
from roplu.execution import attempts, recovery, runner
from roplu.execution.docker import Docker
from roplu.execution.local_engine import LocalEngine
from roplu.execution.workload import demo
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.workers.registry import register

CID = "c" * 64


class ScriptedCli:
    """Hold one container in memory and answer the CLI calls of the backend."""

    def __init__(self) -> None:
        self.identity, self.version = "daemon", "24.0.3"
        self.online = True
        self.status: str | None = None
        self.code = 0
        self.attempt = ""
        self.driver = "json-file"
        # None stands for a request that the engine does not answer.
        self.log: bytes | None = b""
        self.asked: list[str] = []

    def __call__(self, *args: str, **kwargs) -> str:
        self.asked.append(" ".join(args[:2]))
        if not self.online:
            raise RuntimeError("Docker info failed or returned excessive metadata")
        if args[0] == "info":
            if args[-1] == "{{.ID}}":
                return self.identity
            self.asked[-1] = "info version"
            return json.dumps([self.identity, self.version])
        if args[0] == "image":
            return "linux/amd64"
        action = args[1]
        if action == "create":
            self.attempt = args[args.index("--restart=no") + 1].partition("roplu-")[2]
            self.status = "created"
            return CID
        if action == "start":
            self.on_start()
            return ""
        if action == "ls":
            return CID if self.status else ""
        if action == "inspect":
            if args[3] == "{{.HostConfig.LogConfig.Type}}":
                return self.driver
            return json.dumps(
                [CID, f"/roplu-{self.attempt}", self.attempt, IMAGE, self.status]
                + [self.code, self.status == "running", ""]
            )
        if action == "rm":
            self.status = None
            return ""
        raise AssertionError(args)

    def output(self, *args: str) -> bytes:
        if args != ("container", "logs", CID):
            raise AssertionError(args)
        if not self.online or self.log is None:
            raise RuntimeError("Docker container failed or returned excessive metadata")
        return self.log

    def on_start(self) -> None:
        raise NotImplementedError

    def finish(self, code: int, *, line: int | None) -> None:
        """End the container. The line, if any, can name another exit code."""
        self.status, self.code = "exited", code
        self.log = b"" if line is None else worker_line(self.attempt, demo(), line)


class UnwatchedExitTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.cfg = Config(root / "state")
        self.db = Database(self.cfg.home)
        register(self.db, "node", "worker", "slot")
        self.cli = ScriptedCli()
        self.enterContext(patch.object(LocalEngine, "command", side_effect=self.cli))
        self.enterContext(
            patch.object(LocalEngine, "output", side_effect=self.cli.output)
        )
        self.enterContext(
            patch("roplu.execution.local_engine.shutil.which", return_value="/docker")
        )
        self.enterContext(patch.object(Path, "is_socket", return_value=True))
        self.enterContext(
            patch.dict("os.environ", {"DOCKER_HOST": "unix:///local"}, clear=True)
        )
        self.engine = Docker()

    def submit(self) -> dict:
        return runner.submit(self.db, self.engine, self.cfg, "job", "slot", demo())

    def reconcile(self, attempt_id: str) -> dict:
        # A separate controller process recovers from the stored state only.
        return recovery.reconcile(Database(self.db.home), Docker(), attempt_id)

    def assert_closed(self, row: dict, outcome: str, code: int) -> None:
        self.assertEqual(
            (row["phase"], row["outcome"], row["exit_code"]),
            ("RELEASED", outcome, code),
        )
        self.assertIsNone(self.cli.status)

    def assert_held(self, row: dict) -> None:
        self.assertEqual((row["phase"], row["terminal"]), ("HOLD", None))
        self.assertIsNotNone(self.cli.status)

    def test_crash_that_an_affected_release_restores_as_zero(self) -> None:
        def crash() -> None:
            self.cli.online = False

        self.cli.on_start = crash
        for line, outcome in (
            (None, "UNKNOWN"),  # The crash came before the end of the test.
            (1, "UNKNOWN"),  # The test had failed.
            (0, "SUCCEEDED"),  # The test had passed.
        ):
            with self.subTest(line=line):
                self.cli.version = "24.0.3"
                held = self.submit()
                self.assert_held(held)
                # The engine comes back with the same identity. Its release writes 0.
                self.cli.online, self.cli.version = True, "24.0.2"
                self.cli.finish(0, line=line)
                self.cli.asked.clear()
                self.assert_closed(self.reconcile(held["id"]), outcome, 0)
                # Recovery stays possible there. Only new work is refused.
                self.assertNotIn("info version", self.cli.asked)
                self.assertEqual(self.cli.asked.count("container rm"), 1)
                with self.assertRaisesRegex(RuntimeError, "24.0.3"):
                    self.submit()

    def test_affected_release_that_took_over_unnoticed(self) -> None:
        # The engine was replaced and restarted between two calls of the controller.
        for line, outcome in ((None, "UNKNOWN"), (1, "UNKNOWN"), (0, "SUCCEEDED")):
            with self.subTest(line=line):

                def take_over(line: int | None = line) -> None:
                    self.cli.version = "24.0.2"
                    self.cli.finish(0, line=line)

                self.cli.version = "24.0.3"
                self.cli.on_start = take_over
                self.assert_closed(self.submit(), outcome, 0)

    def test_cancellation_does_not_hide_a_replaced_engine(self) -> None:
        def replace_engine(*args: str) -> bytes:
            attempts.cancel(self.db, self.cli.attempt)
            self.cli.identity = "replacement"
            raise RuntimeError

        self.cli.on_start = lambda: self.cli.finish(0, line=0)
        with patch.object(LocalEngine, "output", side_effect=replace_engine):
            held = self.submit()
        self.assert_held(held)
        self.assertTrue(held["cancel_requested"])
        self.assertNotIn("container rm", self.cli.asked)
        self.cli.identity = "daemon"
        self.assert_closed(self.reconcile(held["id"]), "CANCELLED", 0)

    def test_lost_connection_is_not_a_timed_out_test(self) -> None:
        def lose_connection() -> None:
            self.cli.status = "running"

        self.cli.on_start = lose_connection
        for code, driver in (
            (2, "json-file"),
            # Up to 0.3.2 the worker exited with 124 there, although no test had
            # started, and its container had no log.
            (124, "none"),
        ):
            with self.subTest(code=code):
                held = self.submit()
                self.assert_held(held)
                # The worker then waits for input that never ends, until its own
                # deadline.
                self.cli.finish(code, line=None)
                self.cli.driver = driver
                self.cli.log = None if driver == "none" else b""
                self.assert_closed(self.reconcile(held["id"]), "UNKNOWN", code)

    def test_result_waits_for_a_log_that_the_engine_does_not_show(self) -> None:
        def finish_unread() -> None:
            self.cli.finish(1, line=1)
            self.cli.log = None

        self.cli.on_start = finish_unread
        held = self.submit()
        self.assert_held(held)
        self.assert_held(self.reconcile(held["id"]))
        self.cli.finish(1, line=1)
        self.assert_closed(self.reconcile(held["id"]), "FAILED", 1)

    def test_watched_end_keeps_the_workers_result(self) -> None:
        for code, outcome in (
            (0, "SUCCEEDED"),
            (1, "FAILED"),
            (2, "FAILED"),
            (124, "TIMEOUT"),
        ):
            with self.subTest(code=code):

                def finish(code: int = code) -> None:
                    self.cli.finish(code, line=code)

                self.cli.on_start = finish
                self.assert_closed(self.submit(), outcome, code)
