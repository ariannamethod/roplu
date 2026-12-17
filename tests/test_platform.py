"""Synthetic platform metadata only. No Engine is contacted."""

import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import call, patch

from tools import check_platform


class PlatformTests(unittest.TestCase):
    def setUp(self) -> None:
        self.docker = self.enterContext(patch.object(check_platform, "Docker"))
        self.engine = self.docker.return_value
        self.engine.command.return_value = "linux/aarch64"
        self.engine.preflight.return_value = "linux/arm64"
        self.cpu = self.enterContext(patch("platform.machine", return_value="arm64"))
        self.enterContext(patch("platform.system", return_value="Darwin"))
        self.enterContext(patch("platform.python_version", return_value="3.12.0"))

    def observe(self, code: int) -> dict[str, str | None]:
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(check_platform.main(), code)
        self.assertNotIn("private", output.getvalue())
        return json.loads(output.getvalue())

    def test_native_metadata_only(self) -> None:
        self.assertEqual(
            self.observe(0),
            dict(
                host_os="darwin",
                host_cpu="arm64",
                python="3.12.0",
                docker_server="linux/arm64",
                docker_image="linux/arm64",
                architecture="native",
            ),
        )
        self.assertEqual(
            self.engine.method_calls,
            [
                call.command("info", "--format", "{{.OSType}}/{{.Architecture}}"),
                call.verify(),
                call.preflight(),
                call.verify(),
            ],
        )

    def test_amd64_alias(self) -> None:
        self.cpu.return_value = "AMD64"
        self.engine.command.return_value = "linux/x86_64"
        self.engine.preflight.return_value = "linux/amd64"
        self.assertEqual(self.observe(0)["architecture"], "native")

    def test_mismatch_at_either_boundary(self) -> None:
        self.engine.preflight.return_value = "linux/amd64"
        self.assertEqual(self.observe(1)["architecture"], "mismatched")
        self.engine.command.return_value = "linux/x86_64"
        self.assertEqual(self.observe(1)["architecture"], "mismatched")

    def test_no_engine(self) -> None:
        self.docker.side_effect = ValueError("private host")
        self.assertIsNone(self.observe(2)["docker_server"])

    def test_no_image(self) -> None:
        self.engine.preflight.side_effect = TimeoutError("private path")
        result = self.observe(2)
        self.assertEqual(result["docker_server"], "linux/arm64")
        self.assertIsNone(result["docker_image"])

    def test_reject_unrecognized_metadata(self) -> None:
        self.engine.command.return_value = "linux/arm64\nprivate"
        self.assertIsNone(self.observe(2)["docker_server"])

    def test_engine_change(self) -> None:
        self.engine.verify.side_effect = [None, RuntimeError("private identity")]
        self.assertIsNone(self.observe(2)["docker_image"])
