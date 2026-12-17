# Offline provider CLI checks

Run from the source checkout with Python 3.12, pytest and Node.js available.
The CI suite uses Node 26.10.0. A missing Node executable skips these tests.

```sh
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=src:. python -m pytest -q -rs tests/test_provider_cli_lifecycle.py tests/test_managed_roundtrip.py
ruff check tests/test_provider_cli_lifecycle.py deployment/provider-sandboxes/offline.py
```

Each sandbox case invokes the real Roplu operator CLI in fresh Python processes for
planning, running and recovery. A temporary Python environment has no package
downloads. Its command path contains local substitutes for Deno and Railway,
along with the local shell and Node. The isolated Vercel helper imports the
test SDK from that environment. The caller's account configuration, provider
executables and credentials are excluded. The [substitutes](../deployment/provider-sandboxes/offline.py)
are test fixtures and require the temporary fixture environment.

| Adapter | Process and evidence checked locally |
| --- | --- |
| Deno Sandbox | The shell consumes the adapter's standard input. Termination must leave a matching stopped record and timestamp. |
| Railway Sandbox | The shell reads the command through `sh -s`. The final list must include the same sandbox generation in `DESTROYED` state. |
| Vercel Sandbox | The real isolated Python helper sends the command to a simulated SDK session. A separate lookup must confirm absence after deletion. |

A Node test records the SHA-256 of its actual source file. The suite verifies
one execution of the approved bytes, the expected exit handling, removal of
the Node staging directory and a separate provider lookup after termination.
It also checks replay of the same operation key across processes.

For Deno and Railway the suite also sends empty input to a real shell. The
shell exits successfully but never starts Node. Roplu must report an unknown
result, confirm cleanup and refrain from issuing a passing receipt.

A missing creation response keeps Deno and Railway on hold. Vercel can
reconcile the matching named and tagged session. Lost execution responses
never count as passing tests. A lost deletion response requires cleanup
from the original journal. A changed generation blocks deletion.

The Azure Container Apps Jobs round trip uses Node 24+ and a local CLI
substitute. The test launches the actual generated worker command with the
approved source bytes, checks a single replica with no automatic retries,
and compares the outcome of a passing test with a failing test. On a
failed job the adapter conservatively keeps the result unknown. Reopening
either closed journal must issue no additional requests.

All provider records and receipts here are synthetic. These checks establish
local command handling and recovery only. Live CLI compatibility, account
permissions, billing, network policies and real resource teardown require
separate qualification against the intended provider.
