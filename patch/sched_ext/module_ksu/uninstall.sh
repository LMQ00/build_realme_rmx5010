#!/system/bin/sh
# 卸载时清掉 early-init 用的副本、日志；已加载的内核模块会在下次重启后消失。
MOD=${MODPATH:-/data/adb/modules/hmbird_ii}
for d in /metadata/vold/ksu/hmbird_ii /metadata/watchdog/ksu/hmbird_ii /metadata/ksu/hmbird_ii; do
	rm -rf "$d"
done
rm -f "$MOD/early.log" "$MOD/load.log"
/data/adb/ksud initrc refresh 2>/dev/null || true
