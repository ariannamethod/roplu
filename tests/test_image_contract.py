"""Check the standalone image against the host worker without a Docker daemon."""

import io
import json
import tarfile
import tomllib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from roplu.execution.docker import AMD64_CONFIG, Docker
from roplu.execution.local_engine import LocalEngine
from roplu.provisioning.worker_bundle import add_worker_files
from roplu.state import config
from roplu.state.config import IMAGE

ROOT = Path(__file__).resolve().parents[1]
RECIPE = ROOT / "deployment/worker.Dockerfile"
WORKER = "src/roplu/worker.cjs"
TARGET = "/opt/roplu/worker.cjs"
PINS = ROOT / "src/roplu/state/worker.toml"


def instructions(path: Path) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


class ImageContractTests(unittest.TestCase):
    def test_release_pins_match_all_image_consumers(self) -> None:
        node = {"index": IMAGE, "amd64_config": AMD64_CONFIG}
        self.assertEqual(
            tomllib.loads(PINS.read_text(encoding="utf-8")), {"node": node}
        )
        self.assertRegex(AMD64_CONFIG, r"^sha256:[0-9a-f]{64}$")
        provider = ROOT / "deployment/provider-cfcontainer/Dockerfile"
        self.assertEqual(instructions(provider)[0], f"FROM docker.io/library/{IMAGE}")
        check = instructions(ROOT / "deployment/vm/check.sh")
        self.assertEqual(
            [line for line in check if line.startswith("image=")],
            [f"image={AMD64_CONFIG}"],
        )

    def test_worker_bundle_contains_exact_release_pins(self) -> None:
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w") as archive:
            add_worker_files(archive, ROOT / "src/roplu")
        data.seek(0)
        with tarfile.open(fileobj=data, mode="r") as archive:
            member = archive.extractfile("roplu/state/worker.toml")
            assert member is not None
            self.assertEqual(member.read(), PINS.read_bytes())

    def test_operator_settings_cannot_redirect_the_worker(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "worker.toml"
            path.write_text("[node]\nindex = 'node:latest'\n", encoding="utf-8")
            with patch.dict(
                "os.environ",
                {"ROPLU_IMAGE": "node:latest", "ROPLU_WORKER_CONFIG": str(path)},
            ):
                self.assertEqual(config._worker_pins(), (IMAGE, AMD64_CONFIG))
            with self.assertRaises(ValueError):
                config.load_config(path)
            for key in ("image", "index", "amd64_config"):
                with self.subTest(key=key):
                    path.write_text(f"[roplu]\n{key} = 'override'\n", encoding="utf-8")
                    with self.assertRaises(ValueError):
                        config.load_config(path)

    def test_invalid_packaged_pins_fail_closed(self) -> None:
        text = f'[node]\nindex = "{IMAGE}"\namd64_config = "{AMD64_CONFIG}"\n'
        invalid = [
            "",
            "node = false",
            text + "[other]\n",
            text + "extra = true\n",
            text + "index = false\n",
            text.replace('index = "' + IMAGE + '"', ""),
            text.replace('amd64_config = "' + AMD64_CONFIG + '"', ""),
            text.replace(f'"{IMAGE}"', "true"),
            text.replace(f'"{AMD64_CONFIG}"', "1"),
            text.replace(IMAGE, "node:latest"),
            text.replace(IMAGE, "other/" + IMAGE),
            text.replace(IMAGE, IMAGE.upper()),
            text.replace(IMAGE, IMAGE + r"\n"),
            text.replace(AMD64_CONFIG, AMD64_CONFIG[:-1]),
            text.replace(AMD64_CONFIG, AMD64_CONFIG + "0"),
            text.replace(AMD64_CONFIG, AMD64_CONFIG.upper()),
            text.replace(AMD64_CONFIG, IMAGE),
            text + "#" * (64 * 1024),
        ]
        with (
            TemporaryDirectory() as tmp,
            patch.object(config, "files", return_value=Path(tmp)),
        ):
            with self.assertRaisesRegex(ValueError, r"worker\.toml"):
                config._worker_pins()
            for i, raw in enumerate([b"\xff", *(x.encode() for x in invalid)]):
                with self.subTest(case=i):
                    (Path(tmp) / "worker.toml").write_bytes(raw)
                    with self.assertRaisesRegex(ValueError, r"worker\.toml"):
                        config._worker_pins()

    def test_only_worker_and_license_files_enter_context(self) -> None:
        inputs = ("LICENSE", "NOTICE", WORKER)
        rules = instructions(RECIPE.with_name(RECIPE.name + ".dockerignore"))
        self.assertEqual(rules[0], "**")
        self.assertCountEqual(rules[1:], ["!" + name for name in inputs])
        for name in inputs:
            with self.subTest(name=name):
                source = ROOT / name
                self.assertTrue(source.is_file())
                self.assertEqual(source.resolve(), source)
                self.assertTrue(source.stat().st_size)

    def test_pinned_base_and_traversable_worker_directory(self) -> None:
        recipe = instructions(RECIPE)
        self.assertRegex(IMAGE, r"^node@sha256:[0-9a-f]{64}$")
        self.assertEqual(recipe[0], f"FROM {IMAGE}")
        # Create the directory before COPY. Mode 0444 belongs on files only.
        # A directory without execute bits would prevent UID 1000 reaching Node's script.
        self.assertEqual(
            [line.split() for line in recipe[1:-3]],
            [
                ["WORKDIR", "/opt/roplu"],
                ["COPY", "--chmod=0444", "LICENSE", "NOTICE", "/opt/roplu/"],
                ["COPY", "--chmod=0444", WORKER, TARGET],
            ],
        )

    def test_standalone_and_host_use_same_non_root_worker(self) -> None:
        workdir, user, entrypoint = instructions(RECIPE)[-3:]
        self.assertEqual(workdir, "WORKDIR /tmp")
        self.assertEqual(user, "USER 1000:1000")
        directive, arguments = entrypoint.split(maxsplit=1)
        self.assertEqual(directive, "ENTRYPOINT")
        self.assertEqual(json.loads(arguments), ["node", TARGET])

        with (
            patch.object(LocalEngine, "__init__", return_value=None),
            patch.object(LocalEngine, "verify"),
            patch.object(LocalEngine, "command", return_value="c" * 64) as command,
        ):
            Docker().create("a" * 32, {"memory_mb": 128, "cpus": 0.5, "pids": 48})
        args = command.call_args.args
        self.assertIn("--user=1000:1000", args)
        self.assertIn("--workdir=/tmp", args)
        script = (ROOT / WORKER).read_text(encoding="utf-8")
        self.assertEqual(args[-5:], ("--entrypoint", "node", IMAGE, "-e", script))
