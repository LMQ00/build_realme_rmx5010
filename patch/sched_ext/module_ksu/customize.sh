#!/system/bin/sh
# KernelSU 模块安装脚本：只往 /metadata 与模块目录写文件，不碰任何分区。
# early-init 时由 KernelSU 的 modules.rc 调用 early.sh 加载 KO，这样能赶在
# vendor init 加载原厂同名 KO 之前完成替换。

ui_print "- 二代风驰 hmbird_II（RMX5010 / 6.6.118）"
ui_print "- 需要 HMBIRD_EXT dtbo + sched_ext 内核，二者缺一不可"

KO="$MODPATH/payload/oplus_bsp_sched_ext.ko"
[ -f "$KO" ] || abort "模块包里没有 payload/oplus_bsp_sched_ext.ko"

CFG=/proc/device-tree/soc/oplus,hmbird/config_type/type
if [ -f "$CFG" ]; then
	CONFIG_TYPE=$(tr -d '\000' <"$CFG")
else
	CONFIG_TYPE=""
fi
if [ "$CONFIG_TYPE" != "HMBIRD_EXT" ]; then
	abort "dtbo 里的 config_type 不是 HMBIRD_EXT（当前='${CONFIG_TYPE}'），请先刷 dtbo_hmbird_ext.img"
fi

if ! grep -q " ext_sched_class$" /proc/kallsyms 2>/dev/null; then
	abort "当前内核没有 sched_ext（缺 ext_sched_class），请先刷 enable_hmbird_ext=true 构建的 AK3 内核"
fi

if [ -f /proc/sys/hmbird_II/hmbird_debug ] && [ -d /sys/module/oplus_bsp_sched_ext ]; then
	ui_print "- hmbird_II 已经加载，本次安装只更新文件"
fi

# KernelSU early-init 在 /data 挂载前执行，脚本和 KO 需要放到 /metadata。
# ksud 从 uapi 6 起用 /metadata/vold/ksu，更早版本用 /metadata/watchdog/ksu。
BASE=""
for d in /metadata/vold/ksu /metadata/watchdog/ksu /metadata/ksu; do
	[ -d "$d" ] && { BASE=$d; break; }
done
[ -n "$BASE" ] || abort "找不到 KernelSU 的 early-init 目录，模块无法在开机阶段加载"

STAGE=$BASE/hmbird_ii
rm -rf "$STAGE"
mkdir -p "$STAGE" || abort "无法创建 $STAGE"
cp -f "$MODPATH/early.sh" "$STAGE/early.sh" || abort "无法复制 early.sh"
cp -f "$KO" "$STAGE/oplus_bsp_sched_ext.ko" || abort "无法复制 KO"
chmod 0700 "$STAGE" "$STAGE/early.sh"
chmod 0600 "$STAGE/oplus_bsp_sched_ext.ko"
chcon u:object_r:system_file:s0 "$STAGE" "$STAGE/early.sh" \
	"$STAGE/oplus_bsp_sched_ext.ko" 2>/dev/null || true

set_perm_recursive "$MODPATH" 0 0 0755 0644
for f in customize.sh post-fs-data.sh early.sh uninstall.sh; do
	[ -f "$MODPATH/$f" ] && set_perm "$MODPATH/$f" 0 0 0755
done

# init 只认绝对路径，把实际用到的那个目录写进 early.rc。
mkdir -p "$MODPATH/initrc"
RC=$MODPATH/initrc/early.rc
printf 'on early-init\n    exec u:r:ksu:s0 root -- /system/bin/sh %s/early.sh\n' \
	"$STAGE" >"$RC" || abort "无法写入 $RC"
set_perm "$RC" 0 0 0644

ui_print "- 脚本与 KO 已放到 $STAGE"
ui_print "- 日志: /data/adb/modules/hmbird_ii/early.log"
ui_print "- 安装完成，重启后生效"

if ! /data/adb/ksud initrc refresh 2>/dev/null; then
	ui_print "!! initrc refresh 失败，重启前请手动执行 /data/adb/ksud initrc refresh"
	ui_print "!! 否则 KO 只能由 post-fs-data 兜底加载"
fi
