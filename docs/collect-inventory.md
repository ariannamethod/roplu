# Collect read-only inventory

**33 catalog entries support offline normalization. 31 also have an explicit provider read path.** Deno Deploy and Replit currently require a reviewed export. The collector projects resource identities for a single authorized scope. It grants no capacity, performs no enrollment and cannot start a workload. All provider paths have fixture tests. Local Docker, EC2, Lambda, GitHub Actions and Google Compute Engine were also queried with authorized CLI profiles. The other paths require separate checks in the target account.

From an installed preview, use the built-in reader. First inspect the platform and scope table below. A read needs explicit approval on the command line. Use the same home for the console and the command.

```sh
roplu --home "$state" inventory list
roplu --home "$state" --json inventory refresh aws-ec2 --scope eu-central-1 --live
roplu --home "$state" --json inventory show aws-ec2
```

For PythonAnywhere, supply `--scope us YOUR_USERNAME` or `--scope eu YOUR_USERNAME`. Choose `pythonanywhere` for scheduled tasks and `pythonanywhere-always` for always-on tasks. Provide the authorized token through the environment listed below. Do not paste it into the console or a prompt.

An unavailable refresh returns status 3 and records a fixed reason. An offline export can still be reviewed separately. For that workflow, run the standalone collector from the checkout with Python 3.12 or newer. The collector has no default action. Choose exactly one of `--export FILE`, `--export -` or `--live`. Successful output is a single `roplu.inventory.v1` JSON object, ready for the Roplu inventory importer. It replaces each ID with a deterministic platform-specific SHA-256 and always sets `quota_free` to null. Digests can still disclose equality or guessable names. Keep them private. Reprocessing a projection hashes the IDs again.

## Start with an offline snapshot

Supply one complete provider-native document from the table below or an operator-created projection. For an explicit ID export, preserve stable unique provider IDs. Do not include access tokens, environment variables or command bodies. The following example uses one synthetic Replit workspace.

```sh
umask 077
printf '%s\n' '{"services":[{"id":"example-workspace"}]}' |
  PYTHONPATH=src python tools/collect_inventory.py replit --export -
```

For any platform, the portable alternative has the following shape. Use its own catalog key in the platform field.

```json
{"schema":"roplu.inventory.v1","platform":"deno","resources":[{"id":"example-app"}],"quota_free":null}
```

To import an already reviewed snapshot, supply the original observation time with its UTC offset. An old export remains old even when converted today. Existing state is local to the chosen Roplu home. Only one latest snapshot is stored per platform. Using several project scopes consecutively replaces the preceding project. Combine authorized scopes separately using stable, distinct qualified IDs if a fleet-wide total is required.

```sh
PYTHONPATH=src python tools/collect_inventory.py deno --export "$source" |
  roplu --home "$state" --json inventory import deno - --observed-at "$observed_at"
```

## A live read needs explicit scope

Use an approved local CLI installation with its ordinary operator profile, a trusted working directory and reviewed provider endpoints. Direct HTTPS requests only use the hosts listed in the collector. Set the named token through the operator's existing environment, never as a command-line argument. Use only accounts, projects and scopes under your authority. The tool performs no login, scope search, credential discovery or provider writes. Vendor clients can refresh their own local credentials and caches. The examples below require deliberate invocation and an already authorized account.

```sh
umask 077
platform=cf-workers
observed_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
scratch=$(mktemp -d)
if PYTHONPATH=src python tools/collect_inventory.py "$platform" --live \
     --scope "$account_id" --error-json > "$scratch/snapshot" 2> "$scratch/status"
then
  roplu --home "$state" --json inventory import "$platform" "$scratch/snapshot" \
    --observed-at "$observed_at"
else
  cat "$scratch/status" >&2
fi
```

On a failed read, exit 1 produces no snapshot. The optional JSON on stderr contains only `platform`, `observed_at` and a fixed `reason`. Review the failure before recording it. An explicit reason may be `access`, `missing-client`, `not-configured`, `service` or `error`. The last covers unclassified CLI failures and unsuitable export shapes. Offline parsing errors do not independently establish provider downtime. A failed read must never become an empty successful observation.

```sh
roplu --home "$state" --json inventory unavailable "$platform" \
  --reason "$reason" --observed-at "$observed_at"
```

## Coverage by platform

For live reads, supply the listed values as separate arguments after a single `--scope`, in the listed order. Omit that option for rows marked “current”. A scope component is 1–255 ASCII letters, digits, dots, underscores or hyphens, starting with a letter or digit. Use offline exports for names outside that subset. The final column shows the complete JSON shape accepted by `--export`. An initial `[]` means a JSON array.

| Key | Scope | Read operation or limit | Export identity |
| --- | --- | --- | --- |
| local, nas, debian | current | [Docker container list](https://docs.docker.com/reference/cli/docker/container/ls/) on the host's /var/run/docker.sock including stopped containers. Run locally on each host. | [].Id |
| aws-ec2 | region | [EC2 instances](https://docs.aws.amazon.com/cli/latest/reference/ec2/describe-instances.html) under the current AWS profile, excluding terminated instances | Reservations[].Instances[].InstanceId |
| aws-ecs | region cluster | [ECS tasks](https://docs.aws.amazon.com/cli/latest/reference/ecs/list-tasks.html) with default desired status | taskArns[] or tasks[].taskArn |
| aws-lambda | region | [Lambda functions](https://docs.aws.amazon.com/cli/latest/reference/lambda/list-functions.html) | Functions[].FunctionArn |
| gcp-compute | project | [Compute instances](https://docs.cloud.google.com/sdk/gcloud/reference/compute/instances/list) | [].id |
| gcp-run | project region | [Cloud Run Jobs](https://docs.cloud.google.com/sdk/gcloud/reference/run/jobs/list) definitions | [].metadata.name |
| gcp-services | project region | [Cloud Run services](https://docs.cloud.google.com/sdk/gcloud/reference/run/services/list) | [].metadata.name |
| azure-vm | subscription group | [Azure VMs](https://learn.microsoft.com/en-us/cli/azure/vm#az-vm-list) | [].id |
| azure-jobs | subscription group | [Container Apps jobs](https://learn.microsoft.com/en-us/cli/azure/containerapp/job#az-containerapp-job-list) | [].id |
| azure-functions | subscription group | [Function apps](https://learn.microsoft.com/en-us/cli/azure/functionapp#az-functionapp-list) counted by app | [].id |
| oci | region compartment | [OCI compute instances](https://docs.oracle.com/en-us/iaas/tools/oci-cli/latest/oci_cli_docs/cmdref/compute/instance/list.html) excluding terminated instances | data[].id |
| digitalocean | current | [doctl Droplets](https://docs.digitalocean.com/reference/doctl/reference/compute/droplet/list/) in the active profile | droplets[].id or [].id |
| github-actions | owner repo | [Workflow runs](https://docs.github.com/en/rest/actions/workflow-runs) via [gh api](https://cli.github.com/manual/gh_api) on github.com | workflow_runs[].id |
| github-codespaces | current | [Authenticated user's Codespaces](https://docs.github.com/en/rest/codespaces/codespaces#list-codespaces-for-the-authenticated-user) via gh | codespaces[].name |
| pythonanywhere | us or eu, username | [Scheduled tasks](https://help.pythonanywhere.com/pages/API) using PYTHONANYWHERE_API_TOKEN | [].id |
| pythonanywhere-always | us or eu, username | [Always-on tasks](https://help.pythonanywhere.com/pages/API) with the same token | [].id |
| render | owner | [Render services](https://api-docs.render.com/reference/list-services) using RENDER_API_KEY | [].service.id |
| koyeb | app | [Koyeb services list](https://www.koyeb.com/docs/build-and-deploy/cli/reference#koyeb-services-list) | services[].id or [].id |
| northflank | project | [Project services](https://northflank.com/docs/v1/api/project/services/list-services) using NORTHFLANK_API_TOKEN | data.services[].id |
| railway | current | [Railway service status](https://docs.railway.com/cli/service) for the linked project and environment | services[].id or [].id |
| huggingface | author | [hf spaces list](https://huggingface.co/docs/huggingface_hub/en/package_reference/cli#hf-spaces-list) for the approved owner. A result at the 1,000 limit fails. | [].id |
| fly | app | [Fly Machines](https://fly.io/docs/flyctl/machine-list/) | [].id |
| cf-containers | account | [Container applications](https://developers.cloudflare.com/api/containers/applications/methods/list/) using CLOUDFLARE_API_TOKEN | result[].id |
| cf-workers | account | [Workers](https://developers.cloudflare.com/api/workers/methods/list/) with the same token | result[].id |
| cf-pages | account | [Pages projects](https://developers.cloudflare.com/api/pages/methods/list/) with the same token | result[].id |
| vercel | team | [Vercel projects](https://vercel.com/docs/rest-api/reference/endpoints/projects/retrieve-a-list-of-projects) using VERCEL_TOKEN | projects[].id |
| netlify | current | [Sites visible to the profile](https://docs.netlify.com/api-and-cli-guides/api-guides/get-started-with-api/) using NETLIFY_AUTH_TOKEN | [].id |
| defang | project | [Defang services](https://docs.defang.io/docs/cli/defang_services) with the approved local workspace and provider | services[].name or [].name |
| prefect | account UUID, workspace UUID, flow, deployment | [Prefect Cloud deployment by name](https://github.com/PrefectHQ/prefect/blob/3.4.9/src/prefect/client/orchestration/_deployments/client.py) using PREFECT_API_KEY. One named deployment only. | [].id |
| deno | export only | Record reviewed [Deno Deploy application](https://docs.deno.com/deploy/reference/apps/) IDs from the authorized organization. | [].id |
| replit | export only | Record reviewed workspace IDs in an operator-prepared services array or a portable projection. | services[].id |

## Limits and verification

The CLI uses fixed argument lists with no shell. CLI output and complete HTTP/export documents are bounded at 8 MiB. CLI operations have a 45 second timeout. Multi-page HTTPS reads stop at 100 pages, with a 60 second budget for starting requests and a 15 second socket timeout. Redirects and response-provided URLs are never followed by the direct HTTPS reader. Unsupported shapes, repeated identities, detected partial responses and malformed data fail closed. Provider-specific clients can vary across versions. When a client omits pagination metadata, verify completeness independently. Raw data remains in process memory during normalization.

The tool neither infers spare quota nor converts deployment counts into eligible test slots. The inventory timestamp indicates when resources were observed. It cannot establish liveness or prove execution. Run the fixture suite without any credentials or network calls.

```sh
PYTHONPATH=src:.:tests python -B -m unittest -v test_collect_inventory
```
