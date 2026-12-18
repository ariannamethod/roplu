"""In-memory v1 encoders for use with roplu.integrations.extensions.export_record."""

import csv
from io import StringIO
from xml.etree.ElementTree import Element, SubElement, tostring

from roplu.evidence.records import canonical


class JsonLinesExporter:
    """Preserve the complete execution record, including its digest."""

    api_version = 1
    name = "jsonl"

    def encode(self, record: dict) -> bytes:
        return canonical(record) + b"\n"


class SummaryCsvExporter:
    """Emit a header and one summary row. Missing evidence leaves blank cells."""

    api_version = 1
    name = "csv"

    def encode(self, record: dict) -> bytes:
        attempt = record["attempt"]
        row = {
            "task_id": attempt["task_id"],
            "attempt_id": attempt["id"],
            "worker_id": attempt["worker_id"],
            "resource_id": attempt["resource_id"],
            "phase": attempt["phase"],
            "outcome": attempt["outcome"],
            "artifact_digest": attempt["artifact_digest"],
            "record_digest": record["record_digest"],
            "released": "true" if record["release"]["released"] else "false",
        }
        # Every populated v1 summary field begins with an ASCII letter or digit.
        # Keep formula prefixes out of spreadsheets even if validation changes.
        for value in row.values():
            if value is not None and not (
                isinstance(value, str) and value.isascii() and value[:1].isalnum()
            ):
                raise ValueError("invalid CSV summary field")
        output = StringIO(newline="")
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow(row.keys())
        writer.writerow(row.values())
        return output.getvalue().encode("utf-8")


class JUnitExporter:
    """Report one execution summary, preserving unresolved lifecycle evidence."""

    api_version = 1
    name = "junit"

    def encode(self, record: dict) -> bytes:
        attempt = record["attempt"]
        phase, outcome = attempt["phase"], attempt["outcome"]
        tag, kind, message = "", "", ""
        if phase != "RELEASED":
            tag, kind = "error", "roplu.unreleased"
            message = (
                "Execution is not released; completion and cleanup remain unconfirmed."
            )
        elif outcome == "FAILED":
            tag, kind, message = "failure", "roplu.failed", "The workload failed."
        elif outcome == "CANCELLED":
            tag, kind, message = (
                "error",
                "roplu.cancelled",
                "The attempt was cancelled.",
            )
        elif outcome == "TIMEOUT":
            tag, kind, message = (
                "error",
                "roplu.timeout",
                "The workload exceeded its deadline.",
            )
        elif outcome != "SUCCEEDED":
            tag, kind, message = (
                "error",
                "roplu.unknown",
                "The execution outcome is unknown.",
            )

        counts = {
            "tests": "1",
            "failures": "1" if tag == "failure" else "0",
            "errors": "1" if tag == "error" else "0",
            "skipped": "0",
        }
        root = Element("testsuites", counts)
        suite = SubElement(root, "testsuite", {"name": "roplu", **counts})
        case = SubElement(
            suite,
            "testcase",
            {"classname": "roplu.execution", "name": attempt["task_id"]},
        )
        # Only bounded, validated identifiers, enums and digests are included.
        # Free-text reasons, receipts, logs and host details remain in the record.
        fields = {
            "attempt_id": attempt["id"],
            "phase": phase,
            "outcome": outcome or "not observed",
            "released": "true" if record["release"]["released"] else "false",
            "record_digest": record["record_digest"],
        }
        if attempt["artifact_digest"] is not None:
            fields["artifact_digest"] = attempt["artifact_digest"]
        summary = "\n".join(f"{key}={value}" for key, value in fields.items())
        if tag:
            SubElement(case, tag, {"type": kind, "message": message}).text = (
                message + "\n" + summary
            )
        # GitLab reads system-out on the testcase, not on the enclosing suite.
        SubElement(case, "system-out").text = summary
        return tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"
