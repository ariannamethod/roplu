"""First-use diagnostics exercise the real preflight with bounded fake transport."""

import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from roplu import cli
from roplu.execution import attempts
from roplu.state.config import AMD64_CONFIG, IMAGE, Config
from roplu.state.db import Database
from roplu.workers import registry

_SECRET = "do-not-disclose"
_SOCKET = f"unix:///private/{_SECRET}.sock"


def reply(text: str = "private-daemon", code: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], code, text.encode(), _SECRET.encode())


def engine(
    version: str = "29.10.1", identity: str = "private-daemon"
) -> subprocess.CompletedProcess:
    return reply(json.dumps([identity, version]))


class DoctorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.home = self.root / "state"
        self.enterContext(
            patch.dict(
                os.environ,
                {"DOCKER_HOST": _SOCKET, "DOCKER_CONFIG": f"/private/{_SECRET}"},
                clear=True,
            )
        )
        self.which = self.enterContext(
            patch(
                "roplu.execution.local_engine.shutil.which",
                return_value=f"/{_SECRET}/docker",
            )
        )
        self.socket = self.enterContext(
            patch.object(Path, "is_socket", return_value=True)
        )
        self.run = self.enterContext(patch("subprocess.run"))
        self.database = self.enterContext(
            patch.object(
                cli, "Database", side_effect=AssertionError("doctor opened state")
            )
        )

    def invoke(self, *, code: int = 3) -> dict:
        out, err = io.StringIO(), io.StringIO()
        existed = self.home.exists()
        with redirect_stdout(out), redirect_stderr(err):
            result = cli.main(["--home", str(self.home), "--json", "doctor"])
        self.assertEqual(result, code, err.getvalue())
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(self.home.exists(), existed)
        self.database.assert_not_called()
        for secret in (_SECRET, str(self.root), "private-daemon"):
            self.assertNotIn(secret, out.getvalue())
        report = json.loads(out.getvalue())
        self.assertEqual(report["schema"], "roplu.doctor.v1")
        self.assertEqual(report["backend"], "docker")
        self.assertEqual(report["image"], IMAGE)
        self.assertEqual(report["ready"], code == 0)
        if code:
            self.assertIsNone(report["platform"])
        self.assertLessEqual(self.run.call_count, 6)
        for invocation in self.run.call_args_list:
            command = invocation.args[0]
            args = command[3:] if command[1:2] == ["--host"] else command[1:]
            self.assertIn(
                args[:2],
                [["info", "--format"], ["context", "inspect"], ["image", "inspect"]],
            )
            if args[0] == "image":
                self.assertIn(args[-1], (IMAGE, AMD64_CONFIG))
            self.assertEqual(invocation.kwargs["timeout"], 10)
            self.assertIsNone(invocation.kwargs["input"])
            self.assertEqual(invocation.kwargs["stderr"], subprocess.DEVNULL)
            self.assertNotIn("shell", invocation.kwargs)
        return report

    def failure(self, name: str, code: str, status: str = "UNKNOWN") -> dict:
        report = self.invoke()
        rows = report["checks"]
        names = [row["name"] for row in rows]
        index = names.index(name)
        self.assertTrue(all(row["status"] == "PASS" for row in rows[:index]))
        self.assertEqual((rows[index]["status"], rows[index]["code"]), (status, code))
        self.assertTrue(rows[index]["next_step"])
        self.assertTrue(all(row["status"] == "SKIP" for row in rows[index + 1 :]))
        return report

    def test_success_preserves_existing_keys_and_does_not_initialize_state(
        self,
    ) -> None:
        for platform in ("linux/arm64", "linux/amd64"):
            with self.subTest(platform=platform):
                self.run.reset_mock()
                self.run.side_effect = [reply(), engine(), reply(platform), reply()]
                report = self.invoke(code=0)
                self.assertEqual(
                    {key: report[key] for key in ("backend", "image", "platform")},
                    {"backend": "docker", "image": IMAGE, "platform": platform},
                )
                self.assertEqual(
                    [row["status"] for row in report["checks"]], ["PASS"] * 4
                )
                self.assertEqual(self.run.call_count, 4)

    def test_missing_cli_does_not_probe_docker(self) -> None:
        self.which.return_value = None
        self.failure("docker_cli", "docker_cli_missing", "FAIL")
        self.run.assert_not_called()
        self.socket.assert_not_called()

    def test_remote_or_malformed_endpoint_is_rejected_before_a_probe(self) -> None:
        for endpoint in (
            f"tcp://user:{_SECRET}@example.invalid:2375",
            f"ssh://{_SECRET}@example.invalid",
            f"unix://{_SECRET}/socket",
            f"unix:///socket?token={_SECRET}",
            f"unix:///socket#{_SECRET}",
            "http://[malformed",
        ):
            with self.subTest(endpoint=endpoint):
                os.environ["DOCKER_HOST"] = endpoint
                self.failure("docker_endpoint", "docker_endpoint_unsupported", "FAIL")
                self.run.assert_not_called()
        self.socket.assert_not_called()

    def test_unavailable_socket_does_not_probe_engine(self) -> None:
        self.socket.return_value = False
        self.failure("docker_endpoint", "docker_socket_unavailable")
        self.run.assert_not_called()

    def test_unreadable_context_stops_before_engine_and_image(self) -> None:
        os.environ["DOCKER_CONTEXT"] = _SECRET
        self.run.return_value = reply(_SECRET, 1)
        self.failure("docker_endpoint", "docker_context_unavailable")
        self.assertEqual(self.run.call_count, 1)
        self.assertEqual(self.run.call_args.args[0][1:3], ["context", "inspect"])

    def test_context_precedence_is_preserved_and_later_probes_are_pinned(self) -> None:
        os.environ["DOCKER_CONTEXT"] = _SECRET
        os.environ["DOCKER_HOST"] = f"tcp://{_SECRET}@example.invalid"
        observations = iter(
            [reply(_SOCKET), reply(), engine(), reply("linux/arm64"), reply()]
        )
        environments = []

        def observe(command, **kwargs):
            environments.append(kwargs["env"].copy())
            return next(observations)

        self.run.side_effect = observe
        self.invoke(code=0)
        self.assertEqual(self.run.call_count, 5)
        self.assertEqual(environments[0]["DOCKER_CONTEXT"], _SECRET)
        for invocation, environment in zip(
            self.run.call_args_list[1:], environments[1:]
        ):
            self.assertEqual(invocation.args[0][1:3], ["--host", _SOCKET])
            self.assertNotIn("DOCKER_CONTEXT", environment)
            self.assertNotIn("DOCKER_HOST", environment)

    def test_engine_failures_remain_unknown_and_skip_image(self) -> None:
        for observation in (
            reply(_SECRET, 1),
            OSError(_SECRET),
            subprocess.TimeoutExpired(_SECRET, 10),
            subprocess.CompletedProcess([], 0, b"\xff"),
        ):
            with self.subTest(observation=type(observation).__name__):
                self.run.reset_mock()
                self.run.side_effect = [observation]
                self.failure("docker_engine", "docker_engine_unavailable")
                self.assertEqual(self.run.call_count, 1)

    def test_empty_or_malformed_engine_identity_is_unverified(self) -> None:
        for identity in ("", f"one\n{_SECRET}"):
            with self.subTest(identity=identity):
                self.run.reset_mock()
                self.run.side_effect = [reply(identity)]
                self.failure("docker_engine", "docker_engine_identity_unverified")
                self.assertEqual(self.run.call_count, 1)

    def test_engine_versions_that_can_misreport_a_crash_are_refused(self) -> None:
        for version in (
            "24.0.0",
            "24.0.1",
            "24.0.2",
            "24.0.2+azure-1",
            "24.0.2-1~deb12u1",
            "24.0.0-rc.2",
        ):
            with self.subTest(version=version):
                self.run.reset_mock()
                self.run.side_effect = [reply(), engine(version)]
                report = self.failure(
                    "docker_engine", "docker_engine_version_unsupported", "FAIL"
                )
                self.assertIn("24.0.3", report["checks"][2]["next_step"])
                self.assertEqual(self.run.call_count, 2)
        for version in (
            "20.10.24+dfsg1",
            "23.0.6",
            "24.0.3",
            "24.0.3+azure-1",
            "24.0.20",
            "24.1.0",
            "28.0.0-rc.1",
            "29.0.0-dev",
        ):
            with self.subTest(version=version):
                self.run.reset_mock()
                self.run.side_effect = [
                    reply(),
                    engine(version),
                    reply("linux/arm64"),
                    reply(),
                ]
                self.invoke(code=0)

    def test_unrecognized_engine_version_is_not_a_pass(self) -> None:
        for version in (
            "v24.0.2",
            " 24.0.2",
            "5:24.0.2-1",
            "24.0.2garbage",
            "24.0",
            "24.0.2.1",
            "24.0.3-rc.1",  # Possibly from before the fix, which came with 24.0.3.
            "24.0.3~rc.1",
            "24.0.3-rc.1.vendor",
            "24.0.3-preview.1",
            "24.0.3-1",  # A package revision looks the same.
            "24.0.3+!",
            "24.0.3+..",
            "29.10.2+",
            "29.10.2+ ",
            "development",
            "   ",
        ):
            with self.subTest(version=version):
                self.run.reset_mock()
                self.run.side_effect = [reply(), engine(version)]
                report = self.failure(
                    "docker_engine", "docker_engine_version_unverified"
                )
                # Someone on 24.0.3-1 already has "24.0.3 or later".
                self.assertIn("24.0.4", report["checks"][2]["next_step"])
                self.assertEqual(self.run.call_count, 2)

    def test_release_check_asks_for_the_server_version(self) -> None:
        self.run.side_effect = [reply(), engine(), reply("linux/arm64"), reply()]
        self.invoke(code=0)
        self.assertEqual(
            self.run.call_args_list[1].args[0][-3:],
            ["info", "--format", "[{{json .ID}},{{json .ServerVersion}}]"],
        )

    def refusal(self, *args: str) -> str:
        """Run a command that needs the engine and return why it could not."""
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(cli, "Database", Database),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            code = cli.main(["--home", str(self.home), *args])
        self.assertEqual((code, out.getvalue()), (3, ""))
        self.assertNotIn(_SECRET, err.getvalue())
        return err.getvalue()

    def test_other_commands_name_the_same_finding(self) -> None:
        for socket, observations, advice in (
            (True, [reply(), engine("24.0.2")], "upgrade Docker Engine to 24.0.3"),
            (True, [subprocess.TimeoutExpired(_SECRET, 10)], "Check docker info"),
            (False, [], "Start or restore access to the selected local Docker"),
        ):
            with self.subTest(advice=advice):
                self.socket.return_value = socket
                self.run.side_effect = observations
                self.assertIn(advice, self.refusal("demo"))

    def test_failed_withdrawal_is_unconfirmed_and_names_the_finding(self) -> None:
        db, key = self.dispatch()
        self.socket.return_value = False
        message = self.refusal("withdraw", key)
        self.assertTrue(message.startswith("Withdrawal unconfirmed. "), message)
        self.assertIn("Start or restore access to the selected local Docker", message)
        self.assertEqual(attempts.fetch(db, key)["phase"], "HOLD")

    def test_incomplete_engine_observation_is_unverified(self) -> None:
        for observation in (
            "private-daemon",
            '["private-daemon"]',
            '["private-daemon",""]',
            '["private-daemon",null]',
            '["","29.10.1"]',
            "7",
        ):
            with self.subTest(observation=observation):
                self.run.reset_mock()
                self.run.side_effect = [reply(), reply(observation)]
                self.failure("docker_engine", "docker_engine_identity_unverified")
                self.assertEqual(self.run.call_count, 2)

    def test_uncached_or_unreadable_image_is_not_reported_as_absent(self) -> None:
        self.run.side_effect = [
            reply(),
            engine(),
            reply(_SECRET, 1),
            reply(_SECRET, 1),
        ]
        report = self.failure("worker_image", "worker_image_unverified")
        self.assertNotIn("absent", report["checks"][-1]["message"])
        self.assertNotIn("missing", report["checks"][-1]["message"])
        self.assertEqual(self.run.call_count, 4)

    def test_image_timeout_is_unknown_without_retry(self) -> None:
        self.run.side_effect = [
            reply(),
            engine(),
            subprocess.TimeoutExpired(_SECRET, 10),
        ]
        self.failure("worker_image", "worker_image_unverified")
        self.assertEqual(self.run.call_count, 3)

    def test_exact_offline_amd64_image_retains_existing_fallback(self) -> None:
        self.run.side_effect = [
            reply(),
            engine(),
            reply(_SECRET, 1),
            reply("linux/amd64 " + AMD64_CONFIG),
            reply(),
        ]
        report = self.invoke(code=0)
        self.assertEqual(report["platform"], "linux/amd64")
        self.assertEqual(self.run.call_count, 5)

    def test_wrong_offline_image_identity_cannot_pass(self) -> None:
        self.run.side_effect = [
            reply(),
            engine(),
            reply(_SECRET, 1),
            reply("linux/amd64 sha256:" + "f" * 64),
        ]
        self.failure("worker_image", "worker_image_unverified")
        self.assertEqual(self.run.call_count, 4)

    def test_unsupported_image_platform_has_no_raw_metadata(self) -> None:
        self.run.side_effect = [reply(), engine(), reply("linux/" + _SECRET), reply()]
        self.failure("worker_image", "worker_image_platform_unsupported", "FAIL")
        self.assertEqual(self.run.call_count, 4)

    def test_engine_change_cannot_report_a_ready_image(self) -> None:
        for observations in (
            [reply(), engine(identity="another-daemon")],
            [reply(), engine(), reply("linux/arm64"), reply("another-daemon")],
            [
                reply(),
                engine(),
                reply(_SECRET, 1),
                reply("linux/amd64 " + AMD64_CONFIG),
                reply("another-daemon"),
            ],
        ):
            with self.subTest(probes=len(observations)):
                self.run.reset_mock()
                self.run.side_effect = observations
                self.failure("docker_engine", "docker_engine_changed", "FAIL")
                self.assertEqual(self.run.call_count, len(observations))

    def test_missing_identity_after_image_remains_unverified(self) -> None:
        self.run.side_effect = [reply(), engine(), reply("linux/arm64"), reply("")]
        self.failure("docker_engine", "docker_engine_identity_unverified")
        self.assertEqual(self.run.call_count, 4)

    def test_unclassified_failure_does_not_invent_passes_or_expose_exception(
        self,
    ) -> None:
        with patch.object(cli, "Docker", side_effect=RuntimeError(_SECRET)):
            report = self.invoke()
        self.assertEqual([row["status"] for row in report["checks"]], ["UNKNOWN"] * 4)
        self.run.assert_not_called()

    def dispatch(self) -> tuple[Database, str]:
        """Store an attempt whose dispatch began."""
        db = Database(self.home)
        registry.register(db, "node", "worker", "slot")
        key = attempts.reserve(
            db,
            "job",
            "slot",
            "sha256:" + "a" * 64,
            IMAGE,
            Config(self.home).limits(),
            "daemon",
        )
        attempts.starting(db, key)
        return db, key

    def test_existing_hold_and_state_bytes_are_unchanged(self) -> None:
        db, key = self.dispatch()
        attempts.bind(db, key, "b" * 64)
        attempts.running(db, key)
        terminal = {
            "attempt_id": key,
            "daemon_id": "daemon",
            "container_id": "b" * 64,
            "exit_code": 0,
            "outcome": "UNKNOWN",
        }
        attempts.stage(db, key, terminal, json.dumps(terminal).encode())
        attempts.hold(db, key, "cleanup unconfirmed")
        before = {
            path.name: path.read_bytes()
            for path in self.home.iterdir()
            if path.is_file()
        }
        self.which.return_value = None
        self.invoke()
        self.assertEqual(
            before,
            {
                path.name: path.read_bytes()
                for path in self.home.iterdir()
                if path.is_file()
            },
        )
        row = attempts.fetch(db, key)
        self.assertEqual((row["phase"], row["outcome"]), ("HOLD", "UNKNOWN"))

    def test_text_output_includes_one_specific_next_step(self) -> None:
        self.which.return_value = None
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["--home", str(self.home), "doctor"])
        self.assertEqual(code, 3)
        self.assertEqual(err.getvalue(), "")
        self.assertIn("[FAIL] docker_cli", out.getvalue())
        self.assertIn("Next: Install the Docker CLI", out.getvalue())
        self.assertEqual(out.getvalue().count("Next:"), 1)
        self.assertFalse(self.home.exists())

    def test_invalid_configuration_retains_exit_two_without_probing(self) -> None:
        config = self.root / "invalid.toml"
        config.write_text("[roplu]\ntimeout_s = 0\n", encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(
                ["--config", str(config), "--home", str(self.home), "--json", "doctor"]
            )
        self.assertEqual(code, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("error", json.loads(err.getvalue()))
        self.run.assert_not_called()
        self.which.assert_not_called()
        self.assertFalse(self.home.exists())


class DoctorProcessTests(unittest.TestCase):
    def test_fresh_shell_without_docker_gets_actionable_json_and_no_state(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            home = root / "state"
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "roplu",
                    "--home",
                    str(home),
                    "--json",
                    "doctor",
                ],
                env={
                    "PATH": str(root / "empty-bin"),
                    "PYTHONPATH": str(Path(cli.__file__).resolve().parents[1]),
                },
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(result.returncode, 3, result.stderr)
            self.assertEqual(result.stderr, "")
            report = json.loads(result.stdout)
            self.assertFalse(report["ready"])
            self.assertEqual(report["checks"][0]["code"], "docker_cli_missing")
            self.assertFalse(home.exists())
