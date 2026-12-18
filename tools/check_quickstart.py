"""Run the README Quick start on a local Docker engine with the pinned image."""

import json
import os
import re
import subprocess
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    readme = (ROOT / "README.md").read_text()
    section = readme.split("## Quick start\n", 1)[1].split("\n## ", 1)[0]
    install, run = re.findall(r"^```sh\n(.*?)^```$", section, re.MULTILINE | re.DOTALL)
    with TemporaryDirectory(prefix="roplu-readme-") as directory:
        output = Path(directory)
        readback = """
roplu_demo --json version > "$CHECK_DIR/version.json"
roplu_demo --json attempt "$id" > "$CHECK_DIR/attempt.json"
roplu_demo --json artifact "$id" > "$CHECK_DIR/artifact.json"
roplu_demo --json status > "$CHECK_DIR/status.json"
"""
        subprocess.run(
            ["sh", "-eu"],
            input=f"{install}\n{run}\n{readback}",
            text=True,
            cwd=ROOT,
            env={**os.environ, "CHECK_DIR": directory},
            check=True,
            timeout=240,
        )
        version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"][
            "version"
        ]
        installed = json.loads((output / "version.json").read_text())
        attempt = json.loads((output / "attempt.json").read_text())
        artifact = json.loads((output / "artifact.json").read_text())
        status = json.loads((output / "status.json").read_text())
        if installed["version"] != version:
            raise RuntimeError("Quick start installed the wrong version")
        if (
            artifact["task_id"] != "test-capacity"
            or artifact["outcome"] != "SUCCEEDED"
            or artifact["exit_code"] != 0
            or not attempt["release"]["released"]
            or not attempt["attempt"]["cleanup"]["absent"]
            or status["capacity"]["free"] != 1
        ):
            raise RuntimeError("Quick start did not complete and release its test slot")
    print(f"README Quick start passed on Roplu {version}: one free slot.")


if __name__ == "__main__":
    main()
