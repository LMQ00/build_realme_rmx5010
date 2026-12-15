#!/system/bin/sh
# hmbird 场景投喂 / 验收工具（设备侧，手动执行，不自动运行）。
#
# 用途：本 ROM 的 framework 从不向 manager 发 type=1（HMBIRD_II_ENTER），系统
# 场景表里也没有游戏场景；用这里的 binder 事务直接给 17.0 manager 喂一个
# hmbird_game 场景，确认 attach 后 hmbird 是否真的接管调频。
#
# 17.0 manager 对已 attach 的场景有 5s 客户端心跳看门狗：processSceneEnter 会排
# 一条 5s 后的 id=10 超时消息，只有 notifyInfoSync(type=9 HMBIRD_SCENE_HEARTBEAT)
# 会把它重排。feeder 的 attach 会先拉起后台 HmHeartbeat 进程持续发 type=9，再发 type=1。
#
# 安装：把 hmbird_feeder_ksu-*.zip 当 KernelSU 模块安装，然后：
#   su -c 'sh /data/adb/modules/hmbird_feeder/feeder.sh help'
#
# 只做三类写入：
#   1) feed/exit：向 manager 发一次 binder 事务（会改 manager 场景状态/调速器）；
#   2) attach：后台发 type=9 心跳，租约到期自动停发；exit 会先停心跳再发 type=2；
#   3) collect：把只读快照写到 /sdcard/Download/hmbird-verify-*（可手动删）。
# 状态文件写到 /data/adb/hmbird_feeder/（可用 HM_FEEDER_STATE 覆盖）。
# 不写 sysctl、不手改 governor、不加载模块、不重启。

set -u

MODDIR=${0%/*}
[ "$MODDIR" = "$0" ] && MODDIR=.
DEX="$MODDIR/bin/feeder.dex"
SCENE_XML="$MODDIR/scene_game.xml"
SERVICE="vendor.oplus.hardware.hummingbird.IOplusHmbirdService/default"
APP_PROCESS="${APP_PROCESS:-/system/bin/app_process}"
[ -x "$APP_PROCESS" ] || APP_PROCESS=/system/bin/app_process64
STATE_DIR="${HM_FEEDER_STATE:-/data/adb/hmbird_feeder}"
HB_STATE="$STATE_DIR/heartbeat.state"
HB_LOG="$STATE_DIR/heartbeat.log"
HB_INTERVAL_MS="${HM_HEARTBEAT_INTERVAL_MS:-1000}"

say() { echo "$*"; }
warn() { echo "[WARN] $*"; }
err() { echo "[FAIL] $*" >&2; }

need_root() {
	if [ "$(id -u 2>/dev/null)" != "0" ]; then
		err "需要 root：用 su -c 'sh $0 status' 执行"
		exit 2
	fi
}

node() {
	# 读一个节点并去掉 NUL；读不到输出 <missing>。
	if [ -r "$1" ]; then
		tr -d '\000' <"$1" 2>/dev/null || echo "<unreadable>"
	else
		echo "<missing>"
	fi
}

num_or_zero() {
	case "${1:-}" in
	''|*[!0-9]*) echo 0 ;;
	*) echo "$1" ;;
	esac
}

epoch_now() {
	date +%s 2>/dev/null || echo 0
}

run_client() {
	# app_process 的第二个参数是 classpath 父目录；默认包用 /system/bin。
	CLASSPATH="$DEX" "$APP_PROCESS" /system/bin "$@"
}

scene_attach_ret() {
	# bpf_status 占两列（如 "2 (load)"），attach_ret 是倒数第 3 列。
	awk '$1 == "hmbird_II" { print $(NF - 2) }' /proc/oplus_hmbird/scene_stat 2>/dev/null | head -n 1
}

scene_detach_ret() {
	# 倒数第 2 列是 detach_ret，最后一列是 destory_ret。
	awk '$1 == "hmbird_II" { print $(NF - 1) }' /proc/oplus_hmbird/scene_stat 2>/dev/null | head -n 1
}

scene_bpf_num() {
	awk '$1 == "hmbird_II" { print $2 }' /proc/oplus_hmbird/scene_stat 2>/dev/null | head -n 1
}

scene_bpf_status() {
	awk '$1 == "hmbird_II" { print $2 " " $3 }' /proc/oplus_hmbird/scene_stat 2>/dev/null | head -n 1
}

scene_attached() {
	if command -v getprop >/dev/null 2>&1; then
		getprop persist.sys.oplus.hmbird.bpf.scene.attached 2>/dev/null
	else
		echo "<missing>"
	fi
}

hb_field() {
	[ -r "$HB_STATE" ] || return 0
	awk -F= -v k="$1" '$1 == k { sub(/^[^=]*=/, ""); print; exit }' "$HB_STATE" 2>/dev/null
}

hb_pid() {
	hb_field pid
}

pid_alive() {
	[ -n "${1:-}" ] && [ -d "/proc/$1" ]
}

pid_is_heartbeat() {
	# 防止状态文件里的旧 pid 被系统复用后误杀别的进程。
	# 进程退出瞬间 /proc/<pid>/cmdline 的读法不能用 `tr | grep -q`：grep 命中
	# 提前退出会关掉管道读端，dying proc 上 toybox tr 会卡在写端空转，attach
	# 脚本随之挂死。这里先看 /proc/<pid>/stat 状态跳过僵尸/死亡进程，再把
	# cmdline 用 tr 整段读进变量（不经 grep -q 管道，带 1s 超时兜底），
	# 转换后匹配 HmHeartbeat。
	local p="${1:-}" stat rest state cmdline
	pid_alive "$p" || return 1
	if ! IFS= read -r stat <"/proc/$p/stat" 2>/dev/null || [ -z "$stat" ]; then
		return 1
	fi
	rest=${stat##*) }
	state=${rest%% *}
	case "$state" in
	''|Z|X|x) return 1 ;;
	esac
	if command -v timeout >/dev/null 2>&1; then
		cmdline=$(timeout 1 tr '\000' ' ' <"/proc/$p/cmdline" 2>/dev/null)
	else
		cmdline=$(tr '\000' ' ' <"/proc/$p/cmdline" 2>/dev/null)
	fi
	case "$cmdline" in
	*HmHeartbeat*) return 0 ;;
	esac
	return 1
}

hb_is_running() {
	local p r
	p=$(hb_pid)
	r=$(hb_field running)
	[ "${r:-0}" = "1" ] && pid_is_heartbeat "$p"
}

stop_heartbeat() {
	# 停后台 HmHeartbeat；返回 0 表示确实停了一个进程。
	local pid i
	pid=$(hb_pid)
	if [ -n "$pid" ] && pid_is_heartbeat "$pid"; then
		kill "$pid" 2>/dev/null
		i=0
		while pid_is_heartbeat "$pid" && [ "$i" -lt 20 ]; do
			sleep 0.1
			i=$((i + 1))
		done
		if pid_is_heartbeat "$pid"; then
			kill -9 "$pid" 2>/dev/null
		fi
		return 0
	fi
	return 1
}

kernel_hb_oneline() {
	# 内核心跳（manager_hb_stat）：manager 线程喂 /proc/oplus_hmbird/manager_hb_feed，
	# kernel 侧 timeout_sec 约 2.5s。和客户端 type=9 场景心跳是两条线。
	local f=/proc/oplus_hmbird/manager_hb_stat
	if [ -r "$f" ]; then
		printf 'timeout_sec=%s feed_count=%s timeout_count=%s state=%s\n' \
			"$(awk '$1=="timeout_sec:"{print $2; exit}' "$f" 2>/dev/null)" \
			"$(awk '$1=="feed_count:"{print $2; exit}' "$f" 2>/dev/null)" \
			"$(awk '$1=="timeout_count:"{print $2; exit}' "$f" 2>/dev/null)" \
			"$(awk '$1=="state:"{print $2; exit}' "$f" 2>/dev/null)"
	else
		echo "<missing>"
	fi
}

print_heartbeat_status() {
	local pid running state count fail last now age rem deadline interval last_status last_error reason
	if [ ! -r "$HB_STATE" ]; then
		say "state: 未运行（没有 $HB_STATE；attach 后才会启动后台心跳）"
		return
	fi
	pid=$(hb_field pid)
	running=$(hb_field running)
	count=$(num_or_zero "$(hb_field count_ok)")
	fail=$(num_or_zero "$(hb_field fail_count)")
	last=$(num_or_zero "$(hb_field last_ok_epoch)")
	deadline=$(num_or_zero "$(hb_field deadline_epoch)")
	interval=$(hb_field interval_ms)
	last_status=$(hb_field last_status)
	last_error=$(hb_field last_error)
	reason=$(hb_field reason)
	now=$(epoch_now)
	if [ "$running" = "1" ] && pid_is_heartbeat "$pid"; then
		state="running"
	elif [ "$running" = "1" ]; then
		state="stopped（pid $pid 已不在；租约到或被杀）"
	else
		state="stopped（$reason）"
	fi
	age=""
	if [ "$last" -gt 0 ] && [ "$now" -gt 0 ]; then
		age=$((now - last))
		[ "$age" -lt 0 ] && age=0
	fi
	rem=""
	if [ "$deadline" -gt 0 ] && [ "$now" -gt 0 ]; then
		rem=$((deadline - now))
		[ "$rem" -lt 0 ] && rem=0
	fi
	say "state: $state"
	say "pid: $pid"
	say "count_ok: $count   # 客户端 type=9 HMBIRD_SCENE_HEARTBEAT 成功次数"
	say "fail_count: $fail"
	if [ -n "$age" ]; then
		say "last_ok: ${age}s 前（距上次成功心跳；epoch $last）"
	else
		say "last_ok: 从未成功"
	fi
	say "last_status: ${last_status:-<none>}"
	say "last_error: ${last_error:-<none>}"
	say "lease: interval=${interval:-?}ms 剩余=${rem:-?}s"
	say "kernel_hb（manager_hb_stat；与客户端心跳是两条线）: $(kernel_hb_oneline)"
}

do_feed() {
	# notifyInfoSync(type=1, xml)；返回码：0=STATUS=0，1=业务失败，3=服务不存在。
	local xml="${1:-$SCENE_XML}"
	local out
	[ -f "$xml" ] || { err "场景 XML 不存在：$xml"; return 2; }
	[ -f "$DEX" ] || { err "缺少 $DEX（模块没装好？）"; return 2; }
	need_root
	out=$(run_client HmClient "$SERVICE" 3 1 "$xml" 2>&1)
	say "$out"
	case "$out" in
	*"found=false"*) err "manager 的 binder 服务不存在：manager 没起来，或不是 17.0 插件"; return 3 ;;
	*"TRANSACT_EX"*) err "binder transact 抛异常"; return 1 ;;
	*"TRANSACT_OK=false"*) err "binder transact 返回 false"; return 1 ;;
	esac
	case "$out" in
	*"STATUS=0"*) return 0 ;;
	*"STATUS="*) return 1 ;;
	*) err "没有拿到 STATUS（app_process 失败？）"; return 1 ;;
	esac
}

do_exit_with_rollback_check() {
	# 停心跳 → 发 type=2 → 按包内口径核对干净回退。
	# 返回 0 仅当：exit 前确实还在 attach，且最终 bpf_status=4 (detach)、
	# detach_ret=1、scene.attached=none、scx_enabled=0、governor 不再是 hmbird。
	local xml="${1:-$SCENE_XML}"
	local out rc=0 pre_attached pre_bpf pre_attach pre_detach pre_scx pre_gov0 pre_gov6
	local was_attached=0 hb_pid_before hb_ok hb_fail hb_last hb_status
	local fin_bpf_num fin_bpf fin_detach fin_attach fin_attached fin_scx fin_gov0 fin_gov6
	local i clean=1 reasons=""

	[ -f "$xml" ] || { err "场景 XML 不存在：$xml"; return 2; }
	[ -f "$DEX" ] || { err "缺少 $DEX（模块没装好？）"; return 2; }
	need_root

	pre_attached=$(scene_attached)
	pre_bpf=$(scene_bpf_status)
	pre_attach=$(scene_attach_ret)
	pre_detach=$(scene_detach_ret)
	pre_scx=$(node /proc/sys/hmbird_II/scx_enabled)
	pre_gov0=$(node /sys/devices/system/cpu/cpufreq/policy0/scaling_governor)
	pre_gov6=$(node /sys/devices/system/cpu/cpufreq/policy6/scaling_governor)
	hb_pid_before=$(hb_pid)
	hb_ok=$(num_or_zero "$(hb_field count_ok)")
	hb_fail=$(num_or_zero "$(hb_field fail_count)")
	hb_last=$(num_or_zero "$(hb_field last_ok_epoch)")
	hb_status=$(hb_field last_status)

	# scene.attached 是框架属性；feeder 直连 manager binder 时它可能一直是 none。
	# 是否仍在 attach 用内核/场景状态判：scx_enabled=1 或 governor=hmbird。
	[ "$pre_scx" = "1" ] && was_attached=1
	[ "$pre_gov0" = "hmbird" ] && was_attached=1

	if stop_heartbeat; then
		say "已停止后台心跳（pid=$hb_pid_before，count_ok=$hb_ok fail_count=$hb_fail）"
	else
		say "后台心跳未运行（count_ok=$hb_ok fail_count=$hb_fail last_status=${hb_status:-<none>}）"
	fi

	if [ "$was_attached" = "1" ]; then
		out=$(run_client HmClient "$SERVICE" 3 2 "$xml" 2>&1)
		say "$out"
		case "$out" in
		*"found=false"*) err "manager 的 binder 服务不存在"; rc=1 ;;
		*"TRANSACT_EX"*) err "binder transact 抛异常"; rc=1 ;;
		*"TRANSACT_OK=false"*) err "binder transact 返回 false"; rc=1 ;;
		*) case "$out" in
			*"STATUS=0"*) rc=0 ;;
			*"STATUS="*) err "exit 业务失败"; rc=1 ;;
			*) err "没有拿到 STATUS"; rc=1 ;;
			esac ;;
		esac
	else
		warn "exit 前场景已不在 attach：scene.attached=${pre_attached:-?} bpf_status=${pre_bpf:-?} attach_ret=${pre_attach:-?} detach_ret=${pre_detach:-?} scx_enabled=${pre_scx:-?} governor0/6=${pre_gov0:-?}/${pre_gov6:-?}"
		warn "这不是本次 exit 触发的回退（可能是 5s 场景看门狗自动 detach，或心跳租约已到）；不发 type=2"
	fi

	i=0
	while [ "$i" -lt 25 ]; do
		fin_bpf_num=$(scene_bpf_num)
		fin_bpf=$(scene_bpf_status)
		fin_detach=$(scene_detach_ret)
		fin_attach=$(scene_attach_ret)
		fin_attached=$(scene_attached)
		fin_scx=$(node /proc/sys/hmbird_II/scx_enabled)
		fin_gov0=$(node /sys/devices/system/cpu/cpufreq/policy0/scaling_governor)
		fin_gov6=$(node /sys/devices/system/cpu/cpufreq/policy6/scaling_governor)
		if [ "$fin_bpf_num" = "4" ] && [ "$fin_detach" = "1" ] \
			&& [ "$fin_attached" = "none" ] && [ "$fin_scx" = "0" ] \
			&& [ "$fin_gov0" != "hmbird" ] && [ "$fin_gov6" != "hmbird" ]; then
			break
		fi
		sleep 0.2
		i=$((i + 1))
	done

	say "== exit 结果（包内口径）=="
	say "bpf_status:     ${fin_bpf:-?}   # 期望 4 (detach)"
	say "detach_ret:     ${fin_detach:-?}   # 期望 1"
	say "scene.attached: ${fin_attached:-?}   # 期望 none"
	say "attach_ret:     ${fin_attach:-?}   # 最后一次 attach 返回值；成功后保持 1"
	say "scx_enabled:    ${fin_scx:-?}   # 期望 0"
	say "governor0/6:    ${fin_gov0:-?}/${fin_gov6:-?}   # 期望 walt（或原值）"
	say "客户端心跳:     count_ok=$hb_ok fail_count=$hb_fail last_ok_epoch=$hb_last last_status=${hb_status:-<none>}"

	if [ "$rc" != "0" ]; then
		clean=0
		reasons="${reasons}binder exit 失败；"
	fi
	if [ "$was_attached" != "1" ]; then
		clean=0
		reasons="${reasons}exit 前场景已不在 attach（不是 exit 触发的干净回退，不能算成功）；"
	fi
	if [ "${fin_bpf_num:-}" != "4" ]; then
		clean=0
		reasons="${reasons}bpf_status 不是 4 (detach)；"
	fi
	if [ "${fin_detach:-}" != "1" ]; then
		clean=0
		reasons="${reasons}detach_ret 不是 1；"
	fi
	if [ "${fin_attached:-}" != "none" ]; then
		clean=0
		reasons="${reasons}scene.attached 不是 none；"
	fi
	if [ "${fin_scx:-}" != "0" ]; then
		clean=0
		reasons="${reasons}scx_enabled 不是 0；"
	fi
	if [ "${fin_gov0:-}" = "hmbird" ] || [ "${fin_gov6:-}" = "hmbird" ]; then
		clean=0
		reasons="${reasons}governor 仍是 hmbird；"
	fi

	if [ "$clean" = "1" ]; then
		say "[PASS] exit 回退干净：bpf_status=4 (detach)、detach_ret=1、scene.attached=none、scx_enabled=0、governor=${fin_gov0}"
		return 0
	fi
	err "exit 未通过干净回退判据：$reasons"
	return 1
}

do_osense() {
	# 复现 framework 的 osense 事件（游戏识别链），不是 hmbird attach 的必要步骤。
	# 用法：osense <eventId> <type> <begin 0/1> <pid> <pkg> <reason>
	if [ "$#" -lt 6 ]; then
		err "用法：osense <eventId> <type> <begin 0/1> <pid> <pkg> <reason>"
		return 2
	fi
	need_root
	run_client HmOsense "$@"
}

do_status() {
	local p reg
	say "== boot =="
	say "boot_id: $(node /proc/sys/kernel/random/boot_id)"
	say "uptime:  $(cat /proc/uptime 2>/dev/null)"
	say
	say "== manager =="
	reg=$(node /proc/sys/hmbird/common/hmbird_manager_register)
	say "hmbird_manager_register: $reg"
	case "$reg" in
	none|"<missing>"|"") warn "manager 未注册：先确认 hmbird_userspace 模块已装且 manager 进程在跑" ;;
	esac
	say "manager_pid: $(node /proc/oplus_hmbird/manager_pid)"
	if [ -r /proc/oplus_hmbird/manager_hb_stat ]; then
		say "-- manager_hb_stat（state/pid/计数）--"
		cat /proc/oplus_hmbird/manager_hb_stat
	else
		warn "没有 /proc/oplus_hmbird/manager_hb_stat"
	fi
	if [ -r /proc/oplus_hmbird/manager_info ]; then
		say "-- manager_info（场景表；空闲时只有表头）--"
		head -n 30 /proc/oplus_hmbird/manager_info
	else
		warn "没有 /proc/oplus_hmbird/manager_info"
	fi
	say
	say "== scene_stat =="
	if [ -r /proc/oplus_hmbird/scene_stat ]; then
		cat /proc/oplus_hmbird/scene_stat
	else
		warn "没有 /proc/oplus_hmbird/scene_stat"
	fi
	say "-- hmbird_II 解析（包内口径）--"
	say "bpf_status:     $(scene_bpf_status)"
	say "attach_ret:     $(scene_attach_ret)"
	say "detach_ret:     $(scene_detach_ret)"
	say "scene.attached: $(scene_attached)   # 框架属性；feeder 直连 binder 时可能保持 none，不单独当 attach 判据"
	say
	say "== 客户端心跳（type=9 HMBIRD_SCENE_HEARTBEAT）=="
	print_heartbeat_status
	say
	say "== sched_ext =="
	say "scx_enabled: $(node /proc/sys/hmbird_II/scx_enabled)"
	say "busy_pct:    $(node /proc/sys/hmbird_II/busy_pct)"
	say
	say "== governor =="
	for p in policy0 policy4 policy6 policy7; do
		say "$p: $(node /sys/devices/system/cpu/cpufreq/$p/scaling_governor)"
	done
	say "available: $(node /sys/devices/system/cpu/cpufreq/policy0/scaling_available_governors)"
	say
	say "== WALT（D：厂商 sched-walt.ko 原样运行）=="
	say "/proc/sys/walt knobs: $(ls /proc/sys/walt 2>/dev/null | wc -l)"
	say "sched_ravg_window:        $(node /proc/sys/walt/sched_ravg_window)   # D 上就是 <missing>，不要当失败"
	say "sched_ravg_window_hmbird: $(node /proc/sys/walt/sched_ravg_window_hmbird)"
	say "sched_ravg_window_nr_ticks: $(node /proc/sys/walt/sched_ravg_window_nr_ticks)"
	if [ -r /proc/modules ]; then
		say "-- sched_walt --"
		grep '^sched_walt ' /proc/modules 2>/dev/null || warn "sched_walt 不在 /proc/modules"
	fi
	say
	say "== hmbird_II / hmbird_Camera 节点 =="
	say "hmbird_II: $(ls /proc/sys/hmbird_II 2>/dev/null | tr '\n' ' ')"
	say "hmbird_Camera: $(ls /proc/sys/hmbird_Camera 2>/dev/null | tr '\n' ' ')"
	for p in policy0 policy6; do
		say "$p/hmbird: $(ls /sys/devices/system/cpu/cpufreq/$p/hmbird 2>/dev/null | tr '\n' ' ')"
		say "$p soft_freq_min: $(node /sys/devices/system/cpu/cpufreq/$p/hmbird/soft_freq_min)"
		say "$p soft_freq_cur: $(node /sys/devices/system/cpu/cpufreq/$p/hmbird/soft_freq_cur)"
		say "$p scaling_cur_freq: $(node /sys/devices/system/cpu/cpufreq/$p/scaling_cur_freq)"
	done
}

do_attach() {
	# attach [秒]：先启动后台 type=9 心跳，再发 type=1，观察 6s 确认不被 5s 看门狗 detach。
	local seconds="${1:-60}" xml="${2:-$SCENE_XML}"
	local pid i rc bpf attached scx gov count last now age fail_reason="" attach_ret bpf_num
	local ok_seen=0 deadline rem hb_last_status hb_last_error hb_fail

	case "$seconds" in
	''|*[!0-9]*) err "attach 时长必须是数字（秒，例如 60 或 600）"; return 2 ;;
	esac
	if [ "$seconds" -lt 10 ]; then
		err "attach 时长至少 10s（要覆盖 6s 观察窗）；常用 60/600"
		return 2
	fi
	[ -f "$xml" ] || { err "场景 XML 不存在：$xml"; return 2; }
	[ -f "$DEX" ] || { err "缺少 $DEX（模块没装好？）"; return 2; }
	need_root

	if hb_is_running; then
		err "已有后台心跳在运行（pid=$(hb_pid)）；先执行 exit 或等它结束"
		return 1
	fi

	if ! mkdir -p "$STATE_DIR" 2>/dev/null; then
		err "无法创建状态目录：$STATE_DIR"
		return 2
	fi
	rm -f "$HB_STATE" "$HB_STATE.tmp" "$HB_LOG"

	# 先启动 type=9 心跳，再发 type=1：避免 type=1 返回时序把心跳拖到 5s 看门狗之后。
	# nohup/setsid 脱离当前 shell，避免 adb/su 会话退出把心跳带走。
	if command -v setsid >/dev/null 2>&1; then
		CLASSPATH="$DEX" setsid "$APP_PROCESS" /system/bin HmHeartbeat \
			"$SERVICE" "$seconds" "$HB_INTERVAL_MS" "$HB_STATE" \
			>"$HB_LOG" 2>&1 </dev/null &
	elif command -v nohup >/dev/null 2>&1; then
		CLASSPATH="$DEX" nohup "$APP_PROCESS" /system/bin HmHeartbeat \
			"$SERVICE" "$seconds" "$HB_INTERVAL_MS" "$HB_STATE" \
			>"$HB_LOG" 2>&1 </dev/null &
	else
		CLASSPATH="$DEX" "$APP_PROCESS" /system/bin HmHeartbeat \
			"$SERVICE" "$seconds" "$HB_INTERVAL_MS" "$HB_STATE" \
			>"$HB_LOG" 2>&1 </dev/null &
	fi

	i=0
	pid=""
	while [ "$i" -lt 30 ]; do
		pid=$(hb_pid)
		[ -n "$pid" ] && break
		sleep 0.1
		i=$((i + 1))
	done
	if [ -z "$pid" ] || ! pid_is_heartbeat "$pid"; then
		err "后台心跳进程没有起来；heartbeat.log："
		[ -r "$HB_LOG" ] && tail -n 20 "$HB_LOG"
		return 1
	fi
	say "后台心跳已启动：pid=$pid 时长=${seconds}s interval=${HB_INTERVAL_MS}ms"

	do_feed "$xml"
	rc=$?
	if [ "$rc" -ne 0 ]; then
		warn "type=1 发送失败（rc=$rc）；停止后台心跳"
		stop_heartbeat
		return "$rc"
	fi

	# 观察窗 6s，覆盖 manager 的 5s 场景心跳看门狗；期间任何掉 attach 都判失败。
	i=0
	while [ "$i" -lt 12 ]; do
		sleep 0.5
		i=$((i + 1))
		if ! hb_is_running; then
			fail_reason="后台心跳在约 $((i * 500))ms 退出"
			break
		fi
		bpf_num=$(scene_bpf_num)
		attach_ret=$(scene_attach_ret)
		bpf=$(scene_bpf_status)
		attached=$(scene_attached)
		scx=$(node /proc/sys/hmbird_II/scx_enabled)
		gov=$(node /sys/devices/system/cpu/cpufreq/policy0/scaling_governor)
		count=$(num_or_zero "$(hb_field count_ok)")
		last=$(num_or_zero "$(hb_field last_ok_epoch)")
		now=$(epoch_now)
		age=""
		if [ "$last" -gt 0 ] && [ "$now" -gt 0 ]; then
			age=$((now - last))
			[ "$age" -lt 0 ] && age=0
		fi
		if [ "$attach_ret" = "1" ] && [ "$scx" = "1" ] && [ "$gov" = "hmbird" ] && [ "$bpf_num" != "4" ]; then
			ok_seen=1
			if [ "${age:-1}" -gt 2 ]; then
				fail_reason="客户端心跳超过 ${age}s 没有成功（count_ok=$count）"
				break
			fi
		elif [ "$ok_seen" = "1" ]; then
			fail_reason="attach 在约 $((i * 500))ms 后被 manager 自动 detach（5s 场景看门狗）"
			break
		fi
	done

	bpf=$(scene_bpf_status)
	attach_ret=$(scene_attach_ret)
	bpf_num=$(scene_bpf_num)
	attached=$(scene_attached)
	scx=$(node /proc/sys/hmbird_II/scx_enabled)
	gov=$(node /sys/devices/system/cpu/cpufreq/policy0/scaling_governor)
	count=$(num_or_zero "$(hb_field count_ok)")
	hb_fail=$(num_or_zero "$(hb_field fail_count)")
	last=$(num_or_zero "$(hb_field last_ok_epoch)")
	now=$(epoch_now)
	age=""
	if [ "$last" -gt 0 ] && [ "$now" -gt 0 ]; then
		age=$((now - last))
		[ "$age" -lt 0 ] && age=0
	fi
	hb_last_status=$(hb_field last_status)
	hb_last_error=$(hb_field last_error)

	if [ -z "$fail_reason" ]; then
		if [ "$ok_seen" != "1" ] || [ "$attach_ret" != "1" ] \
			|| [ "$scx" != "1" ] || [ "$gov" != "hmbird" ] || [ "$bpf_num" = "4" ]; then
			fail_reason="6s 观察窗内没有保持 attach（bpf_status=${bpf:-?} attach_ret=${attach_ret:-?} scx_enabled=${scx:-?} governor0=${gov:-?} scene.attached=${attached:-?}）"
		elif [ "$count" -lt 1 ] || [ -z "$age" ] || [ "$age" -gt 2 ]; then
			fail_reason="客户端心跳未持续成功（count_ok=$count 距上次=${age:-?}s last_status=${hb_last_status:-?}）"
		fi
	fi

	if [ -n "$fail_reason" ]; then
		err "attach 未通过 6s 观察窗：$fail_reason"
		say "  scene_stat bpf_status=${bpf:-?} attach_ret=${attach_ret:-?} detach_ret=$(scene_detach_ret)"
		say "  scene.attached=${attached:-?}（框架属性，可能保持 none） scx_enabled=${scx:-?} governor0=${gov:-?}"
		say "  客户端心跳: count_ok=$count fail_count=$hb_fail last_status=${hb_last_status:-<none>} last_error=${hb_last_error:-<none>}"
		say "  内核心跳: $(kernel_hb_oneline)"
		[ -r "$HB_LOG" ] && say "  heartbeat.log 尾部: $(tail -n 3 "$HB_LOG" | tr '\n' ' ')"
		if stop_heartbeat; then
			warn "已停止本客户端后台心跳；若场景仍在 attach，manager 会在约 5s 后自动 detach（可立刻 exit 回退）"
		fi
		return 1
	fi

	deadline=$(num_or_zero "$(hb_field deadline_epoch)")
	rem=""
	if [ "$deadline" -gt 0 ] && [ "$now" -gt 0 ]; then
		rem=$((deadline - now))
		[ "$rem" -lt 0 ] && rem=0
	fi
	say "[PASS] attach 已保持 6s 以上（覆盖 manager 5s 场景心跳看门狗）"
	say "  scene_stat bpf_status=${bpf:-?} attach_ret=${attach_ret:-?} detach_ret=$(scene_detach_ret)"
	say "  scene.attached=${attached:-?}（框架属性，可能保持 none） scx_enabled=${scx:-?} governor0=${gov:-?}"
	say "  客户端心跳: count_ok=$count fail_count=$hb_fail last_ok=${age:-?}s 前 last_status=${hb_last_status:-<none>} pid=$pid"
	say "  内核心跳: $(kernel_hb_oneline)"
	say "后台心跳租约 ${seconds}s，剩余约 ${rem:-?}s；到期自动停发，manager 约 5s 后自动 detach"
	say "现在可运行 load 3 看频率；要在干净回退请在租约到期前执行 exit"
	return 0
}

do_watch() {
	# 只读观测；每秒打印 attach/scx/governor/频率，检测重启。
	local seconds="${1:-30}"
	local i boot0 boot1 a s g f
	case "$seconds" in ''|*[!0-9]*) seconds=30 ;; esac
	boot0=$(node /proc/sys/kernel/random/boot_id)
	say "watch ${seconds}s（boot_id=$boot0）"
	say "time  attach scx gov0 freq0(MHz) uptime"
	i=0
	while [ "$i" -lt "$seconds" ]; do
		boot1=$(node /proc/sys/kernel/random/boot_id)
		if [ "$boot1" != "$boot0" ]; then
			err "boot_id 变了：设备在观测窗口内重启/panic；先 collect，再回退"
			return 1
		fi
		a=$(scene_attach_ret)
		s=$(node /proc/sys/hmbird_II/scx_enabled)
		g=$(node /sys/devices/system/cpu/cpufreq/policy0/scaling_governor)
		f=$(node /sys/devices/system/cpu/cpufreq/policy0/scaling_cur_freq)
		case "$f" in ''|*[!0-9]*) ;; *) f=$((f / 1000)) ;; esac
		say "$(date +%H:%M:%S)  ${a:-?}  ${s:-?}  ${g:-?}  ${f:-?}  $(cut -d' ' -f1 /proc/uptime 2>/dev/null)"
		sleep 1
		i=$((i + 1))
	done
}

do_collect() {
	# 崩溃/失败后取证；写入 /sdcard/Download/hmbird-verify-<时间>/。
	local dir="/sdcard/Download/hmbird-verify-$(date +%Y%m%d-%H%M%S)"
	need_root
	mkdir -p "$dir" || { err "创建 $dir 失败"; return 2; }
	do_status >"$dir/status.txt" 2>&1
	dmesg >"$dir/dmesg.txt" 2>&1
	logcat -b all -d >"$dir/logcat.txt" 2>&1
	tail -n 2000 /data/adb/modules/hmbird_userspace/run.log >"$dir/run.log.txt" 2>&1
	cp -f "$HB_STATE" "$dir/heartbeat.state" 2>/dev/null
	cp -f "$HB_LOG" "$dir/heartbeat.log" 2>/dev/null
	cp -f /data/persist_log/backup/SYSTEM_LAST_KMSG.txt "$dir/SYSTEM_LAST_KMSG.txt" 2>/dev/null
	ls -la /sys/fs/pstore >"$dir/pstore.txt" 2>&1
	getprop >"$dir/getprop.txt" 2>&1
	say "已收集到 $dir"
	say "拉回电脑：adb pull $dir ./hmbird-verify"
}

do_load() {
	# 只起 4 个 dd 制造 CPU 负载（不写盘），采样频率后收掉，用来判“调频是否响应”。
	# 用法：load [秒]
	local seconds="${1:-3}" pids p f
	case "$seconds" in ''|*[!0-9]*) seconds=3 ;; esac
	pids=""
	for i in 1 2 3 4; do
		dd if=/dev/zero of=/dev/null >/dev/null 2>&1 &
		pids="$pids $!"
	done
	sleep "$seconds"
	for p in policy0 policy6; do
		f=$(node /sys/devices/system/cpu/cpufreq/$p/scaling_cur_freq)
		case "$f" in ''|*[!0-9]*) ;; *) f=$((f / 1000)) ;; esac
		say "$p scaling_cur_freq: ${f} MHz"
		say "$p soft_freq_cur:   $(node /sys/devices/system/cpu/cpufreq/$p/hmbird/soft_freq_cur)"
		say "$p soft_freq_min:   $(node /sys/devices/system/cpu/cpufreq/$p/hmbird/soft_freq_min)"
	done
	say "governor0: $(node /sys/devices/system/cpu/cpufreq/policy0/scaling_governor)"
	[ -n "$pids" ] && kill $pids 2>/dev/null
}

do_help() {
	cat <<EOF
hmbird 场景投喂 / 验收工具（D 基线；含 17.0 客户端场景心跳）

用法（root）：
  sh $0 status                只读：manager / scene_stat（bpf_status/attach_ret/detach_ret/scene.attached）/
                              心跳计数与距上次成功心跳 / scx_enabled / governor / WALT / 节点
  sh $0 feed [scene.xml]      发一次 type=1（HMBIRD_II_ENTER）；不续心跳，约 5s 后 manager 自动 detach
  sh $0 attach [秒]           先启动后台 type=9 场景心跳，再发 type=1 并观察 6s（默认 60s，至少 10s）；
                              通过后返回，后台心跳在指定时长内持续续 5s 看门狗
  sh $0 exit [scene.xml]      停后台心跳、发 type=2，按 bpf_status/detach_ret/scene.attached 判干净回退；
                              exit 前若已自动 detach 会明确判 FAIL，不当成功
  sh $0 watch [秒]            只读连续观测（默认 30s），会检测 boot_id 变化
  sh $0 load [秒]             起 4 个 dd 负载并采样频率（默认 3s，不写盘）
  sh $0 collect               把 status/dmesg/logcat/run.log/心跳状态/LAST_KMSG 收到 /sdcard/Download
  sh $0 osense <eventId> <type> <begin> <pid> <pkg> <reason>
                              复现 framework 的游戏 osense 事件（可选，不是 attach 必要步骤）

推荐顺序：
  status → attach 60 →（PASS）load 3 看频率 → watch 60 看心跳计数 → exit（在 60s 租约内）
  →（失败）collect → 按 VERIFY.md 的失败映射表定位

注意：feed/attach 会改变 manager 的场景状态和 governor；失败不要连续重试。
attach 的后台心跳是 type=9 HMBIRD_SCENE_HEARTBEAT，与内核心跳 manager_hb（2.5s 超时）
不是同一条线；仍 5s detach 时先看 status 里的客户端心跳计数和 kernel_hb 计数。
EOF
}

cmd="${1:-help}"
[ "$#" -gt 0 ] && shift
case "$cmd" in
status) do_status ;;
feed)
	do_feed "$@"
	rc=$?
	if [ "$rc" -eq 0 ]; then
		warn "feed 只发一次 type=1、不维持场景心跳，约 5s 后 manager 会自动 detach；持续 attach 请用 attach"
	fi
	exit "$rc"
	;;
exit) do_exit_with_rollback_check "$@" ;;
watch) do_watch "$@" ;;
attach) do_attach "$@" ;;
collect) do_collect ;;
load) do_load "$@" ;;
osense) do_osense "$@" ;;
help|-h|--help) do_help ;;
*) err "未知命令：$cmd"; do_help; exit 2 ;;
esac
