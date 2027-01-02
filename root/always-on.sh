#!/bin/bash
set -eu
L=/etc/lightdm/lightdm.conf.d/50-autologin.conf; P=/etc/sysctl.d/60-restart-after-crash.conf
M=/etc/modules-load.d/watchdog.conf; W=/etc/systemd/system.conf.d/watchdog.conf
if [ "${1:-}" = undo ]; then rm -f $L $P $M $W; sysctl -qw kernel.panic=0; systemctl daemon-reexec; echo undone; exit; fi
printf '[Seat:*]\nautologin-user=ds\nautologin-user-timeout=0\nautologin-session=xubuntu\n' > $L; chmod 644 $L
echo 'kernel.panic = 10' > $P; sysctl -q -p $P
if modprobe iTCO_wdt && sleep 1 && [ -e /dev/watchdog0 ]; then
  echo iTCO_wdt > $M; mkdir -p /etc/systemd/system.conf.d; printf '[Manager]\nRuntimeWatchdogSec=60s\n' > $W; systemctl daemon-reexec
else echo "no hardware watchdog on this laptop"; modprobe -r iTCO_wdt 2>/dev/null || true; fi
sleep 2
lightdm --show-config 2>&1 | grep -E "autologin" ; echo "panic=$(cat /proc/sys/kernel/panic)"; systemctl show -p RuntimeWatchdogUSec -p WatchdogDevice; dmesg | grep -i "iTCO_wdt" | tail -3
