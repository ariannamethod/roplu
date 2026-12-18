"""Enumerate the synthetic SQLite drill's tool paths with scripted choices.

This is a separate, model-free test. Nothing from these runs is submitted as
guest evidence. Only the tool paths, final counts and parity leave the test.
"""

from contextlib import chdir
from itertools import product
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from roplu.provisioning import guest_agent as agent  # noqa: E402


def run(order, decisions):
    letters = iter(decisions)
    paths = []
    report = None
    for i, stage in enumerate(agent.STAGES):
        mission = dict(stage=stage, challenge=(order if i == 1 else "234"[i]) * 16)
        if report is not None:
            mission["prior"] = report
        with (
            TemporaryDirectory() as work,
            chdir(work),
            patch.object(
                agent, "infer", side_effect=lambda *_: {"token": next(letters)}
            ),
        ):
            report = agent.agent(mission)
        assert report["count"] == 22
        paths.append(tuple(t["tool"] for t in report["trace"]))
        if i == 1:
            assert report["rows"] == agent.inventory()
            assert report["candidates"] == (
                ["VALID", "CORRUPT"] if order == "1" else ["CORRUPT", "VALID"]
            )
    assert next(letters, None) is None
    assert report["parity"] is True and report["unknown"] == 2
    assert report["audited"] == (22 if decisions[-1] == "A" else 2)
    return tuple(paths)


def main():
    seen = set()
    direct = fallback = 0
    for order, valid in [("0", "B"), ("1", "A")]:
        for snap, check, pick in product("AB", repeat=3):
            for repair in [""] if pick == valid else ["A", "B"]:
                for remaining in product("AB", repeat=3):
                    paths = run(order, (snap, check, pick, *repair, *remaining))
                    restore = paths[1]
                    assert restore[0] == "restore_" + pick
                    if repair:
                        assert len(restore) == 3
                        assert (
                            restore[1]
                            == {"A": "recover_backup", "B": "recover_copy"}[repair]
                        )
                        fallback += 1
                    else:
                        assert len(restore) == 2
                        direct += 1
                    seen.add((order, paths))
    assert (len(seen), direct, fallback) == (192, 64, 128)
    print(
        f"SQLite parity OK on {len(seen)} paths ({direct} direct, {fallback} after checksum rejection)"
    )


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O")
    main()
