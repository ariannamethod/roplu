# Run a reviewed test on Deno Sandbox or Vercel Sandbox

These two experimental adapters use separately billed sandbox products. Deno Deploy inventory and Vercel project inventory do not authorize execution. Both adapters require `"runtime":"sandbox"`. Local tests cover native command shapes and synthetic lifecycle responses. Live qualification remains outstanding.

## Before creating compute

1. Approve a dedicated project or organization with capacity to create and terminate sandbox instances. Check the provider's constraints and billing. Timeouts bound one operation or runtime session. They do not cap total charges.
2. Review one self-contained CommonJS test up to 16 KiB. The sandbox must have Node.js with `node --test`. Use synthetic data only. Test bytes can remain in provider command histories, and passing a test does not prove the file was secret-free.
3. Select the matching provider and configuration in the operator CLI. Keep credentials in the provider environment and retain the private Roplu home. Use the plan digest and the same approved input for the run.
4. Verify the final receipt. The driver compares the staged test with the approved SHA-256 digest before dispatch. A known exit code and unresolved teardown still require cleanup. Preserve the run name for the cleanup command. Roplu never resubmits an uncertain create or test.

## Deno Sandbox

Choose `deno` with the following keys. Replace the organization and region with values from the intended account. The optional `snapshot` selects a reviewed root image that provides Node.js. Omit it only after checking the default image's toolchain. Do not provide the ID of a writable volume.

```json
{"runtime":"sandbox","org":"example","region":"ord","snapshot":"snp_example"}
```

Use [Deno's sandbox CLI](https://docs.deno.com/sandbox/cli/) with `DENO_DEPLOY_TOKEN`. The adapter requires the machine-readable output and headless options in Deno 2.9.7 with @deno/deploy 0.0.9909. First use may download the Deno CLI's dependencies. A successful creation emits the sandbox ID. Roplu records the matching creation time and checks the requested region before execution. The test command is passed through standard input. No SSH or HTTP port is requested. Network access from a Deno sandbox may still be possible.

The Node wrapper verifies the received file's SHA-256 digest before running it.
After a passing test and removal of the staging directory, it prints one result
line containing the run ID and digest. A shell with no input can exit successfully.
Roplu treats a missing, duplicate or mismatched line as an unknown result and
continues with cleanup.

Cleanup requests termination only for the exact instance in the specified organization. A uniquely matching `stopped` record with a stop timestamp confirms the end of compute. An incomplete listing or changed creation time keeps cleanup open. If the creation response was lost before its ID could be saved, review the organization timeline and explicit timeout. Do not delete a sandbox solely because it is the newest.

## Vercel Sandbox

Choose `vercel` with explicit project and team IDs. Use an operator Python environment containing the optional [Vercel Sandbox SDK](https://vercel.com/docs/sandbox/sdk/python). The local signature check used `vercel-sandbox==1.4.1`. Set `VERCEL_TOKEN` in that environment.

```json
{"runtime":"sandbox","project":"prj_example","team":"team_example"}
```

The driver creates one nonpersistent sandbox with the approved session time limit, outbound networking denied, no requested ports, and ownership tags for the run and input digest. It checks the project, name, tags, creation timestamp and runtime session before executing. It uses the current session directly so a stopped sandbox cannot silently start a replacement. A successful command response must name the recorded session. Cleanup destroys only the matching sandbox and its unreferenced snapshots, then performs a separate passive lookup. Roplu records the confirmed session ID as the deletion target before calling destroy. An explicit 404 only confirms absence after that intent was persisted. A missing sandbox before this step leaves a hold. A lost creation response requires positive recovery of the matching tags and session first.

## Replit

For an existing, trusted Replit development App, use the [SSH adapter](provider-replit.md).
It provisions a temporary directory for one job and preserves the App.

## Reproduce the offline checks

```sh
PYTHONPATH=src python -m pytest -q -rs tests/test_provider_sandboxes.py
```

See the [offline CLI checks](provider-cli-checks.md) for full operator runs against process-level substitutes, including loss of shell input and interrupted cleanup.

The tests cover a fresh execution, refused duplicate, wrong session, ambiguous Deno records, missing Vercel creation evidence and idempotent cleanup. With Node installed, the Deno test also executes the exact shell input locally.
