"""Inventory freshness, safe error handling and delivery through the read API."""

import json
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from roplu import platforms
from roplu.api import views
from roplu.state.db import Database
from roplu import collect_inventory


class PlatformTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(
            Path(self.enterContext(TemporaryDirectory())).resolve() / "db"
        )
        self.clock = datetime.now(UTC) - timedelta(seconds=10)
        self.at = self.clock.isoformat()
        self.after = (self.clock + timedelta(seconds=5)).isoformat()
        self.p = "pythonanywhere"
        self.raw = json.dumps(
            {
                "schema": "roplu.inventory.v1",
                "platform": self.p,
                "resources": [{"id": "private-project-22"}],
                "quota_free": 3,
            }
        ).encode()

    def read(self):
        data = views.overview(self.db)
        self.assertEqual(data["counts"]["eligible"], 0)
        self.assertNotIn("private-project-22", json.dumps(data))
        return next(x for x in data["platforms"] if x["id"] == self.p)

    def test_missing_failed_empty_and_stale_are_distinct(self):
        self.assertEqual(self.read()["status"], "unconnected")
        self.assertIsNone(self.read()["resources"])
        platforms.unavailable(self.db, self.p, "access", self.at)
        self.assertIsNone(self.read()["resources"])
        self.assertEqual(self.read()["reason"], "access")
        platforms.ingest(self.db, self.p, b"[]", self.after)
        self.assertEqual(self.read()["resources"], 0)
        self.assertIsNone(self.read()["reason"])
        with patch.object(
            views, "utcnow", return_value=(self.clock + timedelta(hours=1)).isoformat()
        ):
            self.assertEqual(self.read()["status"], "stale")

    def test_failure_masks_a_previously_reported_quota(self):
        platforms.ingest(self.db, self.p, self.raw, self.at)
        self.assertEqual(self.read()["quota_free"], 3)
        self.assertEqual(self.read()["eligible"], 0)
        with self.db.read() as conn:
            self.assertNotIn(
                "private-project-22",
                conn.execute(
                    "select value from settings where key=?", ("inventory:" + self.p,)
                ).fetchone()[0],
            )
        with patch.object(
            views,
            "utcnow",
            return_value=(self.clock + timedelta(seconds=901)).isoformat(),
        ):
            self.assertIsNone(self.read()["quota_free"])
        platforms.unavailable(self.db, self.p, "error", self.after)
        self.assertEqual(self.read()["status"], "unavailable")
        for k in ("quota_free", "resources"):
            self.assertIsNone(self.read()[k])
        for stamp in (self.after, self.at):
            with self.assertRaises(ValueError):
                platforms.ingest(self.db, self.p, self.raw, stamp)

    def test_nontemporal_or_unrecognized_error_never_replaces_good_data(self):
        platforms.ingest(self.db, self.p, self.raw, self.after)
        for at, reason in [
            (self.at, "access"),
            (self.after, "access"),
            (self.after, "private-error-text"),
            ("2020-01-01", "error"),
            ("2099-01-01T12:00:00Z", "error"),
        ]:
            with self.assertRaises(ValueError):
                platforms.unavailable(self.db, self.p, reason, at)
        self.assertEqual(self.read()["resources"], 1)

    def test_reject_bad_projections(self):
        for change in (
            {"quota_free": True},
            {"quota_free": -1},
            {"platform": "render"},
            {"resources": [{"id": "a"}, {"id": "a"}]},
            {"schema": "unknown"},
        ):
            broken = json.loads(self.raw) | change
            with self.assertRaises(ValueError):
                platforms.ingest(self.db, self.p, json.dumps(broken).encode(), self.at)
        for raw in (b'{"error":"failure"}', b'[{"id":1,"id":2}]', b"[{}]"):
            with self.assertRaises(ValueError):
                platforms.ingest(self.db, self.p, raw, self.at)

    def test_recently_terminated_instances_are_not_counted_by_live_filters(self):
        aws = collect_inventory._command("aws-ec2", ["region"])
        self.assertEqual(
            aws[aws.index("--filters") + 1],
            "Name=instance-state-name,Values=pending,running,stopping,stopped,shutting-down",
        )
        oci = collect_inventory._command("oci", ["region", "compartment"])
        self.assertIn("!='TERMINATED'", oci[oci.index("--query") + 1])

    def test_active_read_never_substitutes_empty_results_after_provider_error(self):
        from roplu import cli
        from contextlib import redirect_stdout
        import io

        cmd = [
            "--home",
            str(self.db.home),
            "--json",
            "inventory",
            "refresh",
            self.p,
            "--live",
            "--scope",
            "us",
            "user",
        ]
        with (
            patch.object(
                collect_inventory,
                "_get",
                side_effect=[b'[{"id":234}]', PermissionError("private-account")],
            ),
            redirect_stdout(io.StringIO()) as out,
        ):
            self.assertEqual(cli.main(cmd), 0)
            self.assertEqual(self.read()["resources"], 1)
            self.assertEqual(cli.main(cmd), 3)
        self.assertNotIn("private-account", out.getvalue())
        self.assertEqual(self.read()["reason"], "access")
        self.assertIsNone(self.read()["resources"])

    def test_direct_import_rejects_partial_cloud_snapshots(self):
        with self.assertRaises(ValueError):
            platforms.ingest(
                self.db,
                "cf-workers",
                b'{"result":[],"result_info":{"total_count":2}}',
                self.at,
            )
        with self.assertRaises(ValueError):
            platforms.ingest(
                self.db, "aws-ec2", b'{"Reservations":[],"NextToken":"page2"}', self.at
            )

    def test_new_fields_match_the_status_contract(self):
        spec = json.loads(
            (Path(__file__).resolve().parents[1] / "src/roplu/openapi.json").read_text()
        )
        status = spec["components"]["schemas"]["Status"]
        data = views.overview(self.db)
        self.assertEqual(set(data), set(status["required"]))
        for item in data["platforms"]:
            self.assertEqual(
                set(item), set(status["properties"]["platforms"]["items"]["required"])
            )
