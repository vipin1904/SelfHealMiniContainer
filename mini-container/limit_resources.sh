#!/usr/bin/env bash
set -euo pipefail

if [ $# -lt 1 ]; then
    echo "Usage: $0 <container-pid>"
    exit 1
fi

CONTAINER_PID="$1"
CGROUP_DIR="/sys/fs/cgroup/mini_container"

sudo mkdir -p "$CGROUP_DIR"

# Limit memory to 100MB
echo $((100 * 1024 * 1024)) | sudo tee "$CGROUP_DIR/memory.max" >/dev/null

# Limit CPU to 50% of one core (50ms quota / 100ms period)
echo "50000 100000" | sudo tee "$CGROUP_DIR/cpu.max" >/dev/null

# Attach process to the single cgroup v2 directory
echo "$CONTAINER_PID" | sudo tee "$CGROUP_DIR/cgroup.procs" >/dev/null

echo "Applied CPU=50% and Memory=100MB to PID $CONTAINER_PID in $CGROUP_DIR"
