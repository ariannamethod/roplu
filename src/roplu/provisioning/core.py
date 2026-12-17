"""Local operator journal for a single-use, bounded infrastructure run."""

from __future__ import annotations
import hashlib
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from roplu.evidence.records import canonical
from roplu.state.documents import load_object

NAME = re.compile(r"roplu-[a-f0-9]{16}")


def source_root() -> Path:
    """Deployment helpers are external to the wheel. Require a reviewed source tree."""
    source = Path(__file__).resolve()
    root = source.parents[3]
    if (
        source != root / "src/roplu/provisioning/core.py"
        or not (root / "pyproject.toml").is_file()
        or not (root / "deployment").is_dir()
        or (root / "deployment").is_symlink()
    ):
        raise ValueError("use the full Roplu source checkout for deployment helpers")
    return root


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write(path: Path, data: bytes) -> None:
    """Commit the intent before handing the operation to a provider."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def check_config(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if re.search(
                r"(?i)(?:^|_)(?:password|token|secret|access_key|private_key|api_key|authorization|credential)s?$",
                key,
            ):
                raise ValueError("use the provider's native authentication")
            check_config(item)
    elif isinstance(value, list):
        for item in value:
            check_config(item)
    elif isinstance(value, str) and ("-----BEGIN " in value or "\x00" in value):
        raise ValueError("invalid input")


@dataclass
class Context:
    platform: str
    name: str
    config: dict[str, Any]
    directory: Path
    test: Path
    timeout: int
    state: dict[str, Any] = field(default_factory=dict)
    plan: dict[str, Any] = field(default_factory=dict)
    phase: str = "prepared"
    result: str = "unknown"
    failure: str | None = None
    cleanup_failure: str | None = None

    def command(
        self,
        argv: list[str],
        *,
        stdin: bytes | None = None,
        cwd: Path | None = None,
        timeout: int | None = None,
    ) -> str:
        try:
            proc = subprocess.run(
                argv,
                cwd=cwd,
                input=stdin or b"",
                capture_output=True,
                timeout=timeout if timeout is not None else self.timeout,
                check=False,
                env={
                    **os.environ,
                    "AWS_PAGER": "",
                    "AWS_MAX_ATTEMPTS": "1",
                    "CLOUDSDK_CORE_DISABLE_PROMPTS": "1",
                    "GH_PROMPT_DISABLED": "1",
                },
            )
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError("command unavailable or unconfirmed") from None
        if proc.returncode:
            raise ValueError("command failed")
        return proc.stdout.decode("utf8", errors="replace")

    def save(self, **kwargs: Any) -> None:
        self.state.update(kwargs)
        data = dict(
            name=self.name,
            plan=self.plan,
            config=self.config,
            state=self.state,
            phase=self.phase,
            result=self.result,
            failure=self.failure,
            cleanup_failure=self.cleanup_failure,
        )
        write(
            self.directory / "journal.json",
            canonical({"body": data, "digest": digest(canonical(data))}),
        )

    def receipt(self) -> dict[str, Any]:
        facts = dict(
            schema="roplu.provider-receipt.v1",
            run=self.name,
            platform=self.platform,
            plan_sha256=digest(canonical(self.plan)),
            test_sha256=self.plan["test_sha256"],
            phase=self.phase,
            result=self.result,
            cleanup="confirmed" if self.phase == "closed" else "unconfirmed",
            evidence_sha256=digest(canonical(self.state)),
            assignment_sha256=self.plan.get("assignment_sha256"),
            approved=False,
        )
        # Keep earlier journal receipts verifiable when recovering a prior run.
        if self.state.get("output_sha256") and self.config.get("output") == "json":
            facts["output_sha256"] = self.state["output_sha256"]
        if "execution" in self.plan:
            facts["execution"] = self.plan["execution"]
        return {**facts, "receipt_sha256": digest(canonical(facts))}

    @classmethod
    def read(cls, directory: Path) -> Context:
        if not NAME.fullmatch(directory.name) or directory.is_symlink():
            raise ValueError("invalid run name")
        data = load_object(directory / "journal.json", 4 << 20)
        body = data["body"]
        plan = body["plan"]
        if (
            digest(canonical(body)) != data["digest"]
            or body["name"] != directory.name
            or digest(canonical(body["config"])) != plan["config_sha256"]
        ):
            raise ValueError("journal mismatch")
        return cls(
            plan["platform"],
            body["name"],
            body["config"],
            directory,
            directory
            / (
                "mission.json"
                if plan["kind"] == "mission"
                else "job.py"
                if plan["kind"] == "python"
                else "job.test.cjs"
            ),
            plan["timeout"],
            body["state"],
            plan,
            body["phase"],
            body["result"],
            body["failure"],
            body["cleanup_failure"],
        )


def verify_receipt(report: dict[str, Any], expected: dict[str, Any]) -> bool:
    """Compare with an independently retained local receipt, never a caller's decision."""
    if not isinstance(report, dict) or not isinstance(expected, dict):
        return False
    facts = {k: v for k, v in report.items() if k != "receipt_sha256"}
    return (
        canonical(report) == canonical(expected)
        and report.get("schema") == "roplu.provider-receipt.v1"
        and report.get("receipt_sha256") == digest(canonical(facts))
        and report.get("approved") is False
        and report.get("phase") == "closed"
        and report.get("cleanup") == "confirmed"
        and report.get("result") == "passed"
    )
