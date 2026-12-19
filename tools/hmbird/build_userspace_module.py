#!/usr/bin/env python3
"""把一加 15 的 hmbird 用户态插件打成 KernelSU 模块。

支持两代插件，默认用 16.0（旧路径保持兼容）：

  16.0: system_ext/bin/oplusHmbirdBpfManager + libhmbird_v1.so / libhmbird_v2.so
  17.0: system_ext/bin/oplusHmbirdBpfManager + vendor.oplus.hmbird.apex 里的
        libhmbirdm.so（新 manager 只认 APEX 或 /system_ext/lib64 固定路径）

17.0 的 manager stub 里写死 dlopen("/apex/vendor.oplus.hmbird/lib64/libhmbirdm.so")
和 "/system_ext/lib64/libhmbirdm.so"。realme 的 /system_ext 是只读的，模块无法
往里放文件，所以打包时把第二条路径等长改成 /data/adb/hm/libhmbirdm.so，run.sh
启动前把插件复制到那里。只改字符串，不改代码/依赖。

只写普通文件，不刷机、不启动手机上的任何进程。运行时是否真的能加载 BPF，
还要真机验证；失败时看 /data/adb/modules/hmbird_userspace/run.log 和 dmesg。
"""
import argparse
import hashlib
import pathlib
import shutil
import sys
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent.parent
KSU_ID = "hmbird_userspace"
PLUGIN_NAMES = {1: "libhmbird_v1.so", 2: "libhmbird_v2.so"}
ALL_PLUGINS = ("libhmbird_v1.so", "libhmbird_v2.so")

# 17.0 stub 的固定回退路径；替换成模块可写目录（长度不能超过原字符串）。
MGR17_OLD_PATH = b"/system_ext/lib64/libhmbirdm.so\x00"
MGR17_NEW_PATH = b"/data/adb/hm/libhmbirdm.so\x00"

# 17.0 multimedia BPF 在 6.6 verifier 下的 -13 修复。
#
# 插件源码 multimedia_tick 里是
#   return min(index, (u32)(NUM_LOAD_INDICES - 1));
# clang 把它编成“先 spill r1，再 if (999 > r1) 跳过去，否则 r1=999，再 spill”。
# 6.6 verifier 在第一个 spill 时 r1 还是无界标量，于是把栈槽记成 STACK_MISC；
# 后面 `curr_table[new_index]` 读这个槽就报 R3 unbounded memory access。
# 6.12 能过是因为它不会在分支细化前把无界标量当成可 spill 的 bounded scalar？
# 实际上除此之外代码等价；把 spill 挪到分支之后即可让两条路径都存有界标量。
# 下面的 32 字节序列是 multimedia 对象里 4 处同款 clamp（multimedia_tick 1 处、
# sched_switch 3 处）；顺序：[spill r1][if 999>r1 +2][r1=999][spill r1]。
# 改成：[if 999>r1 +1][r1=999][spill r1][ja +0]，指令数不变，BTF/reloc 不受影响。
_MULTIMEDIA_CLAMP_PATCHES = (
    (bytes.fromhex("7b1a48ff000000002d12020000000000b7010000e70300007b1a48ff00000000"),
     bytes.fromhex("2d12010000000000b7010000e70300007b1a48ff000000000500000000000000")),
    (bytes.fromhex("7b1a60ff000000002d12020000000000b7010000e70300007b1a60ff00000000"),
     bytes.fromhex("2d12010000000000b7010000e70300007b1a60ff000000000500000000000000")),
    (bytes.fromhex("7b1a70ff000000002d19020000000000b7010000e70300007b1a70ff00000000"),
     bytes.fromhex("2d19010000000000b7010000e70300007b1a70ff000000000500000000000000")),
    (bytes.fromhex("7b1a58ff000000002d19020000000000b7010000e70300007b1a58ff00000000"),
     bytes.fromhex("2d19010000000000b7010000e70300007b1a58ff000000000500000000000000")),
)

MODULE_PROP = """id=__ID__
name=风驰 hmbird 用户态（一加15 __VARIANT__ 插件 / RMX5010 6.6）
version=__VERSION__
versionCode=__VERSION_CODE__
author=LMQ00
description=__DESCRIPTION__
"""

GAME_OPT_LOAD = """# 厂商 game_opt.ko 依赖原厂 oplus_bsp_sched_ext.ko，而本内核用内置 hmbird_II
# 取代了它；libmodprobe 合并依赖时可能跳过 game_opt，导致 /proc/game_opt 与
# cpu_max_freq/cpu_min_freq 节点缺失。这里绕过 modprobe 显式 insmod 原厂
# game_opt；不加载与内置实现冲突的厂商 oplus_bsp_sched_ext.ko。
load_vendor_game_opt() {
	[ -d /sys/module/oplus_bsp_game_opt ] && return 0
	for _ko in /vendor_dlkm/lib/modules/oplus_bsp_game_opt.ko \\
		    /vendor/lib/modules/oplus_bsp_game_opt.ko; do
		[ -f "$_ko" ] || continue
		if insmod "$_ko"; then
			echo "loaded $_ko"
			return 0
		fi
	done
	echo "oplus_bsp_game_opt.ko load failed"
	return 1
}
"""

CUSTOMIZE_16 = """#!/system/bin/sh
# 安装前检查：缺任何一项，模块即使装上也无法让 hmbird 生效。
ui_print "- 风驰 hmbird 用户态（一加15 16.0 插件）"

CFG=/proc/device-tree/soc/oplus,hmbird/config_type/type
[ -f "$CFG" ] && CONFIG_TYPE=$(tr -d '\\000' <"$CFG") || CONFIG_TYPE=""
[ "$CONFIG_TYPE" = "HMBIRD_EXT" ] || \\
	abort "dtbo config_type 不是 HMBIRD_EXT（当前='${CONFIG_TYPE}'），先刷 dtbo_hmbird_ext.img"

grep -q " ext_sched_class$" /proc/kallsyms 2>/dev/null || \\
	abort "当前内核没有 sched_ext，先刷 enable_hmbird_ext=true 的 AK3"

for s in bpf_iter_bits_new bpf_cpumask_weight; do
	grep -qw "$s" /proc/kallsyms 2>/dev/null || \\
		abort "内核缺少核心 kfunc $s，先刷带 bpf_core_kfuncs.patch 的 AK3"
done

for s in __tracepoint_android_vh_scx_select_cpu_dfl \\
	 __tracepoint_android_vh_check_preempt_curr_scx; do
	grep -qw "$s" /proc/kallsyms 2>/dev/null || \\
		abort "内核缺少 game_opt tracepoint $s，先刷带 game_opt_hooks.patch 的 AK3"
done


# v2 插件比 v1 多调这 8 个 kfunc；模块没补的话 BPF 调度器会在 verifier 阶段失败。
for s in hb_bpf_boost_soft_min_freq hb_bpf_cfg_busy_pct_get hb_bpf_cfg_hmbird_feat_get \\
	 hb_bpf_get_topapp_boost_tbl hb_bpf_kick_cpu_if_idle hb_bpf_lpm_disallow_touch \\
	 hb_bpf_sched_hook_excuting hb_bpf_task_prio_type; do
	grep -qw "$s" /proc/kallsyms 2>/dev/null || \\
		abort "内核缺少 v2 kfunc $s（内置 hmbird_II 没编进来），先刷新版 AK3"
done
[ -f "$MODPATH/bin/oplusHmbirdBpfManager" ] || abort "模块包缺少 manager"
# manager 的 DT_NEEDED 同时有 v1/v2，两个库缺一个 exec 就会失败。
for l in libhmbird_v1.so libhmbird_v2.so; do
	[ -f "$MODPATH/lib/$l" ] || abort "模块包缺少 $l"
done

if [ -f /proc/sys/hmbird/common/hmbird_manager_register ]; then
	ui_print "- 内核内置 hmbird_II 已初始化"
else
	ui_print "! 没有 /proc/sys/hmbird/common/hmbird_manager_register"
	ui_print "! 当前内核没编进 hmbird_II，先刷 enable_hmbird_ext=true 的新 AK3"
fi

set_perm_recursive "$MODPATH" 0 0 0755 0644
for f in customize.sh post-fs-data.sh run.sh uninstall.sh; do
	[ -f "$MODPATH/$f" ] && set_perm "$MODPATH/$f" 0 0 0755
done
[ -f "$MODPATH/bin/oplusHmbirdBpfManager" ] && set_perm "$MODPATH/bin/oplusHmbirdBpfManager" 0 0 0755
for l in libhmbird_v1.so libhmbird_v2.so; do
	[ -f "$MODPATH/lib/$l" ] && set_perm "$MODPATH/lib/$l" 0 0 0644
done

ui_print "- 重启后由 initrc 在 boot_completed 启动 hmbird_userspace"
ui_print "- 日志: /data/adb/modules/hmbird_userspace/run.log"
"""

CUSTOMIZE_17 = """#!/system/bin/sh
# 17.0 libhmbirdm 的安装前检查。
ui_print "- 风驰 hmbird 用户态（一加15 17.0 libhmbirdm.so）"

CFG=/proc/device-tree/soc/oplus,hmbird/config_type/type
[ -f "$CFG" ] && CONFIG_TYPE=$(tr -d '\\000' <"$CFG") || CONFIG_TYPE=""
[ "$CONFIG_TYPE" = "HMBIRD_EXT" ] || \\
	abort "dtbo config_type 不是 HMBIRD_EXT（当前='${CONFIG_TYPE}'），先刷 dtbo_hmbird_ext.img"

grep -q " ext_sched_class$" /proc/kallsyms 2>/dev/null || \\
	abort "当前内核没有 sched_ext，先刷 enable_hmbird_ext=true 的 AK3"

for s in bpf_iter_bits_new bpf_cpumask_weight; do
	grep -qw "$s" /proc/kallsyms 2>/dev/null || \\
		abort "内核缺少核心 kfunc $s，先刷带 bpf_core_kfuncs.patch 的 AK3"
done

for s in __tracepoint_android_vh_scx_select_cpu_dfl \\
	 __tracepoint_android_vh_check_preempt_curr_scx; do
	grep -qw "$s" /proc/kallsyms 2>/dev/null || \\
		abort "内核缺少 game_opt tracepoint $s，先刷带 game_opt_hooks.patch 的 AK3"
done

# 17.0 比 16.0 v2 多调这 7 个 hb_bpf_*；缺一个 skeleton 就 -22。
for s in hb_bpf_cfg_camera_sub_scene hb_bpf_cfg_uclamp_ctrl_get \\
	 hb_bpf_consume_wake_boost hb_bpf_disallow_run_rq hb_bpf_get_allow_mask \\
	 hb_bpf_get_hmbird_feature_param hb_bpf_sched_prop_update_masked; do
	grep -qw "$s" /proc/kallsyms 2>/dev/null || \\
		abort "内核缺少 17.0 kfunc $s（内置 hmbird_II 没编进来），先刷新版 AK3"
done

# 17.0 manager 会读写这几个节点；缺了 manager 会打 ENOENT 并可能放弃场景。
for f in /proc/sys/hmbird_II/uclamp_ctrl \\
	 /proc/sys/hmbird_Camera/camera_sub_scene \\
	 /proc/sys/hmbird_Camera/kswapd0_boost \\
	 /proc/oplus_hmbird/params_backup; do
	[ -e "$f" ] || abort "内核缺少 $f（先刷带 17.0 节点的 AK3）"
done

[ -f "$MODPATH/bin/oplusHmbirdBpfManager" ] || abort "模块包缺少 manager"
[ -f "$MODPATH/lib/libhmbirdm.so" ] || abort "模块包缺少 libhmbirdm.so"

set_perm_recursive "$MODPATH" 0 0 0755 0644
for f in customize.sh post-fs-data.sh run.sh uninstall.sh; do
	[ -f "$MODPATH/$f" ] && set_perm "$MODPATH/$f" 0 0 0755
done
[ -f "$MODPATH/bin/oplusHmbirdBpfManager" ] && set_perm "$MODPATH/bin/oplusHmbirdBpfManager" 0 0 0755
[ -f "$MODPATH/lib/libhmbirdm.so" ] && set_perm "$MODPATH/lib/libhmbirdm.so" 0 0 0644

ui_print "- 重启后由 initrc 在 boot_completed 启动 hmbird_userspace"
ui_print "- 日志: /data/adb/modules/hmbird_userspace/run.log"
"""

POST_FS_DATA_16 = """#!/system/bin/sh
# /data 挂载后：把插件权限、强制版本属性准备好；manager 在 boot_completed 才启动。
MOD=${MODPATH:-/data/adb/modules/hmbird_userspace}
chmod 0755 "$MOD/run.sh" "$MOD/bin/oplusHmbirdBpfManager" 2>/dev/null
chmod 0644 "$MOD/lib/libhmbird_v1.so" "$MOD/lib/libhmbird_v2.so" 2>/dev/null

# 原厂 rc 在 on boot 设 manager.enable=1，插件也读这个 prop；原厂 rc 在 6.6 不执行，
# 这里补上。16.0 manager 用 GetBoolProperty(force_version) +
# GetIntProperty(force_version_num) 选插件，把 bool 置 true、num 钉到目标版本。
setprop sys.oplus.hmbird.manager.enable 1 2>/dev/null
setprop persist.sys.oplus.hmbird.force_version true 2>/dev/null
setprop persist.sys.oplus.hmbird.force_version_num __VERSION__ 2>/dev/null

__GAME_OPT_LOAD__
# 尽早显式加载原厂 game_opt.ko，让 /proc/game_opt 在 gameopt-service 启动前就位。
{
	echo "[$(date)] load vendor oplus_bsp_game_opt.ko"
	load_vendor_game_opt
} >"$MOD/game_opt.log" 2>&1 || true
exit 0
"""

POST_FS_DATA_17 = """#!/system/bin/sh
# /data 挂载后准备 17.0 manager 的插件副本、属性与启动预算。
MOD=${MODPATH:-/data/adb/modules/hmbird_userspace}
chmod 0755 "$MOD/run.sh" "$MOD/bin/oplusHmbirdBpfManager" 2>/dev/null
chmod 0644 "$MOD/lib/libhmbirdm.so" 2>/dev/null

mkdir -p /data/adb/hm 2>/dev/null
cp -f "$MOD/lib/libhmbirdm.so" /data/adb/hm/libhmbirdm.so 2>/dev/null
chmod 0644 /data/adb/hm/libhmbirdm.so 2>/dev/null

# 17.0 manager 读 sys.oplus.hmbird.manager.enable 才启用；原厂 rc 在 6.6 不执行。
setprop sys.oplus.hmbird.manager.enable 1 2>/dev/null
# manager 启动次数上限 4，超过后 5s 重启直到 reboot；每次开机重置一次。
setprop sys.oplus.hmbird.manager.start.time.count 1 2>/dev/null
# 从 16.0 模块切过来时清掉旧版本选择，17.0 不读这两个 prop。
setprop persist.sys.oplus.hmbird.force_version false 2>/dev/null
setprop persist.sys.oplus.hmbird.force_version_num 0 2>/dev/null

__GAME_OPT_LOAD__
# 尽早显式加载原厂 game_opt.ko，让 /proc/game_opt 在 gameopt-service 启动前就位。
{
	echo "[$(date)] load vendor oplus_bsp_game_opt.ko"
	load_vendor_game_opt
} >"$MOD/game_opt.log" 2>&1 || true
exit 0
"""

SEPOLICY = """# manager 以 u:r:ksu:s0 root 运行；放行 cpufreq sysfs 读写。
# KernelSU sepolicy.rule 语法为 allow <scontext> <tcontext> <tclass> <perms>;
# （checkpolicy 的 :dir / :file 冒号写法会被 ksud 判 Parse error。）
allow ksu sysfs_devices_system_cpu dir search;
allow ksu sysfs_devices_system_cpu file { open read write getattr setattr };
# RMX5010 无 hmbird service_contexts 映射，服务落到 default_android_service；
# gameopt HAL 需要 find 该服务，并 binder call/transfer 到 manager 所在 ksu 域。
allow hal_gameopt_oplus_aidl default_android_service service_manager find;
allow hal_gameopt_oplus_aidl ksu binder { call transfer };
# manager 回调 gameopt 所需。
allow ksu hal_gameopt_oplus_aidl binder { call transfer };
"""

RUN_16 = """#!/system/bin/sh
# 以 root 跑 manager：LD_LIBRARY_PATH 让 dlopen("libhmbird_v__VERSION__.so") 命中
# 模块目录里的插件，其余 NEEDED（libbpf_full/libostatslog/libbase...）走系统。
MODDIR=${0%/*}
LOG="$MODDIR/run.log"
exec >>"$LOG" 2>&1
echo "[$(date)] start hmbird manager (plugin v__VERSION__)"
setprop sys.oplus.hmbird.manager.enable 1 2>/dev/null
# 原厂 rc 在 CameraScene attach 时给 policy0/6 的 hmbird 软限节点 0666；
# 这里在 manager 启动时先放宽，插件写 soft_freq_min 才不会 EACCES。
for p in policy0 policy6; do
	f=/sys/devices/system/cpu/cpufreq/$p/hmbird/soft_freq_min
	[ -e "$f" ] && chmod 0666 "$f" 2>/dev/null
	g=/sys/devices/system/cpu/cpufreq/$p/scaling_governor
	[ -e "$g" ] && chmod 0666 "$g" 2>/dev/null
done
__GAME_OPT_LOAD__
# post-fs-data 阶段可能因依赖模块未就绪而失败，manager 启动前再补一次。
load_vendor_game_opt
export LD_LIBRARY_PATH="$MODDIR/lib"
exec "$MODDIR/bin/oplusHmbirdBpfManager"
"""

RUN_17 = """#!/system/bin/sh
# 17.0 manager stub 只认 /apex/... 或 /system_ext/lib64/libhmbirdm.so；打包时已把
# 回退路径改成 /data/adb/hm/libhmbirdm.so，这里每次启动前刷新一份。
MODDIR=${0%/*}
LOG="$MODDIR/run.log"
# 失败/重启时 verifier dump 很大；保留最近一次完整日志，旧日志滚到 run.log.1。
if [ -f "$LOG" ] && [ "$(wc -c <"$LOG")" -gt 4194304 ]; then
	mv -f "$LOG" "$LOG.1" 2>/dev/null
fi
exec >>"$LOG" 2>&1
echo "[$(date)] start hmbird manager (17.0 libhmbirdm.so)"
setprop sys.oplus.hmbird.manager.enable 1 2>/dev/null
mkdir -p /data/adb/hm 2>/dev/null
cp -f "$MODDIR/lib/libhmbirdm.so" /data/adb/hm/libhmbirdm.so 2>/dev/null
chmod 0644 /data/adb/hm/libhmbirdm.so 2>/dev/null
# 17.0 会读写 policyN/hmbird/soft_freq_min 与 soft_freq_min_ua；root 可写，
# 但原厂可能把属性设成 0400/0600，这里统一放宽。
for p in policy0 policy4 policy6 policy7; do
	for f in soft_freq_min soft_freq_min_ua; do
		a=/sys/devices/system/cpu/cpufreq/$p/hmbird/$f
		[ -e "$a" ] && chmod 0666 "$a" 2>/dev/null
	done
	# manager 的 setGovernor 写 scaling_governor；SELinux 放行见 sepolicy.rule，
	# 这里顺手把 DAC 权限也放开（原厂是 0644 root）。
	g=/sys/devices/system/cpu/cpufreq/$p/scaling_governor
	[ -e "$g" ] && chmod 0666 "$g" 2>/dev/null
done
__GAME_OPT_LOAD__
# post-fs-data 阶段可能因依赖模块未就绪而失败，manager 启动前再补一次。
load_vendor_game_opt
export LD_LIBRARY_PATH="$MODDIR/lib"
exec "$MODDIR/bin/oplusHmbirdBpfManager"
"""

INITRC = """# hmbird 用户态 manager（一加15 16.0/17.0 插件）
# 原厂 system_ext 的 rc 只在 ro.kernel.version=6.12/6.18 启动服务，且 realme
# 策略里没有 oplusHmbirdBpfManager 域；这里用 ksu 域另起一个服务。
service hmbird_userspace /system/bin/sh /data/adb/modules/hmbird_userspace/run.sh
    user root
    group root system readproc
    capabilities CHOWN DAC_OVERRIDE SYS_ADMIN SYS_MODULE NET_ADMIN SETGID SETUID SYS_NICE
    seclabel u:r:ksu:s0
    disabled
    oneshot
    socket HmbirdBpfManager seqpacket+passcred 0660 system system u:object_r:opluscvt_socket:s0

on property:sys.boot_completed=1
    start hmbird_userspace

on property:persist.sys.oplus.hmbird.bpf.scene.attached=CameraScene
    chmod 0666 /sys/devices/system/cpu/cpufreq/policy0/hmbird/soft_freq_min
    chmod 0666 /sys/devices/system/cpu/cpufreq/policy6/hmbird/soft_freq_min
    chmod 0666 /sys/devices/system/cpu/cpufreq/policy0/hmbird/soft_freq_min_ua
    chmod 0666 /sys/devices/system/cpu/cpufreq/policy6/hmbird/soft_freq_min_ua
"""

UNINSTALL_16 = """#!/system/bin/sh
setprop persist.sys.oplus.hmbird.force_version false 2>/dev/null
setprop persist.sys.oplus.hmbird.force_version_num 0 2>/dev/null
exit 0
"""

UNINSTALL_17 = """#!/system/bin/sh
setprop sys.oplus.hmbird.manager.enable 0 2>/dev/null
setprop sys.oplus.hmbird.manager.start.time.count 0 2>/dev/null
rm -f /data/adb/hm/libhmbirdm.so 2>/dev/null
exit 0
"""


def die(msg, code=2):
    print("error: %s" % msg, file=sys.stderr)
    raise SystemExit(code)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_aarch64(path, what):
    data = path.read_bytes()[:4096]
    if len(data) < 20 or data[:4] != b"\x7fELF":
        die("%s 不是 ELF：%s" % (what, path))
    if data[4] != 2 or data[5] != 1:
        die("%s 不是 64 位小端 ELF：%s" % (what, path))
    machine = int.from_bytes(data[18:20], "little")
    if machine != 183:
        die("%s 不是 AArch64（e_machine=%d）：%s" % (what, machine, path))


def check_marker(path, marker, what):
    if marker.encode() not in path.read_bytes():
        die("%s 里找不到 %r，可能拿错文件：%s" % (what, marker, path))


def patch_multimedia_clamp(data):
    """修 17.0 multimedia BPF 在 6.6 verifier 下的 unbounded 栈访问。

    只改内嵌 BPF 的 4 处 clamp 指令顺序（spill 移到分支之后），不改变程序
    语义、指令数、BTF.ext 行号或重定位。找不到就 fail-loud，避免把未修的
    libhmbirdm 当成可加载版本打进去。
    """
    out = data
    patched = 0
    for old, new in _MULTIMEDIA_CLAMP_PATCHES:
        n_old = out.count(old)
        n_new = out.count(new)
        if n_old == 1:
            out = out.replace(old, new)
            patched += 1
        elif n_new == 1:
            # 已经是修好的版本（例如未来 OTA 自带该顺序）。
            patched += 1
        else:
            die("libhmbirdm.so 的 multimedia clamp 序列不匹配"
                "（old=%d new=%d）；不是预期的 17.0 插件，或已被别的修改"
                % (n_old, n_new))
    if patched != len(_MULTIMEDIA_CLAMP_PATCHES):
        die("libhmbirdm.so 只匹配到 %d/%d 处 multimedia clamp"
            % (patched, len(_MULTIMEDIA_CLAMP_PATCHES)))
    return out


def patch_manager17(data):
    """把 17.0 stub 的 system_ext 回退路径改到模块可写目录。

    stub 通过 access()+dlopen() 打开这个绝对路径；realme 的 /system_ext 是
    只读 EROFS，模块无法把 libhmbirdm.so 放进去。两条路径都在 .rodata，
    等长覆盖后 NUL 补齐即可，不动代码和依赖。
    """
    if data.count(MGR17_OLD_PATH) != 1:
        die("17.0 manager 里没有唯一的 %r，无法改插件路径"
            % MGR17_OLD_PATH.rstrip(b"\x00").decode())
    if len(MGR17_NEW_PATH) > len(MGR17_OLD_PATH):
        die("替换路径 %r 比原路径长" % MGR17_NEW_PATH.rstrip(b"\x00").decode())
    new = MGR17_NEW_PATH + b"\x00" * (len(MGR17_OLD_PATH) - len(MGR17_NEW_PATH))
    out = data.replace(MGR17_OLD_PATH, new)
    if out.count(MGR17_NEW_PATH) != 1:
        die("17.0 manager 路径替换后校验失败")
    return out


def render(prop, version=None):
    if version is not None:
        prop = prop.replace("__VERSION__", str(version))
    return prop


def build16(manager, libs, version, out):
    plugin = PLUGIN_NAMES[version]
    stage = out / KSU_ID
    if stage.exists():
        shutil.rmtree(stage)
    for d in ("bin", "lib", "initrc"):
        (stage / d).mkdir(parents=True)
    (stage / "bin" / "oplusHmbirdBpfManager").write_bytes(manager.read_bytes())
    for name in ALL_PLUGINS:
        (stage / "lib" / name).write_bytes(libs[name].read_bytes())
    (stage / "module.prop").write_text(
        MODULE_PROP
        .replace("__ID__", KSU_ID)
        .replace("__VARIANT__", "16.0")
        .replace("__VERSION__", "0.1-r0")
        .replace("__VERSION_CODE__", "1")
        .replace("__DESCRIPTION__",
                 "一加15 16.0 的 oplusHmbirdBpfManager + libhmbird_v1/v2.so（强制 v%d）；"
                 "开机后启动 manager，配合内核内置 hmbird_II 加载 BPF 调度器。"
                 "需先刷带内置 hmbird_II 的 AK3 与 HMBIRD_EXT dtbo" % version),
        encoding="utf-8")
    (stage / "customize.sh").write_text(CUSTOMIZE_16, encoding="utf-8")
    (stage / "post-fs-data.sh").write_text(
        render(POST_FS_DATA_16.replace("__VERSION__", str(version))
               .replace("__GAME_OPT_LOAD__", GAME_OPT_LOAD)), encoding="utf-8")
    (stage / "run.sh").write_text(
        RUN_16.replace("__VERSION__", str(version))
              .replace("__GAME_OPT_LOAD__", GAME_OPT_LOAD), encoding="utf-8")
    (stage / "initrc" / "hmbird_userspace.rc").write_text(INITRC, encoding="utf-8")
    (stage / "uninstall.sh").write_text(UNINSTALL_16, encoding="utf-8")
    (stage / "sepolicy.rule").write_text(SEPOLICY, encoding="utf-8")
    for f in ("customize.sh", "post-fs-data.sh", "run.sh", "uninstall.sh"):
        (stage / f).chmod(0o755)
    (stage / "sepolicy.rule").chmod(0o644)
    (stage / "bin" / "oplusHmbirdBpfManager").chmod(0o755)
    for name in ALL_PLUGINS:
        (stage / "lib" / name).chmod(0o644)

    zip_path = out / "hmbird_userspace_ksu-6.6.118.zip"
    return _zip_stage(stage, zip_path, manager, libs, version, "16.0")


def build17(manager17, libhmbirdm, out):
    stage = out / KSU_ID
    if stage.exists():
        shutil.rmtree(stage)
    for d in ("bin", "lib", "initrc"):
        (stage / d).mkdir(parents=True)
    patched = patch_manager17(manager17.read_bytes())
    lib_patched = patch_multimedia_clamp(libhmbirdm.read_bytes())
    (stage / "bin" / "oplusHmbirdBpfManager").write_bytes(patched)
    (stage / "lib" / "libhmbirdm.so").write_bytes(lib_patched)
    (stage / "module.prop").write_text(
        MODULE_PROP
        .replace("__ID__", KSU_ID)
        .replace("__VARIANT__", "17.0")
        .replace("__VERSION__", "0.2-r0")
        .replace("__VERSION_CODE__", "2")
        .replace("__DESCRIPTION__",
                 "一加15 17.0 的 oplusHmbirdBpfManager stub + libhmbirdm.so（APEX 插件，"
                 "路径改为 /data/adb/hm）；开机后启动 manager，配合内核内置 hmbird_II。"
                 "需先刷带 17.0 kfunc/节点的 AK3 与 HMBIRD_EXT dtbo"),
        encoding="utf-8")
    (stage / "customize.sh").write_text(CUSTOMIZE_17, encoding="utf-8")
    (stage / "post-fs-data.sh").write_text(
        POST_FS_DATA_17.replace("__GAME_OPT_LOAD__", GAME_OPT_LOAD), encoding="utf-8")
    (stage / "run.sh").write_text(
        RUN_17.replace("__GAME_OPT_LOAD__", GAME_OPT_LOAD), encoding="utf-8")
    (stage / "initrc" / "hmbird_userspace.rc").write_text(INITRC, encoding="utf-8")
    (stage / "uninstall.sh").write_text(UNINSTALL_17, encoding="utf-8")
    (stage / "sepolicy.rule").write_text(SEPOLICY, encoding="utf-8")
    for f in ("customize.sh", "post-fs-data.sh", "run.sh", "uninstall.sh"):
        (stage / f).chmod(0o755)
    (stage / "sepolicy.rule").chmod(0o644)
    (stage / "bin" / "oplusHmbirdBpfManager").chmod(0o755)
    (stage / "lib" / "libhmbirdm.so").chmod(0o644)

    zip_path = out / "hmbird_userspace_ksu-6.6.118-17.zip"
    return _zip_stage(stage, zip_path, manager17, {"libhmbirdm.so": libhmbirdm},
                      17, "17.0")


def _zip_stage(stage, zip_path, manager, libs, version, variant):
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(stage.rglob("*")):
            if p.is_file():
                z.write(p, p.relative_to(stage).as_posix())

    print("已打包：%s (%d bytes)" % (zip_path, zip_path.stat().st_size))
    print("  variant %s" % variant)
    print("  manager sha256 %s" % sha256(stage / "bin" / "oplusHmbirdBpfManager"))
    for name in libs:
        print("  %s sha256 %s" % (name, sha256(stage / "lib" / name)))
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            print("  " + name)
    return zip_path


def main(argv=None):
    ap = argparse.ArgumentParser(description="打包一加15 hmbird 用户态 KernelSU 模块")
    ap.add_argument("--manager", type=pathlib.Path,
                    help="16.0 oplusHmbirdBpfManager（system_ext/bin）")
    ap.add_argument("--lib-v1", type=pathlib.Path,
                    help="libhmbird_v1.so（16.0 manager 的 DT_NEEDED）")
    ap.add_argument("--lib-v2", type=pathlib.Path,
                    help="libhmbird_v2.so（16.0 manager 的 DT_NEEDED；默认强制 v2）")
    ap.add_argument("--version", type=int, choices=(1, 2), default=2,
                    help="16.0 force_version 选哪个插件；v2 需要模块补的 8 个 hb_bpf_* kfunc")
    ap.add_argument("--manager17", type=pathlib.Path,
                    help="17.0 oplusHmbirdBpfManager（14KB stub，从 PLK110 17.0 system_ext/bin）")
    ap.add_argument("--lib-hmbirdm", type=pathlib.Path,
                    help="17.0 libhmbirdm.so（vendor.oplus.hmbird.apex/lib64）")
    ap.add_argument("--out", type=pathlib.Path, default=REPO / "out" / "hmbird-userspace")
    args = ap.parse_args(argv)

    use17 = args.manager17 is not None or args.lib_hmbirdm is not None
    if use17:
        if args.manager17 is None or args.lib_hmbirdm is None:
            die("17.0 需要同时给 --manager17 与 --lib-hmbirdm")
        if args.manager or args.lib_v1 or args.lib_v2:
            die("16.0 与 17.0 参数不能混用")
        manager17 = args.manager17.resolve()
        libhmbirdm = args.lib_hmbirdm.resolve()
        if not manager17.is_file():
            die("找不到 17.0 manager：%s" % manager17)
        if not libhmbirdm.is_file():
            die("找不到 libhmbirdm.so：%s" % libhmbirdm)
        check_aarch64(manager17, "17.0 manager")
        check_aarch64(libhmbirdm, "libhmbirdm.so")
        check_marker(manager17, "hmbird_plugin_main", "17.0 manager")
        check_marker(libhmbirdm, "hmbird_plugin_main", "libhmbirdm.so")
        check_marker(libhmbirdm, "libhmbirdm.so", "libhmbirdm.so")
        if libhmbirdm.read_bytes().count(b"\x7fELF") < 3:
            die("libhmbirdm.so 里没有内嵌的 BPF 对象，可能拿错文件：%s" % libhmbirdm)
        args.out.mkdir(parents=True, exist_ok=True)
        build17(manager17, libhmbirdm, args.out)
        return 0

    if not (args.manager and args.lib_v1 and args.lib_v2):
        die("16.0 需要 --manager/--lib-v1/--lib-v2，或改用 --manager17/--lib-hmbirdm")
    manager = args.manager.resolve()
    libs = {"libhmbird_v1.so": args.lib_v1.resolve(),
            "libhmbird_v2.so": args.lib_v2.resolve()}
    if not manager.is_file():
        die("找不到 manager：%s" % manager)
    check_aarch64(manager, "manager")
    check_marker(manager, "hmbird_plugin_main", "manager")
    for name, path in libs.items():
        if not path.is_file():
            die("找不到插件库：%s" % path)
        check_aarch64(path, "插件库 %s" % name)
        check_marker(path, "hmbird_plugin_main", "插件库 %s" % name)
        if name.encode() not in path.read_bytes():
            die("%s 里没有 SONAME %s，可能拿错文件" % (path, name))
        if name.encode() not in manager.read_bytes():
            die("manager 的 DT_NEEDED 里没有 %s" % name)

    args.out.mkdir(parents=True, exist_ok=True)
    build16(manager, libs, args.version, args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
