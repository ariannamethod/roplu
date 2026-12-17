"""Bind a reviewed Yople stage to one provider test or export its Bernstein report offline."""

import argparse
import os
import sys
import tempfile
from pathlib import Path

from roplu.provisioning import workflow as provider_workflow
from roplu.integrations import workflow
from roplu.state.documents import load_object
from roplu.provisioning.core import digest
from roplu.evidence.records import canonical


def _new_file(path: Path, content: bytes) -> None:
    # Publish complete private bytes once, never replace a retained assignment or report.
    with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
        tmp.write(content)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("assign", "report"):
        cmd = sub.add_parser(action)
        cmd.add_argument("--reference", required=True, type=Path)
        cmd.add_argument("--sha256", required=True, help="reviewed Yople digest")
        cmd.add_argument(
            "--plan", required=True, type=Path, help="trusted Org Kit plan JSON"
        )
        cmd.add_argument("--stage", required=True)
        cmd.add_argument(
            "--accepted",
            action="append",
            default=[],
            help="one accepted stage ID per option",
        )
        cmd.add_argument(
            "--task",
            required=True,
            type=Path,
            help="current trusted Bernstein Task.to_dict() JSON",
        )
        cmd.add_argument("--version", required=True, help="Bernstein version")
        cmd.add_argument("--out", required=True, type=Path)
        if action == "assign":
            cmd.add_argument("--test", type=Path, required=True)
        else:
            cmd.add_argument("--directory", type=Path, required=True)
            cmd.add_argument("--assignment", type=Path, required=True)
            cmd.add_argument("--run", required=True)
            cmd.add_argument(
                "--approved-plan", required=True, help="retained provider plan digest"
            )
    a = parser.parse_args(argv)
    try:
        inputs = dict(
            reference=a.reference,
            expected_sha256=a.sha256,
            plan=load_object(a.plan, 4 << 20),
            stage_id=a.stage,
            accepted=set(a.accepted),
            task=load_object(a.task, 1 << 20),
            version=a.version,
        )
        if a.action == "assign":
            if a.test.is_symlink() or not a.test.is_file():
                raise ValueError("regular input required")
            with a.test.open("rb") as stream:
                data = stream.read(262145)
            if not 0 < len(data) <= 262144:
                raise ValueError("wrong test size")
            data.decode("utf-8")
            output = workflow.prepare_assignment(
                **inputs, input_revision="sha256:" + digest(data)
            )
        else:
            output = provider_workflow.report(
                a.directory,
                **inputs,
                expected_run=a.run,
                reviewed_plan_sha256=a.approved_plan,
                assignment=load_object(a.assignment, 65536),
            )
        _new_file(a.out, canonical(output))
    except FileExistsError:
        print(
            "Output exists. Keep the retained evidence and choose a new file.",
            file=sys.stderr,
        )
        return 2
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        RecursionError,
    ):
        print(
            "Unable to verify the stage or save evidence. Check the original inputs, receipt and output directory.",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
