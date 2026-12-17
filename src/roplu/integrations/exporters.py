"""In-memory v1 encoders for use with roplu.integrations.extensions.export_record."""

import csv
from io import StringIO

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
