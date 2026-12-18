#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# 内置看门狗规避：在 RMX5010 6.6.118 内核的 s2idle 入口前后，
# 重新武装/恢复厂商 gh-watchdog 的 pet 定时器与 kthread，
# 让默认 wakeup_enable=1 时 vWDOG 在长 s2idle 期间仍被 pet，
# 避免 QCOM Apps Watchdog ~20s bark -> panic。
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
	die "suspend.c 缺少 s2idle 前的守卫调用"
grep -q 'qcom_gh_wdt_s2idle_guard(false);' "$KDIR/kernel/power/suspend.c" || \
	die "suspend.c 缺少 s2idle 后的守卫调用"
if grep -q '"wakeup_enable"\|wakeup_enable_store\|/wakeup_enable' "$KDIR/kernel/power/suspend.c"; then
	die "suspend.c 不得改写 wakeup_enable"
fi
echo "==> 完成"
