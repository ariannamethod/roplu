# Single-use managed tests

These six adapters are **experimental**. Local tests exercise the Node entrypoints and simulate provider responses. A passing local suite provides no proof of account access, live capacity or successful cloud teardown.

## Before running a test

Use a dedicated non-production account or project with no shared writers, approved spending, the provider's authenticated CLI and a separate operator responsible for unresolved resources. Pin the account and scope in your configuration. Authorize exactly one reviewed CommonJS test, up to 4,096 UTF-8 bytes. Choose a timeout between 15 and 300 seconds, or at most 210 seconds for Azure Functions. Use Node 24+ and a digest-pinned Linux Node image. The test must be harmless when repeated. A cloud provider can retry operations independently of the controller.

The controller sends the test to the selected provider. Container overrides or environment metadata may retain the test source even after a job ends. Use synthetic inputs with no secrets. The Node child has an empty environment and a timeout. It still runs in an environment with provider-specific privileges and network access. Keep the runtime role unprivileged. Run trusted tests only. Budget for image pulls, execution, provider logs and any standing prerequisites.

Create a JSON file containing exactly the fields in one row. Replace every example value as appropriate. All fields are strings.

| Platform | Inputs | Existing resources and constraints |
| --- | --- | --- |
| `aws-ecs` | `account region cluster definition subnet security_group` | AWS CLI v2, 12-digit account, cluster name and immutable task-definition ARN including revision. The reviewed Fargate definition needs one Linux Node container named `worker` with no entrypoint override, task role, external volumes, application environment, exposed ports or restart policy. Its private subnet requires registry connectivity. Public IP assignment is disabled. |
| `aws-lambda` | `account region role` | A same-account execution role ARN for a temporary Node 24 function. Deny log group creation in the role to avoid a persistent group. No function URL or public trigger is configured. |
| `gcp-run` | `project region identity image` | An existing restricted service account email in that project, e.g. `worker@my-project.iam.gserviceaccount.com`, and a digest-pinned image accessible to Cloud Run. The job uses a single task and zero configured retries. |
| `gcp-services` | `project region identity image invoker` | Same prerequisites, plus a dedicated invoker service account email with invocation permission, authorized impersonation, and a controller on an internal network route to Cloud Run. The service requires internal ingress and authenticated calls. |
| `azure-jobs` | `subscription group location environment image` | An existing Container Apps environment in the same resource group, specified by name. The image must be pullable without registry secrets. One manual execution, one replica, zero retries. Ensure the resource provider is registered before running the CLI. |
| `azure-functions` | `subscription group app` | An existing dedicated Windows Functions host with HTTPS only, public network access disabled, a private route, writable per-function deployment, Node 24 with the v3 programming model, default `/api` route prefix and a per-function default key. The adapter creates a single disposable HTTP handler in that app. Run-from-package and code-first v4 hosts cannot use this profile. |

Example configuration for a private Cloud Run job, using the Node image digest in the Roplu source. Confirm the selected registry and digest are usable in your project before approval.

```json
{
  "project": "my-project",
  "region": "us-central1",
  "identity": "worker@my-project.iam.gserviceaccount.com",
  "image": "docker.io/library/node@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070"
}
```

```sh
python -m roplu.providers plan gcp-run --config job.json --test sum.test.cjs --key example-1
```

Check the test, account, cost and access. To authorize that exact plan, repeat with `run` in place of `plan` and append `--approve` followed by the printed digest. Keep the original key when a response is lost. Use `python -m roplu.providers show RUN_NAME` and `python -m roplu.providers cleanup RUN_NAME` with the same provider home.

## What recovery checks

The controller records a random ownership marker and scope before creation. A duplicate dispatch fails closed. Lambda checks its function ARN and tag, then invokes synchronously. Cloud Run checks its ownership label and UID. The Google job must have one successful execution. Azure jobs check the resource ID, tag and execution name. Azure Functions verifies its unique route and function-level access. HTTP replies and Lambda results must identify the current run. Read-only or missing credentials, truncated responses, another owner's resource and unexplained absence can leave cleanup unresolved.

For Fargate, the task creation operation also starts the test. An explicit client token and started-by marker identify it. A missing launch response allows lookup of the existing task. A confirmed terminal task suffices for teardown. AWS retains stopped task metadata. For other profiles, Roplu removes its temporary object and verifies absence in the scoped list. Existing roles, clusters, task definitions, Functions hosts, networks, registries and logs remain. Deleting a resource does not erase provider history or guarantee immediate billing finalization. The deployment scope requires a single writer because provider APIs can race named resource replacement.

## Provider references

* AWS documents [Fargate RunTask](https://docs.aws.amazon.com/cli/latest/reference/ecs/run-task.html), [task state](https://docs.aws.amazon.com/cli/latest/reference/ecs/describe-tasks.html), [function creation](https://docs.aws.amazon.com/cli/latest/reference/lambda/create-function.html) and [synchronous invocation](https://docs.aws.amazon.com/cli/latest/reference/lambda/invoke.html).
* Google documents [job creation](https://cloud.google.com/sdk/gcloud/reference/run/jobs/create), [waiting for execution](https://cloud.google.com/sdk/gcloud/reference/run/jobs/execute), [service deployment](https://cloud.google.com/sdk/gcloud/reference/run/deploy) and [internal ingress](https://cloud.google.com/run/docs/securing/ingress).
* Microsoft documents [Container Apps jobs](https://learn.microsoft.com/en-us/cli/azure/containerapp/job), [execution state](https://learn.microsoft.com/en-us/cli/azure/containerapp/job/execution), [function creation](https://learn.microsoft.com/en-us/rest/api/appservice/web-apps/create-function?view=rest-appservice-2025-03-01) and [function removal](https://learn.microsoft.com/en-us/rest/api/appservice/web-apps/delete-function?view=rest-appservice-2025-03-01).
