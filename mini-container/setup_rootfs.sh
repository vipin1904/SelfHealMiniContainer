#!/usr/bin/env bash
set -euo pipefail

# Build a minimal BusyBox rootfs so symlinks resolve inside chroot.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOTFS="${1:-$SCRIPT_DIR/rootfs}"

if ! command -v busybox >/dev/null 2>&1; then
    echo "Error: busybox is not installed."
    echo "Install it with: sudo apt update && sudo apt install -y busybox-static"
    exit 1
fi

BUSYBOX_BIN="$(command -v busybox)"

# Warn if busybox is dynamically linked (needs shared libs inside chroot).
if command -v ldd >/dev/null 2>&1; then
    if ldd "$BUSYBOX_BIN" >/dev/null 2>&1; then
        echo "Warning: $BUSYBOX_BIN is dynamically linked."
        echo "Install busybox-static if commands fail inside the container:"
        echo "  sudo apt install -y busybox-static"
    fi
fi

echo "Creating rootfs at: $ROOTFS"
rm -rf "$ROOTFS"
mkdir -p "$ROOTFS"/{bin,sbin,usr/bin,usr/sbin,proc,sys,dev,tmp,etc}
chmod 1777 "$ROOTFS/tmp"

cp "$BUSYBOX_BIN" "$ROOTFS/bin/busybox"
chmod 755 "$ROOTFS/bin/busybox"

# Create symlinks inside /bin pointing to busybox in the same directory
# so they always resolve cleanly after chroot.
for applet in $("$ROOTFS/bin/busybox" --list); do
    if [ "$applet" != "busybox" ]; then
        ln -sf busybox "$ROOTFS/bin/$applet"
    fi
done

echo "Done. Rootfs is ready at: $ROOTFS"
