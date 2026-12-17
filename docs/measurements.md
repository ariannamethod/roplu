# Local SQLite measurements

In one synthetic run, all 64 four-way races produced exactly one reservation
each. Rejected calls took the longest at p95 (15.267 ms). Both inventory reads
finished within 1.3 ms at p95 when no writers were active.

## Reproduce the workload

From a checkout containing [the measurement script](../tools/measure.py), use
Python 3.12 or later on a local disk. This command creates a temporary directory
inside the checkout, prints JSON and removes the directory on exit. It requires
only the Python standard library and the Roplu source. It never contacts Docker.

```sh
TMPDIR="$PWD" PYTHONPATH=src python3 tools/measure.py
```

The script registers 256 slots across 16 healthy workers on one synthetic node.
Each of 64 rounds reserves one free slot uncontested, then releases four
threads from a barrier to reserve a second free slot with distinct task IDs.
Every call opens an independent SQLite connection. The run fails on any error
other than an expected `resource already reserved` rejection in a race, or if a
race has zero or multiple winners. It checks committed attempt IDs and
`RESERVED` events against the successful calls.

After all writes, 128 slots are leased and 128 remain eligible. The script
warms each read once, then samples 200 snapshots followed by 200 advice calls.
Advice also evaluates worker health and builds a plan for pending attempts.

## Sample run

Roplu source revision `e2609dd`, Darwin 27.2.0 arm64, CPython 3.12.8,
SQLite 3.45.3, DELETE journal mode, 4,096-byte pages.

| Call | Samples | p50 (ms) | p95 (ms) | p99 (ms) |
| --- | ---: | ---: | ---: | ---: |
| Uncontested reserve | 64 | 1.320 | 1.628 | 1.877 |
| Contested reserve, winner | 64 | 3.183 | 4.114 | 4.569 |
| Contested reserve, rejected | 192 | 6.865 | 15.267 | 16.081 |
| Inventory snapshot | 200 | 0.722 | 0.903 | 0.967 |
| Planning advice | 200 | 1.031 | 1.272 | 1.360 |

The main database file measured 65,536 bytes after schema creation,
81,920 bytes after registration and 159,744 bytes after 128 reservations
and their events. These logical file sizes exclude transient journals,
filesystem allocation overhead and workload artifacts.

Each sample measures elapsed time with `perf_counter_ns`, including Python
validation, connection setup, SQLite lock waits and transaction completion
where applicable. Setup of the inventory, thread submission and barrier
waits are excluded. Percentiles use nearest rank, so p99 is the maximum for
64 samples.

This short, single-process run depends on cache state, thread scheduling,
filesystem and host load. It cannot predict sustained throughput, cold reads,
performance with long attempt histories or end-to-end test duration. Repeat
on the target host before drawing comparisons.
