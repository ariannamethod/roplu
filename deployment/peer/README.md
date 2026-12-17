# Install a paired host offline

Run this on the intended Docker host as its ordinary operator account. Use the same account and home directory as the reviewed peer connection. Keep existing jobs drained and recovered before changing releases.

Bring a reviewed wheel, its independently trusted SHA-256 and both files `deployment/install.sh` and `deployment/peer/install.py` with their original directory layout. Use a local POSIX filesystem, Python 3.12 or newer available as `python3` with venv and ensurepip, an existing local Docker engine, its CLI and the cached [pinned worker image](../../docs/install.md#run-the-included-test). No elevated privileges are needed.

From the checkout or transferred directory, set `wheel` to the local wheel path and `trusted_sha256` to the approved 64-digit hex digest. A digest generated from the candidate itself cannot establish its origin.

```sh
python3 -I -B deployment/peer/install.py "$wheel" "$trusted_sha256"
```

On success the program prints the selected release. Verify it as the peer account.

```sh
readlink "$HOME/.local/roplu/current"
"$HOME/.local/roplu/current/bin/roplu" doctor
```

The new link should read `releases/<lowercase-digest>`. The installer locks the installation directory, delegates a fresh virtual environment to the standard local installer, checks the installed peer module and runs the installed doctor's Docker preflight. The standard installer performs a brief self-test on an ephemeral loopback port and closes it. Nothing downloads, starts a daemon, registers a peer or exposes a persistent listener. Existing controller and peer databases stay untouched.

The switch is atomic. A previous `current` link may point at a same-home `build-<12-hex>/app` trial or `releases/<64-hex>`. Regular files, directories, unrecognized links and already occupied release paths are refused. The installer preserves earlier builds. Do not run unrelated installation tools against this home concurrently.

## Failed checks and retry

* A digest mismatch stops before installation. Obtain the approved wheel and digest.
* A failed module import or doctor leaves the existing selection unchanged. The new candidate is preserved under `releases/.failed-*/candidate`. Do not run a moved virtual environment. Fix the missing module, Docker access or image cache, then repeat the same install command with the reviewed inputs.
* If the original installer itself failed, a process stopped unexpectedly or the selection changed concurrently, inspect the reported release path and `current`. Preserve uncertain files. Retry only when the intended new path is unused. If that release is already selected, run its doctor directly.

## Local regression tests

From a checkout, run `PYTHONPATH=src:.:tests python3 -B -m unittest -v test_peer_install`. The tests use temporary homes and mocked helper processes. They do not touch the operator's installation.
