# Private GitHub tests

These adapters are experimental. The GitHub account and workspace responses in the tests are simulated. The fixture also executes Node against a real local Git checkout. No private runner minutes, hosted Codespace, or provider-side cleanup have been verified by that fixture.

## Prepare a dedicated private repository

Use a private repository that you administer on github.com, with no unrelated workloads or credentials. Use GitHub CLI with its own native login, the same account throughout, and permission to read the selected files and manage the requested operation. Avoid concurrent writers. These profiles send identifiers and test digests. The approved source must already be present in the selected repository.

1. Put one reviewed self-contained test at `roplu.test.cjs` in the repository root. Save a byte-for-byte local copy. Keep the test free of credentials or private customer data.
2. For Actions, install [the exact reference workflow](../deployment/provider-github/roplu-test.yml) as `.github/workflows/roplu-test.yml` on the default branch and at the chosen release commit. Keep it enabled. The package contains a sample only. Roplu will never write or modify a workflow in the target repository.
3. For Codespaces, review the complete development container, build inputs and startup commands. Place `.devcontainer/devcontainer.json` at the chosen commit. Provide Git, SSH, Node, and a checkout under `/workspaces/REPOSITORY_NAME`. Turn off forwarding of unrelated secrets. Obtain the SHA-256 of the exact configuration bytes. Avoid unpinned dependencies.
4. Select an existing [immutable private release](https://docs.github.com/en/code-security/supply-chain-security/understanding-your-software-supply-chain/immutable-releases) with a lightweight tag pointing directly to the approved commit. Avoid a branch with the same tag prefix. Verify the numeric repository ID and full commit SHA independently. The adapters check all of these before sending a request. An unpackaged branch, draft release or movable tag does not qualify.
5. Confirm the current budget for the selected operation. An Actions run requires a verified free balance covering the full seven-minute Linux runner limit. The confirmation is your attestation, not an automated billing check. Recheck it before every run. Codespaces have separate compute and storage charges. Obtain a separate allocation before starting one.

## Review the plan

For `github-actions`, save a file such as `private.json` with these non-sensitive values. The sample starts with the approval flag off. Replace the examples and set the flag only after confirming free minutes.

```json
{
  "repository": "owner/project",
  "repository_id": 123456789,
  "tag": "checked-1",
  "commit": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "free_minutes_confirmed": false
}
```

For `github-codespaces`, remove `free_minutes_confirmed`. Add `machine` with the exact authorized machine name, and `devcontainer_sha256` with the 64 lowercase hex characters from step 3. Set a test limit of 15 to 300 seconds. The provider's startup and cleanup intervals are separate.

```sh
python -m roplu.providers plan github-actions --config private.json --test roplu.test.cjs --key first-private --timeout 60
```

Compare the displayed plan with the reviewed test, repository and approved cost. To run once, use the same arguments with `run` in place of `plan` and add `--approve` followed by the exact approval digest. Retain the run name and the same local provider home.

## Evidence and cleanup

* **Actions.** The reference workflow receives the run name, digest, commit and time limit as inputs. It checks the private tag context, checks out a pinned commit without persistent Git credentials, verifies a regular file and its digest, then runs the test in a bounded process. Roplu checks the actor, run title, repository, event, workflow, commit, original attempt, job result and successful test step. A skipped step never passes. On interruption it requests cancellation for the exact nonterminal run. GitHub manages the temporary runner. Roplu verifies terminal status and preserves GitHub’s run history. It cannot independently inspect the physical runner after termination.
* **Codespaces.** The request limits idle time and stopped retention and opts out of extra repository permissions. Roplu locates the workspace by numeric ID, account, repository and generated display name, verifies commit and source digest over a one-shot CLI connection, then checks the returned run identity. Roplu deletes only the matching workspace and checks that it disappeared. The controller uses a temporary SSH identity for this invocation.
* **Lost reply.** Reuse the same key and check `python -m roplu.providers show RUN_NAME`. Run `python -m roplu.providers cleanup RUN_NAME` with the original account to reconcile a known run. Incomplete lists, competing matches, changed actor, changed scope or an unexplained absence keep cleanup unconfirmed. Resolve that in the provider console before authorizing another attempt. Neither deployment mode can promise exactly-once execution inside GitHub.

GitHub documents [dispatch](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event), [run and cancellation status](https://docs.github.com/en/rest/actions/workflow-runs), [job results](https://docs.github.com/en/rest/actions/workflow-jobs), [Codespace creation and deletion](https://docs.github.com/en/rest/codespaces/codespaces), and [SSH through the CLI](https://cli.github.com/manual/gh_codespace_ssh).
