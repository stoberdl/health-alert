#!/bin/bash
# Root. Tests the repair on a throwaway NTFS image first, then installs it. Does not touch or remount D:.
set -euo pipefail; cd "$(dirname "$(readlink -f "$0")")"
W=$(mktemp -d); L=""; trap 'umount "$W/m" 2>/dev/null || true; [ -n "$L" ] && losetup -d "$L"; rm -rf "$W"' EXIT
MK=$(command -v mkntfs mkfs.ntfs | head -1); truncate -s 64M "$W/i"; L=$(losetup --show -f "$W/i"); mkdir "$W/m"
"$MK" -Q -q "$L" >/dev/null 2>&1; mount -t ntfs3 "$L" "$W/m"; echo hello >"$W/m/f"; umount "$W/m"
echo "clean image:  $(bash mnt-d-repair "$L")"
ntfsfix "$L" >/dev/null                                      # without -d this marks the volume dirty
mount -t ntfs3 "$L" "$W/m" 2>/dev/null && { echo "test image did not become dirty"; exit 1; }
echo "dirty image:  $(bash mnt-d-repair "$L" | paste -sd'|')"
mount -t ntfs3 "$L" "$W/m"; [ "$(cat "$W/m/f")" = hello ]; echo "mounts again, file intact"; umount "$W/m"
echo "real D: now:  $(bash mnt-d-repair)"
install -m 755 mnt-d-repair /usr/local/sbin/mnt-d-repair
install -m 644 mnt-d-repair.service /etc/systemd/system/mnt-d-repair.service
install -D -m 644 repair.conf /etc/systemd/system/mnt-d.mount.d/repair.conf
systemctl daemon-reload
systemd-analyze verify mnt-d.mount mnt-d-repair.service 2>&1 | grep -iE "mnt-d|cycle" || echo "units verify clean"
systemctl show mnt-d.mount -p Wants -p ActiveState
