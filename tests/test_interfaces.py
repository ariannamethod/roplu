"""Cross-check the CLI and local Python client against one temporary state."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from typing import Any
from unittest.mock import patch

from fake_engine import FakeEngine
from roplu import __version__, cli
from roplu.evidence import artifacts, records
from roplu.api import metrics
from roplu.execution import workload
from roplu.api.client import Client
from roplu.state.db import Database
from roplu.api.server import make_server


class InterfaceTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = self.enterContext(TemporaryDirectory())
        self.root = Path(directory).resolve()
        self.home = self.root / "state"
        self.engine = FakeEngine()
        self.docker = self.enterContext(
            patch.object(cli, "Docker", return_value=self.engine)
        )

    def command(self, *args: str, code: int = 0) -> Any:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = cli.main(["--home", str(self.home), "--json", *args])
        self.assertEqual(result, code, err.getvalue())
        if code == 2:
            self.assertTrue(err.getvalue().strip())
            self.assertEqual(out.getvalue(), "")
            return None
        self.assertNotIn(str(self.root), out.getvalue())
        return json.loads(out.getvalue())

    def test_validate_and_version_need_no_state(self) -> None:
        self.assertEqual(self.command("version"), {"version": __version__})
        self.assertEqual(self.command("validate"), {"valid": True})
        config = self.root / "invalid.toml"
        config.write_text("[roplu]\ntimeout_s = 0\n", encoding="utf-8")
        self.command("--config", str(config), "validate", code=2)
        self.assertFalse(self.home.exists())
        self.docker.assert_not_called()

    def test_inventory_and_drain_survive_separate_commands(self) -> None:
        self.command("register", "node", "worker", "slot")
        self.command("drain", "worker")
        self.command("heartbeat", "worker")
        status = self.command("status")
        self.assertTrue(status["workers"][0]["draining"])
        for name in ("nodes", "workers", "resources", "attempts"):
            with self.subTest(name=name):
                self.assertEqual(self.command(name), status[name])
        self.command("resume", "worker")
        self.assertFalse(self.command("workers")[0]["draining"])
        self.docker.assert_not_called()

    def test_failed_run_returns_attempt_and_nonzero_exit(self) -> None:
        self.command("register", "node", "worker", "slot")
        source = self.root / "source"
        source.mkdir()
        (source / "sample.test.cjs").write_text("throw Error();", encoding="utf-8")
        self.engine.exit_code = 1
        row = self.command("run", "slot", str(source), "--task", "sample", code=1)
        self.assertEqual(row["task_id"], "sample")
        self.assertEqual(
            row["input_revision"], workload.revision(workload.snapshot(source))
        )
        self.assertEqual((row["phase"], row["outcome"]), ("RELEASED", "FAILED"))
        self.assertEqual(self.command("attempt", row["id"])["attempt"]["exit_code"], 1)

    def test_reconcile_held_demo_without_restarting(self) -> None:
        with patch.object(self.engine, "remove"):
            held = self.command("demo", code=3)
        self.assertEqual(held["phase"], "HOLD")
        self.assertEqual(self.command("status")["capacity"]["held"], 1)
        released = self.command("reconcile", held["id"])
        self.assertEqual(released["phase"], "RELEASED")
        self.assertEqual(self.engine.calls.count("start"), 1)

    def test_table_shows_the_cause_of_a_hold_only_while_it_lasts(self) -> None:
        def table() -> str:
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.main(["--home", str(self.home), "attempts"]), 0)
            return out.getvalue()

        self.engine.timeout = True
        with patch.object(self.engine, "stop", side_effect=RuntimeError):
            held = self.command("demo", code=3)
        self.assertIn(held["reason"], table())
        row = self.command("reconcile", held["id"], code=1)
        self.assertEqual((row["phase"], row["outcome"]), ("RELEASED", "TIMEOUT"))
        self.assertEqual(row["reason"], held["reason"])
        self.assertNotIn(held["reason"], table())

    def test_client_and_cli_share_records_artifacts_and_event_cursor(self) -> None:
        db = Database(self.home)
        server = make_server(db, port=0)
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        client = Client(server.server_port, timeout=3)
        self.assertEqual(client.events(), [])
        row = self.command("demo")
        self.assertEqual((row["phase"], row["outcome"]), ("RELEASED", "SUCCEEDED"))
        key = row["id"]
        status, remote = self.command("status"), client.status()
        for snapshot in (status, remote):
            self.assertTrue(snapshot.pop("generated_at"))
        self.assertEqual(remote, status)
        self.assertEqual(status["attempts"][0]["id"], key)
        record = client.attempt(key)
        self.assertTrue(records.verify_record(record))
        self.assertEqual(record, self.command("attempt", key))
        body = client.artifact(key)
        self.assertEqual(body, artifacts.read_bytes(db, key))
        self.assertEqual(json.loads(body), self.command("artifact", key))
        events = client.events()
        self.assertEqual(events, metrics.events(db))
        self.assertGreater(len(events), 1)
        first, last = events[0]["seq"], events[-1]["seq"]
        assert isinstance(first, int) and isinstance(last, int)
        self.assertEqual(client.events(after=first), events[1:])
        self.assertEqual(client.events(after=last), [])
