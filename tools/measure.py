"""Measure local SQLite operations on a disposable, synthetic Roplu inventory."""

import json
import platform
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter_ns

from roplu.state.config import IMAGE, Config
from roplu.state.db import Database
from roplu.workers.inventory import snapshot
from roplu.workers.planning import advice
from roplu.workers.registry import register
from roplu.execution.reservations import reserve

ROUNDS = 64
CONTENDERS = 4
READS = 200


def distribution(samples: list[int]) -> dict[str, int | float]:
    """Report nearest-rank percentiles in milliseconds from nanosecond samples."""
    ordered = sorted(samples)
    return {
        "n": len(ordered),
        **{
            f"p{p}": round(ordered[ceil(len(ordered) * p / 100) - 1] / 1e6, 3)
            for p in (50, 95, 99)
        },
    }


def measure(db: Database) -> dict[str, object]:
    slots = [f"slot-{i:03}" for i in range(4 * ROUNDS)]
    empty_bytes = db.path.stat().st_size
    for i, slot in enumerate(slots):
        register(db, "node", f"worker-{i // 16:02}", slot)
    inventory_bytes = db.path.stat().st_size
    limits = Config(db.home).limits()
    gate = Barrier(CONTENDERS, timeout=10)

    def attempt(slot: str, contender: int = 0) -> tuple[str | None, int]:
        # Each reserve opens and closes its own SQLite connection in db.write().
        task = f"task-{slot}-{contender}"
        if contender:
            gate.wait()
        start = perf_counter_ns()
        try:
            key = reserve(db, task, slot, "a" * 64, IMAGE, limits, "daemon")
        except ValueError as error:
            if not contender or str(error) != "resource already reserved":
                raise
            key = None
        return key, perf_counter_ns() - start

    solo: list[int] = []
    won: list[int] = []
    rejected: list[int] = []
    expected: dict[str, str | None] = {}
    with ThreadPoolExecutor(max_workers=CONTENDERS) as pool:
        for i in range(ROUNDS):
            single, contested = slots[4 * i : 4 * i + 2]
            expected[single], elapsed = attempt(single)
            solo.append(elapsed)
            futures = [
                pool.submit(attempt, contested, j + 1) for j in range(CONTENDERS)
            ]
            winners = []
            for future in futures:
                key, elapsed = future.result()
                if key is None:
                    rejected.append(elapsed)
                else:
                    winners.append(key)
                    won.append(elapsed)
            if len(winners) != 1:
                raise RuntimeError(f"{contested} had {len(winners)} winners")
            expected[contested] = winners[0]

    with db.read() as conn:
        rows = conn.execute("""SELECT resource_id, id, phase, kind
                               FROM attempts LEFT JOIN events ON attempt_id = id""")
        actual = sorted(tuple(row) for row in rows)
        if actual != sorted(
            (s, k, "RESERVED", "RESERVED") for s, k in expected.items()
        ):
            raise RuntimeError("committed attempts or events differ from winners")
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]

    # Warm up both reads and verify the state before sampling.
    leased = snapshot(db)["capacity"]["leased"]
    eligible = advice(db)["eligible"]
    if leased != len(expected) or eligible != len(slots) - len(expected):
        raise RuntimeError("unexpected inventory or worker health")
    reads = {}
    for read in (snapshot, advice):
        samples = []
        for _ in range(READS):
            start = perf_counter_ns()
            read(db)
            samples.append(perf_counter_ns() - start)
        reads[read.__name__] = distribution(samples)

    return {
        "platform": f"{platform.system()} {platform.release()} {platform.machine()}",
        "python": f"{platform.python_implementation()} {platform.python_version()}",
        "sqlite": sqlite3.sqlite_version,
        "journal_mode": journal,
        "page_bytes": page_size,
        "database_bytes": {
            "empty": empty_bytes,
            "inventory": inventory_bytes,
            "reserved": db.path.stat().st_size,
        },
        "slots": len(slots),
        "contenders_per_round": CONTENDERS,
        "rounds_with_one_winner": ROUNDS,
        "latency_ms": {
            "reserve_solo": distribution(solo),
            "reserve_winner": distribution(won),
            "reserve_rejected": distribution(rejected),
            **reads,
        },
    }


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        print(json.dumps(measure(Database(Path(folder).resolve() / "state")), indent=2))
