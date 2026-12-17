# Carry one verified result to the next cloud

This page describes `isolated-python`. See the [in-guest profile](guest-agent.md) for model execution on the VM. The two profiles cannot be mixed in a single evidence path.

The isolated Python exercise uses a native agent session for each task. Bernstein records the claim, role, task state and evidence. The Yople reference selects the workflow and its dependencies. Roplu runs a reviewed, self-contained workload on a temporary private VM, retrieves its bounded output, removes the VM and checks remaining resources. The language model stays in the native client. Cloud guests receive neither model credentials nor the operator's session.

The recovery drill exercises three data-processing stages of the Yople `disaster-recovery-drill` graph. The rest of the graph requires a boundary check and a readiness decision. A valid three-stage chain grants neither production approval nor the right to run the next task.

| Stage | Worker | Input and action |
| --- | --- | --- |
| `snapshot-state-inventory` | Amazon EC2 | Create a SQLite inventory from redacted run categories. Observe an older reader and an uncommitted write. Export the committed view with a digest. |
| `execute-isolated-restore` | Google Compute Engine | Receive the exact previous output. Reject a deliberately damaged copy, restore from the checked snapshot and reopen the new database. |
| `verify-data-parity` | Oracle Cloud Infrastructure | Compare the restored records with independently retained evidence of the original inventory. Preserve unknown outcomes. |

## 1. Establish the trusted inputs

Use the full source checkout in a private working directory. Follow [the provider guide](providers.md#run-an-isolated-python-vm) for account, network, image and billing prerequisites. Use an isolated Bernstein 4.0.0 TaskStore and Org Kit 0.2.0. The Org Kit compiler starts with the packaged role registry and applies workspace overrides. Confirm that every stage resolves to its expected role and the compiled plan hash matches the reviewed reference. Keep the reviewed Yople reference, its independent SHA-256 and the compiled plan. Keep the evidence journal's signing material on the controller.

Create one native task per stage with its actual role and dependencies. Claim only eligible tasks. Retain the task ID, current in-progress snapshot and session ownership from the durable journal. Never pass off a replay fixture as the current state. Before accepting a predecessor for this exercise, have a separate operator check its artifact, exact run, result, resource observations and permitted scope. Keep the decision bound to the reviewed digest.

## 2. Review the guest and prepare the assignment

Use [the stage tool](ecosystem.md#provider-receipts) with the correct stage, accepted dependencies and task snapshot. Replace the sample CommonJS job with the exact UTF-8 Python file. Use the same file, assignment and `--key` equal to the Bernstein task ID for the provider plan and run.

For a JSON handoff add `"output": "json"` alongside `"mode": "isolated-python"` in the private VM configuration. The displayed plan must say `provider-visible-json`. Without this explicit option, the guest returns a status marker only.

* One bounded guest writes exactly one nonempty UTF-8 JSON object to stdout. Use no more than 2,048 bytes including any newline. Include `stage` set to the Yople stage ID. For a successor include `input_sha256` computed over the exact canonical `output.json` of the preceding run.
* The guest runs as an unprivileged user. Use a temporary directory for files. Do not assume the working directory is writable. Keep source, dependencies and work within the [VM limits](providers.md#run-an-isolated-python-vm).
* Use only information approved for disclosure to the selected providers. The console carries reversible base64, and instance metadata and provider logs can survive termination. Keep account identifiers, tokens, personal data, real backups and proprietary workloads out of this experiment.
* An admitted agent must review the input and make its own decision on the observation. A shell exit alone cannot establish a JSON handoff. Roplu checks the run name, source digest, output chunks, length and wire digest, stores the canonical JSON and binds its digest to the receipt. The controller never executes the returned JSON.

## 3. Reconcile before passing the result on

When the connection breaks, use [show and cleanup](providers.md#resume-after-a-disconnect) with the original run ID and provider home. If you used a custom home, put `--home "$RUN_HOME"` before `show` or `cleanup`. A conflicting, missing or incomplete result blocks a handoff. Reconcile resource state even after an unsuccessful guest run. A lost response never authorizes a second guest.

Export a Bernstein envelope with `tools/provider_stage.py report` only after the original run is closed and passed. The exporter rechecks the assignment and the result bytes. Post the content through the authorized Bernstein evidence API. Retain the latest verified journal entry and the exact **content** file for each stage. The content file is the canonical encoding of the envelope's `content` object, without a trailing newline. Save it separately from the surrounding envelope and the guest output.

## 4. Verify a linear path offline

The checker accepts ordered steps from a root through a sequence of single-predecessor stages. Use the lower-case hex suffixes of the latest verified Bernstein content hashes. Supply the reference hash independently. Never derive a trusted pin from the file under review.

```sh
PYTHONPATH=src python3 -m roplu.provider_chain \
  --reference disaster-recovery-drill.json --sha256 "$YOPLE_SHA256" \
  --plan compiled.json \
  --step snapshot.content.json "$SNAPSHOT_SHA256" \
  --step restore.content.json "$RESTORE_SHA256" \
  --step parity.content.json "$PARITY_SHA256"
```

Expect the task, run, platform, input, output and report digests for each stage and `approved=false`. A mismatch exits with status 2 and emits no partial success. Check the original journal before retrying. The checker validates the consistency of the supplied evidence. It cannot authenticate a locally fabricated journal, establish the latest version on its own, prove the model ran inside a VM or attest to work outside these steps.

For joins, follow the compiled dependency graph and independently verify each branch. The linear checker refuses to infer that an unobserved branch was accepted.
