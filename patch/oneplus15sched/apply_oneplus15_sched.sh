#!/bin/bash
# Backport the OnePlus 15 hmbird_II scheduling-side control plane
# (hmbird_CameraScene, critical task monitor and the HEAVY/TOP_TASK/CAMERA
# boost triggers of hmbird_II_freqgov) into the 6.6.118 in-tree hmbird.
#
# Usage: apply_oneplus15_sched.sh <kernel source dir>
#
# Dependencies: apply_ace6_hmbird.sh first, then apply_oneplus15_hmbird.sh.
set -euo pipefail

COMMON="${1:-}"
if [ -z "$COMMON" ]; then
	echo "用法: apply_oneplus15_sched.sh <内核源码目录>" >&2
	exit 1
fi
HERE="$(cd "$(dirname "$0")" && pwd)"

fail() {
	echo "::error::$*" >&2
	exit 1
}

[ -d "$COMMON/kernel/sched/hmbird" ] || fail "$COMMON 没有 kernel/sched/hmbird/"
[ -f "$COMMON/kernel/sched/hmbird/hmbird.c" ] || fail "$COMMON 缺少 hmbird.c"
[ -f "$COMMON/kernel/sched/hmbird/hmbird_freqgov.c" ] || fail "$COMMON 缺少 hmbird_freqgov.c（先应用 patch/oneplus15）"
[ -f "$COMMON/kernel/sched/build_policy.c" ] || fail "$COMMON 缺少 build_policy.c"

V="$(awk -F= '/^VERSION[ \t]*=/{gsub(/[ \t]/,"",$2);print $2}' "$COMMON/Makefile")"
P="$(awk -F= '/^PATCHLEVEL[ \t]*=/{gsub(/[ \t]/,"",$2);print $2}' "$COMMON/Makefile")"
S="$(awk -F= '/^SUBLEVEL[ \t]*=/{gsub(/[ \t]/,"",$2);print $2}' "$COMMON/Makefile")"
[ "$V.$P.$S" = "6.6.118" ] || fail "期望 6.6.118，实际 $V.$P.$S"

(cd "$HERE" && sha256sum -c SHA256SUMS >/dev/null) || fail "vendored 调度侧文件哈希不匹配"

echo "== [1/4] 安装 hmbird_CameraScene / critical task monitor / boost =="
for f in hmbird_camera.c hmbird_camera.h \
	 hmbird_critmon.c hmbird_critmon.h \
	 hmbird_boost.c hmbird_boost.h; do
	install -m 0644 "$HERE/$f" "$COMMON/kernel/sched/hmbird/$f"
	echo "  + kernel/sched/hmbird/$f"
done

echo "== [2/4] build_policy.c：编入调度侧文件 =="
python3 - "$COMMON/kernel/sched/build_policy.c" <<'PY'
import sys

p = sys.argv[1]
s = open(p, encoding="utf-8").read()
needle = '#include "hmbird/hmbird_freqgov.c"\n'
incs = ('#include "hmbird/hmbird_camera.c"\n'
        '#include "hmbird/hmbird_critmon.c"\n'
        '#include "hmbird/hmbird_boost.c"\n')

if '#include "hmbird/hmbird_boost.c"\n' in s:
    print("  - 已编入调度侧文件，跳过")
elif needle not in s:
    sys.exit("build_policy.c 找不到 hmbird/hmbird_freqgov.c 的 include")
else:
    s = s.replace(needle, needle + incs, 1)
    open(p, "w", encoding="utf-8").write(s)
    print("  + build_policy.c 已加入 camera/critmon/boost")
PY

echo "== [3/4] hmbird.c：唤醒计数入口 =="
python3 - "$COMMON/kernel/sched/hmbird/hmbird.c" <<'PY'
import sys

p = sys.argv[1]
s = open(p, encoding="utf-8").read()

inc_needle = '#include <linux/sched/hmbird_proc_val.h>\n'
inc = '#include "hmbird_critmon.h"\n'
if inc in s:
    print("  - 已包含 hmbird_critmon.h，跳过")
elif inc_needle not in s:
    sys.exit("hmbird.c 找不到 hmbird_proc_val.h 的 include")
else:
    s = s.replace(inc_needle, inc_needle + inc, 1)
    print("  + hmbird.c 已包含 hmbird_critmon.h")

old = """static void enqueue_task_hmbird(struct rq *rq, struct task_struct *p, int enq_flags)
{
\tint sticky_cpu = get_hmbird_ts(p)->sticky_cpu;

\tenq_flags |= get_hmbird_rq(rq)->extra_enq_flags;
"""
new = """static void enqueue_task_hmbird(struct rq *rq, struct task_struct *p, int enq_flags)
{
\tint sticky_cpu = get_hmbird_ts(p)->sticky_cpu;

\tenq_flags |= get_hmbird_rq(rq)->extra_enq_flags;

\tif (enq_flags & ENQUEUE_WAKEUP)
\t\thmbird_critmon_note_wakeup(p);
"""
if "hmbird_critmon_note_wakeup(p);" in s:
    print("  - 唤醒计数入口已存在，跳过")
elif old not in s:
    sys.exit("hmbird.c 找不到 enqueue_task_hmbird 的预期片段")
else:
    s = s.replace(old, new, 1)
    print("  + enqueue_task_hmbird 唤醒时调用 hmbird_critmon_note_wakeup")

open(p, "w", encoding="utf-8").write(s)
PY

echo "== [4/4] hmbird_freqgov.c：接入 boost 触发 =="
python3 - "$COMMON/kernel/sched/hmbird/hmbird_freqgov.c" <<'PY'
import sys

p = sys.argv[1]
s = open(p, encoding="utf-8").read()

inc_needle = '#include "hmbird_freqgov.h"\n'
inc = '#include "hmbird_boost.h"\n'
if inc in s:
    print("  - 已包含 hmbird_boost.h，跳过")
elif inc_needle not in s:
    sys.exit("hmbird_freqgov.c 找不到 hmbird_freqgov.h 的 include")
else:
    s = s.replace(inc_needle, inc_needle + inc, 1)
    print("  + hmbird_freqgov.c 已包含 hmbird_boost.h")

old = """\tperf = hmbird_gov_cluster_perf(policy);
\thmbird_gov_update_cpufreq(policy, perf);
}"""
new = """\tperf = hmbird_gov_cluster_perf(policy);
\thmbird_boost_apply(policy, &perf);
\thmbird_gov_update_cpufreq(policy, perf);
}"""
if "hmbird_boost_apply(policy, &perf);" in s:
    print("  - 已接入 boost 触发，跳过")
elif old not in s:
    sys.exit("hmbird_freqgov.c 找不到 hmbirdgov_update_freq 的预期片段")
else:
    s = s.replace(old, new, 1)
    print("  + hmbirdgov_update_freq 窗口翻转时应用 boost")

open(p, "w", encoding="utf-8").write(s)
PY

echo "== 自检 =="
grep -q 'hmbird/hmbird_boost.c' "$COMMON/kernel/sched/build_policy.c" || fail "build_policy.c 未编入 boost"
grep -q 'hmbird_critmon_note_wakeup(p);' "$COMMON/kernel/sched/hmbird/hmbird.c" || fail "hmbird.c 未接入唤醒计数"
grep -q 'hmbird_boost_apply(policy, &perf);' "$COMMON/kernel/sched/hmbird/hmbird_freqgov.c" || fail "调速器未接入 boost 触发"
grep -q 'register_sysctl("hmbird_Camera"' "$COMMON/kernel/sched/hmbird/hmbird_camera.c" || fail "camera sysctl 未注册"
grep -q 'register_sysctl("hmbird_II"' "$COMMON/kernel/sched/hmbird/hmbird_critmon.c" || fail "critical task sysctl 未注册"
echo "OnePlus 15 hmbird_II 调度侧（CameraScene / critical task monitor / boost）已接入"
