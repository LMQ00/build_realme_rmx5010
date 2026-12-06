#!/bin/bash
# Port the OnePlus 15 hmbird_II frequency governor into the 6.6.118
# in-tree hmbird implementation installed by apply_ace6_hmbird.sh.
#
# Usage: apply_oneplus15_hmbird.sh <kernel source dir>
#
# The OnePlus 15 scheduler itself is a 6.12 out-of-tree module plus a
# userspace BPF program.  The governor below is the source-available part
# that can be backported to the 6.6 hmbird window/WALT accounting; it
# replaces the stock module's "scx" cpufreq governor.
set -euo pipefail

COMMON="${1:-}"
if [ -z "$COMMON" ]; then
	echo "用法: apply_oneplus15_hmbird.sh <内核源码目录>" >&2
	exit 1
fi
HERE="$(cd "$(dirname "$0")" && pwd)"

fail() {
	echo "::error::$*" >&2
	exit 1
}

[ -d "$COMMON/kernel/sched/hmbird" ] || fail "$COMMON 没有 kernel/sched/hmbird/"
[ -f "$COMMON/kernel/sched/hmbird/hmbird.c" ] || fail "$COMMON 缺少 hmbird.c"
[ -f "$COMMON/kernel/sched/build_policy.c" ] || fail "$COMMON 缺少 build_policy.c"

V="$(awk -F= '/^VERSION[ \t]*=/{gsub(/[ \t]/,"",$2);print $2}' "$COMMON/Makefile")"
P="$(awk -F= '/^PATCHLEVEL[ \t]*=/{gsub(/[ \t]/,"",$2);print $2}' "$COMMON/Makefile")"
S="$(awk -F= '/^SUBLEVEL[ \t]*=/{gsub(/[ \t]/,"",$2);print $2}' "$COMMON/Makefile")"
[ "$V.$P.$S" = "6.6.118" ] || fail "期望 6.6.118，实际 $V.$P.$S"

(cd "$HERE" && sha256sum -c SHA256SUMS >/dev/null) || fail "vendored 调速器文件哈希不匹配"

echo "== [1/5] 安装 OnePlus 15 hmbird 频率调速器 =="
install -m 0644 "$HERE/hmbird_freqgov.c" "$COMMON/kernel/sched/hmbird/hmbird_freqgov.c"
install -m 0644 "$HERE/hmbird_freqgov.h" "$COMMON/kernel/sched/hmbird/hmbird_freqgov.h"
echo "  + kernel/sched/hmbird/hmbird_freqgov.c"
echo "  + kernel/sched/hmbird/hmbird_freqgov.h"

echo "== [2/5] build_policy.c：编入调速器 =="
python3 - "$COMMON/kernel/sched/build_policy.c" <<'PY'
import sys

p = sys.argv[1]
s = open(p, encoding="utf-8").read()
needle = '#include "hmbird/hmbird.c"\n'
inc = '#include "hmbird/hmbird_freqgov.c"\n'
if inc in s:
    print("  - 已包含 hmbird_freqgov.c，跳过")
elif needle not in s:
    sys.exit("build_policy.c 找不到 hmbird/hmbird.c 的 include")
else:
    s = s.replace(needle, needle + inc, 1)
    open(p, "w", encoding="utf-8").write(s)
    print("  + build_policy.c 已加入 hmbird_freqgov.c")
PY

echo "== [3/5] hmbird_sched_proc.c：启用/关闭调速器选路 =="
python3 - "$COMMON/kernel/sched/hmbird/hmbird_sched_proc.c" <<'PY'
import sys

p = sys.argv[1]
s = open(p, encoding="utf-8").read()
changed = False

if '#include "hmbird_freqgov.h"' not in s:
    needle = '#include "slim.h"\n'
    if needle not in s:
        sys.exit("hmbird_sched_proc.c 找不到 #include \"slim.h\"")
    s = s.replace(needle, needle + '#include "hmbird_freqgov.h"\n', 1)
    changed = True
    print("  + 已包含 hmbird_freqgov.h")
else:
    print("  - 已包含 hmbird_freqgov.h，跳过")

old_enable = """\tWRITE_ONCE(sw_type, HMBIRD_SWITCH_PROC);
\tif (hmbird_ctrl(*pval))
\t\treturn -EFAULT;

\treturn count;
}"""
new_enable = """\tWRITE_ONCE(sw_type, HMBIRD_SWITCH_PROC);
\tif (hmbird_ctrl(*pval))
\t\treturn -EFAULT;

\tif (*pval)
\t\thmbird_freqgov_select();
\telse
\t\thmbird_freqgov_restore();

\treturn count;
}"""
if "hmbird_freqgov_select();" not in s:
    if old_enable not in s:
        sys.exit("hmbird_sched_proc.c 找不到 scx_enable_proc_write 的预期片段")
    s = s.replace(old_enable, new_enable, 1)
    changed = True
    print("  + scx_enable 写 1/0 时切换/恢复调速器")
else:
    print("  - scx_enable 已接入调速器，跳过")

if "scx_gov_ctrl_write" not in s:
    anchor = "/* scx_enable ops begin */\n"
    handler = """/* scx_gov_ctrl ops begin */
static ssize_t scx_gov_ctrl_write(struct file *file, const char __user *buf,
\t\t\t\t\tsize_t count, loff_t *ppos)
{
\tint *pval = (int *)pde_data(file_inode(file));

\tif (set_proc_buf_val(file, buf, count, pval))
\t\treturn -EFAULT;

\tif (*pval)
\t\thmbird_freqgov_select();
\telse
\t\thmbird_freqgov_restore();

\treturn count;
}
HMBIRD_PROC_OPS(scx_gov_ctrl, hmbird_common_open, scx_gov_ctrl_write);
/* scx_gov_ctrl ops end */

"""
    if anchor not in s:
        sys.exit("hmbird_sched_proc.c 找不到 scx_enable ops 锚点")
    s = s.replace(anchor, handler + anchor, 1)
    old_create = """\tHMBIRD_CREATE_PROC_ENTRY_DATA("scx_gov_ctrl", HMBIRD_PROC_PERMISSION,
\t\t\t\t\tfreq_gov_dir,
\t\t\t\t\t&hmbird_common_proc_ops,
\t\t\t\t\t&scx_gov_ctrl);"""
    new_create = """\tHMBIRD_CREATE_PROC_ENTRY_DATA("scx_gov_ctrl", HMBIRD_PROC_PERMISSION,
\t\t\t\t\tfreq_gov_dir,
\t\t\t\t\t&scx_gov_ctrl_proc_ops,
\t\t\t\t\t&scx_gov_ctrl);"""
    if old_create not in s:
        sys.exit("hmbird_sched_proc.c 找不到 scx_gov_ctrl 创建片段")
    s = s.replace(old_create, new_create, 1)
    changed = True
    print("  + scx_gov_ctrl 改为切换/恢复调速器")
else:
    print("  - scx_gov_ctrl 已接入调速器，跳过")

if changed:
    open(p, "w", encoding="utf-8").write(s)
PY

echo "== [4/5] hmbird.c / hmbird_util_track.c：窗口翻转逐 CPU 更新频率 =="
python3 - "$COMMON/kernel/sched/hmbird/hmbird.c" <<'PY2'
import sys

p = sys.argv[1]
s = open(p, encoding="utf-8").read()
old = "inline u64 get_hmbird_cpu_util(int cpu)"
new = "static inline u64 get_hmbird_cpu_util(int cpu)"
if new in s:
    print("  - get_hmbird_cpu_util 已是 static inline，跳过")
elif old not in s:
    sys.exit("hmbird.c 找不到 get_hmbird_cpu_util 定义")
else:
    s = s.replace(old, new, 1)
    print("  + get_hmbird_cpu_util 改为 static inline（供调速器同 TU 调用）")

old = """\t\t\tget_hmbird_rq(rq)->srq = &per_cpu(hmbird_sched_rq_stats, cpu);
\t\t\tget_hmbird_rq(rq)->srq->sched_ravg_window_ptr = &hmbird_sched_ravg_window;"""
new = old + """
\t\t\tget_hmbird_rq(rq)->prev_runnable_sum_fixed =
\t\t\t\t&get_hmbird_rq(rq)->srq->prev_runnable_sum;
\t\t\tget_hmbird_rq(rq)->prev_window_size =
\t\t\t\t&get_hmbird_rq(rq)->srq->prev_window_size;"""
if "get_hmbird_rq(rq)->prev_runnable_sum_fixed =" in s:
    print("  - hmbird_rq util 指针已初始化，跳过")
elif old not in s:
    sys.exit("hmbird.c 找不到 hmbird_rq 初始化片段")
else:
    s = s.replace(old, new, 1)
    print("  + hmbird_rq 初始化 prev_runnable_sum_fixed / prev_window_size")

old = """\tu32 prev_window_size = *(u32 *)(get_hmbird_rq(rq)->prev_window_size);

\tdo_div(prev_runnable_sum_fixed, prev_window_size >> SCHED_CAPACITY_SHIFT);"""
new = """\tu32 prev_window_size = *(u32 *)(get_hmbird_rq(rq)->prev_window_size);

\tif (!prev_window_size)
\t\treturn 0;

\tdo_div(prev_runnable_sum_fixed, prev_window_size >> SCHED_CAPACITY_SHIFT);"""
if "if (!prev_window_size)" in s:
    print("  - get_hmbird_cpu_util 已有 0 窗口保护，跳过")
elif old not in s:
    sys.exit("hmbird.c 找不到 get_hmbird_cpu_util 的窗口计算片段")
else:
    s = s.replace(old, new, 1)
    print("  + get_hmbird_cpu_util 增加 prev_window_size==0 保护")

open(p, "w", encoding="utf-8").write(s)
PY2

python3 - "$COMMON/kernel/sched/hmbird/hmbird_util_track.c" <<'PY'
import sys

p = sys.argv[1]
s = open(p, encoding="utf-8").read()
old = "\tcpufreq_update_util(cpu_rq(0), HMBIRD_CPUFREQ_WINDOW_ROLLOVER);\n"
new = """\tfor_each_cpu(cpu, &lock_cpus)
\t\tcpufreq_update_util(cpu_rq(cpu), HMBIRD_CPUFREQ_WINDOW_ROLLOVER);
"""
if "cpufreq_update_util(cpu_rq(cpu), HMBIRD_CPUFREQ_WINDOW_ROLLOVER)" in s:
    print("  - 已是逐 CPU 更新，跳过")
elif old not in s:
    sys.exit("hmbird_util_track.c 找不到单 CPU 的 cpufreq_update_util 调用")
else:
    s = s.replace(old, new, 1)
    open(p, "w", encoding="utf-8").write(s)
    print("  + 窗口翻转时逐 CPU 触发调速器")
PY

echo "== [5/5] 自检 =="
grep -q 'hmbird/hmbird_freqgov.c' "$COMMON/kernel/sched/build_policy.c" || fail "build_policy.c 未编入调速器"
grep -q 'hmbird_freqgov_select' "$COMMON/kernel/sched/hmbird/hmbird_sched_proc.c" || fail "scx_enable 未接入调速器"
grep -q 'scx_gov_ctrl_write' "$COMMON/kernel/sched/hmbird/hmbird_sched_proc.c" || fail "scx_gov_ctrl 未接入调速器"
grep -q 'cpufreq_update_util(cpu_rq(cpu)' "$COMMON/kernel/sched/hmbird/hmbird_util_track.c" || fail "窗口翻转未逐 CPU 更新"
grep -q 'cpufreq_scx_gov' "$COMMON/kernel/sched/hmbird/hmbird_freqgov.c" || fail "调速器未注册"
grep -q 'hmbird_II_freqgov' "$COMMON/kernel/sched/hmbird/hmbird_freqgov.c" || fail "调速器不是 OnePlus 15 版本"
echo "OnePlus 15 hmbird_II 频率调速器已接入（scx governor）"
