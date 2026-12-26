# Run the synthetic recovery drill with a model inside the VM

**0.2.0 · Experimental, source checkout required.** The `guest-agent` profile runs one stage of Yople's `disaster-recovery-drill` per temporary Linux x86-64 VM. Bernstein holds the assignment and evidence on the controller. The guest runs Qwen locally on its CPU. The [isolated Python workflow](cloud-handoffs.md) uses a separate execution profile. Keep every stage in a chain on the same profile.

**Use synthetic data only.** The built-in inventory contains 22 numbered checks, including two unknown outcomes. The VM receives the program and mission through provider metadata. The serial console carries up to 2,048 bytes of JSON encoded as reversible base64, including a small SQLite snapshot or rows. Providers may retain metadata, console history and logs after deletion. Keep real backups, customer data, API keys, operator sessions and private prompts out of the mission.

## What the model controls

At each turn, the guest describes an observation and offers two named tools. Local `llama-completion` generates one token, `A` or `B`, with a grammar and temperature zero. Python maps it to a fixed operation. A timeout, process error or unexpected answer stops the stage. The model has no shell, cloud client, approval mechanism or ability to add tools.

| Stage | Model choices | Required evidence |
| --- | --- | --- |
| `snapshot-state-inventory` | SQLite online backup or row export, then a quick or full integrity check | A reader preserves all 22 committed rows during an uncommitted deletion. The standalone database is 8,192 bytes and has its own SHA-256. |
| `execute-isolated-restore` | Select a candidate, choose a recovery method if its checksum fails, then select an integrity check | The guest reopens the restored database and verifies all 22 original rows. A rejected selection remains in the trace. |
| `verify-data-parity` | Compare using SQL or ordered rows, then audit all rows or only unresolved rows | Every field matches the built-in reference. The audit covers 22 or 2 rows and preserves both unknown outcomes. |

**How to read a restore trace.** The challenge determines which candidate contains the full snapshot and which contains only its first 4,096 bytes.

1. The model chooses `restore_A` or `restore_B`. Python checks the selected bytes against the snapshot digest. A valid selection proceeds directly to SQLite backup.
2. If the selection fails, keep that decision in the trace. The guest excludes the damaged candidate and verifies the remaining copy. The model now chooses `recover_backup` (SQLite backup) or `recover_copy` (byte-for-byte copy). Both operate on the verified copy only. If no copy verifies, stop the handoff.
3. The guest reopens the restored database. The model selects `integrity_check` or `quick_check`. Expect two decisions on the direct path and three after a rejection. A checksum failure never authorizes another VM.

The guest records the token, tool, prompt digest and elapsed milliseconds for each turn. Python verifies the result independently of the tool choice. Both snapshot tools use 4,096-byte pages with auto-vacuum disabled. This keeps the 22-row fixture at two pages (8,192 bytes) across SQLite builds with different defaults. The damaged copy contains only the first page.

## What the recorded exercise established

One synthetic recovery exercise ran on three temporary x86-64 VMs.
Bernstein 4.0.0 coordinated the Yople graph on the operator machine.
The seven decisions below were made on the guest CPUs. Each result was
checked against the preceding data before the next handoff.

| VM | Observed tools | Result |
| --- | --- | --- |
| EC2 | `online_backup`, `integrity_check` | The snapshot kept all 22 committed rows during an uncommitted deletion. |
| Compute Engine | `restore_A`, `recover_backup`, `integrity_check` | A digest check rejected the damaged selection. The agent recovered the verified copy and checked the reopened database. |
| OCI | `compare_sql`, `audit_all` | All 22 records matched. Checks 3 and 17 remained unknown. |

The first GCP run failed during inference. Replaying its input locally
reproduced repeated selection of the damaged copy. The revised drill
removes that choice after a rejection. OCI had no NAT gateway quota.
A separately authorized IPv4 run failed during download before inference.
The completed path used ephemeral IPv4 on all three VMs, with inbound
connections denied. A second resource check confirmed teardown after
each attempt. The workflow's boundary and readiness checks ran separately
on the controller. The three-stage helper does not sign off those checks.

## Check snapshot layout locally

On Linux, use a Python 3.12+ build that links to `libsqlite3.so.0` and set
`SQLITE3_C` to the path of the SQLite amalgamation (`sqlite3.c`). From the
repository root, check the library defaults on a fresh temporary database,
then run the guest and provider tests with scripted choices and offline fixtures.

```sh
(
  set -eu
  lib=$(mktemp -d)
  trap 'rm -rf "$lib"' EXIT
  make setup PYTHON=/usr/bin/python3 CHECK_ENV="$lib/checks"
  py="$lib/checks/bin/python"
  cc -shared -fPIC -DSQLITE_DEFAULT_AUTOVACUUM=1 -DSQLITE_DEFAULT_PAGE_SIZE=8192 \
    "$SQLITE3_C" -o "$lib/libsqlite3.so.0" -lm -ldl -pthread
  export LD_LIBRARY_PATH="$lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
  "$py" - <<'PY'
from contextlib import closing
import sqlite3

with closing(sqlite3.connect("")) as db:
    assert db.execute("PRAGMA auto_vacuum").fetchone() == (1,)
    assert db.execute("PRAGMA page_size").fetchone() == (8192,)
PY
  PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=src:. "$py" -m pytest -q -rs \
    tests/test_guest*.py tests/test_provider_guest.py
)
```

Use `4096` in both page-size settings to isolate the effect of auto-vacuum.
Setting `PRAGMA auto_vacuum=FULL` after connecting writes a database header,
so it cannot reproduce the initial state of an empty file on this build.

## Before authorizing a VM

1. Use the [provider client and image prerequisites](providers.md#run-an-isolated-python-vm) in a disposable account or project with deletion rights. Check quota and regional pricing for compute, boot disk, IPv4, NAT, transfer and retained logs. Include time for cleanup. A timeout cannot cap spending.
2. Check the [execution profile and private ranges](providers.md#execution-profiles). Review the guest-specific resources below. Each stage downloads about 516 MB before extraction. Allow room for both the archives and extracted files. A separate offline status classification test on emulated Linux amd64 used one CPU and peaked at about 602 MiB in a 670 MiB container. Allow additional memory for the OS and startup services. That measurement gives no cloud performance guarantee.
3. Confirm that the guest image provides Python 3.12+, SQLite, CA certificates, `dpkg-deb`, `runuser`, `timeout` and network namespaces. The pinned OpenMP library requires glibc 2.38 or newer.

| Provider | VM and image | Outbound route | Cleanup checks |
| --- | --- | --- | --- |
| `aws-ec2` | `t3.small`, Debian 13 AMD64 | Ephemeral public IPv4 and internet gateway | Instance, disk, interface, gateway, subnet and VPC |
| `gcp-compute` | `e2-small`, dated Debian 13 image | Ephemeral public IPv4 | VM, disk, address reservation, firewall rules, subnet and network |
| `oci` | `VM.Standard.E2.1.Micro`, Canonical Ubuntu 24.04 | Private subnet and temporary NAT gateway by default. An explicitly approved plan can use ephemeral public IPv4 and an internet gateway. | Instance, boot volume, console history capture, selected gateway, subnet and VCN |

**Check OCI quotas before planning.** Confirm available regional capacity for the shape, boot volume, network and chosen gateway. Omit `address` for private NAT. If the NAT gateway quota is zero, stop. To use a public address, first check public IPv4 and internet gateway quotas, exposure and costs. Set `"address": "ephemeral-ipv4"` in the OCI config only and verify `agent.address` in the new plan before approval. There is no automatic fallback. After a failed operation use a clean board or a distinct Bernstein task with a new operation key and fresh approval. Keep the original board and receipt intact.

The profile denies inbound connections and permits outbound TCP 443 for bootstrap. The network rule permits that port across all IPv4 destinations. The downloader separately limits HTTPS redirects to the approved source domains and their subdomains. Provider DNS and metadata services operate separately. Download hosts can observe the request and source address. After fetching the assets, the unprivileged inference process runs in a fresh network namespace with no external connectivity.

On OCI with ephemeral IPv4, cloud-init runs the [download helper](../src/roplu/provisioning/oci_fetch.py) in its final stage. Check `agent.fetch_sha256` before launch. Only a DNS error, connection failure, timeout or HTTP 5xx can trigger one more fetch within the original 180-second limit. A second fetch can double download volume. A digest or certificate mismatch stops the job. This never retries a VM launch or model turn.

The guest records a number instead of a raw error message. For this helper, 51 means DNS, 52 TLS, 53 another connection failure, 54 HTTP 401 or 403, 55 HTTP 429, 56 another HTTP error, 57 local I/O, 58 an unexpected exception and 59 a full disk. A timeout returns 44 and a failed content check returns 46. Keep the original receipt when a provider returns an unknown result.

## Verify the downloads

The [guest program](../src/roplu/provisioning/guest_agent.py) checks each exact size and SHA-256 before extraction. The assets stay in temporary guest storage. Roplu distributes the downloader only. Leave weights, binaries and extracted libraries out of source exports, release kits and evidence bundles.

| Public artifact | Bytes | SHA-256 |
| --- | ---: | --- |
| [Qwen2.5-0.5B-Instruct Q4_K_M](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/9217f5db79a29953eb74d5343926648285ec7e67/qwen2.5-0.5b-instruct-q4_k_m.gguf) | 491400032 | `74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db` |
| [llama.cpp b8130 Ubuntu x64 CPU archive](https://github.com/ggml-org/llama.cpp/releases/download/b8130/llama-b8130-bin-ubuntu-x64.tar.gz) | 24864028 | `d07c575eccad9095e1b7796cfdfb7c78c34a1c5652d85411b9d72880087eb4af` |
| [Debian trixie libgomp1 amd64](https://deb.debian.org/debian/pool/main/g/gcc-14/libgomp1_14.2.0-19_amd64.deb) | 137148 | `72b7a1a33c48f3195efeb044111b34ae684b1e640bb6495c832443b798601cd5` |

The pins were checked against Hugging Face LFS metadata, the GitHub release digest and Debian's signed package index. Review the [Qwen Apache 2.0 license](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/blob/9217f5db79a29953eb74d5343926648285ec7e67/LICENSE), [llama.cpp MIT license](https://github.com/ggml-org/llama.cpp/blob/b8130/LICENSE) and [GNU libgomp terms](https://github.com/gcc-mirror/gcc/blob/releases/gcc-14.2.0/libgomp/libgomp.h) (GPL-3.0-or-later with the [GCC Runtime Library Exception 3.1](https://www.gnu.org/licenses/gcc-exception-3.1.html)). Stop on a missing or changed asset. A replacement requires a new review and plan.

## Review one stage at a time

### Initialize the private board once

Work from the checkout root in a Python environment with Bernstein 4.0.0, Bernstein Addons Org Kit 0.2.0 and Role Pack 0.1.0. Follow the [trusted input procedure](cloud-handoffs.md#1-establish-the-trusted-inputs). Set `BOARD` to a new absolute directory under an existing private parent and `REFERENCE` to the reviewed Yople JSON. Set `YOPLE_SHA256` to its independently verified SHA-256. The reference used for this drill has digest `24d43e9ee98ef2371c4249d05a4477aec831e9555bcaebb0ece2dd288754e55e`.

```sh
umask 077
export PYTHONPATH="src${PYTHONPATH:+:$PYTHONPATH}"
roplu_drill() {
  python3 tools/guest_drill.py --home "$BOARD" --reference "$REFERENCE" \
    --sha256 "$YOPLE_SHA256" "$@"
}
roplu_drill init
```

The [staging tool](../tools/guest_drill.py) initializes a minimal workspace, compiles the graph and creates five tasks. Expect five stage names and task IDs. Protect the board, including its journal and `.seal` signing key. Use the same checkout and board throughout recovery. In a new shell, restore the variables and function above and skip `init`. The bridge handles only the first three tasks. The boundary check and readiness decision need separate handlers and review.

### Stage a mission and compare plans

Set `CONFIG` to the absolute path of the current provider's private JSON file. Include `"mode": "guest-agent"` and `"output": "json"` alongside the [provider fields](providers.md#run-an-isolated-python-vm). Use these pairs in order. Complete the handoff for one stage before preparing the next.

| `PLATFORM` | `N` | Stage |
| --- | --- | --- |
| `aws-ec2` | `0` | `snapshot-state-inventory` |
| `gcp-compute` | `1` | `execute-isolated-restore` |
| `oci` | `2` | `verify-data-parity` |

The first stage is shown below. For each successor, change `PLATFORM`, `N` and `CONFIG` together. Run the whole block again. Stop on any error. Planning writes local task and mission state without creating a VM.

```sh
PLATFORM=aws-ec2
N=0
RUN_HOME="$BOARD/runs"
roplu_drill plan "$PLATFORM" --config "$CONFIG"

MISSION="$BOARD/mission${N}.json"
ASSIGNMENT="$BOARD/assignment${N}.json"
TASK_ID=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["task_id"])' < "$ASSIGNMENT")
python3 -m roplu.providers --home "$RUN_HOME" plan "$PLATFORM" \
  --config "$CONFIG" --test "$MISSION" --assignment "$ASSIGNMENT" \
  --key "$TASK_ID" --timeout 540
```

The bridge verifies completed predecessors and their sealed reports before claiming the eligible task. It saves a canonical JSON mission (up to 9,000 bytes) with a fresh 16-character lowercase hexadecimal challenge. Each successor receives the exact preceding output under `prior`. Repeating the plan for the same task reuses the saved challenge.

Compare the two `approve` values. They must match. Check the stage, current task, account, source, assets, machine, network and input digests. Check that `vm.machine` matches `agent.machine`. Expect `kind=mission`, `execution.profile=guest-agent` and `output=provider-visible-json`. Keep the bridge's 540-second timeout and `$BOARD/runs` provider home. Changing the timeout changes the plan digest. A different home prevents the bridge from locating the run.

The startup payload must fit within 16,384 bytes. The guest allows 180 seconds for fetching, 310 seconds for the inference stage and 145 seconds per model call.

### Launch only the reviewed plan

After authorization for the target, disclosure and cost, set `REVIEWED_DIGEST` to the exact reviewed `approve` value. Run once and save the printed run name as `RUN_ID` immediately. If disconnected, [recover the original run](#recover-and-review-the-evidence).

```sh
python3 -m roplu.providers --home "$RUN_HOME" run "$PLATFORM" \
  --config "$CONFIG" --test "$MISSION" --assignment "$ASSIGNMENT" \
  --key "$TASK_ID" --timeout 540 --approve "$REVIEWED_DIGEST"
```

## Record the handoff

Require `passed`, `closed`, `cleanup=confirmed` and zero remaining resources in the run journal. Check the challenge, trace and data before posting. Use the original run name and plan digest.

```sh
roplu_drill record "$PLATFORM" --run "$RUN_ID" --approved-plan "$REVIEWED_DIGEST"
```

This writes `receipt${N}.json` and `report${N}.json` to the board and posts the exact report content to the private Bernstein journal. Repeating `record` before completion reuses the same report. Have an independent reviewer verify the submitted evidence, run, cleanup and the latest sealed report hash. Once the handoff is approved, set `REVIEWED_REPORT` to the final step's `report_sha256` value, 64 lowercase hexadecimal digits. The plan digest cannot substitute for this report digest.

```sh
roplu_drill finish "$PLATFORM" --reviewed-report "$REVIEWED_REPORT"
roplu_drill verify "$PLATFORM"
```

`finish` marks this bounded task done. `verify` rechecks completed stages through the current one. If completion is uncertain, try `verify` first. Preserve the board on any mismatch. Only after verification should you [stage the next mission](#stage-a-mission-and-compare-plans). Use fresh review values and a new run name for each stage. Completion grants no production approval and leaves Role Pack acceptance to its reviewer.

## Recover and review the evidence

After a disconnect, inspect the original run. Run cleanup if retirement is incomplete, then inspect again. An unsuccessful or unfinished run can make `show` exit nonzero.

```sh
python3 -m roplu.providers --home "$RUN_HOME" show "$RUN_ID"
python3 -m roplu.providers --home "$RUN_HOME" cleanup "$RUN_ID"
python3 -m roplu.providers --home "$RUN_HOME" show "$RUN_ID"
```

* **Hold or unconfirmed cleanup** — Keep the original journal, account access and operation key. Reconcile the owned resources in the table and monitor costs. Retry cleanup only for that run. Guest shutdown alone cannot establish removal.
* **Failed or unknown with confirmed cleanup** — Stop the handoff. Review the last recorded guest step, if available. Check HTTPS access, pins and disk for download errors, then runtime compatibility and resource limits for inference errors. A missing guest result stays unknown even if OCI setup failed before launch.
* **Passed, closed and confirmed** — Check the output, trace, challenge, input digest and provider resource observations before posting the report. The next stage must bind the exact preceding output digest. Use the [offline chain verifier](cloud-handoffs.md#4-verify-a-linear-path-offline) with independently retained Bernstein content hashes.

The verifier checks the pinned reports, assignments, guest profile, distinct boot fingerprints and output-to-input links. Guest timings and fingerprints are self-reported. The chain cannot prove hardware identity, authenticate an untrusted controller or establish production readiness. Keep `approved=false` and obtain independent review before continuing.

### Close a confirmed failure on the private board

Require a `closed` run, `confirmed` cleanup and a full set of zero resource counts. OCI must show `nat=0` for the default route or `gateway=0` for ephemeral IPv4. Use the original run ID and approved plan digest for either of these cases.

* A `failed` result with a verified guest failure marker.
* An OCI setup `ServiceError` before any VM launch request, with no pending operation, VM or guest evidence. The provider receipt stays `unknown`. Only the Bernstein task closes with reason `oci_setup_failed`. Leave every other unknown outcome open for investigation.

```sh
roplu_drill fail "$PLATFORM" --run "$RUN_ID" --approved-plan "$REVIEWED_DIGEST"
```

The command checks the task claim, assignment, mission, failure evidence, journal and receipt. It refuses a successful result, a posted report or inconsistent evidence. Bernstein marks the task failed and blocks dependent tasks. Expect `status=failed`, the task ID, run ID and receipt digest after the board is read back. No VM is launched or retried. Preserve the board if confirmation is interrupted.
