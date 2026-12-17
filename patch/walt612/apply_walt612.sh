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

WALT_NO_EXT=${WALT_ALLOW_NO_EXT:-0}
if [ "$WALT_NO_EXT" = "1" ]; then
	echo "==> WALT-only 隔离构建：不要求 sched_ext core，CONFIG_OPLUS_FEATURE_SCHED_EXT 保持关闭"
else
	[ -f "$KDIR/kernel/sched/ext.c" ] || die "缺 kernel/sched/ext.c：请先跑 apply_sched_ext.sh"
	grep -q 'task_on_scx' "$KDIR/kernel/sched/ext.h" || \
		die "kernel/sched/ext.h 里没有 task_on_scx()：sched_ext 回移未应用"
fi

# WALT 初始化变体（CI 输入 walt_init_mode，与以前一样用 WALT_INIT_ONLY=1
# 也能表达 init-only）。每个变体只改 defconfig，不改应用的源码：
#   full            完整初始化（默认，不写任何变体配置）
#   init-only       早期初始化 + 不接管调度（CONFIG_WALT_INIT_ONLY=y）
#   skip-cycle-wait 跳过分段里的 cycle counter（连同两个 driver 注册与等待）
#   compile-only    只编进 vmlinux，不注册 initcall、不跑任何初始化
#   segmented       分段开关骨架，默认全开（行为等同 full），可用
#                   WALT_SEG_DISABLE 关掉其中若干段
#   no-exports      D：compile-only 且不导出那批厂商同名符号（默认 29 个）；厂商
#                   sched-walt.ko 原样（不应用 vendor_walt_shim）
#   no-exports-hollow E：同 D，但厂商 sched-walt.ko 仍空心化
#   crc-align       F：完整初始化 + 导出保留 + 厂商 KO 空心化；导出 CRC
#                   由 CI 用 vendor_walt_crc.tsv 对齐到厂商模块
WALT_MODE=${WALT_INIT_MODE:-}
if [ -z "$WALT_MODE" ]; then
	if [ "${WALT_INIT_ONLY:-0}" = "1" ]; then
		WALT_MODE=init-only
	else
		WALT_MODE=full
	fi
fi
case "$WALT_MODE" in
	full|init-only|skip-cycle-wait|compile-only|segmented|\
	no-exports|no-exports-hollow|crc-align) ;;
	*) die "未知的 WALT_INIT_MODE=$WALT_MODE（full|init-only|skip-cycle-wait|compile-only|segmented|no-exports|no-exports-hollow|crc-align）" ;;
esac

# 导出/厂商 KO 维度（与初始化变体正交，但由 walt_init_mode 选择）：
#   no-exports        D：不导出、厂商 KO 原样
#   no-exports-hollow E：不导出、厂商 KO 空心化
#   crc-align         F：导出保留、CRC 对齐、厂商 KO 空心化
WALT_NO_EXPORTS=0
WALT_CRC_ALIGN=0
WALT_VENDOR_HOLLOW=1
case "$WALT_MODE" in
	no-exports)
		WALT_NO_EXPORTS=1
		WALT_VENDOR_HOLLOW=0
		;;
	no-exports-hollow)
		WALT_NO_EXPORTS=1
		;;
	crc-align)
		WALT_CRC_ALIGN=1
		;;
esac

# 分段名 → CONFIG 名。默认全开；segmented 变体可用 WALT_SEG_DISABLE
# （逗号/空格分隔）关掉若干段，skip-cycle-wait 等价于只关 cycle-counter。
WALT_SEGMENTS="init-clusters update-topology config cycle-counter sysctl-debugfs"
seg_config() {
	case "$1" in
		init-clusters)   echo CONFIG_WALT_SEG_INIT_CLUSTERS ;;
		update-topology) echo CONFIG_WALT_SEG_UPDATE_TOPOLOGY ;;
		config)          echo CONFIG_WALT_SEG_CONFIG ;;
		cycle-counter)   echo CONFIG_WALT_SEG_CYCLE_COUNTER ;;
		sysctl-debugfs)  echo CONFIG_WALT_SEG_SYSCTL_DEBUGFS ;;
		*) return 1 ;;
	esac
}

WALT_SEG_OFF=""
if [ "$WALT_MODE" = "skip-cycle-wait" ]; then
	WALT_SEG_OFF="cycle-counter"
elif [ "$WALT_MODE" = "segmented" ] && [ -n "${WALT_SEG_DISABLE:-}" ]; then
	WALT_SEG_OFF=$(printf '%s' "$WALT_SEG_DISABLE" | tr ', ' '\n\n' | sed '/^$/d')
	for seg in $WALT_SEG_OFF; do
		seg_config "$seg" >/dev/null || \
			die "未知的 WALT_SEG_DISABLE 段名：$seg（可选：$WALT_SEGMENTS）"
	done
fi
[ -z "$WALT_SEG_OFF" ] || echo "    WALT 分段关闭：$(echo $WALT_SEG_OFF)"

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

if [ "$WALT_VENDOR_HOLLOW" = "1" ]; then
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
else
	# 变体 D：厂商 sched-walt.ko 保持 stock 行为（仍导出、仍跑 init）。
	# 这样 vmlinux 与厂商模块的导出集互不冲突：in-tree 代码只在 .text 里，
	# 消费 WALT 符号的 vendor KO 绑定回厂商模块。
	echo "==> 变体 D：不应用厂商 sched_walt 空心化补丁（厂商模块保持 stock）"
	if grep -q 'vendor copy loaded without init' "$KDIR/kernel/module/main.c"; then
		patch -d "$KDIR" -p1 -R --dry-run --forward -s < "$HERE/vendor_walt_shim.patch" || \
			die "厂商 shim 存在但反向应用失败（源码树不匹配）"
		patch -d "$KDIR" -p1 -R --forward -s < "$HERE/vendor_walt_shim.patch"
		echo "    - 已移除 vendor_walt_shim.patch"
	else
		echo "    厂商 main.c 未空心化，保持原样"
	fi
fi

echo "==> 打开内核配置"
DEFCONFIG="$KDIR/arch/arm64/configs/gki_defconfig"
if [ -f "$DEFCONFIG" ]; then
	if [ "$WALT_NO_EXT" = "1" ]; then
		# WALT-only 对照：不打开 OPLUS_FEATURE_SCHED_EXT，避免 WALT 源码引用
		# 未应用的 task_on_scx()/scx_enabled()；清理可能残留的 =y。
		sed -i '/^CONFIG_OPLUS_FEATURE_SCHED_EXT=y$/d' "$DEFCONFIG"
		for cfg in CONFIG_SCHED_WALT=y; do
			if ! grep -qx "$cfg" "$DEFCONFIG"; then
				printf '%s\n' "$cfg" >> "$DEFCONFIG"
				echo "    + $cfg"
			fi
		done
	else
		for cfg in CONFIG_SCHED_WALT=y CONFIG_OPLUS_FEATURE_SCHED_EXT=y; do
			if ! grep -qx "$cfg" "$DEFCONFIG"; then
				printf '%s\n' "$cfg" >> "$DEFCONFIG"
				echo "    + $cfg"
			fi
		done
	fi
	if grep -qx '# CONFIG_SCHED_WALT is not set' "$DEFCONFIG"; then
		sed -i '/^# CONFIG_SCHED_WALT is not set$/d' "$DEFCONFIG"
		echo "    - # CONFIG_SCHED_WALT is not set"
	fi
	# 先清掉所有变体开关（含 "is not set" 行），保证同一份 defconfig 可以
	# 反复应用不同变体而不残留上一次的选择。
	for cfg in CONFIG_WALT_INIT_ONLY CONFIG_WALT_COMPILE_ONLY \
		   CONFIG_WALT_NO_EXPORTS CONFIG_WALT_CRC_ALIGN; do
		sed -i "/^$cfg=y\$/d; /^# $cfg is not set\$/d" "$DEFCONFIG"
	done
	for seg in $WALT_SEGMENTS; do
		cfg=$(seg_config "$seg")
		sed -i "/^$cfg=y\$/d; /^# $cfg is not set\$/d" "$DEFCONFIG"
	done
	# 分段开关显式落进 defconfig：默认全开（full/init-only/compile-only 与
	# 既有行为一致），segmented 再按 WALT_SEG_DISABLE 关掉指定段。
	for seg in $WALT_SEGMENTS; do
		cfg=$(seg_config "$seg")
		off=0
		for seg_off in $WALT_SEG_OFF; do
			[ "$seg_off" = "$seg" ] && off=1
		done
		if [ "$off" = "1" ]; then
			printf '# %s is not set\n' "$cfg" >> "$DEFCONFIG"
			echo "    - # $cfg is not set"
		else
			printf '%s=y\n' "$cfg" >> "$DEFCONFIG"
			echo "    + $cfg=y"
		fi
	done
	# 各初始化变体（在这个 defconfig 上互斥）：
	if [ "$WALT_MODE" = "init-only" ]; then
		printf '%s\n' 'CONFIG_WALT_INIT_ONLY=y' >> "$DEFCONFIG"
		echo "    + CONFIG_WALT_INIT_ONLY=y（对照变体：只做早期初始化、不接管调度）"
	elif [ "$WALT_MODE" = "compile-only" ]; then
		printf '%s\n' 'CONFIG_WALT_COMPILE_ONLY=y' >> "$DEFCONFIG"
		echo "    + CONFIG_WALT_COMPILE_ONLY=y（只编进 vmlinux：不注册 initcall、不跑任何初始化）"
	elif [ "$WALT_MODE" = "no-exports" ] || [ "$WALT_MODE" = "no-exports-hollow" ]; then
		printf '%s\n' 'CONFIG_WALT_COMPILE_ONLY=y' 'CONFIG_WALT_NO_EXPORTS=y' >> "$DEFCONFIG"
		echo "    + CONFIG_WALT_COMPILE_ONLY=y（不注册 initcall、不跑任何初始化）"
		echo "    + CONFIG_WALT_NO_EXPORTS=y（厂商同名导出不进 __ksymtab/__kcrctab，默认 29 个）"
	else
		echo "    WALT 初始化：完整（早期初始化 + 注册调度 hook/governor）"
	fi
	if [ "$WALT_CRC_ALIGN" = "1" ]; then
		printf '%s\n' 'CONFIG_WALT_CRC_ALIGN=y' >> "$DEFCONFIG"
		echo "    + CONFIG_WALT_CRC_ALIGN=y（导出保留；CI 在链接后按厂商 sched-walt.ko 的 CRC 改写 __kcrctab）"
	fi
	# 观测包（CI: enable_panic_capture=true）：把 oops/lockup/hung task 都转成
	# panic，并让 panic 后 10s 自动重启，这样原本“纯死卡”的失败也能落 pstore
	# （console-ramoops-0；本机 DT 没有 ramoops record-size，不会有
	# dmesg-ramoops-*），重启后还能回到可 adb 状态。默认（0/未设置）保持
	# gki_defconfig 原样（PANIC_TIMEOUT=-1、bootparam panic 关闭）。
	if [ "${PANIC_CAPTURE:-0}" = "1" ]; then
		if grep -qx '# CONFIG_PANIC_ON_OOPS is not set' "$DEFCONFIG"; then
			sed -i 's|^# CONFIG_PANIC_ON_OOPS is not set$|CONFIG_PANIC_ON_OOPS=y|' "$DEFCONFIG"
		elif ! grep -qx 'CONFIG_PANIC_ON_OOPS=y' "$DEFCONFIG"; then
			printf '%s\n' 'CONFIG_PANIC_ON_OOPS=y' >> "$DEFCONFIG"
		fi
		if grep -q '^CONFIG_PANIC_TIMEOUT=' "$DEFCONFIG"; then
			sed -i 's|^CONFIG_PANIC_TIMEOUT=.*$|CONFIG_PANIC_TIMEOUT=10|' "$DEFCONFIG"
		else
			printf '%s\n' 'CONFIG_PANIC_TIMEOUT=10' >> "$DEFCONFIG"
		fi
		for cfg in CONFIG_BOOTPARAM_SOFTLOCKUP_PANIC CONFIG_BOOTPARAM_HUNG_TASK_PANIC; do
			if grep -qx "# $cfg is not set" "$DEFCONFIG"; then
				sed -i "s|^# $cfg is not set$|$cfg=y|" "$DEFCONFIG"
			elif ! grep -qx "$cfg=y" "$DEFCONFIG"; then
				printf '%s\n' "$cfg=y" >> "$DEFCONFIG"
			fi
		done
		echo "    + 观测包：PANIC_ON_OOPS=y PANIC_TIMEOUT=10 BOOTPARAM_SOFTLOCKUP_PANIC=y BOOTPARAM_HUNG_TASK_PANIC=y"
	else
		if grep -qx 'CONFIG_PANIC_TIMEOUT=10' "$DEFCONFIG"; then
			sed -i 's|^CONFIG_PANIC_TIMEOUT=10$|CONFIG_PANIC_TIMEOUT=-1|' "$DEFCONFIG"
		fi
		for cfg in CONFIG_BOOTPARAM_SOFTLOCKUP_PANIC CONFIG_BOOTPARAM_HUNG_TASK_PANIC; do
			if grep -qx "$cfg=y" "$DEFCONFIG"; then
				sed -i "s|^$cfg=y$|# $cfg is not set|" "$DEFCONFIG"
			fi
		done
		echo "    观测包：关闭（保持 gki_defconfig 的 PANIC_TIMEOUT=-1）"
	fi
else
	echo "    警告: 缺少 $DEFCONFIG，跳过 defconfig（CI 全量源码树中会写入）"
fi

echo "==> 完成"
echo "    内核内 WALT: kernel/sched/walt（CONFIG_SCHED_WALT=y，task_on_scx 过滤已开）"
case "$WALT_MODE" in
	init-only)
		echo "    WALT 初始化: 对照变体 CONFIG_WALT_INIT_ONLY=y（只做早期初始化、不接管调度）" ;;
	skip-cycle-wait)
		echo "    WALT 初始化: 跳过 cycle counter 段（两个 driver 不注册、不等完成量）" ;;
	compile-only)
		echo "    WALT 初始化: 只编进 vmlinux（CONFIG_WALT_COMPILE_ONLY=y，不注册 initcall）" ;;
	no-exports|no-exports-hollow)
		echo "    WALT 初始化: 只编进 vmlinux（CONFIG_WALT_COMPILE_ONLY=y，不注册 initcall）"
		echo "    WALT 导出: 关闭（CONFIG_WALT_NO_EXPORTS=y，厂商同名导出不进 __ksymtab，默认 29 个）" ;;
	crc-align)
		echo "    WALT 初始化: 完整（built-in 用 late_initcall_sync 注册 hook，walt_init 由 topology hook 调度）"
		echo "    WALT 导出: 保留，CI 链接后按厂商 sched-walt.ko 的 CRC 改写 __kcrctab（CONFIG_WALT_CRC_ALIGN=y）" ;;
	segmented)
		echo "    WALT 初始化: 分段开关骨架（默认全开，关闭：$(echo ${WALT_SEG_OFF:-无})）" ;;
	*)
		echo "    WALT 初始化: 完整（built-in 用 late_initcall_sync 注册 hook，walt_init 由 topology hook 调度）" ;;
esac
if [ "${PANIC_CAPTURE:-0}" = "1" ]; then
	echo "    观测包: CONFIG_PANIC_ON_OOPS=y / PANIC_TIMEOUT=10 / BOOTPARAM_SOFTLOCKUP_PANIC=y / BOOTPARAM_HUNG_TASK_PANIC=y"
else
	echo "    观测包: 关闭（默认行为不变）"
fi
if [ "$WALT_VENDOR_HOLLOW" = "1" ]; then
	echo "    厂商 sched_walt.ko: insmod 成功但 init/导出被清空（libmodprobe 硬依赖不断）"
else
	echo "    厂商 sched_walt.ko: 保持 stock（insmod 后仍注册 init 与导出，不空心化）"
fi
echo "    构建: make ARCH=arm64 LLVM=1 O=out gki_defconfig && make ... Image"
