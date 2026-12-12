#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# 把 6.12（OnePlusOSS sm8850 16.0.0）的 kernel/sched/walt 并入 6.6.118 内核树，
# 用内核内 WALT 取代 vendor_boot 里的 sched-walt.ko，并保留 6.12 的
# task_on_scx() 过滤，使 WALT 与 sched_ext 共存。
#
# Usage: apply_walt612.sh <kernel-tree>
#
# 前置：apply_sched_ext.sh 已经跑过（本脚本依赖 6.6 树里的 ext.c/task_on_scx）。
# 幂等：重复执行会重新安装 vendored 文件并跳过已存在的 Kconfig/Makefile 改动。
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

[ -f "$KDIR/kernel/sched/ext.c" ] || die "缺 kernel/sched/ext.c：请先跑 apply_sched_ext.sh"
grep -q 'task_on_scx' "$KDIR/kernel/sched/ext.h" || \
	die "kernel/sched/ext.h 里没有 task_on_scx()：sched_ext 回移未应用"

echo "==> 校验 vendored 文件"
(cd "$HERE" && sha256sum -c SHA256SUMS >/dev/null) || die "SHA256SUMS 校验失败"

echo "==> 安装 6.12 WALT 源码"
rm -rf "$KDIR/kernel/sched/walt"
install -d "$KDIR/kernel/sched/walt"
cp -a "$HERE/walt/." "$KDIR/kernel/sched/walt/"
install -m 0644 "$HERE/linux_sched_walt.h" "$KDIR/include/linux/sched/walt.h"

echo "==> 接入 kernel/sched/Makefile"
if ! grep -q '^obj-\$(CONFIG_SCHED_WALT) += walt/$' "$KDIR/kernel/sched/Makefile"; then
	printf '\nobj-$(CONFIG_SCHED_WALT) += walt/\n' >> "$KDIR/kernel/sched/Makefile"
	echo "    + obj-\$(CONFIG_SCHED_WALT) += walt/"
fi

echo "==> 接入 Kconfig"
if ! grep -q '^source "kernel/sched/walt/Kconfig"$' "$KDIR/init/Kconfig"; then
	printf '\nsource "kernel/sched/walt/Kconfig"\n' >> "$KDIR/init/Kconfig"
	echo "    + source \"kernel/sched/walt/Kconfig\""
fi

echo "==> 应用厂商 sched_walt 空心化补丁（insmod 成功、init 跳过、导出摘掉）"
# 幂等标记要同时看三处：旧版（early_mod_check 清 info->mod->init）也打印同一句
# 日志，只看日志会漏掉“重定位把 init 写回”的修复。
if grep -q 'vendor copy loaded without init' "$KDIR/kernel/module/main.c" && \
   grep -q 'mod->init = NULL' "$KDIR/kernel/module/main.c" && \
   ! grep -q 'info->mod->init' "$KDIR/kernel/module/main.c"; then
	echo "    vendor_walt_shim.patch 已存在（重定位后清 init），跳过"
elif patch -d "$KDIR" -p1 --dry-run --forward -s < "$HERE/vendor_walt_shim.patch" 2>/dev/null; then
	patch -d "$KDIR" -p1 --forward -s < "$HERE/vendor_walt_shim.patch"
	echo "    vendor_walt_shim.patch 已应用"
else
	die "vendor_walt_shim.patch 无法应用（源码树不匹配，或已有旧版 early_mod_check shim）"
fi

echo "==> 打开内核配置"
DEFCONFIG="$KDIR/arch/arm64/configs/gki_defconfig"
if [ -f "$DEFCONFIG" ]; then
	for cfg in CONFIG_SCHED_WALT=y CONFIG_OPLUS_FEATURE_SCHED_EXT=y; do
		if ! grep -qx "$cfg" "$DEFCONFIG"; then
			printf '%s\n' "$cfg" >> "$DEFCONFIG"
			echo "    + $cfg"
		fi
	done
	if grep -qx '# CONFIG_SCHED_WALT is not set' "$DEFCONFIG"; then
		sed -i '/^# CONFIG_SCHED_WALT is not set$/d' "$DEFCONFIG"
		echo "    - # CONFIG_SCHED_WALT is not set"
	fi
	# 对照变体（CI: walt_init_mode=init-only）：WALT 仍编进 vmlinux、仍导出
	# 符号，仍做早期初始化（cluster/topology/walt_rq/sysctl/cycle counter），
	# 但不注册任何调度 hook、不起 drain 线程、不注册 walt governor。
	# 默认（0/未设置）是完整初始化。
	if [ "${WALT_INIT_ONLY:-0}" = "1" ]; then
		if ! grep -qx 'CONFIG_WALT_INIT_ONLY=y' "$DEFCONFIG"; then
			printf '%s\n' 'CONFIG_WALT_INIT_ONLY=y' >> "$DEFCONFIG"
			echo "    + CONFIG_WALT_INIT_ONLY=y（对照变体：只做早期初始化、不接管调度）"
		fi
	else
		sed -i '/^CONFIG_WALT_INIT_ONLY=y$/d' "$DEFCONFIG"
		echo "    WALT 初始化：完整（早期初始化 + 注册调度 hook/governor）"
	fi
else
	echo "    警告: 缺少 $DEFCONFIG，跳过 defconfig（CI 全量源码树中会写入）"
fi

echo "==> 完成"
echo "    内核内 WALT: kernel/sched/walt（CONFIG_SCHED_WALT=y，task_on_scx 过滤已开）"
if [ "${WALT_INIT_ONLY:-0}" = "1" ]; then
	echo "    WALT 初始化: 对照变体 CONFIG_WALT_INIT_ONLY=y（只做早期初始化、不接管调度）"
else
	echo "    WALT 初始化: 完整（built-in 用 late_initcall_sync 注册 hook，walt_init 由 topology hook 调度）"
fi
echo "    厂商 sched_walt.ko: insmod 成功但 init/导出被清空（libmodprobe 硬依赖不断）"
echo "    构建: make ARCH=arm64 LLVM=1 O=out gki_defconfig && make ... Image"
