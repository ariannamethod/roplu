"""Fleet operations use a real SQLite database and a disposable host probe."""

import io
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from roplu import cli
from roplu.workers import fleet, inventory, registry
from roplu.execution import reservations
from roplu.execution.preflight import PreflightError
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database


class Probe:
    daemon_id = "one"

    def preflight(self):
        return "linux/amd64"


class FleetTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.db = Database(self.root / "home")
        self.spec = self.root / "fleet.json"
        self.probe = Probe()
        self.worker = {"id": "worker", "slots": ["b", "a"], "draining": False}
        self.data = {
            "schema": "roplu.fleet.v1",
            "node_id": "host",
            "max_slots": 2,
            "backend": "local-docker",
            "profile": "node-test",
            "workers": [self.worker],
        }
        self.save()

    def save(self, **overrides):
        self.spec.write_text(json.dumps(self.data | overrides))

    def review(self, digest=None):
        return fleet.reconcile(self.db, self.spec, self.probe, 120, expect=digest)

    def test_strict_document(self):
        for row in [
            {"schema": "unknown"},
            {"token": "private"},
            {"profile": "python"},
            {"backend": "remote"},
            {"node_id": "../a"},
            {"node_id": None},
            *({"max_slots": x} for x in [True, 1, 65, 2.0, "3", None]),
            {"workers": [self.worker, dict(self.worker, slots=["c"])]},
            {"workers": [self.worker, dict(self.worker, id="two")]},
            {"workers": []},
            {"workers": [False]},
            *(
                {"workers": [self.worker | x]}
                for x in [
                    {"id": "x" * 65},
                    {"id": []},
                    {"draining": 0},
                    {"slots": ["a", "a"]},
                    {"slots": "a"},
                    {"slots": []},
                    {"slots": [{}]},
                    {"extra": 1},
                ]
            ),
        ]:
            self.save(**row)
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.review()
        for raw in (
            "[]",
            '{"schema":1,' + json.dumps(self.data)[1:],
            "[" * 5000,
            " " * 65537,
        ):
            self.spec.write_text(raw)
            with self.assertRaises(ValueError):
                self.review()
        self.assertEqual(inventory.snapshot(self.db)["workers"], [])

    def test_plan_normalizes_order_and_apply_is_repeatable_with_fresh_review(self):
        first = self.review()
        self.assertFalse(first["applied"])
        self.assertEqual(inventory.snapshot(self.db)["workers"], [])
        self.worker["slots"].reverse()
        self.save()
        self.assertEqual(self.review(), first)
        self.assertTrue(self.review(first["digest"])["applied"])
        before = inventory.snapshot(self.db)
        self.assertEqual(before["capacity"]["free"], 2)
        self.assertEqual(self.review()["changes"], [])
        self.review(self.review()["digest"])
        self.assertEqual(before, inventory.snapshot(self.db))
        with self.assertRaises(fleet.FleetConflict):
            self.review(first["digest"])

    def test_review_binds_store_engine_desired_state_health_and_policy(self):
        digest = self.review()["digest"]
        with self.assertRaises(fleet.FleetConflict):
            fleet.reconcile(
                Database(self.root / "other"), self.spec, self.probe, 120, expect=digest
            )
        self.probe.daemon_id = "two"
        with self.assertRaises(fleet.FleetConflict):
            self.review(digest)
        self.probe.daemon_id = "one"
        self.save(max_slots=3)
        with self.assertRaises(fleet.FleetConflict):
            self.review(digest)
        self.save()
        registry.register(self.db, "host", "worker", "a")
        digest = self.review()["digest"]
        registry.heartbeat(self.db, "worker", "UNHEALTHY")
        with self.assertRaises(fleet.FleetConflict):
            self.review(digest)
        digest = self.review()["digest"]
        with self.db.write() as conn:
            conn.execute("INSERT INTO settings VALUES ('drain','1')")
        with self.assertRaises(fleet.FleetConflict):
            self.review(digest)
        plan = self.review()
        self.assertTrue(plan["global_drain"])
        self.review(plan["digest"])
        self.assertTrue(self.review()["global_drain"])
        self.assertEqual(
            inventory.snapshot(self.db)["workers"][0]["health"], "UNHEALTHY"
        )

    def test_retained_capacity_conflicts_and_no_implicit_resume(self):
        registry.register(self.db, "host", "existing", "extra")
        with self.assertRaisesRegex(fleet.FleetConflict, "max_slots"):
            self.review()
        self.save(max_slots=3)
        self.review(self.review()["digest"])
        self.assertEqual(inventory.snapshot(self.db)["capacity"]["total"], 3)
        self.save(max_slots=3, node_id="other")
        with self.assertRaisesRegex(fleet.FleetConflict, "identity"):
            self.review()
        self.save(max_slots=3, workers=[dict(self.worker, id="other")])
        with self.assertRaisesRegex(fleet.FleetConflict, "another worker"):
            self.review()
        self.save(max_slots=3)
        registry.drain(self.db, "worker", True)
        with self.assertRaisesRegex(fleet.FleetConflict, "Resume"):
            self.review()

    def test_same_home_cannot_merge_unrelated_machines(self):
        registry.register(self.db, "mac", "local", "dev-slot")
        self.save(node_id="debian", max_slots=4)
        with self.assertRaisesRegex(fleet.FleetConflict, "Host identity"):
            self.review()

    def test_lease_drift_then_drain_leaves_attempt_in_place(self):
        registry.register(self.db, "host", "worker", "a")
        self.worker["draining"] = True
        self.save()
        digest = self.review()["digest"]
        attempt = reservations.reserve(
            self.db, "task", "a", "a" * 40, IMAGE, Config(self.db.home).limits(), "one"
        )
        with self.assertRaises(fleet.FleetConflict):
            self.review(digest)
        plan = self.review()
        self.assertEqual(plan["capacity_before"]["leased"], 1)
        self.review(plan["digest"])
        snapshot = inventory.snapshot(self.db)
        self.assertTrue(snapshot["workers"][0]["draining"])
        self.assertEqual(snapshot["resources"][0]["attempt_id"], attempt)

    def test_engine_refused_for_new_work_can_still_be_drained(self):
        class Refused(Probe):
            def preflight(self):
                raise PreflightError("docker_engine_version_unsupported", "refused")

            def observe(self):
                return "linux/amd64"

        registry.register(self.db, "host", "worker", "a")
        self.worker.update(slots=["a"], draining=True)
        self.save()
        self.probe = Refused()
        self.review(self.review()["digest"])
        self.assertTrue(inventory.snapshot(self.db)["workers"][0]["draining"])

    def test_second_registration_failure_rolls_back_whole_batch(self):
        original = registry.register_in

        def interrupted(conn, node, worker, slot):
            if slot == "b":
                raise RuntimeError("interrupted")
            original(conn, node, worker, slot)

        with (
            patch.object(registry, "register_in", interrupted),
            self.assertRaises(RuntimeError),
        ):
            self.review(self.review()["digest"])
        self.assertEqual(inventory.snapshot(self.db)["nodes"], [])

    def test_concurrent_apply_one_winner(self):
        digest = self.review()["digest"]

        def attempt(_):
            try:
                return self.review(digest)["applied"]
            except fleet.FleetConflict:
                return False

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(attempt, range(2))), [False, True])

    def test_cli_requires_initialized_store_and_explicit_digest(self):
        def invoke(action, *args):
            out = io.StringIO()
            with (
                redirect_stderr(out),
                redirect_stdout(out),
                patch.object(cli, "_docker", return_value=self.probe),
            ):
                rc = cli.main(
                    [
                        "--home",
                        str(self.root / "new"),
                        "--json",
                        "fleet",
                        action,
                        str(self.spec),
                        *args,
                    ]
                )
            return rc, json.loads(out.getvalue())

        self.assertEqual(invoke("plan")[0], 2)
        self.assertFalse((self.root / "new").exists())
        new = self.root / "new"
        new.mkdir()
        state = new / "state.sqlite3"
        state.touch()
        self.assertNotEqual(invoke("plan")[0], 0)
        self.assertEqual(state.stat().st_size, 0)
        Database(self.root / "new")
        rc, plan = invoke("plan")
        self.assertEqual(rc, 0)
        self.assertEqual(invoke("apply", "--expect", "wrong")[0], 2)
        self.assertTrue(invoke("apply", "--expect", plan["digest"])[1]["applied"])
