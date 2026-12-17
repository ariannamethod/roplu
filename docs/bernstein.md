# Offline Bernstein reports

`roplu.integrations.bernstein` maps a Bernstein 4.0.4, 4.0.0 or 3.20.0 task to one Roplu execution report.
The 3.20.0 source reference is commit `c4d47fd85c637ec1714103cd5809a290700dad66`.
The adapter uses plain dictionaries. It imports no Bernstein package, starts no
work, posts no artifact and never changes a task's status.

## Prepare a report from the CLI

Save a trusted `Task.to_dict()` as a local JSON file. Set `state` and `attempt`
to your existing Roplu home and saved attempt ID. Use the exact version
that supplied the snapshot. This checkout supports 4.0.4, 4.0.0 and 3.20.0.
The original Roplu v0.2.0 download accepts 4.0.0 and 3.20.0 only.
For a 4.0.4 snapshot use this checkout with Python 3.12 or newer, keeping
your existing state and installation separate. Never relabel an older or newer snapshot.

```sh
umask 077
PYTHONPATH=src python3 -B -m roplu --home "$state" --json bernstein-report "$attempt" \
  --task-file task.json --bernstein-version 4.0.4 > report.json
jq '{key, task_id, attempt_id, decision, content_hash}' report.json
```

Check the exit status before using the output. This command writes only to
standard output. No task changes or artifact postings occur. To attach a
workflow stage, use the [Yople and Addons guide](ecosystem.md).

## Bind an existing attempt

Use a trusted `Task.to_dict()` snapshot with `status="in_progress"`. Its `id`
must match `[A-Za-z0-9][A-Za-z0-9_.-]{0,63}` exactly. Use that ID when
creating the local attempt and retain the returned attempt ID independently.
The adapter rejects the aliases `taskId` and `task_id` even alongside `id`.
The caller supplies the installed version. The Python default remains 3.20.0 for existing callers.

```python
from roplu.integrations.bernstein import report, task_id, verify_receipt
from roplu.evidence.records import attempt_record

def prepare(task, db, saved_attempt_id, installed_version):
    task_id(task, version=installed_version)
    record = attempt_record(db, saved_attempt_id)
    return report(task, record, version=installed_version)

def compare(envelope, receipt, saved_attempt_id):
    return verify_receipt(envelope, receipt, attempt_id=saved_attempt_id)
```

`report` checks the execution record and task binding. The resulting
`roplu.bernstein.report.v1` envelope names the key `execution-<attempt_id>`.
Only `content` represents the Bernstein payload. It contains `type="report"`
and a `body` string holding the canonical execution record, including its
digest. Size and `sha256:` digest cover the UTF-8 JSON encoding of **content**
with sorted keys, compact separators, unescaped Unicode and no trailing newline.
The encoded payload must fit within 1 MiB. Any phase before release maps to
`hold`. After release, `SUCCEEDED` maps to `completed`, `UNKNOWN` to `unknown`,
and failure, timeout or cancellation to `failed`.

Check disclosure permissions before sharing this snapshot. It includes worker,
daemon and attempt identifiers.

## Check a receipt

After an independently authorized posting, retain the original
`RunArtifactRecord.to_dict()` and compare its `task_id`, `key`, `artifact_type`
(`report`), `size`, `content_hash` and `version` against the local report.
The receipt version is a positive integer revision for that task and key.
The comparison cannot establish which revision is latest. Supply the saved
Roplu attempt ID separately because the receipt has no dedicated attempt ID.

Treat a mismatch as unresolved. A match can also describe a held attempt or
a failed test. Even `completed` describes a local result only. Verify the
original Bernstein lineage and journal identity independently and check
the underlying execution artifact bytes before acceptance. Matching hashes
alone provide neither authentication nor approval.

Run the offline checks from the repository root with
`PYTHONPATH=src python -m unittest discover -s tests -p test_bernstein.py`.
They use temporary SQLite state, a synthetic engine and synthetic receipts.

A released withdrawal reports a cancelled attempt without a test exit.
The adapter maps it to a failed decision. A withdrawal cannot satisfy a
successful execution requirement.


## Check the observed head

Use `ReportExporter(task, version=version)` with `extensions.export_record`
to produce canonical payload bytes without a trailing newline. For an
independently posted artifact, retrieve a fresh head using Bernstein
`latest_versions` and verify the complete history with `verify_run_artifacts`.
Pass the resulting ordered verdict list, independently saved IDs and actual
local artifact bytes to the stricter comparator.

```python
from roplu.integrations.bernstein import matches_snapshot

consistent = matches_snapshot(
    envelope, receipt,
    task_id=saved_task_id, attempt_id=saved_attempt_id,
    latest=latest_versions(sdd_dir, saved_task_id)[envelope["key"]].to_dict(),
    verdicts=verified_history,
    artifact=verified_artifact_bytes,
)
```

Reject missing, duplicated, corrupt, reordered or stale revisions. A true
result is local consistency at the observed head. It cannot prove the
identity of the complete journal or subsequently published revisions.
Repeat verification after changes. See [the optional store check](../tools/check_bernstein.py)
for an isolated working example.
