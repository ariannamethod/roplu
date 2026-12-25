# Security and operator trust

Keep the controller and each paired host under one trusted operator. Submit only code you
have reviewed and are willing to execute. A test is executable JavaScript
even when it passes every filename and size check. Keep untrusted pull
requests and workloads from other tenants off this host.

## Hosted pull request checks

The upstream `CI` workflow accepts pull requests, including those from forks,
on fresh GitHub-hosted Ubuntu 24.04 runners. Its token has `contents: read`
only, checkout does not persist credentials, and the jobs receive no repository
secrets, operator state or cloud account credentials. Setup downloads public
dependencies and tool archives. Checks use local fixtures, disposable local
Docker containers, browser tests and mocked provider plans.

This hosted CI path does not authorize running unreviewed pull requests on an
operator controller or paired host. The operator trust rules above still apply
to those machines.

## Paired hosts

Keep the controller database, backups, SSH configuration and remote account
private. Each peer has the authority of the account with Docker access.
Binding IDs and content digests do not authenticate the machines. SSH host
verification and the authority of the operator are essential. A compromised
host can forge observations. Use dedicated local state on each host. Never
share a live SQLite file or run two copies of a controller. Revocation applies
only to the pairing. Manage SSH access separately. See [peers](docs/peers.md).

## Before running a test

- Protect the operator account, Python installation, Docker CLI on `PATH`,
  Docker configuration and selected context. Roplu uses a local Unix socket
  and checks the daemon ID. Anyone with equivalent socket access can act
  directly on the engine, independently of Roplu's slot and cleanup checks.
  Give that access only to trusted operators.
- Keep the TOML file supplied to `--config` outside the workload directory.
  Validate the file with `roplu --config FILE validate`.
  An explicit `--home` overrides the configured state directory. Use a
  private directory on local disk and protect its parents, SQLite files,
  locks, backups and exports. Keep secrets out of task names and inputs.
- Review the source revision, build tools, installed package and bundled
  `worker.cjs`. The CLI passes that script to Node separately from the
  [cached image](docs/worker-image.md). Check the image digest against a
  source you trust before caching it. Container creation uses `--pull=never`.
  Pinning selects image content and leaves publisher verification to you.
  [Python extensions](docs/extensions.md) run with the caller's permissions.
- Leave `roplu serve` off if other local processes cannot be trusted.
  Any process that can reach the unauthenticated loopback listener can
  read operational data. Keep it off proxies and tunnels. See
  [operator access](docs/operator-access.md).

## Execution limits

The CLI sends up to 32 top-level `.cjs` files as a JSON snapshot of at most
256 KiB over stdin. The worker runs `node --test` as UID and GID 1000.
The Docker profile disables external networking, drops all capabilities,
sets no-new-privileges and uses a read-only root with a 16 MiB temporary
filesystem at `/tmp`. It mounts neither host directories nor the Docker
socket. Test output is discarded. The worker writes
[one line with its result](docs/operations.md#what-an-exit-code-proves) to
the container's log. Docker keeps about 16 KB of that log on the host and
deletes it with the container.

Defaults per container are 0.5 CPU, 128 MiB memory and 48 PIDs. Enforcement
depends on the engine and host. Budget for concurrent slots and monitor
host disk usage separately. The default 30-second timeout bounds the
attached start command. A second timer inside the worker bounds the wait
for stdin and the test process if the controller disappears. A timeout alone cannot confirm that execution
stopped. For an uncertain attempt, inspect `roplu pending` and use
`roplu reconcile ID` against the same engine and state directory. Preserve
the reservation while evidence is missing. Recovery does not replay tests.

## Optional provider operations

[Cloud jobs](docs/providers.md) run separately from the local Docker
profile. Review the exact account, files, permissions, spend and cleanup
plan before each launch. Keep provider state, signing keys, execution
reports and console output private. A failed job can leave billable
resources. Reconcile the original run before starting another.

The [guest model exercise](docs/guest-agent.md) accepts synthetic
recovery data only. The VM downloads pinned assets over HTTPS. The
inference process runs offline. Metadata and serial logs may persist
at the provider after teardown. Never include credentials, real backups,
private prompts or operator sessions. The recorded decisions and guest
fingerprints are observations from a trusted controller and guest.
A report cannot prove physical host identity.

## What a digest establishes

- The CLI's input revision hashes the encoded snapshot. Files outside the
  snapshot are excluded.
- Reading an artifact checks the SHA-256 of its exact stored result bytes
  against both the artifact and attempt digests. The result includes
  execution identifiers, image, input revision, exit code and outcome.
- The record digest covers the canonical record excluding the digest field
  itself. It includes artifact metadata only. Verify artifact bytes separately.

These checks detect inconsistencies. A writer who controls the data and
digests can change both. They provide no signature or proof of authorship.
`RELEASED` describes slot cleanup. Check the test outcome separately.

## Reporting a concern

Use the repository's private security reporting option if available.
Otherwise ask a maintainer for a private channel without disclosing details
publicly. Include the affected revision, platform, expected and observed
behavior, impact and a minimal synthetic example. Omit credentials, real
workloads, databases and identifying records from the report.
