#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# Backport the 6.12 sched_ext core to a 6.6.118 kernel tree and install the
# OPLUS hmbird_II module sources (oplus_bsp_sched_ext).
#
# Usage: apply_sched_ext.sh <kernel-tree>
#
# The script is idempotent: a second run detects the already applied core
# patch, re-installs the vendored files and leaves the config entries alone.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
KDIR=${1:?usage: $0 <kernel-tree>}
KDIR=$(cd "$KDIR" && pwd)

die() { echo "error: $*" >&2; exit 1; }

[ -f "$KDIR/Makefile" ] || die "$KDIR 不是内核源码树"
VERSION=$(awk -F'=' '/^VERSION[ \t]*=/ {gsub(/ /,"",$2); print $2}' "$KDIR/Makefile")
PATCHLEVEL=$(awk -F'=' '/^PATCHLEVEL[ \t]*=/ {gsub(/ /,"",$2); print $2}' "$KDIR/Makefile")
SUBLEVEL=$(awk -F'=' '/^SUBLEVEL[ \t]*=/ {gsub(/ /,"",$2); print $2}' "$KDIR/Makefile")
[ "$VERSION.$PATCHLEVEL.$SUBLEVEL" = "6.6.118" ] || \
	die "期望 6.6.118 源码树，实际 $VERSION.$PATCHLEVEL.$SUBLEVEL"

echo "==> 校验 vendored 文件"
(cd "$HERE" && sha256sum -c SHA256SUMS >/dev/null) || die "SHA256SUMS 校验失败"

echo "==> 安装 6.12 sched_ext 核心文件"
install -m 0644 "$HERE/core/ext.c" "$KDIR/kernel/sched/ext.c"
install -m 0644 "$HERE/core/kernel_sched_ext.h" "$KDIR/kernel/sched/ext.h"
install -m 0644 "$HERE/core/include_linux_sched_ext.h" "$KDIR/include/linux/sched/ext.h"
install -m 0644 "$HERE/core/include_linux_sched_ext_ops.h" \
	"$KDIR/include/linux/sched/ext_ops.h"
install -m 0644 "$HERE/core/include_trace_events_sched_ext.h" \
	"$KDIR/include/trace/events/sched_ext.h"

echo "==> 应用 sched_ext 核心改动"
if patch -d "$KDIR" -p1 --dry-run --forward -s < "$HERE/sched_ext_core.patch" 2>/dev/null; then
	patch -d "$KDIR" -p1 --forward -s < "$HERE/sched_ext_core.patch"
	echo "    core patch 已应用"
elif patch -d "$KDIR" -p1 --dry-run --reverse -s < "$HERE/sched_ext_core.patch" 2>/dev/null; then
	echo "    core patch 已存在，跳过"
else
	die "core patch 无法应用（源码树不匹配或已被其他补丁改动）"
fi

echo "==> 安装 hmbird_II 模块源码"
install -d "$KDIR/drivers/oplus/sched_ext"
cp -a "$HERE/module/." "$KDIR/drivers/oplus/sched_ext/"

echo "==> 打开内核配置"
DEFCONFIG="$KDIR/arch/arm64/configs/gki_defconfig"
if [ -f "$DEFCONFIG" ]; then
	for cfg in CONFIG_SCHED_CLASS_EXT=y CONFIG_OPLUS_BSP_SCHED_EXT=m; do
		if ! grep -qx "$cfg" "$DEFCONFIG"; then
			printf '%s\n' "$cfg" >> "$DEFCONFIG"
			echo "    + $cfg"
		fi
	done
else
	echo "    警告: 缺少 $DEFCONFIG，跳过 defconfig（CI 全量源码树中会写入）"
fi

echo "==> 完成"
echo "    构建: make ARCH=arm64 LLVM=1 O=out gki_defconfig && make ... kernel/sched/ Image"
echo "    模块: make ARCH=arm64 LLVM=1 O=out M=drivers/oplus/sched_ext modules"
