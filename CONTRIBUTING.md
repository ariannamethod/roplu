# Contributing to Roplu

Use the [module map](docs/modules.md) to locate the code for a task. Update it when adding or moving a module.

Start with a small, reproducible example. Describe the state before the
operation, the observation that changed it and the expected next state. For
a lifecycle change include the failure path, such as losing a reply between
recording an exit and removing the container.

## Run the checks

Use Python 3.12+, Make and uv 0.14.0. From the repository root run

```sh
make check
python3 tools/check_install.py
```

Make creates a local `.checks` environment and installs the pinned tools
from [requirements-dev.txt](requirements-dev.txt). The first install may
need network access. See [dependencies](docs/dependencies.md) for the
lockfile update command. The default suite skips live Docker cases.

For a trusted checkout on a dedicated local Docker engine with the
[pinned image cached](docs/install.md#run-the-included-test), run

```sh
ROPLU_DOCKER=1 make test
```

These checks launch bounded, disposable Node test containers. Use synthetic
inputs. If interrupted, preserve the exact attempt and container identities
for review. Never prune the host or stop unrelated workloads.

## Prepare a change

- Keep control-plane decisions deterministic. Include regression tests for
  stale events, concurrent owners and restart boundaries where relevant.
- Follow the [architecture](docs/architecture.md) and document versioned
  changes to the [API](src/roplu/openapi.json),
  [execution record](docs/execution-v1.schema.json) or
  [extension contracts](docs/extensions.md).
- Update the [readiness matrix](docs/readiness.md) with the platform,
  commands and limitations. Report skipped checks and reproduction steps.
- Keep generated output, credentials, runtime state and personal data out
  of the source tree. Follow the [security reporting guide](SECURITY.md)
  for sensitive concerns.
- Contribute only material you have permission to distribute under the
  [project license](LICENSE). Preserve required notices, identify upstream
  revisions and document adaptations in [ATTRIBUTION.md](ATTRIBUTION.md).
