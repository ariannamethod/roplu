"""Run with PYTHONPATH=src python tools/export_record.py --format csv < record.json."""

import argparse
import json
import sys

from roplu.integrations.exporters import JsonLinesExporter, SummaryCsvExporter
from roplu.integrations.extensions import export_record

_MAX_INPUT = 1024 * 1024


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Verify one v1 execution record from stdin (UTF-8 JSON, up to 1 MiB)."
    )
    parser.add_argument("--format", choices=("jsonl", "csv"), default="jsonl")
    args = parser.parse_args()
    data = sys.stdin.buffer.read(_MAX_INPUT + 1)
    if len(data) > _MAX_INPUT:
        parser.error("input exceeds 1 MiB")
    exporter = SummaryCsvExporter() if args.format == "csv" else JsonLinesExporter()
    try:
        record = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object)
        encoded = export_record(record, exporter)
    except (ValueError, RecursionError):
        parser.error("expected one valid v1 execution record")
    sys.stdout.buffer.write(encoded)


if __name__ == "__main__":
    main()
