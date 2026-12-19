"""Invoke explicitly with PYTHONPATH=src python tools/run_experimental_guest.py."""

import argparse
import json
from pathlib import Path

from roplu.experimental.guest import GuestRequest, recover_guest, run_guest


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Experimental local macOS guest bridge"
    )
    commands = parser.add_subparsers(dest="action", required=True)
    run = commands.add_parser("run", help="dispatch one reviewed commit")
    recover = commands.add_parser("recover", help="inspect an attempt without replay")
    for command in (run, recover):
        command.add_argument("--attempt", type=Path, required=True)
    run.add_argument("--harness", type=Path, required=True)
    run.add_argument("--config", type=Path, required=True)
    run.add_argument("--repo", required=True)
    run.add_argument("--ref", required=True)
    run.add_argument("--script", required=True)
    run.add_argument("--artifact", action="append", default=[])
    run.add_argument("--timeout", type=int, default=900)
    run.add_argument("--deadline", type=int, default=3600)
    args = parser.parse_args()
    if args.action == "recover":
        receipt = recover_guest(args.attempt)
    else:
        try:
            job = GuestRequest(
                args.repo, args.ref, args.script, tuple(args.artifact), args.timeout
            )
            receipt = run_guest(
                args.attempt,
                job,
                harness=args.harness,
                config=args.config,
                deadline=args.deadline,
            )
        except FileExistsError:
            parser.error("attempt already exists. Use recover with the original path.")
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
    print(json.dumps(receipt, sort_keys=True))
    return receipt["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
