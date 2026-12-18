# Verify a local distribution

Work from a clean, trusted Git checkout. Use Python 3.12+, Git and uv
0.14.0. Build on a local filesystem and choose an empty absolute output
directory outside the checkout. For example, from the checkout root run

```sh
set -eu
umask 077
out=$(mktemp -d)
out=$(cd "$out" && pwd -P)
python3 tools/package.py "$out"
python3 tools/verify_dist.py "$out"
printf 'Development artifacts in %s\n' "$out"
```

Each build checks the source archive for [pax headers](https://docs.pypi.org/archives/#source-distributions-must-be-in-pax-format)
before writing the checksums. Use the pinned uv version for offline builds.
The publisher copies the verified wheel and source archive without rebuilding them.

The verifier prints the SHA-256 of the manifest. Compare this digest with
a trusted copy stored separately. To check repeatability, keep the first
directory and run a second build from the same revision and toolchain.

```sh
second=$(mktemp -d)
second=$(cd "$second" && pwd -P)
python3 tools/package.py "$second"
diff -r "$out" "$second"
```

Expect no differences. Check tool versions, source revision, timestamps and
platform before investigating any drift. Successful local reproduction is
evidence for this toolchain only.

## CI artifacts

The CI check job attaches `roplu-distributions-<commit-sha>` after its checks
pass. It contains `dist/` and `kit/` with a separate `SHA256SUMS` in each
directory. Use the artifact from a successful run for the exact source commit
and verify both manifests before extracting or installing files.

CI also downloads its own verified artifact and checks Python distribution
metadata with `twine check --strict`. This check uses read permissions and
produces a job summary for the exact source commit.

## Verify a PyPI candidate

Manually run `pypi-publish.yml` on `main` with its full commit SHA and the
successful CI run ID for that commit. Keep `publish` off to verify the files
and record their digests in the job summary.

An approved publication reuses the same wheel and source distribution from
that CI run. It requires explicit `publish` opt-in and approval through the
protected `pypi` environment. The publishing job rechecks the environment
policy and its recorded approval, requires the version to be absent from
PyPI, and compares the public file digests after upload. A publish request
uses the first attempt of a fresh dispatch.

## Contents and scope

| File | Purpose |
| --- | --- |
| `.zip` | Git source snapshot with examples, tests, deployment definitions, notices and the [readiness matrix](readiness.md) |
| `.tar.gz` | Python source distribution for building a wheel with uv |
| `.whl` | Installable controller, static dashboard, worker script and license files |
| `.cdx.json` | [CycloneDX 1.5](https://cyclonedx.org/docs/1.5/json/) component manifest with selected upstream files and external requirements |
| `SHA256SUMS` | Digests for the four artifacts |

See [dependencies](dependencies.md) for toolchain and external runtime
requirements. The three optional recovery downloads are listed by URL,
size and digest in the component manifest. The component manifest does not enumerate packages inside
Docker or the operator's OS. No container layers or bootable images ship in
the Python distributions. Keep the cached base image and its own license
inventory separate.

Install the verified wheel following the [offline instructions](install.md).
A manifest can detect changed bytes when compared with a trusted digest.
It cannot establish the publisher's identity. The local build does not tag,
sign, upload or publish a release.
