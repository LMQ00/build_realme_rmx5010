#!/system/bin/sh
# /data 挂载后的兜底与日志收集：
#   - early-init 没跑成（KernelSU initrc 不可用）时在这里 insmod；
#   - 把 /metadata 里的 early.log 复制到模块目录，方便 adb 直接看。
MOD=${MODPATH:-/data/adb/modules/hmbird_ii}
LOG="$MOD/load.log"

if [ ! -d /sys/module/oplus_bsp_sched_ext ]; then
	{
		echo "[$(date)] post-fs-data fallback load"
		if [ -d /sys/module/oplus_bsp_sched_ext ]; then
			rmmod oplus_bsp_sched_ext 2>/dev/null || true
		fi
		/system/bin/insmod "$MOD/payload/oplus_bsp_sched_ext.ko"
	} >>"$LOG" 2>&1
fi

for d in /metadata/vold/ksu/hmbird_ii /metadata/watchdog/ksu/hmbird_ii /metadata/ksu/hmbird_ii; do
	[ -f "$d/early.log" ] || continue
	cp -f "$d/early.log" "$MOD/early.log" 2>/dev/null
	break
done

exit 0
