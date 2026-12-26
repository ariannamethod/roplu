"""Exercise default operator workflows in a synthetic home without Docker."""

import io
import json
import stat
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from fake_engine import FakeEngine
from roplu import cli
from roplu.execution import runner
from roplu.execution.reservations import reserve
from roplu.execution.workload import demo
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.state.maintenance import set_drain


class OperatorDefaults(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict("os.environ", HOME=str(self.root), clear=True))
        self.home = self.root / ".local/share/roplu"
        self.engine = FakeEngine()
        self.docker = self.enterContext(
            patch.object(cli, "Docker", return_value=self.engine)
        )

    def command(self, *args: str, code: int = 0) -> Any:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = cli.main(["--json", *args])
        self.assertEqual(result, code, err.getvalue())
        output, unused = (err, out) if code else (out, err)
        self.assertEqual(unused.getvalue(), "")
        self.assertNotIn(str(self.root), output.getvalue())
        return json.loads(output.getvalue())

    def test_first_status_creates_private_state(self) -> None:
        self.assertFalse(self.home.exists())
        self.assertEqual(self.command("status")["counts"]["active"], 0)
        self.assertEqual(stat.S_IMODE(self.home.stat().st_mode), 0o700)
        self.docker.assert_not_called()

    def test_demo_respects_persistent_global_drain(self) -> None:
        set_drain(Database(self.home), True)
        self.assertIn("error", self.command("demo", code=2))
        self.assertEqual(self.engine.calls, [])
        status = self.command("status")
        self.assertTrue(status["drain"])
        self.assertEqual(status["counts"]["attempts"], 0)
        self.assertEqual(status["resources"], [])

    def test_demo_waits_for_preflight_before_registering(self) -> None:
        with patch.object(
            self.engine, "preflight", create=True, side_effect=RuntimeError
        ):
            self.command("demo", code=3)
        status = self.command("status")
        self.assertEqual(status["workers"], [])
        self.assertEqual(status["resources"], [])
        self.assertEqual(status["attempts"], [])

    def test_demo_cannot_restore_a_lost_worker(self) -> None:
        for slot in ("slot-1", "slot-2"):
            self.command("register", "local", "worker-1", slot)
        self.command("lost", "worker-1")
        before = self.command("workers")
        with patch.object(cli, "Docker", side_effect=RuntimeError):
            self.command("demo", code=3)
        self.assertEqual(self.command("workers"), before)
        self.assertEqual(self.command("advice", "--summary")["eligible"], 0)

        # A working engine alone cannot confirm worker recovery.
        self.command("demo", code=2)
        self.assertEqual(self.command("workers"), before)
        self.assertEqual(self.command("attempts"), [])
        self.assertEqual(self.engine.calls, [])
        self.command("heartbeat", "worker-1")
        self.assertEqual(self.command("demo")["outcome"], "SUCCEEDED")
        self.assertEqual(self.command("advice", "--summary")["eligible"], 2)

    def test_demo_cannot_add_a_slot_to_a_stale_worker(self) -> None:
        with patch(
            "roplu.workers.registry.utcnow", return_value="2000-01-01T00:00:00Z"
        ):
            self.command("register", "local", "worker-1", "slot-2")
        before = self.command("status")
        self.assertEqual(before["workers"][0]["effective_health"], "STALE")
        self.command("demo", code=2)
        after = self.command("status")
        self.assertEqual(after["workers"], before["workers"])
        self.assertEqual(after["resources"], before["resources"])
        self.assertEqual(after["attempts"], [])

    def test_run_passes_only_top_level_sources_and_returns_metadata(self) -> None:
        source = self.root / "sample"
        nested = source / "nested"
        nested.mkdir(parents=True)
        files = {
            "a.test.cjs": "require('./helper.cjs')",
            "helper.cjs": "// sample-marker",
        }
        for name, body in files.items():
            (source / name).write_text(body, encoding="utf-8")
        (nested / "other.test.cjs").write_text("// unrelated", encoding="utf-8")
        (source / "package.json").write_text("{}", encoding="utf-8")
        self.command("register", "node", "worker", "slot")
        with patch.object(self.engine, "start", wraps=self.engine.start) as start:
            row = self.command("run", "slot", str(source))
        start.assert_called_once()
        self.assertEqual(json.loads(start.call_args.args[1]), files)
        artifact = self.command("artifact", row["id"])
        self.assertEqual(artifact["input_revision"], row["input_revision"])
        self.assertNotIn("sample-marker", json.dumps([row, artifact]))

    def test_older_pid_limit_stops_new_work_but_not_recovery(self) -> None:
        config = self.root / "older.toml"
        config.write_text("[roplu]\npids = 19\n", encoding="utf-8")
        older = ("--config", str(config))
        for slot in ("slot-1", "slot-2"):
            self.command("register", "local", "worker-1", slot)
        db, cfg = Database(self.home), Config(self.home)
        with patch.object(self.engine, "remove"):
            held = runner.submit(db, self.engine, cfg, "job", "slot-1", demo())["id"]
        unsent = reserve(db, "other", "slot-2", "a" * 40, IMAGE, cfg.limits(), held[:8])
        for command in ("validate", "demo"):
            error = self.command(*older, command, code=2)["error"]
            self.assertIn("pids must be from 20 to 1024", error)
        self.assertEqual(self.command(*older, "status")["counts"]["attempts"], 2)
        self.assertEqual(len(self.command(*older, "pending")), 2)
        self.assertEqual(
            self.command(*older, "attempt", held)["attempt"]["phase"], "HOLD"
        )
        for command, key in (("reconcile", held), ("withdraw", unsent)):
            self.command(*older, command, key)
            self.assertEqual(
                self.command("attempt", key)["attempt"]["phase"], "RELEASED"
            )

    def test_read_only_history_needs_no_engine(self) -> None:
        key = self.command("demo")["id"]
        self.docker.reset_mock()
        self.docker.side_effect = AssertionError("unexpected Docker access")
        self.assertEqual(self.command("attempt", key)["attempt"]["id"], key)
        self.assertEqual(self.command("artifact", key)["attempt_id"], key)
        self.assertEqual(self.command("events")[0]["attempt_id"], key)
        self.assertEqual(self.command("pending"), [])
        self.docker.assert_not_called()
