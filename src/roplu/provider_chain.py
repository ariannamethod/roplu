"""Compare a linear path of cloud handoffs with independently retained Bernstein hashes."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from roplu.integrations import workflow
from roplu.provisioning import guest as provider_guest
from roplu.state.documents import _object, load_object
from roplu.provisioning.core import NAME, digest, verify_receipt
from roplu.provisioning.output import LIMIT
from roplu.evidence.records import canonical


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError("cloud handoff does not match retained evidence")


def _hash(value: str) -> bool:
    return isinstance(value, str) and bool(re.fullmatch("[a-f0-9]{64}", value))


def verify(
    reference: Path, reference_sha256: str, plan: dict, steps: list[tuple[Path, str]]
) -> dict[str, Any]:
    """Check one rooted sequence, including every output-to-input edge.

    Pins come from the trusted latest evidence journal. No remote authority,
    final sign-off or proof of provider identity can be inferred from this check.
    """
    if not steps or len(steps) > 128:
        raise ValueError("expected 1 to 128 consecutive stages")
    accepted: set[str] = set()
    tasks: set[str] = set()
    runs: set[str] = set()
    summary = []
    prior_stage = None
    prior_value = None
    seen_boots = set()
    prior_mode = None
    prior_output = None
    for path, pin in steps:
        try:
            _require(_hash(pin))
            content = load_object(path, 65536, expected_sha256=pin)
            _require(set(content) == {"type", "body"} and content["type"] == "report")
            _require(digest(canonical(content)) == pin)
            body = json.loads(content["body"], object_pairs_hook=_object)
            _require(canonical(body).decode() == content["body"])
            _require(
                body["schema"] == "roplu.provider-workflow.v1"
                and body["approved"] is False
            )
            assignment, receipt, output = (
                body["assignment"],
                body["receipt"],
                body["output"],
            )
            _require(isinstance(output, dict) and len(canonical(output)) <= LIMIT)
            task = assignment["task_id"]
            stage = assignment["stage"]
            run = receipt["run"]
            _require(
                task not in tasks
                and stage not in accepted
                and run not in runs
                and NAME.fullmatch(run) is not None
            )
            _require(
                _hash(receipt["test_sha256"])
                and _hash(receipt["plan_sha256"])
                and _hash(receipt["evidence_sha256"])
            )
            # Reconstruct only the fields embedded in an assignment. The trusted
            # report pin is what binds these fields to the actual TaskStore task.
            projected = workflow.prepare_assignment(
                reference,
                expected_sha256=reference_sha256,
                plan=plan,
                stage_id=stage,
                accepted=accepted,
                task={"id": task, "role": assignment["role"], "status": "in_progress"},
                input_revision="sha256:" + receipt["test_sha256"],
                version="4.0.0",
            )
            _require(canonical(projected) == canonical(assignment))
            _require(
                assignment["accepted_predecessors"]
                == ([] if prior_stage is None else [prior_stage])
            )
            _require(receipt["assignment_sha256"] == digest(canonical(assignment)))
            expected = receipt | dict(
                approved=False,
                cleanup="confirmed",
                phase="closed",
                result="passed",
                output_sha256=digest(canonical(output)),
            )
            _require(verify_receipt(receipt, expected))
            mode = receipt["execution"]["profile"]
            _require(
                mode in ("isolated-python", provider_guest.MODE)
                and receipt["execution"] == {"scope": "provider", "profile": mode}
                and prior_mode in (None, mode)
            )
            prior_mode = mode
            if mode == provider_guest.MODE:
                platform = receipt["platform"]
                public_oci = (
                    platform == "oci" and body["agent"]["address"] == "ephemeral-ipv4"
                )
                expected_agent = provider_guest.profile(
                    platform, "ephemeral-ipv4" if public_oci else None
                )
                _require(body["agent"] == expected_agent)
                _require(assignment["workflow"] == "disaster-recovery-drill")
                provider_guest.check_output(output, stage)
                _require(output["boot"] not in seen_boots)
                seen_boots.add(output["boot"])
                original = dict(stage=stage, challenge=output["challenge"])
                if prior_value is not None:
                    original["prior"] = prior_value
                _require(receipt["test_sha256"] == digest(canonical(original)))
                prior_value = output
            else:
                _require("agent" not in body)
            _require(receipt["platform"] in ("aws-ec2", "gcp-compute", "oci"))
            _require(output["stage"] == stage)
            if prior_stage is not None:
                _require(output["input_sha256"] == prior_output)
            elif "input_sha256" in output:
                _require(_hash(output["input_sha256"]))
            prior_stage = stage
            prior_output = receipt["output_sha256"]
            runs.add(run)
            tasks.add(task)
            accepted.add(stage)
            summary.append(
                dict(
                    stage=stage,
                    task=task,
                    platform=receipt["platform"],
                    run=run,
                    input_sha256=output.get("input_sha256"),
                    output_sha256=prior_output,
                    report_sha256=pin,
                )
            )
        except (
            KeyError,
            TypeError,
            AttributeError,
            IndexError,
            RecursionError,
            OSError,
            OverflowError,
        ) as exc:
            raise ValueError("malformed or unavailable cloud evidence") from exc
    return dict(
        schema="roplu.cloud-handoffs.v1",
        workflow=plan["workflow"],
        plan_hash=plan["plan_hash"],
        reference_sha256=reference_sha256,
        steps=summary,
        approved=False,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument(
        "--sha256", required=True, help="reviewed Yople reference digest"
    )
    parser.add_argument(
        "--plan", type=Path, required=True, help="compiled Org Kit plan"
    )
    parser.add_argument(
        "--step",
        nargs=2,
        metavar=("CONTENT", "SHA256"),
        action="append",
        required=True,
        help="one saved Bernstein content file and independent hex digest per stage",
    )
    a = parser.parse_args(argv)
    try:
        result = verify(
            a.reference,
            a.sha256,
            load_object(a.plan, 4 << 20),
            [(Path(f), h) for f, h in a.step],
        )
    except (ValueError, OSError, RecursionError):
        print(
            "Handoff unconfirmed. Check the original stage, report and retained digest.",
            file=sys.stderr,
        )
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
