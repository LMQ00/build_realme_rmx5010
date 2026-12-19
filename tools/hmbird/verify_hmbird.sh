#!/system/bin/sh
# hmbird / 风驰 运行期只读体检。
#
# 只执行读取：getprop、cat、ls、grep、dmesg、ps。不写 sysctl、不加载模块、
# 不启动/停止服务、不重启。设计成以 root 通过 stdin 执行，不需要先 push 到
# 手机上：
#
#   adb shell su -c 'sh -s' < tools/hmbird/verify_hmbird.sh
#
# 退出码：0 = 内核侧和用户态调度器都在位；1 = 至少一环缺失（输出会逐项说明）。

PATH=/system/bin:/system/xbin:/vendor/bin:$PATH

PASS_N=0
FAIL_N=0
WARN_N=0
STALE_BTF=0

pass() { PASS_N=$((PASS_N + 1)); echo "  [PASS] $*"; }
fail() { FAIL_N=$((FAIL_N + 1)); echo "  [FAIL] $*"; }
warn() { WARN_N=$((WARN_N + 1)); echo "  [WARN] $*"; }
info() { echo "         $*"; }

rd() { cat "$1" 2>/dev/null | tr -d '\000'; }

section() { echo; echo "== $* =="; }

section "内核"
KREL=$(uname -r)
KPROP=$(getprop ro.kernel.version)
info "uname -r: $KREL"
info "ro.kernel.version: ${KPROP:-<未设置>}"
case "$KREL" in
6.6.*) pass "内核是 6.6.x（本移植的基线）" ;;
*) warn "内核不是 6.6.x：本移植的 ABI/DTBO 前提可能不成立" ;;
esac

if grep -qw ext_sched_class /proc/kallsyms; then
	pass "内核导出 ext_sched_class（sched_ext 已编入）"
else
	fail "内核没有 ext_sched_class：当前不是 enable_hmbird_ext=true 的构建"
fi

TAINT=$(rd /proc/sys/kernel/tainted)
if [ -n "$TAINT" ] && [ "$TAINT" != "0" ]; then
	warn "tainted=$TAINT（sched_ext 路径下非 0 是预期的，原厂 KO 被强制加载）"
elif [ -n "$TAINT" ]; then
	pass "tainted=0"
else
	warn "读不到 /proc/sys/kernel/tainted（需要 root）"
fi

section "DTBO 版本声明"
DT=/proc/device-tree/soc/oplus,hmbird
if [ -d "$DT" ]; then
	VT=$(rd "$DT/version_type/type")
	CT=$(rd "$DT/config_type/type")
	info "version_type=${VT:-<空>} config_type=${CT:-<空>}"
	[ "$CT" = "HMBIRD_EXT" ] && pass "config_type=HMBIRD_EXT（内置 hmbird_II 的初始化前提）" \
		|| fail "config_type 不是 HMBIRD_EXT：hmbird_common_init() 会直接返回 -1，kfunc 不注册"
else
	fail "没有 $DT：dtbo 没刷入 HMBIRD_OGKI/HMBIRD_EXT 注入版"
fi

section "内置 hmbird_II"
if grep -qw hmbird_prepare_and_check /proc/kallsyms 2>/dev/null; then
	pass "内核含内置 hmbird_II（hmbird_prepare_and_check 在 kallsyms）"
else
	fail "内核没有内置 hmbird_II：CONFIG_OPLUS_BSP_SCHED_EXT 不是 y？"
fi
# 内置 hmbird_II 没有模块 BTF，也不会有 /sys/module/*/sections；有就说明旧 .ko
# 被加载了（内置方案下二者会抢 governor/同名 sysctl）。
if [ -e /sys/kernel/btf/oplus_bsp_sched_ext ] || [ -d /sys/module/oplus_bsp_sched_ext/sections ]; then
	fail "独立 oplus_bsp_sched_ext.ko 已加载（有模块 BTF/sections）：这是旧 =m 残留，和内置 hmbird_II 冲突"
else
	pass "hmbird_II 是内置实现（没有模块 BTF/sections）"
fi
[ -f /vendor_dlkm/lib/modules/oplus_bsp_sched_ext.ko ] && \
	info "vendor_dlkm 仍有原厂 .ko 文件；未加载则不影响内置实现"

if [ -d /proc/sys/hmbird_II ]; then
	pass "/proc/sys/hmbird_II 已建立（内置 hmbird_II 初始化成功）"
else
	fail "/proc/sys/hmbird_II 不存在"
fi
if [ -d /proc/sys/hmbird_Camera ]; then
	pass "/proc/sys/hmbird_Camera 已建立（CameraScene 控制面）"
else
	warn "没有 /proc/sys/hmbird_Camera：CameraScene 控制面缺失"
fi

MISSING_KF=""
for s in bpf_iter_bits_new bpf_cpumask_weight hb_bpf_task_prio_type \
	 hb_bpf_cfg_busy_pct_get hb_bpf_cfg_hmbird_feat_get; do
	grep -qw "$s" /proc/kallsyms 2>/dev/null || MISSING_KF="$MISSING_KF $s"
done
if [ -n "$MISSING_KF" ]; then
	fail "内核/模块缺 kfunc：$MISSING_KF"
else
	pass "核心 kfunc 与 v2 kfunc 已在 kallsyms"
fi

section "内核代际（struct_ops BTF 是否含 cgroup_init）"
LOG=/data/adb/modules/hmbird_userspace/run.log
if [ ! -r "$LOG" ]; then
	# manager 把 stdout/stderr 重定向到 run.log；KSU 模块重装/删除后文件
	# 可能已 unlink，但 manager 还持有 fd，可从 /proc/<pid>/fd/1 读回。
	MPID_RAW=$(rd /proc/oplus_hmbird/manager_pid)
	case "$MPID_RAW" in
	''|*[!0-9]*) ;;
	*) [ -r "/proc/$MPID_RAW/fd/1" ] && LOG="/proc/$MPID_RAW/fd/1" ;;
	esac
fi
if [ -r "$LOG" ]; then
	# run.log 跨重启追加：只取最后一次 "start hmbird manager" 到 EOF 的行，
	# 不能固定 tail -n 200（真机上一次启动的 verifier 日志就超过 200 行）。
	CUR=$(awk '/start hmbird manager/ {buf=""} {buf=buf $0 "\n"} END {printf "%s", buf}' "$LOG" 2>/dev/null)
	STARTS=$(grep -c 'start hmbird manager' "$LOG" 2>/dev/null)
	info "run.log 里 manager 启动 $STARTS 次；只判最后一次之后的内容"
	case "$CUR" in
	*"Cannot find member cgroup_init in kernel BTF"*)
		STALE_BTF=1
		fail "内核 BTF 的 struct sched_ext_ops 缺 cgroup_init：skeleton 仍会 -95，当前是旧 AK3"
		info "这是内核代际问题，不是用户态/SELinux；刷入修过 cgroup_init 的新 AK3 后这一行会消失"
		;;
	*"not found in kernel or module BTFs"*)
		STALE_BTF=1
		fail "kfunc 不在内核/模块 BTF：当前不是内置 hmbird_II 的 AK3（旧 =m 构建）"
		;;
	*"start hmbird manager"*)
		pass "最近一次 manager 启动没有 cgroup_init/-95 错误（内核 struct_ops BTF 已具备）"
		;;
	*)
		warn "run.log 里没有可判定的 manager 启动记录"
		;;
	esac
	# 直接 case 匹配 $CUR：run.log 一次失败的 verifier dump 可能上千行，
	# 用 `printf '%s' "$CUR" | grep` 会触发 Argument list too long。
	case "$CUR" in
	*"failed to find kernel BTF type ID of 'hmbird_feature_update'"*)
		fail "内核缺 tracepoint hmbird_feature_update：v2 插件的 tp_btf 程序无法 attach，hmbird_II -22"
		;;
	esac
	case "$CUR" in
	*"failed to find kernel BTF type ID of 'hmbird_busy_pct_update'"*)
		fail "内核缺 tracepoint hmbird_busy_pct_update：v2 插件的 tp_btf 程序无法 attach"
		;;
	esac
	case "$CUR" in
	*"reg type unsupported for arg#"*)
		warn "run.log 有 reg type unsupported（verifier 对子程序参数的警告/拒绝；看同 prog 是否 failed to load -22）"
		;;
	esac
	case "$CUR" in
	*"bpf_rcu_read_unlock is missing"*)
		fail "6.6 verifier 在子程序返回时要求先 RCU unlock（6.12 只在最外层退出检查）：skeleton 会 -22"
		;;
	esac
	case "$CUR" in
	*"unbounded memory access"*)
		fail "6.6 verifier 标量边界比 6.12 粗（R? unbounded）：v2 的 boost 表/load 表下标会被拒，skeleton -13"
		info "看 run.log 里该 prog 的失败行；hmbird_II_select_cpu 对应 top_app_boost==0 后的 umin 丢失"
		;;
	esac
else
	warn "读不到 $LOG：用户态模块没装或还没启动过，无法从日志判定内核代际"
fi

section "game_opt（厂商调频节点）"
GO_TP_MISSING=""
for s in __tracepoint_android_vh_scx_select_cpu_dfl \
	 __tracepoint_android_vh_check_preempt_curr_scx; do
	grep -qw "$s" /proc/kallsyms 2>/dev/null || GO_TP_MISSING="$GO_TP_MISSING $s"
done
if [ -n "$GO_TP_MISSING" ]; then
	fail "内核缺 game_opt tracepoint：$GO_TP_MISSING（vendor oplus_bsp_game_opt.ko 会因 Unknown symbol 拒收）"
else
	pass "game_opt 所需两个 tracepoint 已在 kallsyms"
fi
if [ -d /sys/module/oplus_bsp_game_opt ]; then
	pass "厂商 oplus_bsp_game_opt.ko 已加载"
else
	fail "厂商 oplus_bsp_game_opt.ko 未加载：/proc/game_opt 不会建立，gameopt FreqControl 会失败并 detach"
	info "看 ${MODROOT:-/data/adb/modules/hmbird_userspace}/game_opt.log 与 dmesg（Unknown symbol / disagrees about version）"
fi
if [ -d /proc/game_opt ]; then
	pass "/proc/game_opt 已建立"
else
	fail "/proc/game_opt 不存在"
fi
for f in /proc/game_opt/cpu_max_freq /proc/game_opt/cpu_min_freq; do
	if [ -e "$f" ]; then
		pass "$f 在位（$(rd "$f" 2>/dev/null | head -c 32)）"
	else
		fail "缺少 $f"
	fi
done
if [ -e /proc/game_opt/es4g/es4ga_ctrl ]; then
	pass "/proc/game_opt/es4g/es4ga_ctrl 在位（OGKI init 过门，HAL critical thread ioctl 可落）"
else
	fail "/proc/game_opt/es4g 缺失：game_opt OGKI init 没过门（rq[15] 兼容层未生效）"
fi
LEGACY_MISSING=""
for s in hmbird_II_legacy_bridge_init hmbird_II_legacy_scx_enable; do
	grep -qw "$s" /proc/kallsyms 2>/dev/null || LEGACY_MISSING="$LEGACY_MISSING $s"
done
if [ -n "$LEGACY_MISSING" ]; then
	fail "内核缺 hmbird_II legacy 兼容桥符号：$LEGACY_MISSING"
else
	pass "hmbird_II legacy 兼容桥符号在位（rq[14] ops facade + rq[15]/task entity）"
fi
HB=$(rd /proc/sys/hmbird_II/heavy_boost 2>/dev/null)
info "heavy_boost=${HB:-<空>}"
HB_TYPE=$(printf '%s' "$HB" | sed -n 's/.*type=\([0-9]*\).*/\1/p')
if [ -n "$HB_TYPE" ] && [ $((HB_TYPE & 6)) -eq 6 ]; then
	pass "heavy_boost 已开启 HEAVY|TOP_TASK boost（type=$HB_TYPE）"
else
	warn "heavy_boost 未同时打开 bit2/bit4（type=${HB_TYPE:-?}），HEAVY/TOP_TASK boost 分支会被跳过"
fi

section "调速器"
GOV=$(rd /sys/devices/system/cpu/cpufreq/policy0/scaling_governor)
AV=$(rd /sys/devices/system/cpu/cpufreq/policy0/scaling_available_governors)
info "scaling_governor=${GOV:-<空>}"
info "available=${AV:-<空>}"
case " $AV " in
*" hmbird "*) pass "hmbird governor 已注册（模块 hmbird_freqgov_init 成功）" ;;
*) fail "hmbird governor 未注册" ;;
esac
case " $AV " in
*" scx "*) fail "available governors 出现旧 scx：game_opt 的 cpufreq_scx_gov 没被阻断，会和 hmbird_II governor 抢调频" ;;
*) pass "available governors 未出现旧 scx（game_opt scx governor 已被阻断）" ;;
esac
if [ "$GOV" = "hmbird" ]; then
	pass "policy0 当前就用 hmbird governor"
else
	fail "policy0 当前是 ${GOV:-<空>}，不是 hmbird：调速器没有在工作"
fi
if [ -d /sys/devices/system/cpu/cpufreq/policy0/hmbird ]; then
	pass "policy0/hmbird sysfs 已建立（governor->init 跑过）"
	# 17.0 libhmbirdm 会读写 policyN/hmbird/soft_freq_min_ua；它随 governor
	# start 才实例化，governor 不是 hmbird 时不能据此判失败。
	UA_MISS=""
	UA_VALS=""
	for d in /sys/devices/system/cpu/cpufreq/policy*/hmbird; do
		[ -d "$d" ] || continue
		[ -e "$d/soft_freq_min_ua" ] || UA_MISS="$UA_MISS $d"
		UA_VALS="$UA_VALS ${d%/hmbird}=$(rd "$d/soft_freq_min_ua" 2>/dev/null)"
	done
	if [ -n "$UA_MISS" ]; then
		fail "policyN/hmbird 缺少 soft_freq_min_ua：$UA_MISS"
	else
		pass "policyN/hmbird/soft_freq_min_ua 已在位"
		[ -n "$UA_VALS" ] && info "soft_freq_min_ua:${UA_VALS}"
	fi
elif [ "$GOV" = "hmbird" ]; then
	fail "governor=hmbird 但 policy0/hmbird sysfs 不存在：governor 没有 start，tunables 未生效"
else
	warn "governor 不是 hmbird，policyN/hmbird 未实例化；soft_freq_min_ua 要等 governor 切到 hmbird 后再核对（不能据此判失败）"
fi

F1=$(rd /sys/devices/system/cpu/cpufreq/policy0/scaling_cur_freq)
F2=$(rd /sys/devices/system/cpu/cpufreq/policy6/scaling_cur_freq)
info "当前频率：policy0=$F1 policy6=$F2"
if [ "$GOV" = "hmbird" ]; then
	info "（hmbird 的调频只由 BPF 调度器的 hb_bpf_cpuperf_set 驱动；见下面“用户态调度器”）"
fi

MISSING_17KF=""
MISSING_17NODE=""
section "用户态调度器（oplusHmbirdBpfManager + libhmbirdm）"
if [ -x /system_ext/bin/oplusHmbirdBpfManager ]; then
	pass "manager 可执行文件在位"
else
	fail "缺少 /system_ext/bin/oplusHmbirdBpfManager"
fi
if [ -f /system_ext/etc/init/oplusHmbirdBpfManager.rc ]; then
	pass "manager 的 init rc 在位"
	KREQ=$(grep -oE 'ro\.kernel\.version=[0-9.]+' /system_ext/etc/init/oplusHmbirdBpfManager.rc | cut -d= -f2 | sort -u | tr '\n' ' ')
	[ -n "$KREQ" ] && info "rc 只在 ro.kernel.version=[$KREQ] 时 start（本机是 ${KPROP:-?}）"
else
	warn "缺少 manager 的 init rc"
fi
MODROOT=/data/adb/modules/hmbird_userspace
LIB_V1=""
LIB_V2=""
LIB_HM=""
for d in /system_ext/lib64 /vendor/lib64 /apex/vendor.oplus.hmbird/lib64 "$MODROOT/lib"; do
	[ -f "$d/libhmbird_v1.so" ] && LIB_V1="$d/libhmbird_v1.so"
	[ -f "$d/libhmbird_v2.so" ] && LIB_V2="$d/libhmbird_v2.so"
	[ -f "$d/libhmbirdm.so" ] && LIB_HM="$d/libhmbirdm.so"
done
LIB_SRC=""
if [ -n "$LIB_HM" ]; then
	# 17.0: stub + libhmbirdm（APEX 插件）；16.0 的 v1/v2 不需要。
	LIB_SRC="17.0 libhmbirdm=$LIB_HM"
	pass "17.0 插件库 libhmbirdm.so 在位（$LIB_HM）"
	for s in hb_bpf_cfg_camera_sub_scene hb_bpf_cfg_uclamp_ctrl_get \
		 hb_bpf_consume_wake_boost hb_bpf_disallow_run_rq hb_bpf_get_allow_mask \
		 hb_bpf_get_hmbird_feature_param hb_bpf_sched_prop_update_masked; do
		grep -qw "$s" /proc/kallsyms 2>/dev/null || MISSING_17KF="$MISSING_17KF $s"
	done
	if [ -n "${MISSING_17KF:-}" ]; then
		fail "17.0 kfunc 缺失：$MISSING_17KF（内核还是 16.0 的 AK3？）"
	else
		pass "17.0 的 7 个 hb_bpf_* kfunc 已在 kallsyms"
	fi
	for f in /proc/sys/hmbird_II/uclamp_ctrl \
		 /proc/sys/hmbird_Camera/camera_sub_scene \
		 /proc/sys/hmbird_Camera/kswapd0_boost \
		 /proc/oplus_hmbird/params_backup; do
		[ -e "$f" ] || MISSING_17NODE="$MISSING_17NODE $f"
	done
	if [ -n "${MISSING_17NODE:-}" ]; then
		fail "17.0 节点缺失：$MISSING_17NODE"
	else
		pass "17.0 的 4 个新节点都在位（uclamp_ctrl/camera_sub_scene/kswapd0_boost/params_backup）"
	fi
	STUB_HM="$MODROOT/bin/oplusHmbirdBpfManager"
	if [ -f "$STUB_HM" ]; then
		if grep -aq "/data/adb/hm/libhmbirdm.so" "$STUB_HM"; then
			pass "17.0 manager stub 已把插件路径改到 /data/adb/hm/libhmbirdm.so"
		else
			fail "17.0 manager stub 还是 /system_ext 固定路径：模块没按 17.0 打包"
		fi
	fi
elif [ -n "$LIB_V1" ] && [ -n "$LIB_V2" ]; then
	LIB_SRC="16.0 v1=$LIB_V1 v2=$LIB_V2"
	pass "16.0 v1/v2 插件库都在位（manager 的 DT_NEEDED 两个都要）"
else
	fail "插件库不全：17.0 libhmbirdm=${LIB_HM:-缺} 16.0 v1=${LIB_V1:-缺} v2=${LIB_V2:-缺}"
fi
if [ -x "$MODROOT/bin/oplusHmbirdBpfManager" ]; then
	pass "KSU 模块 manager 在位"
fi
if [ -d /apex/vendor.oplus.hmbird ] || [ -f /vendor/apex/vendor.oplus.hmbird.apex ]; then
	pass "vendor.oplus.hmbird APEX 在位"
fi

REG=$(rd /proc/sys/hmbird/common/hmbird_manager_register)
info "hmbird_manager_register=\"${REG:-<读不到>}\""
REG_PID=""
REG_ALIVE=0
case "$REG" in
none|"")
	fail "manager 没有注册：BPF 调度器未加载，SCX 不会启用"
	;;
*)
	case "${REG##* }" in
	''|*[!0-9]*) fail "manager 注册项格式异常：$REG" ;;
	*)
		REG_PID=${REG##* }
		CMD=$(rd "/proc/$REG_PID/cmdline" 2>/dev/null)
		case "$CMD" in
		*bin/oplusHmbirdBpfManager*)
			REG_ALIVE=1
			pass "manager 已注册且进程存活：$REG"
			;;
		*)
			fail "manager 注册项是残留：pid=$REG_PID 已不存在或不是 manager（内核注册后不会自动清）"
			;;
		esac
		;;
	esac
	;;
esac

MPID=$(rd /proc/oplus_hmbird/manager_pid)
info "/proc/oplus_hmbird/manager_pid=${MPID:-<无>}"
if [ "$REG_ALIVE" = "1" ] && [ "$MPID" = "$REG_PID" ]; then
	pass "内核 manager_pid 与存活进程一致（pid=$MPID）"
elif [ -n "$MPID" ] && [ "$MPID" != "0" ]; then
	warn "manager_pid=$MPID 与注册项不一致：可能是退出后的残留"
else
	warn "内核没有 manager pid"
fi
RUNNING=0
for c in /proc/[0-9]*/cmdline; do
	cmd=$(tr '\000' ' ' <"$c" 2>/dev/null)
	case "$cmd" in
	*oplusHmbirdBpfManager*) RUNNING=1; break ;;
	esac
done
if [ "$RUNNING" = "1" ]; then
	pass "oplusHmbirdBpfManager 进程在跑（按 cmdline 匹配，comm 只有 15 字节）"
else
	fail "oplusHmbirdBpfManager 进程不在"
fi

section "sched_ext / 场景"
SCX=$(rd /proc/sys/hmbird_II/scx_enabled)
info "scx_enabled=${SCX:-<无>}"
if [ "$SCX" = "1" ]; then
	pass "scx_enabled=1（BPF 调度器已启用）"
else
	fail "scx_enabled=${SCX:-<无>}，不是 1：hmbird_II struct_ops 没加载/没启用"
fi
HB_LOAD=$(awk '$1=="hmbird_II"{print $5}' /proc/oplus_hmbird/scene_stat 2>/dev/null | head -1)
info "hmbird_II skeleton load_ret=${HB_LOAD:-<无>}"
if [ "$HB_LOAD" = "1" ]; then
	pass "hmbird_II skeleton 已加载（load_ret=1）"
elif [ -n "$HB_LOAD" ]; then
	fail "hmbird_II skeleton 没加载（load_ret=$HB_LOAD）：看 run.log 的 verifier 拒绝"
else
	warn "读不到 /proc/oplus_hmbird/scene_stat 的 hmbird_II 状态"
fi
if [ -r /sys/kernel/debug/sched_ext/state ]; then
	pass "sched_ext debugfs：$(rd /sys/kernel/debug/sched_ext/state)"
else
	warn "读不到 /sys/kernel/debug/sched_ext/state（debugfs 没挂到 /sys/kernel/debug，无法直接看 ops 状态）"
fi
HITS=$(dmesg 2>/dev/null | grep -iE 'hmbird_II|hmbird:|sched_ext|scx_' | grep -vE 'Modules linked in|\(F+O?\)' | tail -n 12)
if [ -n "$HITS" ]; then
	info "dmesg 最近相关行："
	echo "$HITS" | sed 's/^/         /'
else
	warn "dmesg 里没有 hmbird/sched_ext 记录（环形缓冲区可能已覆盖开机日志）"
fi

SCENE=/system_ext/etc/sys_hummingbird_scene_config.xml
SCENE_ATTACHED=$(getprop persist.sys.oplus.hmbird.bpf.scene.attached)
info "persist.sys.oplus.hmbird.bpf.scene.attached=${SCENE_ATTACHED:-<无>}"
# 脚本可能通过 stdin 喂给 sh，content 会继承并吃掉剩余脚本；必须 < /dev/null。
RUS_ROWS=$(content query --uri content://com.oplus.romupdate.provider.db/update_list 	--where "filterName='sys_hummingbird_scene_config'" </dev/null 2>/dev/null | grep -c '^Row')
if [ "${RUS_ROWS:-0}" -gt 0 ]; then
	warn "RUS 有 ${RUS_ROWS} 条 sys_hummingbird_scene_config，云 XML 会覆盖本地 XML"
else
	pass "RUS 没有 sys_hummingbird_scene_config，本地 XML 是实际来源"
fi
if [ -r "$SCENE" ]; then
	pass "场景配置在位：$SCENE"
	info "场景数：$(grep -c '<scene ' "$SCENE" 2>/dev/null)，hmbird state=true 的 sched 配置数：$(grep -c '<hmbird state="true"' "$SCENE" 2>/dev/null)"
	grep -oE '<scene id="[0-9]+" description="[^"]+"' "$SCENE" 2>/dev/null | sed 's/^/         /'
	case "$SCENE_ATTACHED" in
	none|"") warn "当前没有 attached 场景：相机只有 burstcapture(90) 是 state=true；4K60(50) state=false。迅驰闪拍/连拍若仍 none，先查相机侧有没有上报 sceneId=burstcapture，不是只改 XML（空载 governor=walt 不等于部署失败）" ;;
	*) pass "当前 attached 场景：$SCENE_ATTACHED" ;;
	esac
else
	warn "没有 $SCENE"
fi
# 游戏场景不在 sys_hummingbird_scene_config.xml 里：一加15 16.0/17 与
# realme 的 my_product/etc/extension 版本都只有微信/抖音或相机场景；
# sys_game_manager_config.json 也没有 hmbird 字段。游戏只能靠 RUS 云 XML
# 或本地合并 XML（固定 id=10/20/30/40，需 packagename+activity+delay），
# 且 RUS 非空时本地 XML 会被忽略。
EXT_SCENE=/my_product/etc/extension/sys_hummingbird_scene_config.xml
if [ -r "$EXT_SCENE" ]; then
	info "my_product 扩展场景：$(grep -c '<scene ' "$EXT_SCENE" 2>/dev/null) 个，hmbird state=true 的 sched 数：$(grep -c '<hmbird state="true"' "$EXT_SCENE" 2>/dev/null)"
	grep -oE '<scene id="[0-9]+" description="[^"]+"' "$EXT_SCENE" 2>/dev/null | sed 's/^/         /'
else
	warn "没有 $EXT_SCENE：游戏 scene 无法从本地扩展加载（system_ext 只有相机 50/90）"
fi
if [ -r /proc/oplus_hmbird/manager_info ]; then
	info "manager_info 场景行：$(grep -c -E '^[0-9]{4}-' /proc/oplus_hmbird/manager_info 2>/dev/null)"
fi
if [ -r /proc/sys/hmbird_Camera/cam_thread_set_params ]; then
	pass "camera 线程参数入口（cam_thread_set_params）在位"
else
	warn "没有 /proc/sys/hmbird_Camera/cam_thread_set_params：Camera HAL 的 CamHmbird 写入会失败"
fi
info "CameraScene 控制面：$(ls /proc/sys/hmbird_Camera 2>/dev/null | tr '\n' ' ')"

section "结论"
echo "  PASS=$PASS_N FAIL=$FAIL_N WARN=$WARN_N"
if [ "$GOV" = "hmbird" ] && [ "$REG_ALIVE" = "1" ] && \
   [ "$SCX" = "1" ] && [ "$HB_LOAD" = "1" ]; then
	echo "  hmbird 调速器与 BPF 调度器都在位：风驰调度已启用，调频由 BPF 调度器驱动。"
	exit 0
fi
echo "  hmbird 未确认生效："
[ "$GOV" = "hmbird" ] || echo "  - 当前 governor 不是 hmbird；空载/无场景时这不是唯一判据，需进游戏或相机 burst 场景再验；"
case "$REG" in
none|"") echo "  - manager 未注册/未加载 BPF struct_ops，sched_ext 没启用，hmbird_enable 也不会进入 SCENE；" ;;
*) [ "$REG_ALIVE" = "1" ] || echo "  - manager 注册项是退出残留（pid 已不存在），SCX 已 detach；" ;;
esac
if [ "$HB_LOAD" = "1" ] && [ "$SCX" != "1" ]; then
	echo "  - hmbird_II skeleton 已加载（load_ret=1），但 struct_ops 还没 attach/scx_enabled=0；"
	echo "    当前 scene.attached=${SCENE_ATTACHED:-<无>}，没有游戏/多媒体场景时这属于“已挂载、未触发”，不是部署失败；"
	echo "    进游戏或相机 burstcapture 后再看 scx_enabled/governor。"
fi
[ "$SCX" = "1" ] || echo "  - scx_enabled=${SCX:-<无>} 不是 1：BPF struct_ops 未启用；"
[ "$HB_LOAD" = "1" ] || echo "  - hmbird_II skeleton load_ret=${HB_LOAD:-<无>} 不是 1：调度器 BPF 对象没加载；"
[ -n "$LIB_SRC" ] || \
	echo "  - 用户态 v1/v2 插件库不全（manager DT_NEEDED 同时要 libhmbird_v1.so 和 v2.so）；"
[ "$STALE_BTF" = "1" ] && \
	echo "  - 当前内核 BTF 缺 struct_ops cgroup_init（run.log -95）：设备还是旧 AK3，先刷 enable_hmbird_ext=true 的新 AK3；"
echo "  详见 patch/sched_ext/RUNTIME.md。"
exit 1
