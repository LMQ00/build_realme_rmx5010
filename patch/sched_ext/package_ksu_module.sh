#!/bin/bash
# 把 hmbird_II 模块模板打成可直接刷入的 KernelSU 模块 zip。
#
# 用法：package_ksu_module.sh <输出目录> <KO 目录>
#
# KO 目录里需要有 oplus_bsp_sched_ext.ko（enable_hmbird_ext=true 的 CI 产物）。
# 生成的 zip 在 KernelSU/BakaSU 管理器中安装，重启后由 early-init 加载；
# 不需要改 boot/vendor_boot/vendor_dlkm 分区。
set -euo pipefail

OUT="${1:?用法: package_ksu_module.sh <输出目录> <KO 目录>}"
KODIR="${2:?用法: package_ksu_module.sh <输出目录> <KO 目录>}"
MODSRC="$(cd "$(dirname "$0")" && pwd)/module_ksu"
KO="$KODIR/oplus_bsp_sched_ext.ko"

fail() {
	echo "::error::$*" >&2
	exit 1
}

[ -d "$MODSRC" ] || fail "缺少模块模板 ${MODSRC}"
[ -f "$KO" ] || fail "${KODIR} 里没有 oplus_bsp_sched_ext.ko"

# 防止把 x86 或空文件打进刷机包。
[ "$(od -An -tx1 -j18 -N2 "$KO" | tr -d ' ')" = "b700" ] || \
	fail "${KO} 不是 AArch64 ELF（e_machine != 183）"

STAGE="$OUT/hmbird_ii"
rm -rf "$STAGE"
mkdir -p "$STAGE/payload"
cp -a "$MODSRC"/. "$STAGE"/
rm -f "$STAGE"/payload/*.ko "$STAGE"/early.log "$STAGE"/load.log
cp "$KO" "$STAGE/payload/oplus_bsp_sched_ext.ko"

chmod 0755 "$STAGE"/customize.sh "$STAGE"/post-fs-data.sh \
	"$STAGE"/early.sh "$STAGE"/uninstall.sh
chmod 0644 "$STAGE"/module.prop "$STAGE"/payload/oplus_bsp_sched_ext.ko

ZIP="$OUT/hmbird_II_ksu-6.6.118.zip"
rm -f "$ZIP"
(cd "$STAGE" && zip -qr "$ZIP" .)
echo "已打包：${ZIP} ($(stat -c%s "$ZIP") bytes)"
unzip -l "$ZIP" | sed -n '1,20p'
