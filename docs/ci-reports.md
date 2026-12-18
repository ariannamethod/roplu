# Show an existing execution in CI

`junit-report` reads one existing attempt from the controller's state and writes
a JUnit XML report to standard output. Its exit status carries the execution
result, so a CI job can display the report and fail when the attempt is unsuccessful
or unresolved.

Run it in the operator's environment with the installed Roplu package and the
same persistent state directory used for the attempt:

```sh
roplu --home "$ROPLU_HOME" junit-report "$ROPLU_ATTEMPT" > roplu.xml
```

Use an actual attempt ID, such as the `id` returned by `roplu --json run`. The
command checks the execution record, event history, stored artifact bytes and
release evidence. It opens an existing database for reading and does not create
a missing home, contact Docker, run work, retry an attempt or perform cleanup.
The command always writes XML; combining it with `--json` is an input error.

## Result and exit status

Each report contains exactly one testcase: the Roplu execution as a whole. The
class is `roplu.execution` and the testcase name is the task ID. The report does
not claim individual Node test results or an execution duration.

| Observed state | JUnit result | Process status |
| --- | --- | --- |
| Released, succeeded | Passed | `0` |
| Released, failed | Failure | `1` |
| Released, cancelled or timed out | Error | `1` |
| Released, outcome unknown | Error | `3` |
| Held or any active phase, including success awaiting cleanup | Error | `3` |
| Missing attempt, invalid record or corrupt artifact | No XML | `2` |
| State unavailable or interrupted read | No complete report | `3` |

Unresolved attempts are errors, never skipped or passed. A successful workload
with unconfirmed cleanup remains unsuccessful for CI. Inspect the original
attempt and use the existing recovery commands when needed; reporting never
changes its state.

The testcase's `system-out` includes the attempt ID, phase, outcome, released
flag, record digest and any artifact digest. Diagnostics use fixed text. Raw
hold reasons, logs, host identities and paths are omitted. A report summarizes
local observations; it is not an authenticated execution receipt. Keep the full
record and exact artifact bytes when independent verification is required.

## GitLab CI

Use a trusted runner on the existing controller host. Configure `ROPLU_HOME`
and `ROPLU_ATTEMPT` for that run, and use a runner tag that selects this host.
The package must already be installed in the runner account's environment.

```yaml
roplu_report:
  stage: test
  tags: [roplu-controller]
  script:
    - roplu --home "$ROPLU_HOME" junit-report "$ROPLU_ATTEMPT" > roplu.xml
  artifacts:
    when: always
    reports:
      junit: roplu.xml
```

The script returns the report command's status directly. GitLab's
[JUnit reports](https://docs.gitlab.com/ci/testing/unit_test_reports/) display
results but do not determine whether a job succeeds, so do not suppress the
command's nonzero status. `when: always` retains reports from unsuccessful jobs.
If reporting fails before XML is available, the job still fails.

Use different task IDs when collecting several execution summaries in one job:
GitLab ignores duplicate testcase names. Keep a stable task ID across comparable
pipeline runs if you want result comparisons.

## Jenkins Pipeline

Run the stage on an agent with access to the controller's existing state. Supply
`ROPLU_HOME` and `ROPLU_ATTEMPT` through your pipeline's environment or parameters.
This example requires the Jenkins JUnit plugin.

```groovy
pipeline {
    agent { label 'roplu-controller' }
    stages {
        stage('Roplu execution') {
            steps {
                sh 'roplu --home "$ROPLU_HOME" junit-report "$ROPLU_ATTEMPT" > roplu.xml'
            }
            post {
                always {
                    junit testResults: 'roplu.xml', skipPublishingChecks: true
                }
            }
        }
    }
}
```

The shell step fails on the command's nonzero status, and `post` archives any
available XML. Keep the [JUnit plugin's](https://www.jenkins.io/doc/pipeline/steps/junit/)
default rejection of missing or empty reports. `skipPublishingChecks` disables
the plugin's separate SCM check publication; Jenkins still displays the report.

These examples use the documented JUnit interfaces. Roplu's checks validate the
XML shape, lifecycle mapping and command behavior locally; they do not provision
or exercise a hosted GitLab or Jenkins instance.

## Run a workload and preserve both statuses

When a CI step also submits an approved workload, capture its attempt ID and then
report that exact attempt. Use a healthy, already registered slot, a persistent
controller home and trusted `.cjs` files. This shell body works inside either
platform's ordinary script step:

```sh
set -eu
: > roplu.xml
run_status=0
roplu --home "$ROPLU_HOME" --json run "$ROPLU_SLOT" "$ROPLU_WORKLOAD" \
  --task ci-node-test > attempt.json || run_status=$?

if attempt_id=$(python -c '
import json, re
from pathlib import Path
row = json.loads(Path("attempt.json").read_text(encoding="utf-8"))
key = row["id"]
if not isinstance(key, str) or re.fullmatch("[0-9a-f]{32}", key) is None:
    raise ValueError("missing attempt identity")
print(key)
'); then
  report_status=0
  roplu --home "$ROPLU_HOME" junit-report "$attempt_id" > roplu.xml \
    || report_status=$?
  if [ "$report_status" -ne 0 ]; then
    exit "$report_status"
  fi
  exit "$run_status"
else
  if [ "$run_status" -ne 0 ]; then
    exit "$run_status"
  fi
  exit 2
fi
```

A nonzero report status takes precedence; otherwise the original run status is
preserved. The initial truncation prevents an older report being reused when
submission produces no usable response. Keep the controller's attempt history
and inspect `roplu pending` after an interrupted or unknown submission before
deciding whether new work is safe. Do not automatically repeat a submission to
obtain a report.

## Python exporter

The reusable encoder follows the existing bounded v1 export API:

```python
from roplu.integrations.exporters import JUnitExporter
from roplu.integrations.extensions import export_record

xml_bytes = export_record(record, JUnitExporter())
```

`export_record` verifies consistency before calling the encoder and limits its
output to 1 MiB. Call it with a trusted execution record; verification of a copied
record does not authenticate its author or independently read the original
artifact bytes. The caller owns storage, delivery and process status. Existing
JSONL and CSV exporters retain their original behavior.
