# Offline upgrades and rollback

Use one operator, one installation root and one local state directory. Both
releases must support the existing SQLite schema v1 without migrations. Keep
the old environment intact. Activation only changes a symlink. Running
services keep their loaded code.

Upgrade each [paired host](../deployment/peer/README.md) as well. It decides the
outcome of its own jobs with the release installed there.

The 0.1.0 controller can read the local schema but predates the
[provider CLI](providers.md). Settle every active provider operation
with the original checkout and private provider home before switching
versions. Preserve that checkout and its evidence separately from the
controller backup. Check `doctor` before resuming. See the [guest exercise](vm.md).

## Prepare

Use a private absolute root on a local POSIX filesystem with advisory locks
and atomic rename. Keep the parent directories under trusted control.
Install each verified distribution in its own Python 3.12+ environment at
its final location, such as `versions/0.2.0` under the root. Verify
the release digest independently and trust the interpreter, dependencies
and scripts before activation. A status probe executes the selected code
with your access to the database. It cannot authenticate a release.

The installation must already have a relative `current` symlink pointing
directly to the previous environment, such as `versions/0.1.0`.
The root, versions directory, both environments, their bin directories and
regular executable bin/roplu files must be owned by you or root, free of
group and other write permissions and free of symlinks at those locations.
Use distinct, dedicated paths for the installation and state.

## Switch

Set ROOT, STATE and BACKUP to absolute paths and NEXT to the exact
installed version string. Choose a new backup filename outside the state
directory. Run each step separately and stop on errors.

1. Record `readlink "$ROOT/current"`. Run
   `roplu-admin --home "$STATE" drain`. Allow running work to finish.
   Inspect `roplu --home "$STATE" --json status` and resolve any held
   attempts. Require drain enabled, zero active local attempts and zero
   pending peer jobs. Inspect `roplu --home "$STATE" peer history` and recover
   any job outside `RELEASED` or `NOT_STARTED` with
   `roplu --home "$STATE" peer recover NAME ID` before continuing.
2. Quiesce all services and other writers under your maintenance procedure.
   Run `roplu-admin --home "$STATE" backup "$BACKUP"` and retain the
   returned digest separately. Keep both versions installed.
3. Run `roplu-admin --home "$STATE" activate "$ROOT" "$NEXT"`.
   This locks the root and state directories, checks drain and idle state,
   atomically replaces current, then runs the selected CLI against STATE.
   The JSON status check allows five seconds and 8 MiB. It requires exit
   code zero, schema roplu.v1, the exact version, drain enabled and zero
   active local attempts. The controller checks the database for unresolved
   peer jobs before and after the switch. A failed check after the switch
   triggers atomic pointer rollback.
4. Verify the link and run
   `"$ROOT/current/bin/roplu" --home "$STATE" --json status` independently.
   Check dependent services under your normal startup procedure. Only
   after acceptance run `roplu-admin --home "$STATE" resume`.

## Recover

Activation leaves the system drained. If interrupted or rollback is
uncertain, keep services offline and inspect current, the installed versions
and state before any further action. Never retry automatically. To revert
an accepted binary, repeat the drained procedure with the recorded previous
version. A pointer switch preserves the live database. Restoring a snapshot
is separate disaster recovery into a new home and requires reconciliation
of all work since the backup before resuming.
