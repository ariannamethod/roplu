# One-shot application workers

These eight experimental drivers run one reviewed, self-contained CommonJS test file. The local checks exercise Node and synthetic provider responses. Live qualification is outstanding for every row. None of these drivers converts inventory into a Docker slot.

## Prepare the operator account

Use an isolated nonproduction account, project or application with permission to create, observe and remove the indicated resource. Review costs, quotas and provider retention first. No new account or billing setup is performed. A provider may charge while jobs wait, start or stop. Timeouts bound individual operations and the Node child. They are not a spending cap.

The workload must be safe to transmit and to run in this environment. The transfer uses reversible encoding. Roplu verifies the staged bytes against the approved digest before submission and again before starting execution. Provider command histories, job records and logs can retain it. Use synthetic tests without secrets, personal information, repository credentials or production data. Tests may have network or filesystem access. The Node child has an empty environment, which alone does not isolate it from the host. Use a dedicated account for PythonAnywhere. Render one-off jobs inherit base service configuration. Keep that service free of secrets and attached to a disposable environment.

Select the matching provider key in the local operator CLI. Supply a JSON object with exactly the named keys. IDs must be concrete and drawn from the intended account. Supply provider tokens through the indicated environment variables. Test code is limited to 16 KiB. Provider-specific command limits may be lower. For each image field provide a reviewed immutable image such as `node@sha256:` followed by the 64 lowercase hexadecimal digits of an approved image manifest. The image must include Node.js with `node --test` on its path. The adapter neither builds nor pushes an image.

| Inventory key | Configuration fields and native identity | What is created and how it ends |
| --- | --- | --- |
| `fly` | `app`, `region`, `image`, with `FLY_API_TOKEN` | One [Fly Machine](https://docs.fly.io/machines/api/machines-resource) in an existing app. No services or mounts. A separate start follows version capture. A single successful guest exit is required. Cleanup deletes this machine and checks for absence. |
| `render` | `service` with `RENDER_API_KEY` | A [one-off job](https://render.com/docs/one-off-jobs) on a reviewed Node service. Success requires `succeeded`. Cleanup cancels a pending job and observes a terminal state. Render reclaims compute and retains the job record. |
| `huggingface` | `runtime` set to `jobs`, `namespace`, `image`, with `HF_TOKEN` | [Hugging Face Jobs](https://huggingface.co/docs/huggingface_hub/guides/jobs) runs the image on `cpu-basic`. Success requires `COMPLETED`. Cleanup cancels unfinished work and verifies its terminal state. This requires Jobs access and billing independently of Spaces inventory. No Space is created or edited. |
| `northflank` | `project`, `plan` (deployment plan ID), `image`, with `NORTHFLANK_API_TOKEN` | A [manual job](https://northflank.com/docs/v1/api/project/jobs/create-job) with no automatic source triggers and zero retries. [One run](https://northflank.com/docs/v1/api/project/jobs/run-job) must match its original ID and finish successfully. Deletion checks the job's permanent UID and confirms absence. |
| `pythonanywhere` | `region` set to `us` or `eu`, `username`, with `PYTHONANYWHERE_API_TOKEN` | A [scheduled task](https://help.pythonanywhere.com/pages/API) set for the UTC minute two minutes ahead. Allow at least 150 seconds and confirm your account schedules in UTC. Requires an installed Node version supporting the [permission model](https://nodejs.org/api/permissions.html) and [in-process test execution](https://nodejs.org/api/cli.html#--test-isolationmode), plus Python 3 and hard links in the home directory. |
| `pythonanywhere-always` | Same configuration as above and a plan permitting [always-on tasks](https://help.pythonanywhere.com/pages/AlwaysOnTasks/) | A new always-on task. An exclusive per-run file prevents another execution after restart. Only a single successful result counts. |
| `railway` | `project` and `environment` IDs, authenticated [Railway CLI](https://docs.railway.com/cli/sandbox) supporting `--no-wait` and `list --all --json` | One Railway Sandbox with a ten-minute idle timeout and no requested domain or private network. The CLI can change its active sandbox selection. Every operation uses the exact project, environment and sandbox ID. Confirmation requires the matching creation timestamp and `DESTROYED` record. |
| `koyeb` | `app` (existing app ID), `image` (sandbox-compatible image), `region`, with `KOYEB_API_TOKEN` | Use the optional [Koyeb Python SDK](https://github.com/koyeb/koyeb-python-sdk/blob/main/docs/sandbox.md) installed for the operator interpreter. The SDK creates a Sandbox in the existing app with network blocking. A successful execution result is required. [Service deletion](https://www.koyeb.com/docs/reference/api) targets the named service ID after checking its app. The app is retained. |

For example, a Render configuration contains just the existing private test service identifier.

```json
{"service":"srv-example"}
```

Review the exact test, plan digest and cost before launching. Keep the private provider home through shutdown. A success receipt requires independent result and teardown checks. A terminal record for Render or Hugging Face attests to the end of compute. It does not erase provider history.

### Railway execution evidence

Railway receives the Node command through standard input. The wrapper checks
the delivered bytes against the approved SHA-256 digest before execution.
After a passing test and removal of the staging directory, it prints one line
with the run ID and digest. Empty or unrelated output leaves the result unknown
even if the shell returned zero. Cleanup still runs. The [offline CLI checks](provider-cli-checks.md)
exercise both delivery and dropped input.

## Interrupted work

Use cleanup with the original run ID and retain its journal and staged test. Never recreate a resource to resolve a missing creation reply. The adapter can find a uniquely marked Fly Machine, PythonAnywhere task, Northflank job or Koyeb Sandbox in its original scope. Missing or mismatched evidence keeps cleanup unresolved. An initial HTTP 404 cannot prove a deletion. Roplu first verifies ownership, then records the exact deletion target on disk before requesting deletion. If the reply is lost, cleanup can reconcile the recorded request with a later absence. A lost Render, Hugging Face or Railway create response requires review of the provider console. Check the dedicated project and the recorded attempt time. A missing Railway list entry alone cannot close the run. The CLI may limit the list to 100 rows.

For PythonAnywhere, provide an account where the task command can resolve Python 3 and a current Node executable. The driver additionally requires the files API in that account. A one-use runner at `/home/USERNAME/.RUN_ID.permit` contains the approved test. The task acquires an exclusive hard link named `.RUN_ID.lock`, consumes the permit and checks its digest before starting Node. A late restart cannot use the consumed permit, even after cleanup removes the lock. The supervised Node process runs tests in-process without child process permission. Timeout triggers process-group termination. The runner writes `.RUN_ID.result` only after observing that the process group ended.

Cleanup first verifies deletion of the exact task. It then revokes an unused permit or validates both the lock and a completion receipt before deleting the files. Missing proof keeps cleanup unresolved. If an account denies process-group inspection or the runner was interrupted, inspect the account's process list before handling leftovers. Recovery never starts a second task. Always-on and scheduled tasks can outlive the operator process, so resume cleanup promptly.

[Defang release tasks](https://docs.defang.io/docs/concepts/one-off-jobs) currently require a deployment on AWS or GCP. A successful Compose command alone does not prove deletion of underlying cloud resources. The separate `defang` adapter supports a local rehearsal with `{"runtime":"compose-local"}`. Verify the intended cloud independently before authorizing a deployment.

## Verify locally

```sh
PYTHONPATH=src python -m pytest -q -rs tests/test_provider_apps.py
```

The tests make no provider calls. They exercise all eight drivers with simulated responses, reject changed identities and ambiguous cleanup, and run both passing and failing local Node tests when Node is present. Before reporting any provider as live, retain creation identity, test status, interrupted-run behavior and a scoped final read-back from that provider.
