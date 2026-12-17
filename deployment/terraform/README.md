# Plan an inventory for an existing Docker host

Use Terraform or OpenTofu to produce a `roplu.fleet.v1` manifest offline. The module only transforms input data into an output. It declares no providers, resources, remote backends or executable hooks. Planning requires neither Docker nor a running Roplu instance. Each host retains its own Docker engine, database and capacity limits.

| Recipe under `examples/` | Default inventory | Output |
|---|---|---|
| `existing-mac` | One worker with two slots on a Mac | One manifest |
| `existing-debian` | Two workers with one slot each on Debian | One manifest |
| `independent-hosts` | Both examples on independent hosts | A map of manifests keyed by `node_id` |

## Generate a file without applying anything

Run from the repository root in a shell with Terraform and `jq`. The commands copy only the example source files into a fresh temporary directory. Set `recipe=existing-debian` for the Debian example.

```sh
export CHECKPOINT_DISABLE=1
recipe=existing-mac
work=$(mktemp -d)
mkdir -p "$work/modules/fleet" "$work/examples/$recipe" "$work/empty-plugins"
cp deployment/terraform/modules/fleet/main.tf "$work/modules/fleet/"
cp "deployment/terraform/examples/$recipe/main.tf" "$work/examples/$recipe/"
cd "$work/examples/$recipe"
terraform init -backend=false -input=false -plugin-dir="$work/empty-plugins"
terraform validate
terraform plan -refresh=false -input=false -out=inventory.tfplan
terraform show -json inventory.tfplan |
  jq -e '.planned_values.outputs.roplu_fleet.value' > "$work/fleet.json"
cat "$work/fleet.json"
```

For OpenTofu, use `tofu` in place of `terraform` in a fresh copy. Extract the saved plan using the explicit OpenTofu plan selector.

```sh
tofu show -json -plan=inventory.tfplan |
  jq -e '.planned_values.outputs.roplu_fleet.value' > "$work/fleet.json"
```

For multiple machines, set `recipe=independent-hosts` and follow the same steps through extraction. Select one manifest per host from the resulting map.

```sh
jq -e '.["dev-mac"]' "$work/fleet.json" > "$work/dev-mac.json"
jq -e '.["debian-ci"]' "$work/fleet.json" > "$work/debian-ci.json"
```

The entire map is unsuitable as a single-host manifest. Use only the selected file on its intended host. Plan files contain all inputs. Keep them local and discard the temporary directory when finished.

## Specify your own inventory

For a single host, save this example as `host.tfvars` in the temporary recipe directory. Add `-var-file=host.tfvars` to the plan command. For multiple hosts pass `hosts = { ... }` with each key equal to the corresponding `node_id`.

```hcl
host = {
  node_id   = "test-box"
  max_slots = 2
  workers = [
    { id = "check", slots = ["slot-1", "slot-2"], draining = false }
  ]
}
```

The local module lives in [modules/fleet](modules/fleet/main.tf). Its `host` input accepts exactly `node_id`, `max_slots` and `workers`. Every worker needs an `id` and at least one slot. Optional `draining` defaults to false. Worker IDs must be unique per host and slot IDs must be unique across all workers on that host. Identifiers follow `[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}`. Each host needs at least one worker. The total number of slots, including draining workers, cannot exceed the integer `max_slots` from 1 through 64. The module fixes the backend to `local-docker` and the workload to `node-test`.

## Review on the target host

For an initialized Roplu home with a working local Docker engine and cached test image, use `roplu fleet plan /path/to/fleet.json` with the single-host file. Initialize a fresh home with `roplu status` first. Roplu compares the manifest with local inventory, including retained slots. Review the proposed changes and the Roplu plan digest separately. Generating a manifest never reserves capacity, starts workloads or changes a host. See [review, apply and run a test](../../docs/fleet.md).

## Check the examples offline

From the repository root, run `python3 -B deployment/terraform/tests/check.py` with Python 3.12 and both CLIs installed. Append `--tool terraform` or `--tool tofu` for one implementation. The checks use temporary copies with an empty plugin directory, validate each recipe, compare exact planned JSON, load the manifests with Roplu's parser and require rejection of malformed inputs. The tests never apply plans or connect to a host. Verified with Terraform 1.14.8 and OpenTofu 1.12.6.
