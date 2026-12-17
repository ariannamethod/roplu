# Capability profiles

Use `roplu.workers.profiles.describe(kind)` to inspect a profile offline. Each call
returns a fresh dictionary with schema `roplu.capability.v1`, the exact
`kind` and three Boolean flags. Unknown names raise `ValueError`.

| Kind | Meaning | `transport_only` | `local_node_test` | `supported` |
| --- | --- | --- | --- | --- |
| `edge-relay` | Transport a digest reference | true | false | false |
| `edge-stateless` | Short-lived compute with no assumed state between calls | false | false | false |
| `managed-container` | Container whose lifecycle belongs to an external service | false | false | false |
| `persistent-node` | Long-lived host that can retain local state | false | false | false |
| `vm` | Virtual machine | false | false | false |
| `physical` | Hardware that can be observed separately | false | false | false |
| `local-docker` | Local Docker worker for `node-test` | false | true | true |

A connected physical device can be healthy while offering zero execution
slots. A VM or persistent host can run Docker, but its host profile alone
says nothing about worker registration. Even for `local-docker`, support
describes the software. Admission still requires a registered worker and
an available slot that passes the runtime checks.

The `Relay` protocol declares only `send_reference(reference)`. Its input
is one immutable `DigestReference` containing `sha256:` followed by exactly
64 lowercase hexadecimal digits. Roplu supplies no forwarding service.
A digest alone proves neither delivery nor execution. Stateless edge
compute is a separate category, with no adapter for running local tests.
See [Backend v1](extensions.md#execute-with-backend-v1) for the execution
and cleanup requirements.
