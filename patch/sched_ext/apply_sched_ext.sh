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
# 不能只靠 patch --reverse 判断幂等：sched_ext_layout.patch 会移动 core patch
# 加的 task_struct/rq 字段，导致第二次 reverse dry-run 失败。用 core patch
# 独有的 sched_cancel_fork() 作为“已经应用”的标记。
if grep -q 'sched_cancel_fork(struct task_struct' "$KDIR/kernel/sched/core.c"; then
	echo "    core patch 已存在，跳过"
elif patch -d "$KDIR" -p1 --dry-run --forward -s < "$HERE/sched_ext_core.patch" 2>/dev/null; then
	patch -d "$KDIR" -p1 --forward -s < "$HERE/sched_ext_core.patch"
	echo "    core patch 已应用"
else
	die "core patch 无法应用（源码树不匹配或已被其他补丁改动）"
fi

echo "==> 适配 CONFIG_HMBIRD_SCHED=n（hmbird_II 取代 in-tree hmbird）"
if grep -q 'pre_forked __maybe_unused' "$KDIR/kernel/sched/core.c"; then
	echo "    sched_ext_hmbird_off.patch 已存在，跳过"
elif patch -d "$KDIR" -p1 --dry-run --forward -s < "$HERE/sched_ext_hmbird_off.patch" 2>/dev/null; then
	patch -d "$KDIR" -p1 --forward -s < "$HERE/sched_ext_hmbird_off.patch"
	echo "    sched_ext_hmbird_off.patch 已应用"
else
	die "sched_ext_hmbird_off.patch 无法应用（core patch 未应用或源码树不匹配）"
fi

echo "==> 把 sched_ext 字段移到 task_struct/rq 末尾"
if awk '/randomized_struct_fields_end/{seen=1} /struct sched_ext_entity/ && /scx;/{if (seen) ok=1} END{exit ok?0:1}' \
	"$KDIR/include/linux/sched.h"; then
	echo "    sched_ext_layout.patch 已存在，跳过"
elif patch -d "$KDIR" -p1 --dry-run --forward -s < "$HERE/sched_ext_layout.patch" 2>/dev/null; then
	patch -d "$KDIR" -p1 --forward -s < "$HERE/sched_ext_layout.patch"
	echo "    sched_ext_layout.patch 已应用"
else
	die "sched_ext_layout.patch 无法应用（core patch 未应用或源码树不匹配）"
fi

echo "==> 应用 vendor KO 强制加载补丁"
if grep -q 'RMX5010 sched_ext path' "$KDIR/kernel/module/version.c"; then
	echo "    vendor_ko_force_load.patch 已存在，跳过"
elif patch -d "$KDIR" -p1 --dry-run --forward -s < "$HERE/vendor_ko_force_load.patch" 2>/dev/null; then
	patch -d "$KDIR" -p1 --forward -s < "$HERE/vendor_ko_force_load.patch"
	echo "    vendor_ko_force_load.patch 已应用"
else
	die "vendor_ko_force_load.patch 无法应用（源码树不匹配）"
fi

echo "==> 回移 hmbird 调度器需要的核心 BPF kfunc"
# 一加 15 的 libhmbird_v1/v2 与 libhmbirdm 的 BPF 调度器都调用
# bpf_iter_bits_{new,next,destroy} 和 bpf_cpumask_weight；6.6.118 只回移了
# 其它 bpf_cpumask_* / bpf_iter_num_*，这两个要自己补，否则 verifier 在
# 加载 struct_ops 时就报 unknown kfunc。
if grep -q 'bpf_iter_bits_new' "$KDIR/kernel/bpf/helpers.c" && \
   grep -q 'bpf_cpumask_weight' "$KDIR/kernel/bpf/cpumask.c"; then
	echo "    bpf_core_kfuncs.patch 已存在，跳过"
elif patch -d "$KDIR" -p1 --dry-run --forward -s < "$HERE/bpf_core_kfuncs.patch" 2>/dev/null; then
	patch -d "$KDIR" -p1 --forward -s < "$HERE/bpf_core_kfuncs.patch"
	echo "    bpf_core_kfuncs.patch 已应用"
else
	die "bpf_core_kfuncs.patch 无法应用（源码树不匹配）"
fi

echo "==> 回移 17.0 的 LPM disallow vendor hook"
# 17.0 WALT 的 sched_lpm_disallowed_time() 会在返回前询问
# android_vh_scx_sched_lpm_disallowed_time(cpu, &disallow)；
# 6.6 没有这个 hook，lpm_disallow_window 就只是存数。
if grep -q 'android_vh_scx_sched_lpm_disallowed_time' "$KDIR/include/trace/hooks/sched.h" 2>/dev/null; then
	echo "    lpm_disallow_hook.patch 已存在，跳过"
elif patch -d "$KDIR" -p1 --dry-run --forward -s < "$HERE/lpm_disallow_hook.patch" 2>/dev/null; then
	patch -d "$KDIR" -p1 --forward -s < "$HERE/lpm_disallow_hook.patch"
	echo "    lpm_disallow_hook.patch 已应用"
else
	die "lpm_disallow_hook.patch 无法应用（源码树不匹配）"
fi

echo "==> 回移 game_opt 需要的 scx vendor hooks"
# 厂商 oplus_bsp_game_opt.ko 注册 android_vh_scx_select_cpu_dfl 和
# android_vh_check_preempt_curr_scx；vmlinux 缺这两个导出符号时模块拒收，
# /proc/game_opt 不建立，gameopt 的 FreqControl 随即失败并退出。
if grep -q 'android_vh_check_preempt_curr_scx' "$KDIR/include/trace/hooks/sched.h" 2>/dev/null; then
	echo "    game_opt_hooks.patch 已存在，跳过"
elif patch -d "$KDIR" -p1 --dry-run --forward -s < "$HERE/game_opt_hooks.patch" 2>/dev/null; then
	patch -d "$KDIR" -p1 --forward -s < "$HERE/game_opt_hooks.patch"
	echo "    game_opt_hooks.patch 已应用"
else
	die "game_opt_hooks.patch 无法应用（源码树不匹配）"
fi

echo "==> 阻断 game_opt 的旧 scx 调频器（保 hmbird_II hmbird governor 唯一）"
# 放行 game_opt OGKI init 后，hmbird_cpufreq_init() 会注册它自己的 "scx"
# governor。hmbird_II 已注册 "hmbird" governor，且 game_opt 的部分 hook 假设
# scx governor 持有 governor_data；任其注册会与 hmbird_II 调频控制冲突。
if grep -q 'legacy scx governor blocked' "$KDIR/drivers/cpufreq/cpufreq.c" 2>/dev/null; then
	echo "    scx_gov_conflict.patch 已存在，跳过"
elif patch -d "$KDIR" -p1 --dry-run --forward -s < "$HERE/scx_gov_conflict.patch" 2>/dev/null; then
	patch -d "$KDIR" -p1 --forward -s < "$HERE/scx_gov_conflict.patch"
	echo "    scx_gov_conflict.patch 已应用"
else
	die "scx_gov_conflict.patch 无法应用（源码树不匹配）"
fi

echo "==> 回移 6.12 的 BPF 子程序参数/RCU 退出语义"
# v2 插件的 multimedia_select_cpu 用 map_value 指针调用静态子程序
# hmbird_pick_idle_preempt_cpu_wrapper，并在 bpf_rcu_read_lock() 内返回；
# 6.6 的 verifier 分别报 "reg type unsupported for arg#0" 和
# "bpf_rcu_read_unlock is missing"，整个 skeleton -22。
if grep -q '静态子程序接收指针参数' "$KDIR/kernel/bpf/btf.c" 2>/dev/null; then
	echo "    verifier_subprog_args.patch 已存在，跳过"
elif patch -d "$KDIR" -p1 --dry-run --forward -s < "$HERE/verifier_subprog_args.patch" 2>/dev/null; then
	patch -d "$KDIR" -p1 --forward -s < "$HERE/verifier_subprog_args.patch"
	echo "    verifier_subprog_args.patch 已应用"
else
	die "verifier_subprog_args.patch 无法应用（源码树不匹配）"
fi

echo "==> 回移 6.12 的“不等于常量”标量边界"
# v2 的 hmbird_II_select_cpu 用 `if (top_app_boost == 0) return` 的
# fallthrough 做 boost 表下标；6.6 只把“相等”分支标成常量，fallthrough
# 的 umin 仍是 0，verifier 报 topapp_boost_tbl[i-1] 无界（-13）。
if grep -q 'reg_refine_neq_const' "$KDIR/kernel/bpf/verifier.c" 2>/dev/null; then
	echo "    verifier_jne_bounds.patch 已存在，跳过"
elif patch -d "$KDIR" -p1 --dry-run --forward -s < "$HERE/verifier_jne_bounds.patch" 2>/dev/null; then
	patch -d "$KDIR" -p1 --forward -s < "$HERE/verifier_jne_bounds.patch"
	echo "    verifier_jne_bounds.patch 已应用"
else
	die "verifier_jne_bounds.patch 无法应用（源码树不匹配）"
fi

echo "==> 安装 hmbird_II 源码（编进 vmlinux）"
install -d "$KDIR/drivers/oplus/sched_ext"
cp -a "$HERE/module/." "$KDIR/drivers/oplus/sched_ext/"

echo "==> 打开内核配置"
DEFCONFIG="$KDIR/arch/arm64/configs/gki_defconfig"
if [ -f "$DEFCONFIG" ]; then
	# hmbird_II 编进 vmlinux，而不是 .ko：realme 的 vendor 模块 BTF 与本内核
	# BTF 不匹配时，libbpf 加载模块 BTF 会中途失败，看不到模块里的 kfunc；
	# 编进 vmlinux 后 hb_bpf_* 直接在内核 BTF 里，manager 才能解析 extern。
	if grep -qx 'CONFIG_OPLUS_BSP_SCHED_EXT=m' "$DEFCONFIG"; then
		sed -i 's/^CONFIG_OPLUS_BSP_SCHED_EXT=m$/CONFIG_OPLUS_BSP_SCHED_EXT=y/' "$DEFCONFIG"
		echo "    CONFIG_OPLUS_BSP_SCHED_EXT=m -> y（编进 vmlinux）"
	elif grep -qx '# CONFIG_OPLUS_BSP_SCHED_EXT is not set' "$DEFCONFIG"; then
		sed -i 's/^# CONFIG_OPLUS_BSP_SCHED_EXT is not set$/CONFIG_OPLUS_BSP_SCHED_EXT=y/' "$DEFCONFIG"
		echo "    CONFIG_OPLUS_BSP_SCHED_EXT=y（替换 not set）"
	fi
	for cfg in CONFIG_SCHED_CLASS_EXT=y CONFIG_OPLUS_BSP_SCHED_EXT=y; do
		if ! grep -qx "$cfg" "$DEFCONFIG"; then
			printf '%s\n' "$cfg" >> "$DEFCONFIG"
			echo "    + $cfg"
		fi
	done

	# 原厂 vendor_boot 的 KO 按 stock 树构建，__versions 与本文不一致；
	# 打开 FORCE_LOAD 让 check_version() 的 mismatch 走 taint 而不是 -ENOEXEC。
	if grep -qx '# CONFIG_MODULE_FORCE_LOAD is not set' "$DEFCONFIG"; then
		sed -i 's/^# CONFIG_MODULE_FORCE_LOAD is not set$/CONFIG_MODULE_FORCE_LOAD=y/' "$DEFCONFIG"
		echo "    + CONFIG_MODULE_FORCE_LOAD=y（替换原 not set）"
	elif ! grep -qx 'CONFIG_MODULE_FORCE_LOAD=y' "$DEFCONFIG"; then
		printf '%s\n' 'CONFIG_MODULE_FORCE_LOAD=y' >> "$DEFCONFIG"
		echo "    + CONFIG_MODULE_FORCE_LOAD=y"
	fi

	# libhmbird_v2 的 BPF 对象带 cgroup_init/cgroup_exit/... 成员；
	# include_linux_sched_ext_ops.h 里这些字段不再受 EXT_GROUP_SCHED 保护，
	# 这样 BTF 有字段而 cgroup 运行时代码仍保持关闭（6.6 无 task_group
	# 的 scx_weight/scx_flags 字段，不能直接打开 EXT_GROUP_SCHED）。
	# 内置 hmbird_II 自己注册 hmbird 调速器；in-tree hmbird 的 late_initcall
	# 也会注册同名 governor，二者只能留一个，否则内置 init 拿到 -EEXIST。
	if grep -qx 'CONFIG_HMBIRD_SCHED=y' "$DEFCONFIG"; then
		sed -i 's/^CONFIG_HMBIRD_SCHED=y$/# CONFIG_HMBIRD_SCHED is not set/' "$DEFCONFIG"
		echo "    - CONFIG_HMBIRD_SCHED（由 hmbird_II 取代）"
	elif ! grep -qx '# CONFIG_HMBIRD_SCHED is not set' "$DEFCONFIG"; then
		printf '%s\n' '# CONFIG_HMBIRD_SCHED is not set' >> "$DEFCONFIG"
		echo "    + # CONFIG_HMBIRD_SCHED is not set"
	fi
else
	echo "    警告: 缺少 $DEFCONFIG，跳过 defconfig（CI 全量源码树中会写入）"
fi

echo "==> 完成"
echo "    构建: make ARCH=arm64 LLVM=1 O=out gki_defconfig && make ... Image"
echo "    验证: out/System.map 应含 hmbird_prepare_and_check / hb_bpf_cfg_coefficient_get"
