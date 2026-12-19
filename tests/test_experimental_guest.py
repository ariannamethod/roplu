"""Offline adapter tests. Positive Mac records are synthetic protocol fixtures."""

import fcntl
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from roplu.experimental.guest import SCHEMA, GuestRequest, recover_guest, run_guest

REPO = "https://example.invalid/org/reviewed.git"
SHA = "cafe123" + "f" * 33
RUN_ID = "20261219T081500Z-aaaabbbb1111"
START, END = "2026-12-19T08:15:00Z", "2026-12-19T08:16:00Z"
ROOT = Path(__file__).resolve().parents[1]


def write(path: Path, doc: dict) -> None:
    path.write_text(json.dumps(doc))


class GuestTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.attempt = self.root / "attempt"
        self.config = self.root / "test.env"
        self.config.write_text(f"MACOS_RUN_ALLOWED_REPOS='{REPO}'\n")
        self.harness = self.root / "harness with spaces"
        self.harness.write_text("#!/bin/sh\nexit 0\n")
        self.harness.chmod(0o700)
        self.job = GuestRequest(REPO, SHA[:8].upper(), "ci/ui.sh", ("report",), 10)

    def dispatch(self, deadline=10):
        return run_guest(
            self.attempt,
            self.job,
            config=self.config,
            harness=self.harness,
            deadline=deadline,
        )

    def fixture(self, status="ok", rc=0):
        """Write static records. No test executable imitates Darwin."""
        self.attempt.mkdir(mode=0o700, exist_ok=True)
        self.result = self.attempt / "results" / RUN_ID
        self.result.mkdir(parents=True, exist_ok=True)
        write(
            self.attempt / "request.json",
            {
                "schema": SCHEMA,
                **self.job.identity(),
                "requested_artifacts": ["report"],
                "deadline": 1800,
            },
        )
        write(self.attempt / "supervisor.json", {"state": "exited", "returncode": rc})
        output = self.result / "artifacts" / "report"
        output.mkdir(parents=True, exist_ok=True)
        (output / "test.txt").write_text("hello")
        for name in ("stdout.log", "stderr.log", "infra.log", "transport.log"):
            (self.result / name).touch()
        proof = {
            "protocol": 1,
            "evidence_kind": "live_worker",
            "worker": {
                "uname_s": "Darwin",
                "arch": "x86_64",
                "uname_a": "Darwin fixture",
                "sw_vers": {"product_version": "fixture", "build_version": "fixture"},
            },
        }
        worker = {
            **self.job.identity(),
            **proof,
            "run_id": RUN_ID,
            "resolved_sha": SHA,
            "status": status,
            "exit_code": rc,
            "test_exit_code": None if status == "timeout" else rc,
            "cleanup": {"complete": True},
            "artifacts": [{"path": "report/test.txt", "size_bytes": 5}],
            "missing_artifacts": [],
        }
        metrics = {
            "qemu_started_at": START,
            "qemu_exit_code": 0,
            "vm_stop_reason": "requested",
        }
        cleanup = {"complete": True, "detail": "fixture"}
        self.guard = {
            "event": "finished",
            "run_id": RUN_ID,
            "error": None,
            "cleanup": cleanup,
            "metrics": metrics,
        }
        self.data = {
            **worker,
            "mode": "run",
            "backend": "qemu-tcg",
            "requested_artifacts": ["report"],
            "worker_result": worker,
            "worker_transport_exit_code": 0,
            "timestamps": {"started_at": START, "ended_at": END},
            "cleanup": cleanup,
            "checks": [{"ok": True}],
            "metrics": {"accelerator": "tcg", **metrics},
        }
        write(
            self.result / "doctor.json",
            {**proof, "status": "ready", "checks": [{"ok": True}]},
        )
        write(self.result / "result.json", worker)
        write(self.result / "metadata.json", self.data)
        write(self.result / "vm.json", self.guard)

    def assert_held(self):
        receipt = recover_guest(self.attempt)
        self.assertIs(receipt["held"], True)
        self.assertIs(receipt["cleanup_confirmed"], False)
        self.assertNotEqual(receipt["exit_code"], 0)
        return receipt

    def test_zero_exit_alone_is_held_and_repeat_never_runs(self):
        self.harness.write_text(
            "#!/bin/sh\n[ -f request.json ] || exit 9\n"
            'printf "%s\\n" "$@" "$MACOS_RUN_RESULTS_DIR" "$MACOS_RUN_CONFIG" '
            '"${DISPATCHER_SENTINEL-unset}" "${MACOS_RUN_ALLOWED_REPOS-unset}"\n'
        )
        with patch.dict(
            os.environ,
            {"DISPATCHER_SENTINEL": "secret", "MACOS_RUN_ALLOWED_REPOS": "other"},
        ):
            receipt = self.dispatch()
        self.assertTrue(receipt["held"])
        self.assertEqual(receipt["status"], "unknown")
        self.assertEqual(
            (self.attempt / "dispatcher.out").read_text().splitlines(),
            [
                "run",
                "--repo",
                REPO,
                "--ref",
                self.job.ref,
                "--script",
                "ci/ui.sh",
                "--timeout",
                "10",
                "--artifacts",
                "report",
                str(self.attempt / "results"),
                str(self.config),
                "unset",
                "unset",
            ],
        )
        self.assertEqual(
            json.loads((self.attempt / "receipt.json").read_bytes()), receipt
        )
        with patch("subprocess.Popen", side_effect=AssertionError("replay")):
            with self.assertRaises(FileExistsError):
                self.dispatch()
            self.assert_held()

    def test_preflight_requires_exact_allowlist_and_owner_inputs(self):
        for value in (
            REPO + "/",
            REPO.upper(),
            "",
            "https://other.invalid/org/reviewed.git",
        ):
            self.config.write_text(f"MACOS_RUN_ALLOWED_REPOS='{value}'\n")
            with self.assertRaises(ValueError):
                self.dispatch()
        self.assertFalse(self.attempt.exists())
        with self.assertRaises(ValueError):
            run_guest(
                self.attempt, self.job, harness=Path("relative"), config=self.config
            )

    def test_unsafe_requests(self):
        for repo in (
            "file:///tmp/repo",
            "https://user@example.invalid/a",
            REPO + "?token=x",
        ):
            with self.assertRaises(ValueError):
                GuestRequest(repo, SHA, "ci/test.sh")
        for ref in ("main", "f" * 6, "--all", "0" * 41):
            with self.assertRaises(ValueError):
                GuestRequest(REPO, ref, "ci/test.sh")
        for path in (
            "../x",
            "bad name",
            "/etc/passwd",
            ".git/HEAD",
            "a;touch",
            "x/./file",
        ):
            with self.assertRaises(ValueError):
                GuestRequest(REPO, SHA, path)
            with self.assertRaises(ValueError):
                GuestRequest(REPO, SHA, "ci/test.sh", (path,))
        with self.assertRaises(ValueError):
            GuestRequest(REPO, SHA, "test.sh", timeout=True)

    def test_outer_deadline_is_distinct_from_test_timeout(self):
        self.harness.write_text("#!/bin/sh\nexec /bin/sleep 20\n")
        receipt = self.dispatch(deadline=1)
        self.assertEqual(
            (receipt["status"], receipt["exit_code"]), ("dispatcher_timeout", 71)
        )
        self.assertTrue(receipt["held"])

    def test_positive_receipts_require_both_cleanup_reports(self):
        for status, rc in (
            ("ok", 0),
            ("test_failed", 70),
            ("test_failed", 124),
            ("timeout", 124),
        ):
            self.fixture(status, rc)
            receipt = recover_guest(self.attempt)
            self.assertEqual((receipt["status"], receipt["exit_code"]), (status, rc))
            self.assertEqual(
                receipt["test_exit_code"], None if status == "timeout" else rc
            )
            self.assertEqual(receipt["resolved_sha"], SHA)
            self.assertIs(receipt["cleanup_confirmed"], True)
            self.assertFalse(receipt["held"])
            self.assertNotIn("container_id", receipt)
            self.assertNotIn("release", receipt)

    def test_caller_disconnected_recovery_is_read_only(self):
        self.fixture()
        (self.attempt / "supervisor.json").unlink()
        files = {p: p.read_bytes() for p in self.attempt.rglob("*") if p.is_file()}
        with patch("subprocess.Popen", side_effect=AssertionError("no replay")):
            self.assertFalse(recover_guest(self.attempt)["held"])
            self.assertFalse(recover_guest(self.attempt)["held"])
        self.assertEqual(
            files, {p: p.read_bytes() for p in self.attempt.rglob("*") if p.is_file()}
        )

    def test_active_or_ambiguous_runs_stay_held(self):
        self.fixture()
        active = self.result / ".active"
        active.touch()
        self.assert_held()
        active.unlink()
        fd = os.open(self.attempt, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.assert_held()
        finally:
            os.close(fd)
        (self.result.parent / "another").mkdir()
        self.assert_held()

    def test_failed_or_missing_guardian_report_holds_even_after_pass(self):
        self.fixture()
        for change in (
            {"cleanup": {"complete": False}},
            {"event": "launched"},
            {"run_id": "20261219T081500Z-222222222222"},
            {"error": "lease expired"},
            {"metrics": {}},
        ):
            write(self.result / "vm.json", {**self.guard, **change})
            self.assert_held()
        write(
            self.result / "vm.json",
            {k: v for k, v in self.guard.items() if k != "run_id"},
        )
        self.assert_held()
        (self.result / "vm.json").unlink()
        self.assert_held()

    def test_false_evidence_and_mismatches_stay_held(self):
        self.fixture()
        for change in (
            {"protocol": True},
            {"worker_transport_exit_code": False},
            {"backend": "docker"},
            {"status": "unknown"},
            {"exit_code": False},
            {"repo": REPO + "/"},
            {"requested_ref": "abcdef0"},
            {"script": "wrong.sh"},
            {"resolved_sha": "a" * 40},
            {"test_exit_code": 2},
            {"evidence_kind": "transport_double"},
            {"checks": [{"ok": False}]},
            {"cleanup": {"complete": False}},
            {"worker": {"uname_s": "Linux"}},
            {"run_id": "wrong"},
            {"timestamps": {"started_at": START, "ended_at": None}},
        ):
            with self.subTest(change=change):
                write(self.result / "metadata.json", {**self.data, **change})
                self.assert_held()

    def test_cancelled_and_unknown_outcomes_stay_held(self):
        self.fixture("cancelled", 130)
        self.assertEqual(self.assert_held()["status"], "cancelled")
        self.fixture("backend_unavailable", 69)
        self.assertEqual(self.assert_held()["status"], "backend_unavailable")
        self.fixture()
        for state in (
            "cancelled",
            "deadline_exceeded",
            "dispatcher_error",
            "unrecognized",
        ):
            write(self.attempt / "supervisor.json", {"state": state, "returncode": 0})
            self.assert_held()

    def test_malformed_duplicate_or_linked_evidence_holds(self):
        self.fixture()
        path = self.result / "metadata.json"
        for text in ("{", "[]", '{"protocol":1,"protocol":1}'):
            path.write_text(text)
            self.assert_held()
        external = self.root / "external"
        write(external, self.data)
        path.unlink()
        path.symlink_to(external)
        self.assert_held()

    def test_output_sizes_and_links_validated(self):
        self.fixture()
        output = self.result / "artifacts/report/test.txt"
        output.write_text("shortened")
        self.assert_held()
        output.unlink()
        self.assert_held()
        external = self.root / "external"
        external.write_text("hello")
        output.symlink_to(external)
        self.assert_held()

    def test_success_cannot_hide_an_omitted_or_missing_request(self):
        self.fixture()
        self.data["requested_artifacts"].append("build.json")
        write(self.result / "metadata.json", self.data)
        self.assert_held()
        self.data["requested_artifacts"] = ["report"]
        worker = self.data["worker_result"]
        worker["missing_artifacts"] = ["report"]
        write(self.result / "result.json", worker)
        write(self.result / "metadata.json", self.data)
        self.assert_held()

    def test_cli_recovery_reads_existing_receipt_inputs(self):
        self.fixture("test_failed", 42)
        p = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools/run_experimental_guest.py"),
                "recover",
                "--attempt",
                str(self.attempt),
            ],
            env={"PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1"},
            capture_output=True,
            check=False,
            timeout=10,
        )
        self.assertEqual(p.returncode, 42, p.stderr)
        self.assertEqual(json.loads(p.stdout)["status"], "test_failed")
