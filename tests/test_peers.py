"""Paired-host failure semantics over local function calls and two temporary stores."""

import base64
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fake_engine import FakeEngine

from roplu.evidence import artifacts, records
from roplu.execution import attempts, withdrawal, workload
from roplu import cli, link_worker
from roplu.state import maintenance
from roplu.workers import peers, registry
from roplu.state.db import Database, is_drained, utcnow


class Interrupted(BaseException):
    """Stop the worker before it can confirm or handle a launch."""


class PeerTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.local = Database(root / "controller")
        self.remote = Database(root / "worker")
        self.engine = FakeEngine()
        self.sent = []
        self.ssh = self.enterContext(
            patch.object(peers, "ssh", side_effect=self.channel)
        )

    def channel(self, destination, request):
        self.assertEqual(destination, "worker.invalid")
        return self.deliver(request)

    def deliver(self, request):
        self.sent.append(request)
        return link_worker.respond(self.remote, self.engine, request)

    def lose_request(self, request):
        self.sent.append(request)
        raise TimeoutError("private channel location")

    def lose_reply(self, request):
        self.deliver(request)
        raise ConnectionError("private channel location")

    def exchange(self, action, *, transport=None, **kwargs):
        if action == "enroll":
            kwargs.setdefault("platform", "debian")
            kwargs.setdefault("destination", "worker.invalid")
        return peers.exchange(
            self.local, "host", action, transport=transport or self.deliver, **kwargs
        )

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["--home", str(self.local.home), "--json", "peer", *args])
        self.assertNotIn("private channel location", err.getvalue())
        return code, json.loads(out.getvalue()) if out.getvalue() else None

    def status(self, stamp=None):
        with self.local.read() as conn:
            return peers.rows(conn, stamp or utcnow(), 120, is_drained(conn))[0]

    def first_failure(self, transport, claimed):
        with self.assertRaises(peers.PeerError) as failure:
            self.exchange("enroll", transport=transport)
        self.assertNotIn("private channel location", str(failure.exception))
        first = self.sent[0]
        with self.remote.read() as conn:
            self.assertEqual(
                conn.execute("SELECT count(*) FROM workers").fetchone()[0], int(claimed)
            )
        self.assertEqual(self.status()["eligible"], 0)
        with self.assertRaises(peers.PeerError):
            self.exchange("run", task="not-ready")
        # The controller cannot commit a revocation before confirming the pairing.
        with self.assertRaises(peers.PeerError):
            self.exchange("revoke")
        self.assertEqual(len(self.sent), 1)
        self.local = Database(self.local.home, initialize=False)
        self.remote = Database(self.remote.home, initialize=False)
        self.assertEqual(self.exchange("enroll")["eligible"], 1)
        self.assertEqual(self.sent[-1]["binding"], first["binding"])
        self.assertGreater(self.sent[-1]["sequence"], first["sequence"])
        self.assertEqual(self.exchange("revoke")["health"], "REVOKED")
        self.assertEqual(self.status()["eligible"], 0)

    def test_enrollment_interruption_before_worker_registration(self):
        self.first_failure(self.lose_request, False)

    def test_enrollment_interruption_after_worker_registration(self):
        self.first_failure(self.lose_reply, True)

    def test_existing_worker_and_different_pair_are_never_adopted(self):
        registry.register(self.remote, "old-host", "local", "occupied")
        with self.assertRaises(peers.PeerError):
            self.exchange("enroll")
        self.assertEqual(self.status()["eligible"], 0)
        with self.assertRaises(peers.PeerError):
            self.exchange("enroll", destination="different.invalid")
        with self.assertRaises(peers.PeerError):
            self.exchange("enroll", platform="nas")
        self.assertEqual(len(self.sent), 1)

    def test_only_host_profiles_can_be_paired(self):
        for platform in ("local", "cf-workers", "gcp-run"):
            with self.subTest(platform=platform), self.assertRaises(ValueError):
                self.exchange("enroll", platform=platform)
        self.assertEqual(self.sent, [])

    def test_lost_revoke_response_requires_retry_without_reactivation(self):
        self.exchange("enroll")
        with self.assertRaises(peers.PeerError):
            self.exchange("revoke", transport=self.lose_reply)
        self.assertEqual(self.status()["eligible"], 0)
        for action in ("heartbeat", "resume", "enroll"):
            with self.assertRaises(peers.PeerError):
                self.exchange(action)
        self.assertEqual(self.exchange("revoke")["health"], "REVOKED")
        with self.assertRaises(peers.PeerError):
            self.exchange("enroll")
        self.assertEqual(self.engine.calls, [])

    def test_stale_clock_and_daemon_change_invalidate_eligibility(self):
        stamp = datetime.fromisoformat(self.exchange("enroll")["last_seen"])
        self.assertEqual(
            self.status((stamp + timedelta(seconds=120)).isoformat())["eligible"], 1
        )
        stale = (stamp + timedelta(seconds=121)).isoformat()
        self.assertEqual(self.status(stale)["health"], "STALE")
        self.assertEqual(
            self.status((stamp - timedelta(seconds=1)).isoformat())["eligible"], 0
        )
        with (
            patch.object(peers, "utcnow", return_value=stale),
            self.assertRaises(peers.PeerError),
        ):
            self.exchange("run", task="stale")
        self.engine.daemon_id = "different"
        with self.assertRaises(peers.PeerError):
            self.exchange("heartbeat")
        self.assertEqual(self.status()["eligible"], 0)
        self.assertEqual(self.engine.calls, [])

    def test_repeated_or_out_of_order_messages_cannot_refresh_health(self):
        self.exchange("enroll")
        original = self.sent[-1]
        self.exchange("heartbeat")
        latest = self.sent[-1]
        for stale in (original, latest):
            with self.assertRaises(ValueError):
                link_worker.respond(self.remote, self.engine, stale)

        def old_receipt(request):
            reply = self.deliver(request)
            return reply | {"nonce": latest["nonce"], "sequence": latest["sequence"]}

        with self.assertRaises(peers.PeerError):
            self.exchange("heartbeat", transport=old_receipt)
        self.assertEqual(self.status()["eligible"], 0)
        self.assertEqual(self.exchange("heartbeat")["eligible"], 1)

    def test_delayed_heartbeat_cannot_overwrite_later_drain(self):
        self.exchange("enroll")

        def delayed(request):
            reply = self.deliver(request)
            self.assertEqual(self.exchange("drain")["health"], "DRAINED")
            return reply

        with self.assertRaises(peers.PeerError):
            self.exchange("heartbeat", transport=delayed)
        self.assertEqual(self.status()["health"], "DRAINED")
        with self.assertRaises(peers.PeerError):
            self.exchange("run", task="blocked")
        self.exchange("resume")
        maintenance.set_drain(self.local, True)
        with self.assertRaises(peers.PeerError):
            self.exchange("run", task="blocked")
        self.assertEqual(self.status()["eligible"], 0)
        self.assertEqual(self.engine.calls, [])

    def test_lost_run_reply_survives_restart_and_recovers_once(self):
        self.exchange("enroll")
        with self.assertRaises(peers.PeerError):
            self.exchange("run", task="once", transport=self.lose_reply)
        original = self.sent[-1]
        key = original["job"]["id"]
        self.local = Database(self.local.home, initialize=False)
        self.remote = Database(self.remote.home, initialize=False)
        self.assertEqual(self.exchange("heartbeat")["pending"], 1)
        self.assertEqual(self.status()["eligible"], 0)
        with self.assertRaises(peers.PeerError):
            self.exchange("revoke")
        with self.assertRaises(peers.PeerError):
            self.exchange("run", task="other")
        job = self.exchange("recover", operation=key)
        self.assertEqual((job["phase"], job["outcome"]), ("RELEASED", "SUCCEEDED"))
        self.assertEqual(job["record"]["attempt"]["id"], key)
        self.assertEqual(
            base64.b64decode(job["artifact_b64"]),
            artifacts.read_bytes(self.remote, key),
        )
        self.assertEqual(self.cli("receipt", key), (0, job))
        before = len(self.sent)
        self.assertEqual(self.exchange("recover", operation=key), job)
        self.assertEqual(len(self.sent), before)
        self.exchange("heartbeat")
        with self.assertRaises(peers.PeerError):
            self.exchange("run", task="once")
        self.assertEqual(self.engine.calls.count("start"), 1)

    def test_recovery_does_not_grant_capacity_without_current_preflight(self):
        self.exchange("enroll")
        with self.assertRaises(peers.PeerError):
            self.exchange("run", task="lost", transport=self.lose_reply)
        operation = self.sent[-1]["job"]["id"]
        with patch.object(
            self.engine,
            "preflight",
            create=True,
            side_effect=RuntimeError("image missing"),
        ):
            self.assertEqual(
                self.exchange("recover", operation=operation)["phase"], "RELEASED"
            )
            self.assertEqual(self.status()["eligible"], 0)
        self.assertEqual(self.exchange("heartbeat")["eligible"], 1)

    def test_fence_blocks_delayed_dispatch_and_later_delivery_of_same_operation(self):
        self.exchange("enroll")
        with self.assertRaises(peers.PeerError):
            self.exchange("run", task="absent", transport=self.lose_request)
        missed = self.sent[-1]
        key = missed["job"]["id"]
        job = self.exchange("recover", operation=key)
        self.assertEqual(job["phase"], "NOT_STARTED")
        self.assertIsNone(job["outcome"])
        self.assertNotIn("record", job)
        with self.assertRaises(ValueError):
            self.deliver(missed)
        with self.assertRaises(ValueError):
            link_worker._job(self.remote, self.engine, "run", missed["job"])
        self.assertEqual(self.engine.calls, [])
        self.exchange("heartbeat")
        rerun = self.exchange("run", task="absent")
        self.assertNotEqual(rerun["id"], key)
        self.assertEqual(self.engine.calls.count("start"), 1)

    def test_unapproved_workload_is_never_sent_or_started(self):
        self.exchange("enroll")
        source = {"approved.test.cjs": "// local fixture only"}
        revision = workload.revision(workload.encode(source))
        with self.assertRaises(peers.PeerError):
            self.exchange("run", task="custom", revision=revision)
        request = self.sent[-1]
        self.assertEqual(set(request["job"]), {"id", "task", "revision"})
        self.assertNotIn("local fixture", str(request))
        operation = request["job"]["id"]
        self.assertEqual(
            self.exchange("recover", operation=operation)["phase"], "NOT_STARTED"
        )
        self.assertEqual(self.engine.calls, [])
        folder = self.remote.home / "approved" / revision[7:]
        folder.mkdir(parents=True)
        (folder / "approved.test.cjs").write_text(source["approved.test.cjs"])
        self.exchange("heartbeat")
        job = self.exchange("run", task="custom", revision=revision)
        self.assertEqual(job["record"]["attempt"]["input_revision"], revision)
        self.assertEqual(self.engine.calls.count("start"), 1)

    def test_restart_with_only_reservation_withdraws_without_fabricated_exit(self):
        self.exchange("enroll")
        with (
            patch.object(attempts, "starting", side_effect=Interrupted),
            self.assertRaises(Interrupted),
        ):
            self.exchange("run", task="reserve-only")
        key = self.sent[-1]["job"]["id"]
        self.remote = Database(self.remote.home, initialize=False)
        self.assertEqual(attempts.fetch(self.remote, key)["phase"], "RESERVED")
        job = self.exchange("recover", operation=key)
        final = job["record"]["attempt"]
        self.assertEqual((job["phase"], job["outcome"]), ("RELEASED", "CANCELLED"))
        self.assertIsNone(final["exit_code"])
        self.assertIsNone(final["cleanup"])
        self.assertEqual(final["terminal"]["non_execution"], "NOT_DISPATCHED")
        self.assertEqual(self.status()["pending"], 0)
        self.assertIsNone(self.status()["last_seen"])
        self.assertEqual(self.engine.calls, [])

    def test_restart_after_starting_keeps_ambiguous_launch_on_hold(self):
        self.exchange("enroll")
        with (
            patch.object(self.engine, "create", side_effect=Interrupted),
            self.assertRaises(Interrupted),
        ):
            self.exchange("run", task="create-interrupted")
        key = self.sent[-1]["job"]["id"]
        self.assertEqual(attempts.fetch(self.remote, key)["phase"], "STARTING")
        job = self.exchange("recover", operation=key)
        self.assertEqual(job["phase"], "HOLD")
        self.assertIsNone(job["record"]["attempt"]["terminal"])
        self.assertIsNone(job["record"]["artifact"])
        self.assertEqual(self.status()["pending"], 1)
        self.assertNotIn("start", self.engine.calls)
        self.assertNotIn("remove", self.engine.calls)

    def test_withdrawn_before_dispatch_has_no_cleanup_observation(self):
        self.exchange("enroll")
        with patch.object(attempts, "starting", side_effect=OSError("interrupted")):
            held = self.exchange("run", task="not-dispatched")
        self.assertEqual(held["phase"], "HOLD")
        key = held["id"]
        withdrawn = withdrawal.withdraw(self.remote, key)
        self.assertIsNone(withdrawn["cleanup"])
        self.assertEqual(withdrawn["terminal"]["non_execution"], "NOT_DISPATCHED")
        self.assertTrue(records.verify_record(records.attempt_record(self.remote, key)))
        result = self.exchange("recover", operation=key)
        self.assertEqual(
            (result["phase"], result["outcome"]), ("RELEASED", "CANCELLED")
        )
        self.assertEqual(self.status()["pending"], 0)
        self.assertEqual(self.engine.calls, [])

    def test_changed_artifact_or_receipt_leaves_original_pending(self):
        self.exchange("enroll")

        def damaged(request):
            reply = self.deliver(request)
            reply["artifact_b64"] = base64.b64encode(b"wrong").decode()
            return reply

        with self.assertRaises(peers.PeerError):
            self.exchange("run", task="check", transport=damaged)
        key = self.sent[-1]["job"]["id"]

        def altered(request):
            reply = self.deliver(request)
            reply["record"]["attempt"]["exit_code"] = 1
            return reply

        with self.assertRaises(peers.PeerError):
            self.exchange("recover", operation=key, transport=altered)
        self.assertEqual(self.status()["pending"], 1)
        self.assertEqual(self.status()["eligible"], 0)
        self.assertEqual(
            self.exchange("recover", operation=key)["outcome"], "SUCCEEDED"
        )
        self.assertEqual(self.engine.calls.count("start"), 1)

    def test_cached_receipt_is_rechecked_on_read_and_recovery(self):
        self.exchange("enroll")
        original = self.exchange("run", task="receipt")
        key = original["id"]
        requests = len(self.sent)
        for changed in (
            {"artifact_b64": "d3Jvbmc="},
            {"outcome": "FAILED"},
            {"task": "other"},
            {"id": "0" * 32},
        ):
            with self.subTest(fields=list(changed)):
                with self.local.write() as conn:
                    peers._put(conn, "dispatch:" + key, original | changed)
                with self.local.read() as conn, self.assertRaises(peers.PeerError):
                    peers.checked_receipt(conn, key)
                with self.assertRaises(peers.PeerError):
                    self.exchange("recover", operation=key)
        self.assertEqual(len(self.sent), requests)
        self.assertEqual(self.engine.calls.count("start"), 1)

    def test_missing_cleanup_response_keeps_same_artifact_and_slot(self):
        self.exchange("enroll")
        remove = self.engine.remove

        def lose_cleanup(*args):
            remove(*args)
            raise TimeoutError

        with patch.object(self.engine, "remove", side_effect=lose_cleanup):
            held = self.exchange("run", task="cleanup")
        self.assertEqual((held["phase"], held["outcome"]), ("HOLD", "SUCCEEDED"))
        self.assertEqual(self.status()["eligible"], 0)
        released = self.exchange("recover", operation=held["id"])
        self.assertEqual(released["phase"], "RELEASED")
        self.assertEqual(held["artifact_b64"], released["artifact_b64"])
        self.assertEqual(self.engine.calls.count("start"), 1)

    def test_unknown_is_inconclusive_even_after_release(self):
        self.exchange("enroll")
        self.engine.log = b""  # Without the worker's line, its exit proves nothing.
        start = self.engine.start

        def lost(*args):
            start(*args)
            raise OSError("lost worker reply")

        with patch.object(self.engine, "start", side_effect=lost):
            code, held = self.cli("run", "host", "--task", "lost")
        self.assertEqual((code, held["phase"]), (3, "HOLD"))
        code, job = self.cli("recover", "host", held["id"])
        self.assertEqual((job["phase"], job["outcome"]), ("RELEASED", "UNKNOWN"))
        self.assertEqual(code, 3)
        self.assertEqual(self.engine.calls.count("start"), 1)

    def test_ordinary_success_and_failure_cli_codes(self):
        self.exchange("enroll")
        for code, expected in ((0, "SUCCEEDED"), (1, "FAILED")):
            self.engine.exit_code = code
            result, job = self.cli("run", "host", "--task", f"case-{code}")
            self.assertEqual((result, job["outcome"]), (code, expected))

    def test_history_preserves_pending_and_latest_hundred_closed(self):
        self.exchange("enroll")
        with self.assertRaises(peers.PeerError):
            self.exchange("run", task="unresolved", transport=self.lose_request)
        pending = self.sent[-1]["job"]["id"]
        # Unrelated completed operations on another peer must not hide this ID.
        with self.local.write() as conn:
            for index in range(101):
                key = f"{index:032x}"
                peers._put(
                    conn,
                    "dispatch:" + key,
                    {
                        "id": key,
                        "peer": "other",
                        "task": f"task-{index}",
                        "revision": workload.revision(workload.demo()),
                        "phase": "RELEASED",
                        "outcome": "SUCCEEDED",
                        "created_at": utcnow(),
                        "record": {},
                        "artifact_b64": "omitted",
                    },
                )
        code, body = self.cli("history")
        self.assertEqual(code, 0)
        items = body["dispatches"]
        self.assertEqual(len(items), 101)
        self.assertIn(pending, [row["id"] for row in items])
        self.assertNotIn("task-0", [row["task"] for row in items])
        self.assertIn("task-100", [row["task"] for row in items])
        self.assertTrue(
            all("record" not in row and "artifact_b64" not in row for row in items)
        )
