# Where to find things in Roplu

Start with a task. The links below point to the code that owns the decision.

| Task | Follow the work | Check |
| --- | --- | --- |
| Find a run after a disconnect | [Attempts](../src/roplu/execution/attempts.py) → [recovery](../src/roplu/execution/recovery.py) → [records](../src/roplu/evidence/records.py) | [Worked example](demo.md). A missing result can outlive the worker. |
| See whether a worker is available | [Inventory](../src/roplu/workers/inventory.py) → [planning](../src/roplu/workers/planning.py) → [reservations](../src/roplu/execution/reservations.py) | Only a successful reservation grants a slot. |
| Choose one local slot from a reviewed list | [Selection](../src/roplu/execution/selection.py) → [reservations](../src/roplu/execution/reservations.py) → [runner](../src/roplu/execution/runner.py) | [Run-any guide](run-any.md). Selection ends when the attempt is reserved. |
| Diagnose local prerequisites | [Doctor](../src/roplu/execution/doctor.py) → [preflight findings](../src/roplu/execution/preflight.py) → [local engine](../src/roplu/execution/local_engine.py) | [Doctor guide](doctor.md). Inspection does not admit or run work. |
| Report one attempt to CI | [Records](../src/roplu/evidence/records.py) → [exporters](../src/roplu/integrations/exporters.py) | [JUnit guide](ci-reports.md). Preserve both the report and its exit status. |
| Check transferred evidence without the controller | [Verification](../src/roplu/evidence/verification.py) → [records](../src/roplu/evidence/records.py) and exact artifact bytes | [Worked example](demo.md#verify-the-record-and-artifact). Keep the original attempt ID separately. |
| Add a provider | [Inventory keys](../src/roplu/platforms.py) → [driver selection](../src/roplu/providers.py) → [drivers](../src/roplu/provisioning/drivers/) | [Coverage by mode](providers.md). Keep inventory and provisioning separate. |
| Trace a guest agent | [Plan](../src/roplu/provisioning/guest.py) → [guest](../src/roplu/provisioning/guest_agent.py) → [receipt](../src/roplu/provisioning/output.py) | [Guest agent guide](guest-agent.md) |
| Inspect a local macOS guest attempt | [Experimental guest bridge](../src/roplu/experimental/guest.py) | [Run and recover a guest](experimental-guests.md). Review test results and teardown evidence separately. |
| Check a workflow handoff | [Yople](../src/roplu/integrations/workflow.py) → [provider report](../src/roplu/provisioning/workflow.py) → [Bernstein](../src/roplu/integrations/bernstein.py) | [Cloud handoffs](cloud-handoffs.md) |
| Change the console | [Routes](../src/roplu/api/server.py) → [views](../src/roplu/api/views.py) → [static assets](../src/roplu/static/) | [OpenAPI](../src/roplu/openapi.json) and [console build](odd-ui.md) |

## Entry points

The two console scripts are `roplu` and `roplu-admin`. From a reviewed checkout with `PYTHONPATH=src`, use `python -m roplu --help` and `python -m roplu.providers catalog` to explore the available commands. These two commands do not provision a worker.

Use the documented CLIs and data formats for external tools. The Python imports below are for contributors. If you used an earlier preview, update your imports to match the packages below. For example, `from roplu.db import Database` becomes `from roplu.state.db import Database`. The CLI names, operation keys and receipt schemas stay the same.

| Modules | Responsibility |
| --- | --- |
| [`__init__`](../src/roplu/__init__.py), [`__main__`](../src/roplu/__main__.py), [`cli`](../src/roplu/cli.py), [`admin`](../src/roplu/admin.py) | Package version, main command, operator CLI and offline administration. |
| [`platforms`](../src/roplu/platforms.py), [`collect_inventory`](../src/roplu/collect_inventory.py) | Platform identifiers, inventory fields and explicit reads or exports. |
| [`providers`](../src/roplu/providers.py), [`provider_chain`](../src/roplu/provider_chain.py) | Plan and submit approved operations, then verify a sequence of receipts. |
| [`link_worker`](../src/roplu/link_worker.py) | Respond to an enrolled peer over standard input and output. |

## Execution and recovery

[`roplu.execution`](../src/roplu/execution/)

| Modules | Responsibility |
| --- | --- |
| [`attempts`](../src/roplu/execution/attempts.py), [`reservations`](../src/roplu/execution/reservations.py) | Track the lifecycle of a run and acquire capacity in SQLite. |
| [`selection`](../src/roplu/execution/selection.py) | Select and reserve one eligible slot from an explicit list in one transaction. |
| [`workload`](../src/roplu/execution/workload.py), [`backend`](../src/roplu/execution/backend.py), [`runner`](../src/roplu/execution/runner.py) | Prepare the selected inputs and dispatch once to an admitted backend. |
| [`docker`](../src/roplu/execution/docker.py), [`local_engine`](../src/roplu/execution/local_engine.py) | Run the [Node worker](../src/roplu/worker.cjs) through the local engine. |
| [`doctor`](../src/roplu/execution/doctor.py), [`preflight`](../src/roplu/execution/preflight.py) | Report bounded prerequisite findings with typed failure categories. |
| [`recovery`](../src/roplu/execution/recovery.py), [`restart`](../src/roplu/execution/restart.py), [`withdrawal`](../src/roplu/execution/withdrawal.py) | Reconcile one attempt or all pending attempts. Withdraw only when non-execution is proven. |

## Worker inventory and scheduling

[`roplu.workers`](../src/roplu/workers/)

| Modules | Responsibility |
| --- | --- |
| [`devices`](../src/roplu/workers/devices.py), [`profiles`](../src/roplu/workers/profiles.py), [`inventory`](../src/roplu/workers/inventory.py) | Describe devices, capabilities and commitments. |
| [`registry`](../src/roplu/workers/registry.py), [`health`](../src/roplu/workers/health.py), [`planning`](../src/roplu/workers/planning.py) | Register a worker, evaluate observations and inspect eligible slots. |
| [`fleet`](../src/roplu/workers/fleet.py), [`peers`](../src/roplu/workers/peers.py), [`scheduling`](../src/roplu/workers/scheduling.py) | Reconcile a fleet, exchange peer messages and track schedule occurrences. |

## Provisioning and guest programs

[`roplu.provisioning`](../src/roplu/provisioning/)

| Modules | Responsibility |
| --- | --- |
| [`core`](../src/roplu/provisioning/core.py), [`workflow`](../src/roplu/provisioning/workflow.py) | Journal an operation and bind the receipt to an approved workflow stage. |
| [`profiles`](../src/roplu/provisioning/profiles.py), [VM and service defaults](../src/roplu/provisioning/profiles-v1.toml) | Resolve [operator options](providers.md#execution-profiles) and bind them to the launch approval. |
| [Worker image pins](../src/roplu/state/worker.toml) | Match the Node image and the offline amd64 image ID across the controller, SSH worker and deployment recipes. |
| [`guest`](../src/roplu/provisioning/guest.py), [`guest_agent`](../src/roplu/provisioning/guest_agent.py), [`oci_fetch`](../src/roplu/provisioning/oci_fetch.py), [`output`](../src/roplu/provisioning/output.py) | Check guest inputs, run the bounded exercise, fetch approved guest assets and validate the result. |
| [`worker_bundle`](../src/roplu/provisioning/worker_bundle.py) | List the files needed by a disposable peer. New files stay local until reviewed. |

## Provider drivers

[`roplu.provisioning.drivers`](../src/roplu/provisioning/drivers/)

| Modules | Responsibility |
| --- | --- |
| [`local`](../src/roplu/provisioning/drivers/local.py), [`defang`](../src/roplu/provisioning/drivers/defang.py), [`edge`](../src/roplu/provisioning/drivers/edge.py) | Local Docker and Compose exercises, Cloudflare Workflows and local edge checks. |
| [`hosts`](../src/roplu/provisioning/drivers/hosts.py), [`island`](../src/roplu/provisioning/drivers/island.py), [`gce`](../src/roplu/provisioning/drivers/gce.py), [`oci`](../src/roplu/provisioning/drivers/oci.py) | Existing SSH peers, disposable Docker VMs and isolated guest execution. |
| [`cloud`](../src/roplu/provisioning/drivers/cloud.py), [`apps`](../src/roplu/provisioning/drivers/apps.py), [`github`](../src/roplu/provisioning/drivers/github.py) | One-shot managed jobs, application workers and GitHub Actions. |
| [`cfcontainer`](../src/roplu/provisioning/drivers/cfcontainer.py), [`sandboxes`](../src/roplu/provisioning/drivers/sandboxes.py), [`replit`](../src/roplu/provisioning/drivers/replit.py) | Cloudflare Containers, Deno and Vercel sandboxes and an existing Replit environment. |

## Local HTTP API

[`roplu.api`](../src/roplu/api/)

| Modules | Responsibility |
| --- | --- |
| [`client`](../src/roplu/api/client.py), [`server`](../src/roplu/api/server.py), [`gates`](../src/roplu/api/gates.py) | Loopback client, routes and request policy. |
| [`views`](../src/roplu/api/views.py), [`metrics`](../src/roplu/api/metrics.py) | Status snapshots, event pages and Prometheus output. |

## Local state

[`roplu.state`](../src/roplu/state/)

| Modules | Responsibility |
| --- | --- |
| [`config`](../src/roplu/state/config.py), [`documents`](../src/roplu/state/documents.py), [`db`](../src/roplu/state/db.py), [`locking`](../src/roplu/state/locking.py) | Read settings and structured inputs. Keep transactions and locks local. |
| [`maintenance`](../src/roplu/state/maintenance.py), [`upgrade`](../src/roplu/state/upgrade.py) | Back up or restore a controller and activate a trusted installation. |

## Evidence

[`roplu.evidence`](../src/roplu/evidence/)

| Modules | Responsibility |
| --- | --- |
| [`artifacts`](../src/roplu/evidence/artifacts.py), [`artifact_uri`](../src/roplu/evidence/artifact_uri.py), [`records`](../src/roplu/evidence/records.py) | Inspect exact output bytes, validate artifact addresses and verify portable records. |
| [`verification`](../src/roplu/evidence/verification.py) | Check a saved record and exact artifact bytes without configuration, SQLite or Docker. |

## Workflow and export integrations

[`roplu.integrations`](../src/roplu/integrations/)

| Modules | Responsibility |
| --- | --- |
| [`bernstein`](../src/roplu/integrations/bernstein.py), [`workflow`](../src/roplu/integrations/workflow.py) | Map Bernstein tasks and link evidence to Yople assignments. |
| [`extensions`](../src/roplu/integrations/extensions.py), [`exporters`](../src/roplu/integrations/exporters.py) | Export verified records through in-process JSONL, CSV and JUnit encoders. |

## When moving code

Run [the module tests](../tests/test_modules.py) and the full suite before packaging. The tests import a worker from its actual staged archive and check that every source module is listed here. Verify the installed wheel separately. Deployment helpers stay in the full checkout.
