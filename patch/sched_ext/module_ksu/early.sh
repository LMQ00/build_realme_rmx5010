#!/system/bin/sh
# early-init 加载 hmbird_II 模块。由 KernelSU 的 modules.rc 调用，此时 /data
# 还没挂载，所以 KO 由 customize.sh 预先复制到 /metadata/<ksu>/hmbird_ii/。
# 日志写在 KO 旁边，post-fs-data.sh 会复制回模块目录。
STAGE=$(dirname "$0")
LOG="$STAGE/early.log"
exec >>"$LOG" 2>&1
echo "[$(date)] hmbird_II early-init load"

# 把自带 KO bind mount 到 vendor_boot ramdisk / vendor_dlkm 里的同名文件上。
# vendor.modprobe 即使抢在我们前面，读到的也是这份 KO；正常顺序下我们自己
# insmod 后，它看到 /sys/module 已存在会跳过。
for vk in /lib/modules/oplus_bsp_sched_ext.ko \
	  /vendor_dlkm/lib/modules/oplus_bsp_sched_ext.ko; do
	[ -f "$vk" ] || continue
	if mount -o bind "$STAGE/oplus_bsp_sched_ext.ko" "$vk" 2>/dev/null; then
		echo "bind mounted over $vk"
	else
		echo "warning: bind mount over $vk failed"
	fi
done

# 原厂/旧版同名模块若已经加载，先卸载；本内核关闭了 in-tree hmbird，
# 原厂 KO 通常会因为缺符号加载失败，这里的 rmmod 只是兜底。
if [ -d /sys/module/oplus_bsp_sched_ext ]; then
	echo "already loaded, trying rmmod"
	rmmod oplus_bsp_sched_ext 2>/dev/null || true
fi

if [ -d /sys/module/oplus_bsp_sched_ext ]; then
	echo "error: oplus_bsp_sched_ext still loaded, cannot replace"
	exit 1
fi

if ! /system/bin/insmod "$STAGE/oplus_bsp_sched_ext.ko"; then
	echo "error: insmod failed"
	exit 1
fi
echo "ok: oplus_bsp_sched_ext loaded"
exit 0
