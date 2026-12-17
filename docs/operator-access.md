# Local operator access

Run `roplu serve` on a trusted, single-operator machine. Open
`http://127.0.0.1:8765/` on that machine, adjusting the port if you selected
another one. The dashboard, API and metrics are read-only. Use the local CLI
to change worker state or reconcile attempts.

The listener binds to IPv4 loopback. Any process that can reach that socket,
including a process running as another local user, can read status, events,
attempt records and test artifacts. HTTP does not authenticate a user,
process or browser. Host and Origin checks and browser response policies
limit cross-origin access. They cannot identify the person making a request.

Keep the data directory private to the operator. Do not expose the listener
through a proxy, tunnel or port forward. On a shared machine with untrusted
users or workloads, leave the server off. Stop it with Ctrl+C when finished.
