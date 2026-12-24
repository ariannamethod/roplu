"""Close real SQLite attempts through the Docker backend after a lost engine.

Only the Docker CLI is simulated. The scripted engine answers like one that lost
track of a container in a crash, or that dropped the controller's connection.
"""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from roplu.execution import recovery, runner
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
        self.version = "24.0.3"
        self.online = True
        self.status: str | None = None
        self.code = 0
        self.attempt = ""
        self.asked: list[str] = []

    def __call__(self, *args: str, **kwargs) -> str:
        self.asked.append(" ".join(args[:2]))
        if not self.online:
            raise RuntimeError("Docker info failed or returned excessive metadata")
        if args[0] == "info":
            if args[-1] == "{{.ID}}":
                return "daemon"
            self.asked[-1] = "info version"
            return json.dumps(["daemon", self.version])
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
            return json.dumps(
                [CID, f"/roplu-{self.attempt}", self.attempt, IMAGE, self.status]
                + [self.code, self.status == "running", ""]
            )
        if action == "rm":
            self.status = None
            return ""
        raise AssertionError(args)

    def on_start(self) -> None:
        raise NotImplementedError


class UnwatchedExitTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.cfg = Config(root / "state")
        self.db = Database(self.cfg.home)
        register(self.db, "node", "worker", "slot")
        self.cli = ScriptedCli()
        self.enterContext(patch.object(LocalEngine, "command", side_effect=self.cli))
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

    def test_crash_that_an_affected_release_restores_as_zero(self) -> None:
        def crash() -> None:
            self.cli.online = False

        self.cli.on_start = crash
        held = self.submit()
        self.assertEqual((held["phase"], held["terminal"]), ("HOLD", None))
        # The engine comes back with the same identity. Its release writes 0.
        self.cli.online, self.cli.version = True, "24.0.2"
        self.cli.status, self.cli.code = "exited", 0
        self.cli.asked.clear()
        self.assert_closed(self.reconcile(held["id"]), "UNKNOWN", 0)
        # Recovery stays possible there. Only new work is refused.
        self.assertNotIn("info version", self.cli.asked)
        self.assertEqual(self.cli.asked.count("container rm"), 1)
        with self.assertRaisesRegex(RuntimeError, "24.0.3"):
            self.submit()

    def test_affected_release_that_took_over_unnoticed(self) -> None:
        # The engine was replaced and restarted between two calls of the controller.
        for version, outcome in (
            ("24.0.2", "UNKNOWN"),
            ("unrecognized", "UNKNOWN"),
            ("24.0.4", "SUCCEEDED"),
        ):
            with self.subTest(version=version):

                def take_over(version: str = version) -> None:
                    self.cli.version = version
                    self.cli.status, self.cli.code = "exited", 0

                self.cli.version = "24.0.3"
                self.cli.on_start = take_over
                self.assert_closed(self.submit(), outcome, 0)

    def test_lost_connection_is_not_a_timed_out_test(self) -> None:
        def lose_connection() -> None:
            self.cli.status = "running"

        self.cli.on_start = lose_connection
        held = self.submit()
        self.assertEqual((held["phase"], held["terminal"]), ("HOLD", None))
        # The worker then waits for input that never ends, until its own deadline.
        # Up to 0.3.2 it exited with 124 there, although no test had started.
        self.cli.status, self.cli.code = "exited", 124
        self.assert_closed(self.reconcile(held["id"]), "UNKNOWN", 124)

    def test_watched_end_keeps_the_workers_result(self) -> None:
        for code, outcome in ((0, "SUCCEEDED"), (1, "FAILED"), (124, "TIMEOUT")):
            with self.subTest(code=code):

                def finish(code: int = code) -> None:
                    self.cli.status, self.cli.code = "exited", code

                self.cli.on_start = finish
                self.assert_closed(self.submit(), outcome, code)
