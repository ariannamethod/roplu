# Private Cloudflare Container runs

This profile starts, executes and destroys a **single container instance** through an existing private Worker and SQLite Durable Object. The Worker, service binding, registry image and object namespace stay installed. It does not create an account, deploy a public service or remove a shared application.

## Evidence and limits

The local check runs the TypeScript handler in workerd, uses actual Durable Object RPC and SQLite, and simulates the container binding. The test also runs the exact Node launcher in a separate local process. No hosted Cloudflare Containers execution or usage clearance is implied. The public [instances API](https://developers.cloudflare.com/api/resources/containers/subresources/applications/subresources/instances/) provides read operations. The [scheduler-backed service](https://developers.cloudflare.com/api/containers/applications/methods/create/) maintains an instance count. Use the [Durable Object scheduling policy](https://developers.cloudflare.com/containers/guides/migrate-to-durable-object-scheduling-policy/) for explicit lifetime control.

## Existing infrastructure

This is an opt-in operator profile. Confirm the account, paid Containers entitlement, limits, approved spend, isolation and teardown access before any live deployment. The configuration samples ship with no routes or public preview. Do not expose the controller, bridge or Worker to the public internet. Use one dedicated service binding and signing key per environment.

1. Review [the Worker](../deployment/provider-cfcontainer/worker.ts), [Dockerfile](../deployment/provider-cfcontainer/Dockerfile) and [private configuration](../deployment/provider-cfcontainer/wrangler.example.jsonc). The fixed base uses Roplu's Node image digest and an unprivileged user. The image is selected through the preconfigured `images.base` binding. The request cannot supply its own image or command. For production, independently verify the built image and the binding in the dedicated account.
2. Set the Worker's `APPROVED_SHA256` to the lowercase SHA-256 of one reviewed, non-sensitive CommonJS test of 1–65,536 UTF-8 bytes. The disabled sample value rejects all launches. Provision `ROPLU_CONTAINER_SIGNING_KEY` as a separate Worker secret and in the invoking process environment. Its format is 32 cryptographically random bytes encoded as 64 lowercase hex characters. Never put the key in JSON, workflow files, the local bridge, the terminal transcript or the journal. Keep the same key until every outstanding run is closed.
3. For an already provisioned private Worker, review [the loopback bridge](../deployment/provider-cfcontainer/bridge.ts) and [service binding](../deployment/provider-cfcontainer/bridge.example.jsonc). Set the binding's service name and select the intended account. The bridge uses [Wrangler remote Service Bindings](https://developers.cloudflare.com/workers/development-testing/bindings-per-env/) and can incur charges. Start it with an approved Wrangler release in a separate environment **without** the signing key. Restrict it to `127.0.0.1` and use a trusted local machine. This bridge can see the test content. Do not save or log request bodies.
4. Save the local configuration. Replace both digests. The key fingerprint is SHA-256 over the decoded key bytes. The test digest must match both the file and the Worker's approval. Change `private_binding` to `true` only after confirming the private binding and budget.

```json
{
  "private_binding": false,
  "port": 8787,
  "key_sha256": "REPLACE_WITH_KEY_FINGERPRINT",
  "approved_sha256": "REPLACE_WITH_TEST_DIGEST"
}
```

From the source checkout the bridge command is

```sh
wrangler dev --config deployment/provider-cfcontainer/bridge.example.jsonc --ip 127.0.0.1 --port 8787
```

With the private secret available only to the invoking process, review a single plan.

```sh
python -m roplu.providers plan cf-containers --config private.json --test sum.test.cjs --timeout 30 --key private-1
```

Use 15–180 seconds. After reviewing the test digest, provider and costs, repeat with `run` instead of `plan` and append `--approve` with the displayed digest. Retain the original provider home, run name and key. Reuse the same key after an interrupted request.

## Run and cleanup guarantees

Every request and reply uses a distinct HMAC domain. The Worker checks a 60-second request window and requires a matching test digest before any run. Both sides check the run identity and a random ownership claim. Durable state fences duplicate starts and submissions. The Worker disables container Internet access, uses a single `lite` instance and [executes a bounded Node test](https://developers.cloudflare.com/containers/guides/execute-commands/). The Worker drops test output. Only the exit status is returned.

A [Durable Object alarm](https://developers.cloudflare.com/durable-objects/api/alarms/) schedules a fallback cleanup. The controller also requests explicit destruction and independently reads back status. Both operations check instance ownership through [Container inspection](https://developers.cloudflare.com/durable-objects/api/container/). A signed closed state requires the runtime to report no running instance and an empty inspection. A temporary tombstone prevents a delayed start from reusing the retired slot. Tombstones expire after ten minutes. Cleanup does not require the test source or current launch allowlist to remain available.

If a reply is lost, run `python -m roplu.providers show RUN_NAME` and `python -m roplu.providers cleanup RUN_NAME` using the original bridge and key. Keep the private bridge available until the journal confirms closure. Conflicting ownership, invalid signatures, missing acknowledgements and unknown state require inspection. The alarm is a fallback, never proof of closure. Stop the local bridge after all runs are closed.

## Offline verification

Use Node 24+ and the pinned local dependencies from `deployment/provider-edge`. The loopback test uses a throwaway signing key and no Cloudflare account, registry push or public endpoint.

```sh
ROPLU_TEST_WORKER_RUNTIME=1 PYTHONPATH=src python -m pytest -q tests/test_provider_cfcontainer.py
```
