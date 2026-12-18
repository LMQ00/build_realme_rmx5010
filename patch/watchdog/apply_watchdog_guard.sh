#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# 内置看门狗规避：RMX5010 6.6.118 在 s2idle 的 device suspend/resume 窗口内
# 置位厂商 gh-watchdog 驱动自己的 hibernation 标志（wdog_dd+0x408），使
# qcom_wdt_pet_suspend 走已有的 disable_wdt 分支停用 vWDOG、resume_early
# 重新 enable vWDOG；wakeup_enable 保持原厂默认 1，不写 sysfs。
#
# Usage: apply_watchdog_guard.sh <kernel-tree>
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
[ -f "$KDIR/kernel/power/suspend.c" ] || die "缺 kernel/power/suspend.c"

echo "==> 校验 vendored 文件"
(cd "$HERE" && sha256sum -c SHA256SUMS >/dev/null) || die "SHA256SUMS 校验失败"

echo "==> 应用 gh-watchdog s2idle 守卫（不改 wakeup_enable）"
if grep -q 'qcom_gh_wdt_s2idle_guard' "$KDIR/kernel/power/suspend.c"; then
	echo "    qcom_wdt_s2idle_guard.patch 已存在，跳过"
elif patch -d "$KDIR" -p1 --dry-run --forward -s < "$HERE/qcom_wdt_s2idle_guard.patch" 2>/dev/null; then
	patch -d "$KDIR" -p1 --forward -s < "$HERE/qcom_wdt_s2idle_guard.patch"
	echo "    qcom_wdt_s2idle_guard.patch 已应用"
else
	die "qcom_wdt_s2idle_guard.patch 无法应用（源码树不匹配）"
fi

grep -q 'qcom_gh_wdt_s2idle_guard(true);' "$KDIR/kernel/power/suspend.c" || \
	die "suspend.c 缺少 s2idle 前（dpm_suspend_start 前）的守卫启用调用"
grep -q 'qcom_gh_wdt_s2idle_guard(false);' "$KDIR/kernel/power/suspend.c" || \
	die "suspend.c 缺少 s2idle 后（resume 后）的守卫恢复调用"
grep -q 'QCOM_GH_WDT_HIBERNATION_OFFSET' "$KDIR/kernel/power/suspend.c" || \
	die "suspend.c 缺少 gh-watchdog hibernation 标志偏移"
grep -q 'dev_get_drvdata(dev)' "$KDIR/kernel/power/suspend.c" || \
	die "suspend.c 没有通过 dev_get_drvdata 取 wdog_dd"
grep -q 'gh-watchdog s2idle guard:' "$KDIR/kernel/power/suspend.c" || \
	die "suspend.c 缺少运行时可见的 guard 日志标记"
if grep -q '"wakeup_enable"\|wakeup_enable_store\|/wakeup_enable' "$KDIR/kernel/power/suspend.c"; then
	die "suspend.c 不得改写 wakeup_enable"
fi
if grep -q 'WRITE_ONCE(wd\[QCOM_GH_WDT_WAKEUP_ENABLE_OFFSET\]' "$KDIR/kernel/power/suspend.c"; then
	die "suspend.c 不得写入 wakeup_enable 偏移"
fi
echo "==> 完成"
