# From a Yople workflow to one Roplu test report

Use this path when the same run must be recognizable to the person who chose a workflow, the task owner and an independent reviewer. The standalone [local test](fleet.md) needs none of these integrations.

| System | Owns | Evidence carried forward |
| --- | --- | --- |
| Yople | A reference copy of a workflow | Reviewed source bytes, workflow ID and plan hash |
| Bernstein Addons · Org Kit | A compiled, dependency-ordered plan | Stage hash, role, prerequisites and approval gates |
| Bernstein | Task identity, lifecycle and evidence store | In-progress task snapshot, versioned report and journal |
| Roplu | One admitted workload, its slot and its recovery | Input revision, attempt ID, result, artifact digest and cleanup observation |
| Bernstein Addons · Role Pack | Independent acceptance | Reviewed bytes and a decision by an authorized reviewer |

## 1. Choose a workflow

The joint offline check used Bernstein **4.0.0**, Org Kit **0.2.0** and Role Pack **0.1.0**. Use the add-ons from a reviewed installation in the same Python environment. The separate [report adapter](bernstein.md) also handles 3.20.0. These add-ons require Bernstein 3.24 or newer below 5. Do not mix their environment with 3.20.0.

Choose `code-review-merge` in Yople. Save the raw `workflows/code-review-merge.json` catalog record and retain its SHA-256 from an independently reviewed catalog index. Preserve source revision and verification status. A local digest match does not verify the publisher. Descriptive fields and instructions from the catalog have no authority to execute.

Compile the approved workflow by name in Org Kit. Read accepted stages from the owner of the workflow. For the `run-tests` stage the example requires an accepted `draft-change`. An empty accepted set must block it. Keep the approval gates attached even after tests pass.

## 2. Keep the identities together

Use a trusted Bernstein task snapshot after the transition to `in_progress`. A claim alone is insufficient. Validate the role, operator policy, approved tests and budget before execution. Compute the submitted revision with `roplu.execution.workload.revision(roplu.execution.workload.snapshot(directory))`. Pin the assignment before dispatch and keep the resulting bytes in the task owner's trusted evidence store.

```python
from bernstein_org_kit.compiler import compile_workflow
from roplu.evidence.records import canonical
from roplu.integrations.workflow import prepare_assignment

assignment = prepare_assignment(
    reference_path, expected_sha256=reviewed_sha256,
    plan=compile_workflow("code-review-merge"),
    stage_id="run-tests", accepted=set(accepted_ids),
    task=task, input_revision=submitted_revision, version="4.0.0",
)
with assignment_path.open("xb") as output:
    output.write(canonical(assignment))
```

Use a new private path per assignment. Pass the task's exact `id` to `roplu run ... --task`. Save the attempt ID alongside the assignment independently of the returned report. Reload the original assignment with `json.loads(assignment_path.read_bytes())` for review. Even if two stages have the same role, reassigning an attempt must fail. An interrupted response calls for inspection of that same attempt.

## 3. Link an existing report

This Python function needs a trusted plan and stage state. The caller supplies actual controller observations. The reference file is never executed. Install the package from the same checkout as the [CLI](install.md).

```python
from bernstein_org_kit.compiler import compile_workflow
from roplu.integrations.bernstein import report
from roplu.integrations.workflow import link_report


def prepare_review(reference_path, reviewed_sha256, accepted_ids, task,
                   execution_record, submitted_revision, saved_attempt_id,
                   saved_assignment):
    plan = compile_workflow("code-review-merge")
    link = link_report(
        reference_path,  # pathlib.Path to the reviewed raw Yople JSON
        expected_sha256=reviewed_sha256,  # lowercase hex from the trusted index
        plan=plan,
        stage_id="run-tests",
        accepted=set(accepted_ids),
        task=task,  # trusted Bernstein Task.to_dict()
        saved_assignment=saved_assignment,
        record=execution_record,
        input_revision=submitted_revision,
        attempt_id=saved_attempt_id,
        version="4.0.0",
    )
    return link, report(task, execution_record, version="4.0.0")
```

Expect a `roplu.workflow-link.v1` sidecar plus a `roplu.bernstein.report.v1` envelope with the same content hash. Keep the link separate from the report body so the canonical hash stays stable. An exception means the reference, plan, stage, role, prerequisites or execution could not be matched. Recheck the source version and observed IDs. Never bypass a mismatch by taking the expected hash from the disputed file.

This is a consistency check on supplied snapshots. Trust in the task-to-stage assignment, accepted stage set, user authority and review process comes from the caller. The link always says `approved=false`. It creates no task, cloud worker or remote action.

## 4. Recover without starting a duplicate

A `hold` report can contain a passing test. Inspect Roplu's `pending` and `attempt` views, then reconcile the original attempt when evidence is available. A subsequent release is a new report revision under the same task and `execution-<attempt_id>` key. Verify the latest stored row, full revision sequence and artifact bytes using [matches_snapshot](bernstein.md#check-the-observed-head). A stale report cannot stand in for a current one.

## 5. Review and acceptance

After an independently authorized posting, review the exact canonical payload in Bernstein. Check journal identity separately. A missing external seal can leave identity unverifiable even though the artifact chain matches. Keep the task pending if the required proof is unavailable. Role Pack should reject self-review, missing approval and changed files. A checked link, successful Docker exit, matching hash or `completed` report alone grants no acceptance.

## Run the integrated check

Set up the exact optional packages listed above, the local Docker engine and
the [pinned Node image](install.md#run-the-included-test). Use Python 3.12 or
newer supported by those packages. Generate the default
[`existing-mac` manifest](../deployment/terraform/README.md) in a temporary
directory. Keep its path in `MANIFEST`. Set `REFERENCE` to the reviewed
raw JSON workflow file and `REVIEWED_SHA256` to its digest from the trusted
Yople index. From the Roplu root run the following.

```sh
umask 077
scratch=$(mktemp -d)
echo "$scratch"
PYTHONPATH=src python3 -B tools/check_ecosystem.py \
  --reference "$REFERENCE" --sha256 "$REVIEWED_SHA256" \
  --manifest "$MANIFEST" --out "$scratch/run"
```

This command creates a new private fixture workspace, registers only the
two sample slots, runs the bundled test once in local Docker and posts a
report to a new temporary Bernstein evidence store. It uses a synthetic task
and an example predecessor set. It does not submit live work to Bernstein.
The ephemeral fixture signing key expires with the process. Keep the local
summary for comparison. It cannot establish external journal identity.

Expect `SUCCEEDED`, `RELEASED`, `cleanup_absent=true`, `matched=true` and
`approval_blocked=true`. A blocked approval is the expected result because
no reviewer accepted this fixture. If the run stops, inspect the printed
workspace and `roplu --home "$scratch/run/roplu" pending` before any retry.

## What was exercised

The local integration test combined real catalog bytes, compiled stages, add-on hooks, a temporary Bernstein task store, one local Node worker and a simulated engine cleanup interruption. The fixture replayed an in-progress snapshot into an isolated store. It verified two revisions and exercised rejection paths. The integrated check also ran the `run-tests` example in real local Docker, matched its current Bernstein report and retained the independent acceptance requirement. Live dispatch, unattended acceptance, remote enrollment and a native Roplu add-on are outside this preview.

## Provider receipts

Use the [provider CLI](providers.md) from the checkout root. The command below consumes existing trusted files. It cannot start a task, make an external request, approve an operation or change Bernstein's state. It creates a new private output file and refuses to overwrite existing evidence.

1. Export the selected Yople workflow as `reference.json`. Obtain `YOPLE_SHA256` independently from the reviewed catalog manifest. Save the Org Kit compiled JSON as `compiled.json` and the authorized Bernstein 4.0.0 in-progress task snapshot as `task.json`. Choose accepted predecessors from the workflow owner's ledger. Use one `--accepted` per accepted stage.
2. Run the following example in a POSIX shell. Replace `TASK_ID` with the exact task ID. Assign the real test file before planning. Provider assignments use a SHA-256 over that file's raw bytes.
3. Review the execution plan and the authority for this specific job. Copy the approved digest into `PROVIDER_PLAN`. Keep the run ID independently of the worker receipt. Reusing the same home, platform, inputs and key retrieves the original operation.
4. Refresh the task snapshot and approval state. Export only if the original assignment, input, workflow, role, run and plan still match. A missing or unsuccessful result, uncertain cleanup or a changed receipt blocks the export.

```sh
umask 077
export PYTHONPATH=src
job=examples/providers/sum.test.cjs
provider_stage() {
  python3 tools/provider_stage.py "$@" --reference reference.json \
    --sha256 "$YOPLE_SHA256" --plan compiled.json --stage run-tests \
    --accepted draft-change --task task.json --version 4.0.0
}
provider_stage assign --test "$job" --out assignment.json
provider_job() {
  local_action=$1
  shift
  python3 -m roplu.providers "$local_action" local "$@" --config examples/providers/local.json \
    --key "$TASK_ID" --test "$job" --assignment assignment.json
}
provider_job plan
# Stop and review the exact plan before continuing.
provider_job run --approve "$PROVIDER_PLAN"
# Set RUN_ID to the retained run name and refresh the trusted task snapshot.
provider_stage report --directory "$HOME/.roplu-providers/$RUN_ID" \
    --assignment assignment.json --run "$RUN_ID" \
    --approved-plan "$PROVIDER_PLAN" --out report.json
```

The report contains a Bernstein report payload, byte length, hash, task ID and run-specific key. Submit the payload through the authorized task owner. Compare the latest journal entry with the exported task ID, key, size and content hash. An independent reviewer decides acceptance. A matching JSON file alone cannot authenticate its author.

### Rehearse the whole chain locally

Run in the reviewed Bernstein 4.0.0 environment with Org Kit 0.2.0, Role Pack 0.1.0, Docker and a cached image. Choose an unused directory on a private disk.

```sh
PYTHONPATH=src python3 tools/check_provider_workflow.py \
  --reference reference.json --sha256 "$YOPLE_SHA256" --out "$HOME/.roplu-demo-stage"
```

This exercise creates an isolated TaskStore, claims a task, replays an in-progress fixture in a separate store and runs the bundled Docker test. It checks that a second submission returns the original receipt, a different run is rejected, the signed local journal matches and acceptance without review stays blocked. Expect `journal_match`, `successor_rejected` and `blocked_without_review` to be true. The pilot never touches the shared company queue.
