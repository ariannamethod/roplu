# Schedule a reviewed test and check its receipt

The optional Prefect adapter runs a fixed local Node workload on one Roplu controller. A separate batch verifier checks a copied execution record and artifact. An optional Cloudflare Worker returns a small, content-addressed receipt. The three steps exchange files. No adapter installs a schedule, uploads data or provisions infrastructure.

## Run the offline checks

Use a trusted checkout, Python 3.12 or newer and Node 22 or newer. Run from the repository root. Only the last check needs a separate Python environment with Prefect 3.4.9 installed.

```sh
PYTHONPATH=src:.:tests python -B -m unittest -v test_scheduling
node --test deployment/integrations/worker.test.mjs
python -I -B deployment/integrations/check_offline.py
```

The optional check constructs a paused deployment definition and calls the flow body twice in real Prefect run contexts. It exercises the pinned sample via the host Node worker, a temporary SQLite store, a simulated Docker lifecycle, the batch entry point and a Worker with simulated KV. The check contacts no Prefect server, Docker daemon or cloud account. It deliberately fails if the sample changes without review.

## Prefect on the controller host

Use a dedicated operator account, an existing [healthy Docker slot](fleet.md), the cached worker image and a persistent Roplu home on local disk. A reliable local health observer must keep the worker heartbeat fresh. The flow never clears a drain or asserts health. Install Roplu and Prefect in the flow runner's Python environment. Keep the checked-out integration module available in its working directory.

1. Prepare the entry point `deployment/integrations/prefect_schedule.py:reviewed_check` as a new paused deployment under your normal approval process. Use an exact minute cron schedule, such as `0 8 * * *` in UTC, with no flow parameters. The flow accepts only auto-scheduled runs. Keep the schedule paused until the operator has checked its ID, first intended occurrence, health coverage and absence of historical runs.
2. Review every top-level `.cjs` file and pin the approved snapshot. To inspect a proposed revision, use the following command from a checkout. Obtain approval separately.

   ```sh
   PYTHONPATH=src python -c 'from pathlib import Path; from roplu.execution.workload import snapshot, revision; print(revision(snapshot(Path("examples/workload"))))'
   ```
3. Write the following policy to the runner account's private `~/.config/roplu/prefect.json`. Use real absolute paths, a stable schedule name, the actual deployment ID and the independently accepted revision. This example pins the included workload.

   ```json
   {
     "deployment_id": "00000000-0000-0000-0000-000000000000",
     "home": "/srv/roplu/state",
     "schedule": "daily-capacity",
     "slot": "test-1",
     "directory": "/srv/roplu/checkout/examples/workload",
     "input_revision": "sha256:ac8cf712e48e76009173c4fc4053f96c4be7101e56b42cd8806ee632aabaa346"
   }
   ```

The scheduled UTC minute and schedule name identify one occurrence. Reserve the `scheduled-` task prefix for this adapter. Keep one durable home and schedule name across retries and upgrades. Cloned controllers, a renamed schedule or restoring an earlier database can defeat duplicate prevention. The adapter records one settings row per occurrence. Preserve those rows with the corresponding execution history.

The first caller commits its intent with a unique attempt ID before submission. Only that caller may start a test. Later callbacks inspect the same task, resource, daemon, image, limits and input revision, then reconcile the unique original attempt. A simultaneous callback fails while the occurrence lock is held. The first caller may fail before a reservation exists, for example if a heartbeat expired. Such an occurrence remains unresolved and cannot automatically launch again. There is no guarantee that a test starts.

## Recover an interrupted reply

Keep the original policy, worker and UTC minute. Inspect the dashboard or use the recovery-only call below from the checkout with the same environment. It neither needs the original source files nor resubmits input.

```python
from datetime import datetime
from uuid import UUID
from deployment.integrations.prefect_schedule import local_job
from roplu.execution.docker import Docker
from roplu.workers.scheduling import run_occurrence

cfg, job = local_job(UUID("00000000-0000-0000-0000-000000000000"))
record = run_occurrence(
    cfg, Docker(), job, datetime.fromisoformat("2030-01-02T08:00:00+00:00"),
    recover_only=True,
)
print(record["attempt"]["id"], record["attempt"]["phase"])
```

Replace both example values. Stop on absent, multiple or inconsistent observations and investigate the recorded task. Never remove the intent or issue a replacement with a different name. Only a verified, released success completes the flow. A held, failed, unknown or cancelled attempt requires review.

## Batch verification

This single-process job is suitable for a private batch runner such as Cloud Run Jobs. Give it the Roplu package, the checked-out `deployment/integrations` module, and a read-only mounted directory containing `record.json` and `artifact.json`. Generate both files on the controller with the same attempt ID. Use an empty, private directory and keep the trusted digest and attempt ID separate.

```python
from pathlib import Path
from roplu.evidence import artifacts, records
from roplu.state.db import Database

db = Database(Path("/srv/roplu/state"), initialize=False)
folder = Path("/srv/roplu/private-export")
folder.mkdir(mode=0o700)
attempt = "replace-with-the-observed-attempt-id"
record = records.attempt_record(db, attempt)
(folder / "record.json").write_bytes(records.canonical(record))
artifacts.export(db, attempt, folder / "artifact.json")
print(record["record_digest"])
```

Use exact artifact bytes. Pretty-printing the artifact invalidates it. Supply the expected record digest and attempt ID from the trusted execution receipt. Run the same command locally or as the operator-managed job's fixed entry point.

```sh
python -m deployment.integrations.verify_job --folder "$folder" \
  --attempt "$attempt" --expect "$trusted_digest" > receipt.json
```

Continue only on exit code zero. The verifier checks the execution history, release, outcome, artifact identity, size, digest and exact canonical bytes. It emits one compact JSON object without a trailing newline. The receipt has no host names, IDs or test sources. Hashes may still reveal correlations. Publication needs an independent decision. No image build, upload, provider invocation, scheduler registration or approval occurs here.

## Read-only edge receipt

The Workers module `deployment/integrations/worker.mjs` expects a KV binding named `RECEIPTS`. For receipts explicitly approved for this audience, the operator can provision exact receipt bytes under their 64-character lowercase SHA-256 hex key. No upload route exists. A client with an independently known digest can read `GET /v1/receipts/<hex>`. Missing objects return 404. Invalid hashes, extra fields, noncanonical encodings and unsuccessful outcomes return 502. Other methods return 405. Keep access controls outside this handler. A digest is neither a permission check nor a signature.

## Data-only manifest checks

The second workload checks a release manifest's structure, filenames, sizes and digest syntax. It never opens listed paths or authenticates the files. From the checkout, choose a new output directory.

```sh
PYTHONPATH=src python -m deployment.integrations.prepare_manifest \
  deployment/integrations/manifest.example.json reviewed-manifest
```

The generator embeds a bounded JSON object as base64 data in a fixed Node test. Inspect the generated test before admitting its revision. It uses the existing Node worker and has no additional execution backend.
