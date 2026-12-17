"""Read-only collectors with isolated transport fixtures. No provider calls."""

import io
import json
import subprocess
import sys
import unittest
from contextlib import redirect_stderr
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from roplu import platforms
from roplu.state.db import Database, utcnow
from roplu.evidence.records import canonical
from roplu import collect_inventory as inventory

TOKEN = "private-resource-value"
ITEM = {"id": TOKEN, "command": "never retained"}
ACCOUNT = "b" * 32
UUID = "b1e935e9-a59f-49ba-9103-9fbed68bb91a"


def encoded(obj):
    return json.dumps(obj).encode()


def exports():
    data = {
        key: [ITEM]
        for key in (
            "gcp-compute",
            "azure-vm",
            "azure-jobs",
            "azure-functions",
            "pythonanywhere",
            "pythonanywhere-always",
            "huggingface",
            "fly",
            "deno",
            "netlify",
            "prefect",
        )
    }
    for key in ("local", "nas", "debian"):
        data[key] = [{"Id": TOKEN}]
    for key in ("gcp-run", "gcp-services"):
        data[key] = [{"metadata": {"name": TOKEN}}]
    for key in ("cf-containers", "cf-pages", "cf-workers"):
        data[key] = {
            "success": True,
            "result": [ITEM],
            "result_info": {"page": 1, "total_pages": 1, "total_count": 1},
        }
    data.update(
        {
            "aws-ec2": {"Reservations": [{"Instances": [{"InstanceId": TOKEN}]}]},
            "aws-ecs": {"tasks": [{"taskArn": TOKEN}]},
            "aws-lambda": {"Functions": [{"FunctionArn": TOKEN}]},
            "oci": {"data": [ITEM]},
            "digitalocean": {"droplets": [ITEM]},
            "github-actions": {"total_count": 1, "workflow_runs": [ITEM]},
            "github-codespaces": {"total_count": 1, "codespaces": [{"name": TOKEN}]},
            "replit": {"services": [ITEM]},
            "defang": {"services": [{"name": TOKEN}]},
            "render": [{"service": ITEM}],
            "koyeb": {"services": [ITEM]},
            "railway": {"services": [ITEM]},
            "northflank": {"data": {"services": [ITEM]}},
            "vercel": {"projects": [ITEM], "pagination": {"next": None}},
        }
    )
    return data


class InventoryCollectionTests(unittest.TestCase):
    def setUp(self):
        self.cli = self.enterContext(patch.object(inventory, "_run"))
        self.http = self.enterContext(patch.object(inventory, "_get"))

    def test_all_native_exports_ingest_and_never_grant_admission(self):
        fixtures = exports()
        self.assertEqual(set(fixtures), set(platforms.CATALOG))
        with TemporaryDirectory() as tmp:
            db = Database(Path(tmp))
            for key, obj in fixtures.items():
                with self.subTest(platform=key):
                    projection = inventory.from_export(key, encoded(obj))
                    self.assertNotIn(TOKEN.encode(), projection)
                    self.assertNotIn(b"command", projection)
                    result = platforms.ingest(db, key, projection, utcnow())
                    self.assertEqual(result["resources"], 1)
                    self.assertIsNone(result["quota_free"])
            with db.read() as con:
                summary = platforms.summary(con, utcnow(), [], 0, 0)
                self.assertTrue(all(row["eligible"] == 0 for row in summary))
                self.assertEqual(
                    con.execute("SELECT count(*) FROM workers").fetchone()[0], 0
                )
        self.cli.assert_not_called()
        self.http.assert_not_called()

    def test_every_supported_live_transport_with_fixtures(self):
        self.assertEqual(
            set(inventory.SCOPES), set(platforms.CATALOG) - {"deno", "replit"}
        )
        for key, spec in inventory.SCOPES.items():
            with self.subTest(platform=key):
                args = [
                    {
                        "account": ACCOUNT,
                        "account-uuid": UUID,
                        "workspace-uuid": UUID,
                        "us-or-eu": "eu",
                    }.get(name, name)
                    for name in spec.split()
                ]
                obj = exports()[key]
                if key.startswith(("aws-", "azure-")) or key == "oci":
                    obj = [TOKEN]
                if key in {"github-actions", "github-codespaces"}:
                    obj = [obj]
                if key == "huggingface":
                    obj = [{"id": "author/space"}]
                if key == "prefect":
                    obj = ITEM
                if key == "digitalocean":
                    obj = [ITEM]
                self.cli.reset_mock()
                self.http.reset_mock()
                self.cli.return_value = (
                    b"a" * 64 + b"\n" if key in inventory._DOCKER else encoded(obj)
                )
                self.http.return_value = encoded(obj)
                result = inventory.acquire(key, args)
                self.assertEqual(len(json.loads(result)["resources"]), 1)
                self.assertNotIn(TOKEN.encode(), result)
                self.assertEqual(self.cli.call_count + self.http.call_count, 1)
                if self.cli.called:
                    cmd = self.cli.call_args.args[0]
                    self.assertIsInstance(cmd, list)
                    self.assertFalse(
                        set(cmd)
                        & {"deploy", "apply", "create", "run-task", "execute", "invoke"}
                    )
                    if key == "github-codespaces":
                        self.assertEqual(cmd[-1], "/user/codespaces?per_page=100")
                    if key == "defang":
                        self.assertEqual(cmd[:3], ["defang", "services", "--json"])
                    if key == "aws-ecs":
                        self.assertEqual(cmd[:3], ["aws", "ecs", "list-tasks"])
                else:
                    self.assertTrue(self.http.call_args.args[1].startswith("/"))

    def test_precise_provider_paths_and_scopes(self):
        self.http.return_value = encoded([ITEM])
        inventory.acquire("pythonanywhere-always", ["eu", "tester"])
        self.http.assert_called_once_with(
            "eu.pythonanywhere.com",
            "/api/v0/user/tester/always_on/",
            "PYTHONANYWHERE_API_TOKEN",
            "Token",
        )
        inventory.acquire("pythonanywhere", ["us", "tester"])
        self.assertEqual(
            self.http.call_args.args[:2],
            ("www.pythonanywhere.com", "/api/v0/user/tester/schedule/"),
        )
        for key, endpoint in (
            ("cf-workers", "workers/workers"),
            ("cf-pages", "pages/projects"),
        ):
            self.http.return_value = encoded(exports()[key])
            inventory.acquire(key, [ACCOUNT])
            self.assertEqual(
                self.http.call_args.args[:2],
                (
                    "api.cloudflare.com",
                    f"/client/v4/accounts/{ACCOUNT}/{endpoint}?page=1",
                ),
            )
        self.http.return_value = encoded(ITEM)
        inventory.acquire("prefect", [UUID, UUID, "flow", "reviewed"])
        self.assertEqual(
            self.http.call_args.args[1],
            f"/api/accounts/{UUID}/workspaces/{UUID}/deployments/name/flow/reviewed",
        )

    def test_bounded_cursor_paging(self):
        cursor = "x&host=another"
        self.http.side_effect = [
            encoded(
                {
                    "success": True,
                    "result": [ITEM],
                    "result_info": {"next_page_token": cursor},
                }
            ),
            encoded({"success": True, "result": [{"id": "two"}], "result_info": {}}),
        ]
        result = json.loads(inventory.acquire("cf-containers", [ACCOUNT]))
        self.assertEqual(len(result["resources"]), 2)
        self.assertTrue(
            self.http.call_args.args[1].endswith("?page_token=x%26host%3Danother")
        )
        self.http.side_effect = None
        self.http.return_value = encoded(
            {
                "success": True,
                "result": [ITEM],
                "result_info": {"next_page_token": "repeat"},
            }
        )
        with self.assertRaises(ValueError):
            inventory.acquire("cf-containers", [ACCOUNT])

    def test_workers_can_report_total_count_without_total_pages(self):
        self.http.side_effect = [
            encoded(
                {
                    "success": True,
                    "result": [{"id": str(i)}],
                    "result_info": {"page": i, "count": 1, "total_count": 2},
                }
            )
            for i in (1, 2)
        ]
        data = json.loads(inventory.acquire("cf-workers", [ACCOUNT]))
        self.assertEqual(len(data["resources"]), 2)
        self.assertEqual(self.http.call_count, 2)

    def test_count_or_pagination_drift_does_not_emit_partial_snapshots(self):
        def page(i, total):
            return encoded(
                {
                    "success": True,
                    "result": [{"id": i}],
                    "result_info": {"page": i, "total_pages": 2, "total_count": total},
                }
            )

        self.http.side_effect = [page(1, 2), page(2, 2)]
        self.assertEqual(
            len(json.loads(inventory.acquire("cf-pages", [ACCOUNT]))["resources"]), 2
        )
        self.http.side_effect = [page(1, 2), page(2, 3)]
        with self.assertRaises(ValueError):
            inventory.acquire("cf-pages", [ACCOUNT])
        self.cli.return_value = encoded([{"workflow_runs": [ITEM], "total_count": 3}])
        with self.assertRaises(ValueError):
            inventory.acquire("github-actions", ["org", "repo"])

    def test_invalid_scopes_never_reach_a_transport(self):
        for key, scope in [
            ("deno", []),
            ("replit", []),
            ("gcp-run", []),
            ("cf-workers", ["other"]),
            ("defang", ["--debug"]),
            ("azure-jobs", ["sub", "../../x"]),
            ("github-actions", ["org", "repo?token"]),
            ("pythonanywhere", ["xx", "tester"]),
            ("fly", ["host.invalid/app"]),
        ]:
            with self.assertRaises((ValueError, KeyError)):
                inventory.acquire(key, scope)
        self.cli.assert_not_called()
        self.http.assert_not_called()

    def test_bad_exports_and_ambiguous_ids_fail(self):
        for data in [
            b'[{"id":"x","id":"y"}]',
            encoded([{"id": 1}, {"id": "1"}]),
            encoded([{"id": False}]),
            encoded([{"id": ""}]),
            b'[{"id":"\\n"}]',
            b"x" * (platforms.LIMIT + 1),
        ]:
            with self.assertRaises(ValueError):
                inventory.from_export("deno", data)
        for obj in [
            {"result": [], "success": False},
            {"result": [], "result_info": {"total_pages": 2}},
            {"result": [], "errors": ["bad"]},
            {"result": [], "nextToken": "more"},
        ]:
            with self.assertRaises(ValueError):
                inventory.from_export("cf-pages", encoded(obj))

    def test_projection_strips_claimed_quota_and_metadata(self):
        obj = {
            "schema": "roplu.inventory.v1",
            "platform": "deno",
            "resources": [ITEM],
            "quota_free": 9,
        }
        projected = inventory.from_export("deno", canonical(obj))
        self.assertIsNone(json.loads(projected)["quota_free"])
        self.assertNotIn(TOKEN.encode(), projected)

    def test_disconnected_transport_emits_no_inventory_or_fake_zero(self):
        for failure, reason in [
            (FileNotFoundError(TOKEN), "missing-client"),
            (TimeoutError(TOKEN), "service"),
            (PermissionError(TOKEN), "access"),
            (inventory.Unavailable("not-configured"), "not-configured"),
            (ValueError(TOKEN), "error"),
        ]:
            self.cli.side_effect = failure
            log = io.StringIO()
            with (
                patch.object(
                    sys, "argv", ["collector", "local", "--live", "--error-json"]
                ),
                patch.object(sys, "stdout") as out,
                redirect_stderr(log),
            ):
                self.assertEqual(inventory.main(), 1)
                out.buffer.write.assert_not_called()
            status = json.loads(log.getvalue())
            self.assertEqual(status["reason"], reason)
            self.assertEqual(set(status), {"platform", "observed_at", "reason"})
            self.assertNotIn(TOKEN, log.getvalue())

    def test_successful_empty_list_is_distinct_from_an_error(self):
        self.cli.return_value = encoded([])
        self.assertEqual(
            json.loads(inventory.acquire("aws-ecs", ["region", "cluster"]))[
                "resources"
            ],
            [],
        )
        self.assertEqual(
            len(
                json.loads(
                    inventory.from_export("aws-ecs", encoded({"taskArns": [TOKEN]}))
                )["resources"]
            ),
            1,
        )

    def test_error_diagnostics_do_not_reprint_provider_output(self):
        self.cli.side_effect = subprocess.CalledProcessError(1, TOKEN)
        log = io.StringIO()
        with (
            patch.object(
                sys, "argv", ["collector", "defang", "--live", "--scope", "fixture"]
            ),
            redirect_stderr(log),
        ):
            self.assertEqual(inventory.main(), 1)
        self.assertNotIn(TOKEN, log.getvalue())


class TransportTests(unittest.TestCase):
    def test_https_get_with_no_redirect_or_error_echo(self):
        with (
            patch.object(inventory.http.client, "HTTPSConnection") as connect,
            patch.dict(
                inventory.os.environ,
                {"PYTHONANYWHERE_API_TOKEN": "synthetic"},
                clear=True,
            ),
        ):
            client = connect.return_value
            reply = client.getresponse.return_value.__enter__.return_value
            reply.status = 200
            reply.headers = Message()
            reply.headers["Content-Type"] = "application/json"
            reply.read.return_value = encoded([ITEM])
            reply.length = 0
            inventory.acquire("pythonanywhere", ["us", "tester"])
            self.assertEqual(client.request.call_args.args[0], "GET")
            self.assertEqual(
                client.request.call_args.kwargs["headers"]["Authorization"],
                "Token synthetic",
            )
            reply.status = 302
            with self.assertRaises(ValueError):
                inventory.acquire("pythonanywhere", ["us", "tester"])
            self.assertEqual(client.request.call_count, 2)
            self.assertEqual(client.close.call_count, 2)
            for status, reason in [
                (401, "access"),
                (403, "access"),
                (429, "service"),
                (503, "service"),
            ]:
                reply.status = status
                with self.assertRaisesRegex(inventory.Unavailable, reason):
                    inventory.acquire("pythonanywhere", ["us", "tester"])
            with (
                patch.dict(inventory.os.environ, {}, clear=True),
                self.assertRaisesRegex(inventory.Unavailable, "not-configured"),
            ):
                inventory.acquire("pythonanywhere", ["us", "tester"])

    def test_fixed_local_process_output_limits(self):
        with patch.dict(inventory.os.environ, {}, clear=True):
            self.assertEqual(
                inventory._run([sys.executable, "-I", "-B", "-c", "print('[]')"]),
                b"[]\n",
            )
            with patch.object(platforms, "LIMIT", 16), self.assertRaises(ValueError):
                inventory._run([sys.executable, "-I", "-B", "-c", "print('x'*17)"])
