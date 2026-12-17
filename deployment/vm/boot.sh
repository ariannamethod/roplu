#!/bin/sh
# Run from a private bundle directory on an operator-controlled QEMU host.
set -eu
umask 077
mode=${1:-check}
case "$mode" in
    setup|rollback|recover|check|console) ;;
    *) echo 'Expected setup, rollback, recover, check or console.' >&2; exit 2 ;;
esac
sha256sum -c SHA256SUMS
if [ "$mode" = setup ]; then
    test ! -e state.qcow2 && test ! -L state.qcow2 || exit 1
    cp empty.qcow2 state.qcow2
fi
test -f state.qcow2 && test ! -L state.qcow2 || exit 1
exec qemu-system-x86_64 -machine pc,accel=tcg -cpu max -smp 2 -m 1900 \
    -nodefaults -no-reboot -display none -serial stdio -nic none \
    -kernel vmlinuz -initrd initrd.img \
    -append "console=ttyS0 root=/dev/vda rw init=/sbin/roplu-init panic=-1 quiet roplu.mode=$mode" \
    -drive file=root.qcow2,if=virtio,format=qcow2,snapshot=on \
    -drive file=state.qcow2,if=virtio,format=qcow2 \
    -drive file=payload.qcow2,if=virtio,format=qcow2,readonly=on -device virtio-rng-pci
