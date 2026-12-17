# Netlify-style functions on local Node

Choose `netlify` with `{"runtime":"local"}`. The catalog grade is
`local-esbuild-node`. The [local harness](../deployment/provider-edge/run.mjs)
wraps a reviewed, self-contained `check(run)` in a default Web handler.
It bundles that module with esbuild 0.28.2, imports the emitted ESM file
in Node and calls the handler with a Web `Request`. A successful `Response`
must return the original run ID as JSON. A build error or mismatched ID leaves
the result unknown. Cleanup removes the staging directory in either case.

Netlify documents [esbuild as a function bundling option](https://docs.netlify.com/build/configure-builds/file-based-configuration/#functions).
This test calls esbuild directly. It covers the Web request and response
contract only. It skips the Netlify CLI, Netlify packaging, function discovery,
provider context, routing and hosted execution. Use trusted code only. The
local Node process has access to the host filesystem.

## Reproduce the local check

Run from a source checkout using Node 26.10.0 and Python 3.12 or newer.
The first command fetches the pinned packages, including the native
esbuild binary for your platform. Keep npm optional dependencies enabled.

```sh
npm ci --prefix deployment/provider-edge --ignore-scripts --no-audit --no-fund
npm --prefix deployment/provider-edge run check
ROPLU_TEST_WORKER_RUNTIME=1 PYTHONPATH=src:. python3 -m unittest discover -s tests -p test_providers.py
```

The suite checks the emitted module path, an incorrect run ID and a syntax
error. It also exercises Cloudflare Workers and Pages locally via Miniflare.
No cloud account is needed.

## Why remote execution is disabled

The [Netlify API](https://github.com/netlify/open-api/blob/master/swagger.yml)
supports `createSiteBuild` with `commit_sha` for a Git source and `draft=true`.
ZIP builds ignore `commit_sha`. A [draft has a preview URL](https://docs.netlify.com/api-and-cli-guides/cli-guides/get-started-with-cli/#draft-deploys).
[Preview and production visibility](https://docs.netlify.com/manage/security/secure-access-to-sites/project-visibility/)
are separate. The published site schema does not expose a reliable preflight
for private previews, and the build request cannot require private access.
Checking the URL afterward would be too late.

The API offers `cancelSiteDeploy` and `deleteDeploy`. Deletion is asynchronous
and [in-progress deploys must finish or be canceled first](https://docs.netlify.com/deploy/manage-deploys/manage-deploys-overview/#deploy-deletion-requirements).
A delete acknowledgment alone cannot confirm cleanup.

[Agent Runners](https://docs.netlify.com/build/build-with-ai/agent-runners/overview/)
accept AI tasks. The API describes background sandbox shutdown after session
cancellation. The published API does not document a standalone command runner
with a verifiable exit code and an independent stop check. Reconsider remote
support when either that contract or a verifiable private build path is available.
