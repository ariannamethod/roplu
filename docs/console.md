# Inspect a local run in Roplu

Run `roplu serve` in the same Roplu home as the workload. Open the loopback URL it prints. The console uses read-only HTTP on a trusted machine. Anyone with access to that port can read the data. Keep it on loopback. [Operator access](operator-access.md) describes the boundary.

## Find the original attempt

**Overview** separates unreserved slots from slots eligible for work. An unhealthy worker, an old heartbeat or drain can prevent admission even when a slot is free. Select **Review workers** for the local worker, node and reservation tables. CPU and memory are commitments.

**Attempts** searches the newest 100 attempts plus every unreleased attempt. Filter by task, attempt, worker, slot, phase or outcome. Select a task name to inspect the full attempt ID, input revision, container, result, terminal evidence and cleanup receipt. An artifact download appears only when verification succeeds. The dialog also links to the execution record and shows its digest. Escape closes it.

## Explore the fleet

Bookmark the console URL with `#fleet` to reopen this view. Switch between **Platforms**, **Peers** and **Peer jobs**. Search inventory by name, ID, source or failure reason, then narrow the results by status or platform type. Clear filters to restore the list. Counts at the top describe the full snapshot.

| Platform status | Interpretation |
|---|---|
| Verified | A current peer report exists. A drained peer can still be verified. |
| Observed | The local registry or a recent inventory export supplied data. |
| Unavailable | The latest inventory check failed. The row shows the reason and check time. Previous capacity figures are hidden. |
| Stale | The observation is out of date or the reporting peer lacks a current health confirmation. |
| Unconnected | The platform is in the catalog with no current inventory source. |

A dash indicates missing data. Reported zeroes stay visible. Platform quotas have different units, and an inventory export cannot grant execution. Check **Peers** for each host’s health, last report, eligible slots, attempt count and pending work. Local **Workers** and **Overview** describe this controller’s own slots.

### Inspect a remote job

Select a pending count under **Peers** to see unresolved jobs for that host. **Peer jobs** includes all unresolved jobs and the latest 100 closed jobs. Filter by peer or status, or search by task, operation ID, revision or outcome. Unresolved jobs stay at the top, even when the test already reported success.

* For an unresolved job, copy `roplu peer recover NAME ID` to check the original operation. Recovery can finish cleanup on the peer. Keep the original ID and avoid submitting a duplicate.
* For a released job or a confirmed `NOT_STARTED` result, copy `roplu peer receipt ID` to inspect the stored controller record.

Run copied commands in a terminal using the original controller and Roplu home. **Copy** only writes to the clipboard. Select **Refresh** to see updated state.

## Review the audit history

**Audit** opens on the latest 100 local lifecycle events in descending sequence order. **Older** and **Newer** move between windows. Older pages stay in place as events arrive. **Latest** follows new events again. Search and event filters apply to the displayed page. Task names are available for the attempts in the current status snapshot. Older rows still open the record by ID.

The event feed uses `GET /api/v1/events?after=N` with an exclusive cursor. It contains structured observations and excludes raw workload output. A local record digest checks consistency. The event history is unsigned.

## Recover an occupied slot

1. Open **Recovery** or choose **Review recovery** from Overview. Held attempts appear first. Filter by worker, slot, task, attempt or phase.
2. Open the original record and compare the result with release evidence. A successful test can still have a held reservation. Start with the read-only `roplu pending` and `roplu attempt ID` commands.
3. For a held attempt, expand the relevant review when available. With no recorded dispatch, withdrawal is only appropriate for an abandoned reservation. For dispatched work, reconciliation can finish a cancellation or timeout, remove the original container and release its slot after verification. Review the evidence and use the original host and Roplu home.
4. **Copy** places a command on the clipboard. If clipboard access is unavailable, copy the selected text manually. Only running the command in a terminal can change state. Refresh the console after inspection. Keep uncertain work on hold and avoid resubmitting its input.

See [the recovery rules](architecture.md#reservation-and-recovery) for evidence requirements. The console refreshes every ten seconds while visible. It defers automatic refresh during record inspection, table interaction and expanded recovery steps. **Pause updates** keeps the current snapshot. **Refresh** requests a new one. A failed read leaves the previous data visible with a warning.

## Check the console locally

From a checkout, use the normal Python test environment for the HTTP checks. The optional browser scenario needs Playwright and an already installed browser. It runs with temporary SQLite state, a simulated engine, synthetic peer reports and a local inventory sample. It rejects nonlocal requests and any method other than GET.

```sh
PYTHONPATH=src:. python3 -m pytest -q tests/test_dashboard.py tests/test_api.py
PYTHONPATH=src:tests ROPLU_CONSOLE_BROWSER=chrome python3 -B tests/test_console_browser.py -v
```

Select `webkit` or `firefox` for the other engines. Set `ROPLU_CONSOLE_SHOTS` to a dedicated folder to save the 1440 px and 390 px captures. The scenario also checks 768 px and 320 px layouts.
