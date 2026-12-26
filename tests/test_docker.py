"""Exercise Docker command construction without a daemon or external processes."""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from roplu.state.config import IMAGE
from roplu.execution.docker import Docker
from roplu.execution.local_engine import LocalEngine
from roplu.execution.preflight import PreflightError

ATTEMPT = "a" * 32
CID = "c" * 64
NAME = f"roplu-{ATTEMPT}"
LIMITS = dict(memory_mb=128, cpus=0.5, pids=48, timeout_s=12)


class DockerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cli = self.enterContext(patch.object(LocalEngine, "command"))
        self.enterContext(
            patch("roplu.execution.local_engine.shutil.which", return_value="/docker")
        )
        self.enterContext(patch.object(Path, "is_socket", return_value=True))
        self.enterContext(patch.object(Path, "read_text", return_value="wrapper"))
        self.enterContext(
            patch.dict("os.environ", {"DOCKER_HOST": "unix:///local"}, clear=True)
        )
        self.cli.return_value = "daemon"
        self.engine = Docker()
        self.cli.reset_mock()
        self.record = [CID, "/" + NAME, ATTEMPT, IMAGE, "exited", 1, False, ""]

    def observe(self, status: str = "exited") -> None:
        self.record[4:7] = [status, int(status == "exited"), status == "running"]
        self.cli.side_effect = [
            "daemon",
            CID,
            "daemon",
            json.dumps(self.record),
            "daemon",
            "",
        ]

    def create(self) -> None:
        self.cli.side_effect = ["daemon", CID, "daemon"]
        self.assertEqual(self.engine.create(ATTEMPT, LIMITS), CID)

    def test_profile_and_single_start(self) -> None:
        self.create()
        args = self.cli.call_args_list[1].args
        self.assertEqual(args[-5:], ("--entrypoint", "node", IMAGE, "-e", "wrapper"))
        for flag in (
            "--pull=never",
            "--restart=no",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--memory=128m",
            "--memory-swap=128m",
            "--cpus=0.5",
            "--pids-limit=48",
            "--interactive",
            "--name=" + NAME,
            "--label=roplu.attempt=" + ATTEMPT,
            "--env=ROPLU_ATTEMPT=" + ATTEMPT,
            "--log-driver=json-file",
            "--log-opt=max-size=16k",
            "--log-opt=max-file=1",
            # A host default of compress=true cannot start a one-file log.
            "--log-opt=compress=false",
        ):
            self.assertIn(flag, args)
        self.assertFalse(
            any(
                x.startswith(("--rm", "--mount", "--volume", "--privileged"))
                for x in args
            )
        )
        self.observe("created")
        self.engine.start(CID, b"input", 12)
        self.cli.assert_called_with(
            "container",
            "start",
            "--attach",
            "--interactive",
            CID,
            payload=b"input",
            timeout=12,
            attach=True,
        )
        with self.assertRaises(RuntimeError):
            self.engine.start(CID, b"input", 12)

    def test_affected_engine_refuses_new_work_but_closes_existing(self) -> None:
        self.cli.side_effect = ['["daemon","24.0.2"]']
        with self.assertRaises(PreflightError) as caught:
            self.engine.preflight()
        self.assertEqual(caught.exception.code, "docker_engine_version_unsupported")
        self.assertIn("24.0.3", str(caught.exception))
        self.assertEqual(self.cli.call_count, 1)
        # Cleanup asks only for the engine identity, so a refusal cannot strand it.
        self.observe()
        self.engine.remove(ATTEMPT, CID)
        self.cli.assert_called_with("container", "rm", CID)

    def test_observation_for_a_drain_checks_all_but_the_release(self) -> None:
        self.cli.side_effect = ["daemon", "linux/amd64", "daemon"]
        self.assertEqual(self.engine.observe(), "linux/amd64")
        engine = ("info", "--format", "{{.ID}}")
        image = ("image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", IMAGE)
        self.assertEqual(
            [call.args for call in self.cli.call_args_list], [engine, image, engine]
        )
        for replies in (["other"], ["daemon", "linux/amd64", "other"]):
            with self.subTest(replies=replies):
                self.cli.side_effect = replies
                with self.assertRaises(PreflightError) as caught:
                    self.engine.observe()
                self.assertEqual(caught.exception.code, "docker_engine_changed")

    def test_exact_recovery_and_exit(self) -> None:
        self.observe()
        result = self.engine.inspect(ATTEMPT, None)
        self.assertIn("name=^/" + NAME + "$", self.cli.call_args_list[1].args)
        self.assertEqual(
            result,
            dict(
                container_id=CID,
                attempt_id=ATTEMPT,
                status="exited",
                exit_code=1,
                daemon_id="daemon",
            ),
        )

    def test_log_is_returned_as_printed_by_the_original_engine(self) -> None:
        with patch.object(self.engine, "output", return_value=b" \xff\n\n") as output:
            self.cli.side_effect = ["daemon"]
            self.assertEqual(self.engine.read_log(CID), b" \xff\n\n")
            output.assert_called_once_with("container", "logs", CID)
            for change in ("other", RuntimeError(), TimeoutError()):
                self.cli.side_effect = [change]
                with self.subTest(change=change):
                    with self.assertRaises((OSError, RuntimeError)):
                        self.engine.read_log(CID)
            with self.assertRaises(ValueError):
                self.engine.read_log(CID[:12])

    def test_only_a_container_created_without_a_log_has_none(self) -> None:
        with patch.object(self.engine, "output", side_effect=RuntimeError):
            # The way every release up to 0.3.2 created its containers.
            self.cli.side_effect = ["none", "daemon"]
            self.assertEqual(self.engine.read_log(CID), b"")
            self.assertEqual(
                self.cli.call_args_list[0].args,
                ("container", "inspect", "--format")
                + ("{{.HostConfig.LogConfig.Type}}", CID),
            )
            # The connection can fail once and be back for the next question.
            for replies in (
                ["json-file", "daemon"],
                ["", "daemon"],
                ["none", "other"],
                [RuntimeError()],
                [TimeoutError()],
            ):
                self.cli.side_effect = replies
                with self.subTest(replies=replies):
                    with self.assertRaises((OSError, RuntimeError)):
                        self.engine.read_log(CID)
        with patch.object(self.engine, "output", side_effect=TimeoutError):
            self.cli.side_effect = AssertionError("no second question")
            with self.assertRaises(TimeoutError):
                self.engine.read_log(CID)

    def test_absence_requires_success_and_same_daemon(self) -> None:
        self.cli.side_effect = ["daemon", "", "daemon"]
        self.assertIsNone(self.engine.inspect(ATTEMPT, CID))
        self.cli.assert_any_call(
            "container",
            "ls",
            "-a",
            "--no-trunc",
            "--filter",
            "id=" + CID,
            "--format",
            "{{.ID}}",
        )
        for reply in ("d" * 64, CID + "\n" + CID, "bad", RuntimeError()):
            self.cli.side_effect = ["daemon", reply, "daemon"]
            with self.assertRaises(RuntimeError):
                self.engine.inspect(ATTEMPT, CID)
        self.cli.side_effect = ["daemon", "", "changed"]
        with self.assertRaises(RuntimeError):
            self.engine.inspect(ATTEMPT, CID)

    def test_bad_observations_block_mutations(self) -> None:
        for index, bad in enumerate(
            ("d" * 64, "wrong", "b" * 32, "other", "paused", True, True, "error")
        ):
            record = self.record.copy()
            record[index] = bad
            for action in (self.engine.stop, self.engine.remove):
                self.cli.side_effect = [
                    "daemon",
                    CID,
                    "daemon",
                    json.dumps(record),
                    "daemon",
                ]
                with self.assertRaises(RuntimeError):
                    action(ATTEMPT, CID)
        self.cli.side_effect = ["daemon", CID, "daemon", "{", "daemon"]
        with self.assertRaises(RuntimeError):
            self.engine.inspect(ATTEMPT, CID)

    def test_recheck_before_stop_and_nonforced_remove(self) -> None:
        self.observe("running")
        with self.assertRaises(RuntimeError):
            self.engine.remove(ATTEMPT, CID)
        self.observe("running")
        self.engine.stop(ATTEMPT, CID)
        self.cli.assert_called_with("container", "stop", "--timeout=2", CID)
        self.observe()
        self.engine.remove(ATTEMPT, CID)
        self.cli.assert_called_with("container", "rm", CID)

    def test_attachment_timeout_consumes_dispatch(self) -> None:
        self.create()
        self.record[4:7] = ["created", 0, False]
        self.cli.side_effect = [
            "daemon",
            CID,
            "daemon",
            json.dumps(self.record),
            "daemon",
            TimeoutError(),
        ]
        with self.assertRaises(TimeoutError):
            self.engine.start(CID, b"input", 12)
        with self.assertRaises(RuntimeError):
            self.engine.start(CID, b"input", 12)

    def test_reject_invalid_selectors_and_quotas_before_cli(self) -> None:
        with self.assertRaises(ValueError):
            self.engine.inspect(ATTEMPT, CID[:12])
        with self.assertRaises(ValueError):
            self.engine.inspect(".*", None)
        for pids in (-1, 19, 1025):
            with self.subTest(pids=pids), self.assertRaises(ValueError):
                self.engine.create(ATTEMPT, {**LIMITS, "pids": pids})
        self.cli.assert_not_called()
        for pids in (20, 1024):
            with self.subTest(pids=pids):
                self.cli.side_effect = ["daemon", CID, "daemon"]
                self.engine.create(ATTEMPT, {**LIMITS, "pids": pids})
                args = self.cli.call_args_list[-2].args
                self.assertIn(f"--pids-limit={pids}", args)
