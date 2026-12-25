# Roplu dependencies

## Host and worker

The controller runs on a POSIX host with Python 3.12 or later. Its Python
imports use the standard library and Roplu modules. [Package metadata](../pyproject.toml)
declares an empty runtime dependency list. Use a Python build with SQLite
support and keep state on local disk. File locking uses `fcntl`. The
[offline installer](install.md) also uses `sh`, `venv`, `ensurepip` and pip.
The dashboard serves local HTML, CSS and JavaScript.

Running a test requires the Docker CLI, a local Docker Engine reachable by
Unix socket and this image in the engine's cache.

```text
node@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070
```

The controller checks for `linux/arm64` or `linux/amd64` and creates the
container with `--pull=never`. Classic offline stores can also use the
[exact AMD64 image config](vm.md) verified against that index. It passes the bundled `worker.cjs` to
`node -e`. The worker uses Node built-ins and runs `node --test` without
installing npm packages. Node runs inside the container. The
[optional standalone image](worker-image.md) uses the same base and copies
the worker, LICENSE and NOTICE into it. The Python distributions contain
no image layers.

## Optional cloud recovery drill

The [in-guest exercise](guest-agent.md) uses a private Bernstein 4.0.0
board, Org Kit 0.2.0, Role Pack 0.1.0 and a reviewed Yople reference.
The operator supplies the relevant cloud client and account. The guest
downloads the pinned Qwen GGUF, llama.cpp runtime and Debian OpenMP
library before switching to offline inference. See the [source credits](../ATTRIBUTION.md)
and the optional file entries in the component manifest for the exact
download sources. Neither ordinary Docker tests nor kit installation
request these files.

## Build and checks

| Purpose | Tool or environment | Where to check |
| --- | --- | --- |
| Build backend | `uv_build==0.14.0` | `pyproject.toml` |
| CI build and tool runner | `uv==0.14.0`, Python 3.12, Make on `ubuntu-24.04` | `.github/workflows/ci.yml` |
| Checkout in CI | `actions/checkout@de0fac2e4500dabe0009e67214ff5f5447ce83dd` | `.github/workflows/ci.yml` |
| Lint and format | `ruff==0.15.8` | `requirements-dev.txt` |
| Type checking | `mypy==2.3.1` | `requirements-dev.txt` |
| Test suite | `pytest==9.1.1`, including unittest cases and pytest compatibility tests | `requirements-dev.txt` |
| Optional inventory tests | Terraform 1.14.8, OpenTofu 1.12.6, AWS 6.28.0, Google 7.15.0, AzureRM 4.57.0 and OCI 7.32.0 for mocked plans only | [Fleet](fleet.md) |
| Browser tests | Playwright 1.66.1, Chrome, Firefox and WebKit | [Console](console.md) |
| Optional scheduling and edge checks | Prefect 3.4.9 in a separate environment, Node for the edge tests | [Integrations](integrations.md) |
| Local provider functions | Node 26.10.0, Miniflare 5.20261210.0 and esbuild 0.28.2 | [Provider lockfile](../deployment/provider-edge/package-lock.json), [local scope](provider-netlify.md) |
| Optional workflow projection | Bernstein 4.0.0, Org Kit 0.2.0, Role Pack 0.1.0, reviewed Yople JSON | [Ecosystem](ecosystem.md) |
| Optional report integration check | Bernstein 4.0.4, 4.0.0 or 3.20.0 in the check environment | `tools/check_bernstein.py` |

Run `make check` from a checkout. The isolated tool runs can require
downloads on a cold cache. Set `ROPLU_DOCKER=1` only for live Docker tests.
The [report adapter](bernstein.md) itself accepts dictionaries and does
not import Bernstein.

## Source credits and scope

[LICENSE](../LICENSE) and [NOTICE](../NOTICE) are declared as distribution
license files. [ATTRIBUTION.md](../ATTRIBUTION.md) records upstream commits,
hashes and changes for Bernstein's artifact URI module and compatibility
tests and Yople's distribution verifier. The module ships in the Python
package. The source distribution also includes the tests, verifier and
attribution file.

The test toolchain and its dependencies are pinned with SHA-256 hashes in
`requirements-dev.txt`. To update from `requirements-dev.in`, run
`uv pip compile --generate-hashes --universal --python-version 3.12 --no-header --no-annotate -o requirements-dev.txt requirements-dev.in` and review the diff. For a container
inventory, record the selected platform and inspect the base image's own
packages, licenses and notices alongside the files added by Roplu.
