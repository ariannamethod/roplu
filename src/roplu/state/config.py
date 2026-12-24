"""Local operator settings. Loading a configuration never creates state."""

import re
import tomllib
from dataclasses import dataclass, fields, replace
from importlib.resources import files
from pathlib import Path

_MAX_CONFIG_BYTES = 64 * 1024


def _worker_pins() -> tuple[str, str]:
    """Load the packaged image index and classic Docker store fallback."""
    try:
        with files("roplu.state").joinpath("worker.toml").open("rb") as stream:
            data = stream.read(_MAX_CONFIG_BYTES + 1)
        if len(data) > _MAX_CONFIG_BYTES:
            raise ValueError("packaged worker.toml exceeds 64 KiB")
        document = tomllib.loads(data.decode("utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError, RecursionError) as exc:
        raise ValueError("cannot read packaged worker.toml") from exc
    node = document.get("node")
    if (
        document.keys() != {"node"}
        or not isinstance(node, dict)
        or node.keys() != {"index", "amd64_config"}
    ):
        raise ValueError("invalid packaged worker.toml schema")
    index, amd64 = node["index"], node["amd64_config"]
    if (
        not isinstance(index, str)
        or not re.fullmatch(r"node@sha256:[0-9a-f]{64}", index)
        or not isinstance(amd64, str)
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", amd64)
    ):
        raise ValueError("invalid Node image pins in packaged worker.toml")
    return index, amd64


IMAGE, AMD64_CONFIG = _worker_pins()


def _state_path(path: Path) -> Path:
    if not isinstance(path, Path) or ".." in path.parts or "\0" in str(path):
        raise ValueError("home must be a dedicated directory without parent traversal")
    try:
        path = path.expanduser()
        if not path.is_absolute() or path.is_symlink():
            raise ValueError("home must be absolute and cannot be a symlink")
        resolved = path.resolve()
        user = Path.home().resolve()
        if (
            resolved in (user, Path.cwd(), Path(resolved.anchor))
            or resolved in user.parents
        ):
            raise ValueError("choose a dedicated state directory")
        if any(p.exists() and not p.is_dir() for p in (resolved, *resolved.parents)):
            raise ValueError("home must be a directory")
        return resolved
    except (OSError, RuntimeError) as exc:
        raise ValueError("cannot resolve home") from exc


def validate_limits(limits: dict[str, int | float]) -> None:
    """Apply the same worker limits to configuration and exported evidence."""
    if not isinstance(limits, dict) or limits.keys() != {
        "timeout_s",
        "memory_mb",
        "pids",
        "cpus",
    }:
        raise ValueError("expected complete worker limits")
    for key, low, high in (
        ("timeout_s", 1, 3600),
        ("memory_mb", 16, 8192),
        ("pids", 1, 1024),
    ):
        value = limits[key]
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{key} must be an integer from {low} to {high}")
    cpus = limits["cpus"]
    if type(cpus) is not float or not 0.01 <= cpus <= 8.0:
        raise ValueError("cpus must be a float from 0.01 to 8.0")


# The worker, its test runner and one test file are three Node processes with several
# threads each. Below this limit the worker hangs or fails without running a test, as
# measured on Docker Engine 24.0.3 and 29.10.2.
MIN_PIDS = 20


class LimitsError(ValueError):
    """Limits that a record or a configuration can carry, but no test can run with."""


def require_runnable(limits: dict[str, int | float]) -> None:
    """Refuse new work that could not run. Attempts from older releases stay usable."""
    if limits["pids"] < MIN_PIDS:
        raise LimitsError(
            f"pids must be from {MIN_PIDS} to 1024 to run a test. "
            "Change it in the configuration. Existing attempts are not affected."
        )


@dataclass(frozen=True, slots=True)
class Config:
    home: Path
    timeout_s: int = 30
    memory_mb: int = 128
    cpus: float = 0.5
    pids: int = 48
    heartbeat_ttl_s: int = 120

    def __post_init__(self) -> None:
        object.__setattr__(self, "home", _state_path(self.home))
        validate_limits(self.limits())
        if (
            type(self.heartbeat_ttl_s) is not int
            or not 1 <= self.heartbeat_ttl_s <= 86400
        ):
            raise ValueError("heartbeat_ttl_s must be an integer from 1 to 86400")

    def limits(self) -> dict[str, int | float]:
        return {
            "timeout_s": self.timeout_s,
            "memory_mb": self.memory_mb,
            "cpus": self.cpus,
            "pids": self.pids,
        }


def load_config(path: Path | None = None, *, home: Path | None = None) -> Config:
    """Apply an explicit home override after validating all file settings."""
    if path is None:
        return Config(home if home is not None else Path("~/.local/share/roplu"))
    try:
        with path.open("rb") as stream:
            data = stream.read(_MAX_CONFIG_BYTES + 1)
        if len(data) > _MAX_CONFIG_BYTES:
            raise ValueError("configuration exceeds 64 KiB")
        document = tomllib.loads(data.decode("utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError, RecursionError) as exc:
        raise ValueError("cannot read TOML configuration") from exc
    settings = document.get("roplu")
    if set(document) != {"roplu"} or not isinstance(settings, dict):
        raise ValueError("expected only a [roplu] table")
    if set(settings) - {field.name for field in fields(Config)}:
        raise ValueError("unknown [roplu] setting")
    raw = settings.pop("home", "~/.local/share/roplu")
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("home must be a nonempty path string")
    config = Config(Path(raw), **settings)
    return config if home is None else replace(config, home=home)
