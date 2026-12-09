#!/usr/bin/env python3
"""把一加 15 16.0 的 hmbird 用户态插件打成 KernelSU 模块。

输入是已经解出来的两个文件（从 PLK110_16.0.10.502 的 system_ext 分区取）：

  bin/oplusHmbirdBpfManager        18.7 KB，自带 v1/v2 双版本选择
  lib64/libhmbird_v2.so            1.47 MB，默认；本仓库模块已补它多用的 8 个 kfunc
  lib64/libhmbird_v1.so            1.08 MB，仅作退回 v1 时用

输出 hmbird_userspace_ksu-6.6.118.zip。模块不写分区，开机后由 KernelSU 的
initrc 在 sys.boot_completed=1 起一个自定义服务：

  - 服务 seclabel 用 u:r:ksu:s0。realme 策略里只有 opluscvt_socket，没有
    oplusHmbirdBpfManager 域，直接 start 原厂 rc 的服务会被 init 拒绝；
  - 二进制和 .so 放在模块目录，run.sh 用 LD_LIBRARY_PATH 指过去，避免往只读
    /system_ext 里 bind mount 新文件；
  - 服务声明原厂同款 socket，system_server/HIDL 侧的 attach 才连得上。

只写普通文件，不刷机、不启动手机上的任何进程。运行时是否真的能加载 BPF，
还要真机验证；失败时看 /data/adb/modules/hmbird_userspace/run.log 和 dmesg。
"""
import argparse
import hashlib
import pathlib
import sys
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent.parent
KSU_ID = "hmbird_userspace"
PLUGIN_NAMES = {1: "libhmbird_v1.so", 2: "libhmbird_v2.so"}
ALL_PLUGINS = ("libhmbird_v1.so", "libhmbird_v2.so")

MODULE_PROP = """id=__ID__
name=风驰 hmbird 用户态（一加15 16.0 插件 / RMX5010 6.6）
version=0.1-r0
versionCode=1
author=LMQ00
description=一加15 16.0 的 oplusHmbirdBpfManager + libhmbird_v1/v2.so（强制 v__VERSION__）；开机后启动 manager，配合内核内置 hmbird_II 加载 BPF 调度器。需先刷带内置 hmbird_II 的 AK3 与 HMBIRD_EXT dtbo
"""

CUSTOMIZE = """#!/system/bin/sh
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


# v2 插件比 v1 多调这 8 个 kfunc；模块没补的话 BPF 调度器会在 verifier 阶段失败。
for s in hb_bpf_boost_soft_min_freq hb_bpf_cfg_busy_pct_get hb_bpf_cfg_hmbird_feat_get \
	 hb_bpf_get_topapp_boost_tbl hb_bpf_kick_cpu_if_idle hb_bpf_lpm_disallow_touch \
	 hb_bpf_sched_hook_excuting hb_bpf_task_prio_type; do
	grep -qw "$s" /proc/kallsyms 2>/dev/null || \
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

POST_FS_DATA = """#!/system/bin/sh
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
exit 0
"""

RUN = """#!/system/bin/sh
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
done
export LD_LIBRARY_PATH="$MODDIR/lib"
exec "$MODDIR/bin/oplusHmbirdBpfManager"
"""

INITRC = """# hmbird 用户态 manager（一加15 16.0 插件）
# 原厂 system_ext 的 rc 只在 ro.kernel.version=6.12/6.18 启动服务，且 realme
# 策略里没有 oplusHmbirdBpfManager 域；这里用 ksu 域另起一个服务。
service hmbird_userspace /system/bin/sh /data/adb/modules/hmbird_userspace/run.sh
    user root
    group root system readproc
    capabilities CHOWN SYS_ADMIN NET_ADMIN SETGID SETUID
    seclabel u:r:ksu:s0
    disabled
    socket HmbirdBpfManager seqpacket+passcred 0660 system system u:object_r:opluscvt_socket:s0

on property:sys.boot_completed=1
    start hmbird_userspace

on property:persist.sys.oplus.hmbird.bpf.scene.attached=CameraScene
    chmod 0666 /sys/devices/system/cpu/cpufreq/policy0/hmbird/soft_freq_min
    chmod 0666 /sys/devices/system/cpu/cpufreq/policy6/hmbird/soft_freq_min
"""

UNINSTALL = """#!/system/bin/sh
setprop persist.sys.oplus.hmbird.force_version false 2>/dev/null
setprop persist.sys.oplus.hmbird.force_version_num 0 2>/dev/null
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


def build(manager, libs, version, out):
    plugin = PLUGIN_NAMES[version]
    stage = out / KSU_ID
    if stage.exists():
        import shutil
        shutil.rmtree(stage)
    for d in ("bin", "lib", "initrc"):
        (stage / d).mkdir(parents=True)
    (stage / "bin" / "oplusHmbirdBpfManager").write_bytes(manager.read_bytes())
    for name in ALL_PLUGINS:
        (stage / "lib" / name).write_bytes(libs[name].read_bytes())
    (stage / "module.prop").write_text(
        MODULE_PROP.replace("__ID__", KSU_ID).replace("__VERSION__", str(version)),
        encoding="utf-8")
    (stage / "customize.sh").write_text(CUSTOMIZE, encoding="utf-8")
    (stage / "post-fs-data.sh").write_text(
        POST_FS_DATA.replace("__VERSION__", str(version)),
        encoding="utf-8")
    (stage / "run.sh").write_text(RUN.replace("__VERSION__", str(version)), encoding="utf-8")
    (stage / "initrc" / "hmbird_userspace.rc").write_text(INITRC, encoding="utf-8")
    (stage / "uninstall.sh").write_text(UNINSTALL, encoding="utf-8")
    for f in ("customize.sh", "post-fs-data.sh", "run.sh", "uninstall.sh"):
        (stage / f).chmod(0o755)
    (stage / "bin" / "oplusHmbirdBpfManager").chmod(0o755)
    for name in ALL_PLUGINS:
        (stage / "lib" / name).chmod(0o644)

    zip_path = out / ("hmbird_userspace_ksu-6.6.118.zip")
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(stage.rglob("*")):
            if p.is_file():
                z.write(p, p.relative_to(stage).as_posix())

    print("已打包：%s (%d bytes)" % (zip_path, zip_path.stat().st_size))
    print("  manager sha256 %s" % sha256(manager))
    for name in ALL_PLUGINS:
        print("  %s sha256 %s" % (name, sha256(libs[name])))
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            print("  " + name)
    return zip_path


def main(argv=None):
    ap = argparse.ArgumentParser(description="打包一加15 16.0 hmbird 用户态 KernelSU 模块")
    ap.add_argument("--manager", required=True, type=pathlib.Path,
                    help="oplusHmbirdBpfManager（16.0 system_ext/bin）")
    ap.add_argument("--lib-v1", required=True, type=pathlib.Path,
                    help="libhmbird_v1.so（manager 的 DT_NEEDED）")
    ap.add_argument("--lib-v2", required=True, type=pathlib.Path,
                    help="libhmbird_v2.so（manager 的 DT_NEEDED；默认强制 v2）")
    ap.add_argument("--version", type=int, choices=(1, 2), default=2,
                    help="force_version 选哪个插件；v2 需要模块补的 8 个 hb_bpf_* kfunc")
    ap.add_argument("--out", type=pathlib.Path, default=REPO / "out" / "hmbird-userspace")
    args = ap.parse_args(argv)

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
    build(manager, libs, args.version, args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
