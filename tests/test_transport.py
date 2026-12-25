"""Engine transport must stay on the selected local socket."""

import os
import unittest
from unittest.mock import patch
from subprocess import DEVNULL, PIPE, CompletedProcess, TimeoutExpired
from roplu.execution.local_engine import LocalEngine


class TransportTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(
            os.environ, {"DOCKER_HOST": "unix:///synthetic.sock"}, clear=True
        )
        env.start()
        self.addCleanup(env.stop)
        for name, value in (
            ("shutil.which", "/test/docker"),
            ("pathlib.Path.is_socket", True),
        ):
            p = patch(name, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    @patch("subprocess.run")
    def test_rejects_remote_before_docker_call(self, run):
        os.environ["DOCKER_HOST"] = "tcp://example.invalid:2345"
        with self.assertRaises(ValueError):
            LocalEngine()
        run.assert_not_called()

    @patch("subprocess.run")
    def test_engine_change_stops_operations(self, run):
        run.side_effect = [
            CompletedProcess([], 0, b"first"),
            CompletedProcess([], 0, b"other"),
        ]
        engine = LocalEngine()
        with self.assertRaises(RuntimeError):
            engine.verify()
        args, kwargs = run.call_args
        self.assertEqual(
            args[0][:3], ["/test/docker", "--host", "unix:///synthetic.sock"]
        )
        self.assertNotIn("DOCKER_HOST", kwargs["env"])
        self.assertGreater(kwargs["timeout"], 0)

    @patch("subprocess.run")
    def test_output_keeps_every_byte_and_refuses_an_oversized_answer(self, run):
        run.return_value = CompletedProcess([], 0, b"first")
        engine = LocalEngine()
        run.return_value = CompletedProcess([], 0, b"  \xff \n\n")
        self.assertEqual(engine.output("container", "logs"), b"  \xff \n\n")
        streams = run.call_args.kwargs
        self.assertEqual((streams["stdout"], streams["stderr"]), (PIPE, DEVNULL))
        run.return_value = CompletedProcess([], 0, b"\n" * 65537)
        with self.assertRaises(RuntimeError):
            engine.output("container", "logs")

    @patch("subprocess.run")
    def test_attached_start_gets_the_input_and_its_own_limit(self, run):
        run.return_value = CompletedProcess([], 0, b"first")
        engine = LocalEngine()
        # The CLI exits like the test here, so 1 is not a failed start.
        run.return_value = CompletedProcess([], 1)
        options = dict(payload=b"input", timeout=60, attach=True)
        self.assertEqual(engine.command("container", "start", **options), "")
        given = run.call_args.kwargs
        self.assertEqual((given["input"], given["timeout"]), (b"input", 60))
        self.assertEqual((given["stdout"], given["stderr"]), (DEVNULL, DEVNULL))

    @patch("subprocess.run")
    def test_failures_are_unknown(self, run):
        for effect, exc in [
            (TimeoutExpired([], 10), TimeoutError),
            (OSError("synthetic"), RuntimeError),
            (CompletedProcess([], 1, b""), RuntimeError),
        ]:
            run.side_effect = [effect]
            with self.assertRaises(exc):
                LocalEngine()
