#!/bin/sh
# Build in an empty private directory with e2fsprogs and qemu-img, offline.
set -eu
umask 077
test "$#" = 3 || { echo 'Usage: sh build.sh GUEST_ROOT INPUTS OUTPUT' >&2; exit 2; }
guest=$(realpath "$1")
inputs=$(realpath "$2")
here=$(dirname "$(realpath "$0")")
mkdir "$3"
cd "$3"
test "$(cat "$guest/etc/debian_version" | cut -d. -f1)" = 13
test "$(stat -c %u "$guest/sbin/roplu-init")" = 0
cmp "$here/init" "$guest/sbin/roplu-init"
(cd "$inputs" && sha256sum -c SHA256SUMS)
mkdir payload
for required in node.tar roplu-0.2.0-py3-none-any.whl; do
    grep -Fqx "$(cd "$inputs" && sha256sum "$required")" "$inputs/SHA256SUMS"
done
baseline=roplu-0.1.0-py3-none-any.whl
if [ -f "$inputs/$baseline" ]; then
    grep -F "  $baseline" "$inputs/SHA256SUMS" | grep -Fqx "$(cd "$inputs" && sha256sum "$baseline")"
    cp "$inputs/$baseline" payload/
fi
cp "$inputs/node.tar" \
    "$inputs/roplu-0.2.0-py3-none-any.whl" "$here/../install.sh" \
    "$here/verify.py" "$here/check.sh" payload/
(cd payload && sha256sum ./* > SHA256SUMS)
cp "$guest"/boot/vmlinuz-*-cloud-amd64 vmlinuz
cp "$guest"/boot/initrd.img-*-cloud-amd64 initrd.img
cp "$here/boot.sh" .
mke2fs -q -t ext4 -d "$guest" -F root.raw 1152M
mke2fs -q -t ext4 -d payload -F payload.raw 400M
mke2fs -q -t ext4 -F empty.raw 2G
for component in root payload empty; do
    qemu-img convert -c -f raw -O qcow2 "$component.raw" "$component.qcow2"
    qemu-img check "$component.qcow2"
done
sha256sum ./*.qcow2 vmlinuz initrd.img boot.sh > SHA256SUMS
