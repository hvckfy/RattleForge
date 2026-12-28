#!/bin/sh
# Create the minimal read-only tool tree used by the bundled Linux executor.
set -eu
umask 022
root=/opt/rattleforge-runner/rootfs
if [ "$(id -u)" != 0 ] || [ ! -x /bin/busybox ]; then
    echo "Install busybox-static and run this installer as root." >&2
    exit 1
fi
# Leave an existing operator-supplied tree untouched.
mkdir -m 0755 "$root"
for directory in bin dev src tmp work; do
    mkdir -m 0755 "$root/$directory"
done
install -m 0755 /bin/busybox "$root/bin/busybox"
for tool in sh cp cat ls mkdir pwd rm grep sed wc head tail printf test; do
    ln -s busybox "$root/bin/$tool"
done
