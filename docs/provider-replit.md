# Replit development App over SSH

`replit` provisions **one temporary test directory on an existing App**.
The operator supplies the development App. Roplu creates no App, deployment,
public URL, SSH key or subscription. The [Replit SSH guide](https://docs.replit.com/features/workspace-tools/ssh)
lists paid-plan availability and shows where to copy the App connection details.
Check plan limits and charges before authorizing a run.

## Before the run

1. Use your own dedicated, trusted development App with Python 3, POSIX directory
   locks, and Node 24+ supporting [in-process tests](https://nodejs.org/api/cli.html#--test-isolationmode).
   The same App and temporary filesystem must be available throughout cleanup.
2. Confirm that the exact host is already trusted in `~/.ssh/known_hosts` and
   the account's existing identity is `~/.ssh/replit`. The adapter uses
   noninteractive OpenSSH on port 22, ignores custom configuration files,
   and disables host key updates and forwarding. A changed or unknown host
   requires independent verification. Keep keys out of the JSON.
3. Replace the example UUID and hostname below with the SSH username and
   hostname from the same App. The adapter accepts the documented UUID-prefixed
   hostname form. Every call checks [REPL_ID](https://docs.replit.com/features/project-setup/configuration)
   against the approved UUID.

```json
{
  "runtime": "ssh",
  "app": "00000000-0000-0000-0000-000000000000",
  "host": "00000000-0000-0000-0000-000000000000-00-example.riker.replit.dev"
}
```

Use one reviewed, self-contained `node:test` file up to 64 KiB. The adapter
checks its SHA-256 before sending it on standard input and again in the App.
Node receives a minimal environment, read permission for the run directory,
and no child-process or worker grant. Use trusted code only. The process
shares the App's operating-system account and may have network access.

## Result and recovery

A private `/tmp/roplu-<run suffix>` directory contains the job and a single-use
marker. The helper holds a directory lock, waits for Node in the foreground,
and kills the process group on timeout. A terminal marker requires both a
reaped process and an absent process group. A nonzero exit fails the run.

Cleanup checks the marker, journals intent, rechecks under lock, removes
only the expected files and directory, then confirms absence over a separate
connection. If the connection drops, resume cleanup from the same journal.
An active marker, unknown files, missing ownership evidence, or an unexplained
disappearance keep cleanup on hold. Inspect the original App before retrying.
Do not resubmit the test to resolve an unknown result.

The adapter tests run the exact helper with a local transport substitute and
real Node. A successful local test gives no evidence about live Replit access.
