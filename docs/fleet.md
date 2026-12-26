# Review a worker inventory

**One existing Docker host per Roplu home.** A worker is a logical group of test slots on that machine. Two workers on one Docker engine still share that engine. Choose a separate state directory on each machine. No remote enrollment or background controller runs here.

## 1. Choose an inventory

Use the [Terraform and OpenTofu recipes](../deployment/terraform/README.md) for an existing Mac, Debian host or a map of independent machines. A single JSON object works without either tool. Save the following as `fleet.json` on a fresh host.

```json
{
  "schema": "roplu.fleet.v1",
  "backend": "local-docker",
  "profile": "node-test",
  "node_id": "dev-mac",
  "max_slots": 2,
  "workers": [
    {"id": "node", "slots": ["test-1", "test-2"], "draining": false}
  ]
}
```

Use a single regular UTF-8 file up to 64 KiB. All fields shown are required. Unknown and duplicate fields fail. IDs contain 1–64 ASCII letters, digits, underscores, dots or hyphens and start with a letter or digit. Choose unique worker IDs and globally unique slot IDs in the home. A node needs at least one worker, each worker at least one slot. The 1–64 slot ceiling includes retained, drained and held slots. This is a registration guard in this plan. It does not set a quota for other commands, reserve hardware or provision a VM.

## 2. Inspect the target

Use a CLI built from this checkout and the [cached worker image](install.md#run-the-included-test). Run in a local POSIX shell with `jq`. Keep the directory printed by `mktemp`. Replace `state` with your existing absolute directory if you already have a controller.

```sh
umask 077
state=$(mktemp -d)
echo "$state"
roplu --home "$state" doctor
roplu --home "$state" status
roplu --home "$state" --json fleet plan fleet.json > "$state/review.json"
jq . "$state/review.json"
```

`status` initializes empty state. Expect two registration actions, zero prior slots and `applied=false` on the fresh example. Plan reads an initialized store, checks the Docker engine's identity and the pinned image, and writes no registrations. It does not check the Docker Engine release, so you can still drain a host whose release `run` refuses. Review the desired node, slot IDs, current holds, drain settings, target fingerprint, actions and digest. Stop if any value is unexpected.

## 3. Apply exactly the review

```sh
reviewed=$(jq -er '.digest' "$state/review.json")
roplu --home "$state" fleet apply fleet.json --expect "$reviewed"
roplu --home "$state" advice
roplu --home "$state" --json fleet plan fleet.json | jq .changes
```

Expect `applied=true` and then `[]`. Apply repeats these checks and compares the review under one SQLite writer lock before committing the whole set. Changing the manifest, home, daemon, inventory, effective health or admission policy can invalidate the digest. If the plan changed, inspect a new one. Never retry automatically with a fresh digest.

The digest detects drift. Anyone with local write access could compute another digest. Keep state and reviews private. New workers get an initial heartbeat. Subsequent plans preserve heartbeat and health. Omitted workers and slots stay registered. No operation transfers a slot, clears a drain or releases an attempt. A requested drain blocks future admissions without interrupting current work. For explicit recovery use [operator instructions](operator-access.md).

## 4. Run one test and keep the original ID

From the checkout root, use a unique task ID. For a Bernstein task use its actual in-progress ID. A stale worker requires an explicit heartbeat after checking its Docker engine and cached image.

```sh
roplu --home "$state" heartbeat node
roplu --home "$state" --json run test-1 examples/workload --task trial-1 > "$state/run.json"
attempt=$(jq -er '.id' "$state/run.json")
roplu --home "$state" attempt "$attempt"
roplu --home "$state" advice
```

Check the outcome and release separately. A successful test can still occupy its slot. If the client disconnects before saving the ID, use `attempts`, match the task and resource, and inspect `pending` before any recovery action. Preserve the original ID, then follow [the recovery walkthrough](demo.md) or [prepare a Bernstein report](bernstein.md). A fresh run is a different attempt.
