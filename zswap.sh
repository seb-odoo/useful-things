#!/bin/bash
set -eu

# sudo needs a terminal for the password, and hctl runs this without one.
if [ ! -t 0 ]; then
    log=$(mktemp)
    gnome-terminal --wait --title "zswap: sudo" -- bash -c 'bash "$0" 2>&1 | tee "$1"; echo "${PIPESTATUS[0]}" > "$1.status"; read -rsn1 -t 60 -p "press a key to close"' "$(realpath "$0")" "$log" || true
    cat "$log"
    status=$(cat "$log.status" 2>/dev/null || echo 1)
    rm -f "$log" "$log.status"
    exit "$status"
fi

sudo tee /etc/tmpfiles.d/zswap.conf > /dev/null <<'EOF'
w /sys/module/zswap/parameters/compressor - - - - lz4
w /sys/module/zswap/parameters/zpool - - - - zsmalloc
w /sys/module/zswap/parameters/max_pool_percent - - - - 25
w /sys/module/zswap/parameters/enabled - - - - 1
EOF
sudo systemd-tmpfiles --create /etc/tmpfiles.d/zswap.conf || echo "the kernel refused a value and keeps its own"
grep -r . /sys/module/zswap/parameters/
[ "$(cat /sys/module/zswap/parameters/enabled)" = Y ]
