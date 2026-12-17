"""Report architecture metadata with PYTHONPATH=src python tools/check_platform.py.

Exit 0 for matching host, Engine and cached worker architectures, 1 for a
mismatch and 2 for unavailable or unsupported metadata. Host CPU is the
architecture visible to Python. No translation or workload is tested.
"""

import json
import platform

from roplu.execution.docker import Docker

_ARCH = {"arm64": "arm64", "aarch64": "arm64", "amd64": "amd64", "x86_64": "amd64"}


def _linux_platform(value: str) -> str | None:
    system, _, cpu = value.partition("/")
    arch = _ARCH.get(cpu.lower())
    return f"linux/{arch}" if system == "linux" and arch else None


def report() -> dict[str, str | None]:
    system = platform.system().lower()
    host = _ARCH.get(platform.machine().lower())
    result = {
        "host_os": system if system in {"darwin", "linux", "windows"} else None,
        "host_cpu": host,
        "python": platform.python_version(),
        "docker_server": None,
        "docker_image": None,
        "architecture": "unknown",
    }
    try:
        engine = Docker()
        server = _linux_platform(
            engine.command("info", "--format", "{{.OSType}}/{{.Architecture}}")
        )
        engine.verify()
        result["docker_server"] = server
        image = _linux_platform(engine.preflight())
        engine.verify()
    except (OSError, RuntimeError, ValueError):
        # Docker diagnostics can include private paths or endpoint details.
        return result
    result["docker_image"] = image
    if host and server and image:
        result["architecture"] = (
            "native" if server == image == f"linux/{host}" else "mismatched"
        )
    return result


def main() -> int:
    result = report()
    print(json.dumps(result, sort_keys=True))
    return {"native": 0, "mismatched": 1}.get(result["architecture"] or "", 2)


if __name__ == "__main__":
    raise SystemExit(main())
