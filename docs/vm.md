# Debian AMD64 VM profile

An isolated QEMU guest running the 0.1.0 baseline exercised the controller and a real Docker worker on an
emulated x86-64 CPU. The host was ARM64. The guest used Debian 13.8,
Linux 6.12.121+deb13-cloud-amd64, Python 3.13, Docker 26.1.5 and Node
22.24.0. The worker completed the demo, verified cleanup and freed its
slot. The same attempt and artifact survived a rejected version, a rollback
and a return to that baseline. The steps below target 0.2.0. Repeat the
exercise on the exact wheel before relying on a new build.

This is a local test profile. It uses direct Linux kernel boot and a
dedicated init program. It has no network adapter, login service,
bootloader, unattended OS updater or production supervision. Keep the
console private. Anyone with console access can operate the guest as root.
The [VM capability](capabilities.md) itself contributes no worker slots.
The worker runs through the ordinary Docker backend inside the VM.

## Prepare the inputs

Use trusted disposable Linux build environments with sufficient disk space.
The reference build used e2fsprogs 1.47.2 and QEMU 10.0.13. Run the guest
preparation in a disposable AMD64 Debian container. Keep its package manifest,
signed repository metadata and exact image identity for the build record.
Choose a Debian snapshot matching the required versions for later rebuilds.
Current package mirrors can advance. Image timestamps, filesystem UUIDs
and initial state differ between builds.

1. Start with `debian@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0`
   for `linux/amd64`. In the container, run `apt-get update` and
   `apt-get install -y --no-install-recommends docker.io docker-cli python3 python3-venv linux-image-cloud-amd64 busybox-static kmod iproute2`.
   Save `dpkg-query -W` and run `apt-get clean`. Require a single matching
   cloud kernel and initramfs with virtio block support. Export the stopped
   container using `docker export`. Unpack as root into an empty, disposable
   Linux directory, excluding `dev/*`. Keep device mounts outside the build.
2. In that root only, omit container markers, machine identity, hostname,
   resolver and hosts files, apt lists and logs. Create `state` and `payload`
   directories. Install [init](../deployment/vm/init) as root with mode 0755
   at `sbin/roplu-init` under the extracted tree. Never install it on the host.
3. In a separate input directory place the verified 0.2.0 wheel.
   A verified 0.1.0 wheel is optional for cross-version testing.
   Without it, the rollback test verifies restoration after a failed probe
   using 0.2.0 alone. Pull the [pinned index](dependencies.md)
   with `docker pull --platform linux/amd64` followed by the image reference.
   Save that exact reference with `docker image save --platform linux/amd64 -o node.tar`.
   Confirm the AMD64 manifest and config against the index. The classic
   Docker store can lose the index reference on load. Roplu accepts only
   the matching Linux AMD64 config digest as an offline alternative.
4. Record all approved input hashes in `SHA256SUMS` with their
   basenames. Verify them from a trusted source before use. From the
   checkout run `sh deployment/vm/build.sh GUEST_ROOT INPUTS NEW_OUTPUT`.
   Substitute the actual directory paths. The [builder](../deployment/vm/build.sh)
   uses ext4 directory population and compressed QCOW2 conversion. No
   loop mounts or host daemon installation are required.

| Object | SHA-256 |
| --- | --- |
| Node AMD64 manifest | `7d44e1134e45410e9d513b5b0ca605e0d5b2140eee40fcf77e85f3dded87e4ce` |
| Node AMD64 config | `7dfa97071740a6730106eca79b14d317ab14856f0f1e0ada9e911f50f1ddfaa9` |

## Boot and verify

Keep only `boot.sh`, `vmlinuz`, `initrd.img`, `root.qcow2`, `payload.qcow2`,
`empty.qcow2` and `SHA256SUMS` in a fresh private run directory. Verify
the manifest independently. The [launcher](../deployment/vm/boot.sh) uses
QEMU TCG with two virtual CPUs and 1900 MiB RAM. The root disk is a
temporary snapshot of a 1152 MiB image. The 400 MiB payload is read-only.
A new 2 GiB data disk retains Docker state, both controller environments,
backups and SQLite history. Keep that disk with the deployment.

Run these modes **one at a time** from the run directory. Require the
serial line `ROPLU_VM_RESULT=0` and a clean shutdown after every step.
A successful QEMU exit alone is insufficient. Do not repeat setup on an
existing disk. The first boot can take several minutes under emulation.

| Command | Expected behavior |
| --- | --- |
| `sh boot.sh setup` | Create state, load the cached worker, install the baseline, check health and zero initial slots, drain, back up, activate 0.2.0 if switching versions, run one demo, drain and verify the result. |
| `sh boot.sh rollback` | Recheck after reboot. Reject a deliberately broken status probe, restore the link, then check the baseline and verify the original result. One maintenance failure is expected. |
| `sh boot.sh recover` | Boot with the baseline, verify evidence, return to 0.2.0 and run doctor. |
| `sh boot.sh check` | Recheck 0.2.0, loopback HTTP, artifact bytes, event history, empty engine inventory and exactly one free slot. No task replay. |

The [guest exercise](../deployment/vm/check.sh) leaves admission drained.
Its [verifier](../deployment/vm/verify.py) checks a single synthetic history.
Use `sh boot.sh console` only on a private copy for interactive testing.
Use `roplu --home /state/history status` and review the installed version.
After `roplu-admin --home /state/history resume` the controller can run
further trusted tests. The single-attempt fixture no longer applies after
such changes. Exit the console to shut down.

Only the controller changes in this exercise. For an OS change, retain the
old boot files, stop admissions, verify an idle backup and test the new
immutable media on a separate copy before any switch. See
[upgrades](upgrades.md). Neither operating system rollback nor native AMD64
hardware is qualified here. The guest disks, kernel, initramfs and external
worker layers require separate licensing review and are excluded from
controller packages.
