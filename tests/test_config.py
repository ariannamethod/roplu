"""Configuration contracts using only temporary files."""

import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from roplu.state.config import (
    IMAGE,
    Config,
    LimitsError,
    load_config,
    require_runnable,
    validate_limits,
)


class ConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.path = self.root / "config.toml"
        self.home = self.root / "state"

    def test_defaults_are_immutable_and_do_not_create_state(self) -> None:
        with patch.dict("os.environ", HOME=str(self.root)):
            config = load_config()
        self.assertEqual(config.home, self.root / ".local/share/roplu")
        self.assertEqual(config.heartbeat_ttl_s, 120)
        self.assertEqual(
            config.limits(),
            {"timeout_s": 30, "memory_mb": 128, "cpus": 0.5, "pids": 48},
        )
        with self.assertRaises(FrozenInstanceError):
            config.pids = 16
        self.assertFalse(config.home.exists())

    def test_fixed_image(self) -> None:
        self.assertEqual(
            IMAGE,
            "node@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070",
        )

    def test_home_override_preserves_file_limits(self) -> None:
        other = self.root / "other"
        self.path.write_text(
            f'[roplu]\nhome = "{other}"\ntimeout_s = 45\nmemory_mb = 256\n'
            "cpus = 0.75\npids = 64\nheartbeat_ttl_s = 90\n",
            encoding="utf-8",
        )
        self.assertEqual(load_config(self.path).home, other)
        config = load_config(self.path, home=self.home)
        self.assertEqual(config, Config(self.home, 45, 256, 0.75, 64, 90))
        self.assertFalse(other.exists())
        self.assertFalse(self.home.exists())

    def test_invalid_file_is_rejected_without_creating_state(self) -> None:
        for settings in (
            "[roplu",
            "roplu = true",
            "[roplu]\ntimout_s = 30",
            '[roplu]\nimage = "other"',
            "[roplu]\nhome = 7",
            "[roplu]\npids = 4.5",
            "[roplu]\ncpus = nan",
            "[roplu]\ncpus = inf",
            '[roplu]\ntimeout_s = "30"',
            "[roplu]\nheartbeat_ttl_s = false",
        ):
            with (
                self.subTest(settings=settings),
                patch.dict("os.environ", HOME=str(self.root)),
            ):
                self.path.write_text(settings, encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_config(self.path)
                self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_constructor_checks_types_and_bounds(self) -> None:
        for key in ("timeout_s", "memory_mb", "cpus", "pids", "heartbeat_ttl_s"):
            for value in (True, 0, -1, 10**15, "1"):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    Config(self.home, **{key: value})

    def test_pid_floor_applies_to_new_work_only(self) -> None:
        require_runnable(Config(self.home, pids=20).limits())
        older = Config(self.home, pids=19)
        with self.assertRaisesRegex(LimitsError, "pids must be from 20 to 1024"):
            require_runnable(older.limits())
        validate_limits({**older.limits(), "pids": 1})

    def test_rejects_root_and_home_directory(self) -> None:
        with patch.dict("os.environ", HOME=str(self.root)):
            for home in (Path("/"), self.root):
                with self.subTest(home=home), self.assertRaises(ValueError):
                    load_config(home=home)
