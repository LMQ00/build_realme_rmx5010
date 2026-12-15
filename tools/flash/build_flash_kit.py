#!/usr/bin/env python3
"""组装 RMX5010 的可刷组合（内核 + DTBO + 用户态 manager）并生成刷写清单。

hmbird_II 已编进 vmlinux，不再有独立 KO/模块。

输入：
  --stock-dtbo        设备当前/OTA 里的原厂 dtbo.img
  --ak3               enable_hmbird_ext=true 构建出的 AK3 zip
  --hmbird-userspace  hmbird 用户态 KernelSU 模块 zip（manager + libhmbird_v1/v2）

输出目录里会有：
  dtbo_hmbird_ext.img     注入 HMBIRD_OGKI + HMBIRD_EXT 的 dtbo（默认补零到原镜像大小）
  <AK3 原文件名>          原样复制的内核包
  <模块原文件名>          原样复制的 KernelSU 模块
  sha256sums.txt          所有产物与输入的哈希
  FLASH.md                逐分区、逐步骤的刷写清单与开机验证命令

只写普通文件，不调用 fastboot，不碰任何分区。dtbo 注入需要 dtc >= 1.7.1。
"""
import argparse
import hashlib
import importlib.util
import pathlib
import re
import shutil
import struct
import subprocess
import sys
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent.parent
DTBO_TOOL = REPO / "tools" / "dtbo" / "patch_hmbird_dtbo.py"

BASELINE_VERSION = "6.6.118-android15-8-g9bc34d5b0c79-abogki537459655-4k"
BASELINE_AK3 = "AK3_35262_realme_GT7pro_BakaSU.zip"
BASELINE_DTBO = "dtbo_hmbird_full_fit.img"
BASELINE_LZ4 = "LZ4KDS_module_realme_GT7pro.zip"


def die(msg, code=2):
    print("error: %s" % msg, file=sys.stderr)
    raise SystemExit(code)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def inspect_ak3(path):
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        die("%s 不是 zip" % path)
    names = set(z.namelist())
    if "anykernel.sh" not in names:
        die("%s 里没有 anykernel.sh，不是 AnyKernel3 包" % path)
    script = z.read("anykernel.sh").decode("utf-8", "replace")
    if not any(n.endswith(".7z") for n in names):
        die("%s 里没有 7z 内核负载" % path)
    # CI 在 enable_hmbird_ext=true 的 AK3 里写这个标记；旧的 =m 构建没有，
    # 会生成“内置 hmbird_II”的错误清单，直接拒绝。
    if "hmbird_builtin.txt" not in names:
        die("%s 不是内置 hmbird_II 的 AK3（缺 hmbird_builtin.txt 标记）" % path)
    marker = z.read("hmbird_builtin.txt").decode("utf-8", "replace")
    if "CONFIG_OPLUS_BSP_SCHED_EXT=y" not in marker:
        die("%s 的 hmbird_builtin 标记不是 =y" % path)
    if "tools/ak3-core.sh" not in names and "tools/ak3-loader" not in names:
        die("%s 里没有 AK3 后端（tools/ak3-core.sh 或 tools/ak3-loader）" % path)
    if "do.devicecheck=0" not in script:
        print("warning: AK3 没关 devicecheck，刷入时可能被机型校验拦住", file=sys.stderr)
    # walt_init_mode：老包（walt2 及更早）没有这一行，按 full 处理；新包由 CI
    # 按变体写入。未知取值直接拒绝，避免把错误的对照包标成可用版本。
    walt_mode = "full"
    m = re.search(r"^walt_init_mode=(.+)$", marker, re.M)
    if m:
        walt_mode = m.group(1).strip()
    if walt_mode not in WALT_VARIANTS:
        die("%s 的 walt_init_mode=%s 不是已知变体（%s）"
            % (path, walt_mode, "、".join(WALT_VARIANTS)))
    seg_disable = "none"
    m = re.search(r"^walt_seg_disable=(.+)$", marker, re.M)
    if m:
        seg_disable = m.group(1).strip()
    # 老包没有 walt_cycle_counter / walt_compile_only 行：用模式与段列表兜底。
    cycle_skipped = (
        walt_mode == "skip-cycle-wait"
        or "walt_cycle_counter=skipped" in marker
        or "cycle-counter" in seg_disable.split(",")
    )
    compile_only = (
        walt_mode in ("compile-only", "no-exports", "no-exports-hollow")
        or "walt_compile_only=y" in marker
    )
    no_exports = (walt_mode in ("no-exports", "no-exports-hollow")
                  or "walt_no_exports=y" in marker)
    vendor_ko = "stock" if "walt_vendor_ko=stock" in marker else "hollow"
    crc_align = walt_mode == "crc-align" or "walt_crc_align=y" in marker
    panic_capture = "panic_capture=y" in marker
    return {"path": str(path), "sha256": sha256(path), "bytes": path.stat().st_size,
            "walt_init_mode": walt_mode, "walt_seg_disable": seg_disable,
            "cycle_counter_skipped": cycle_skipped,
            "compile_only": compile_only, "no_exports": no_exports,
            "vendor_ko": vendor_ko, "crc_align": crc_align,
            "panic_capture": panic_capture}


def inspect_userspace_ksu(path):
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        die("%s 不是 zip" % path)
    names = set(z.namelist())
    if "module.prop" not in names:
        die("%s 里没有 module.prop，不是 KernelSU 模块" % path)
    prop = z.read("module.prop").decode("utf-8", "replace")
    if "id=hmbird_userspace" not in prop:
        die("%s 的 module.prop id 不是 hmbird_userspace" % path)
    if "bin/oplusHmbirdBpfManager" not in names:
        die("%s 缺少 bin/oplusHmbirdBpfManager" % path)
    if "lib/libhmbirdm.so" in names:
        # 17.0：stub 的 /system_ext 回退路径已被改成 /data/adb/hm。
        stub = z.read("bin/oplusHmbirdBpfManager")
        if b"/data/adb/hm/libhmbirdm.so\x00" not in stub:
            die("%s 的 17.0 manager stub 没改成 /data/adb/hm/libhmbirdm.so" % path)
        variant = "17.0"
    else:
        for name in ("lib/libhmbird_v1.so", "lib/libhmbird_v2.so"):
            if name not in names:
                die("%s 缺少 %s（16.0 manager 的 DT_NEEDED 同时要 v1/v2）" % (path, name))
        variant = "16.0"
    return {"path": str(path), "sha256": sha256(path),
            "bytes": path.stat().st_size, "variant": variant}


def inspect_lz4_ksu(path):
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        die("%s 不是 zip" % path)
    names = set(z.namelist())
    prop = z.read("module.prop").decode("utf-8", "replace") if "module.prop" in names else ""
    if not re.search(r"^id=lz4kds$", prop, re.M):
        die("%s 的 module.prop id 不是 lz4kds" % path)
    ko = "payload/oplus_bsp_hybridswap_zram.ko"
    if ko not in names:
        die("%s 里没有 %s" % (path, ko))
    data = z.read(ko)
    if data[:4] != b"\x7fELF":
        die("%s 里的 KO 不是 ELF" % path)
    if struct.unpack_from("<H", data, 0x12)[0] != 183:
        die("%s 里的 KO 不是 AArch64（e_machine != 183）" % path)
    return {"path": str(path), "sha256": sha256(path), "bytes": path.stat().st_size}


def _load_dtbo_tool():
    spec = importlib.util.spec_from_file_location("patch_hmbird_dtbo", DTBO_TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def verify_dtbo(path, project_id, version_type, config_type):
    mod = _load_dtbo_tool()
    data = pathlib.Path(path).read_bytes()
    magic, total, hs, es, count, off, page, ver = struct.unpack_from(">8I", data, 0)
    if magic != mod.DTBO_MAGIC:
        die("%s 不是 DTBO" % path)
    if total > len(data):
        die("%s 的 total_size 超过文件大小" % path)
    targets = []
    for i in range(count):
        size, eoff = struct.unpack_from(">II", data, off + i * es)
        blob = data[eoff:eoff + size]
        props = mod.fdt_root_props(blob)
        pid = None
        raw = props.get("oplus,project-id")
        if raw and len(raw) >= 4:
            pid = struct.unpack(">I", raw[:4])[0]
        if pid != project_id:
            continue
        tree = mod.fdt_tree(blob)
        nodes = {}
        for npath, nprops in tree.items():
            for node in ("version_type", "config_type"):
                suffix = "/oplus,hmbird/" + node
                if npath.endswith(suffix) and "type" in nprops:
                    nodes[node] = nprops["type"].rstrip(b"\x00").decode("utf-8", "replace")
        if version_type:
            if nodes.get("version_type") != version_type:
                die("entry %d 的 version_type 不是 %s" % (i, version_type))
        if config_type:
            if nodes.get("config_type") != config_type:
                die("entry %d 的 config_type 不是 %s" % (i, config_type))
        targets.append({"entry": i, "nodes": nodes})
    if not targets:
        die("%s 里没有 oplus,project-id=0x%x 的 entry" % (path, project_id))

    # 刷机用 dtbo 必须保留 AVBf footer，且 footer.original_image_size / hash
    # descriptor image_size 要与新 total_size 一致，否则 bootloader 会按旧尺寸截断。
    foot = data[-64:]
    if foot[:4] != b"AVBf":
        die("%s 缺少 AVBf footer（不能用精确 total_size 镜像刷机）" % path)
    orig = struct.unpack_from(">Q", foot, 12)[0]
    if orig != total:
        die("%s 的 AVBf.original_image_size=%d 与 header total_size=%d 不一致" % (path, orig, total))
    voff = struct.unpack_from(">Q", foot, 20)[0]
    auth = struct.unpack_from(">Q", data, voff + 12)[0]
    desc_off = struct.unpack_from(">Q", data, voff + 96)[0]
    desc_size = struct.unpack_from(">Q", data, voff + 104)[0]
    p = voff + 256 + auth + desc_off
    end = p + desc_size
    checked = False
    while p + 16 <= end:
        tag = struct.unpack_from(">Q", data, p)[0]
        following = struct.unpack_from(">Q", data, p + 8)[0]
        if tag == 0:
            break
        if tag == 2:
            image_size = struct.unpack_from(">Q", data, p + 16)[0]
            alg = data[p + 24:p + 56].split(b"\x00")[0].decode()
            pn, salt_len, digest_len = struct.unpack_from(">III", data, p + 56)
            name_off = p + 132
            name = data[name_off:name_off + pn]
            salt = data[name_off + pn:name_off + pn + salt_len]
            digest = data[name_off + pn + salt_len:name_off + pn + salt_len + digest_len]
            if name == b"dtbo":
                if image_size != total:
                    die("%s 的 dtbo hash descriptor image_size=%d 与 total_size=%d 不一致"
                        % (path, image_size, total))
                calc = hashlib.new(alg, salt + data[:total]).digest()
                if calc != digest:
                    die("%s 的 dtbo hash descriptor 摘要不匹配" % path)
                checked = True
                break
        p += 16 + following
    if not checked:
        die("%s 里没有 dtbo hash descriptor，无法确认 AVB 尺寸" % path)
    return {
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "total_size": total,
        "entries": count,
        "targets": targets,
    }


def inject_dtbo(stock, out, project_id, version_type, config_type, dtc, pad_to):
    if not DTBO_TOOL.is_file():
        die("找不到 %s" % DTBO_TOOL)
    cmd = [
        sys.executable,
        str(DTBO_TOOL),
        "--input", str(stock),
        "--output", str(out),
        "--project-id", hex(project_id),
        "--type", version_type,
        "--config-type", config_type,
        "--dtc", dtc,
    ]
    if pad_to:
        cmd += ["--pad-to", str(pad_to)]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if proc.returncode != 0:
        die("dtbo 注入失败（dtc 必须 >= 1.7.1）:\n%s" % proc.stdout.strip(), proc.returncode)
    return proc.stdout.strip()


def _fmt_size(n):
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return "%d %s" % (n, unit) if unit == "B" else "%.1f %s" % (n, unit)
        n /= 1024.0


def render_manifest(ctx):
    ak3_name = pathlib.Path(ctx["ak3"]["path"]).name
    userspace_name = pathlib.Path(ctx["userspace"]["path"]).name if ctx.get("userspace") else ""
    if ctx.get("lz4"):
        lz4_name = pathlib.Path(ctx["lz4"]["path"]).name
        lz4_line = "%s  %s" % (ctx["lz4"]["sha256"], lz4_name)
        lz4_row = "| 内存压缩（可选） | `%s` | LZ4KDS KernelSU 模块，early-init 接管 zram；不写分区 |" % lz4_name
    else:
        lz4_name = "（未纳入）"
        lz4_line = "LZ4KDS 未纳入本 kit"
        lz4_row = "| 内存压缩（可选） | 未纳入 | 可单独安装 LZ4KDS 模块 |"
    node_lines = []
    for t in ctx["dtbo"]["targets"]:
        n = t["nodes"]
        node_lines.append("- dtbo entry %d：`version_type=%s`，`config_type=%s`"
                          % (t["entry"], n.get("version_type", "缺失"),
                             n.get("config_type", "缺失")))
    nodes = "\n".join(node_lines)
    userspace_variant = ctx["userspace"].get("variant", "16.0") if ctx.get("userspace") else ""
    userspace_row = ("| 风驰用户态 | `%s` | %s manager + 插件库，"
                     "boot_completed 起 manager；不写分区 |"
                     % (userspace_name, userspace_variant)) if userspace_name else ""
    userspace_line = ("userspace %s  %s" % (ctx["userspace"]["sha256"], userspace_name)
                      if userspace_name else "userspace 未纳入")
    userspace_step = """### 第 3 步：风驰用户态（%s manager + 插件库）

```bash
adb push %s /sdcard/
```

在 BakaSU/KernelSU 管理器里安装，重启。模块把 `oplusHmbirdBpfManager` 与插件库
放到 `/data/adb/modules/hmbird_userspace/`，由模块自己的 initrc 在
`sys.boot_completed=1` 启动 manager。%s

```bash
adb shell 'su -c "tail -n 60 /data/adb/modules/hmbird_userspace/run.log"'
# 最后一次 start 之后不应再出现 "Cannot find member cgroup_init in kernel BTF" / -95
# 出现就说明内核还是旧 AK3（struct_ops BTF 缺 cgroup_init），与本清单的 AK3 不符
adb shell 'su -c "cat /proc/sys/hmbird/common/hmbird_manager_register"'
# 期望不是 none，形如 oplusHmbirdBpfM <pid>（comm 只有 15 字节）
adb shell 'su -c "cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor"'
# 期望 hmbird
```
""" % (
        userspace_variant if userspace_name else "（未纳入）",
        userspace_name,
        "17.0 manager 的插件路径已改到 `/data/adb/hm/libhmbirdm.so`（stub 只认 APEX/"
        "system_ext 固定路径，realme 的 /system_ext 只读；这是打包期等长字符串替换，"
        "不改 vendor 分区）。" if userspace_variant == "17.0" else
        "16.0 模块同时装 `libhmbird_v1.so`/`libhmbird_v2.so`，由 "
        "`persist.sys.oplus.hmbird.force_version_num` 选择。",
    ) if userspace_name else "### 第 3 步：风驰用户态（未纳入本 kit）\n\n本 kit 没带 hmbird_userspace 模块，manager 不会启动。\n"
    return """# RMX5010（realme GT7 Pro）刷写清单

本清单由 `tools/flash/build_flash_kit.py` 生成。文件只在电脑上组装，命令由你
在手机上执行；仓库不刷机。

## 0. 这套组合是什么

| 组成 | 文件 | 作用 |
|---|---|---|
| DTBO | `dtbo_hmbird_ext.img` | 注入 `version_type=HMBIRD_OGKI` 与 `config_type=HMBIRD_EXT` |
| 内核 | `%s` | sched_ext 内核；**hmbird_II（kfunc/调速器/sysctl）已编进 vmlinux**，不再有独立 KO |
%s
%s

校验和：

```text
dtbo       %s  dtbo_hmbird_ext.img
AK3        %s  %s
%s
%s
```

`dtbo_hmbird_ext.img` 的 DTBO total_size=%d，文件 %s（整分区）；
`0x703000` 的 AVB0 尾部保留，AVBf.original_image_size 与 dtbo hash
descriptor 的 image_size/摘要已更新（签名不重签，设备必须已关闭 AVB 验证）。
目标 entry：

%s

## 1. 刷前准备

1. bootloader 已解锁，AVB 验证已关闭（改 dtbo 会破坏原厂签名）。
2. 备份 boot / init_boot / dtbo / vendor_boot / vendor_dlkm：

```bash
adb shell 'su -c "mkdir -p /sdcard/rmx5010-backup"'
for p in boot init_boot dtbo vendor_boot vendor_dlkm; do
  adb shell "su -c \\"dd if=/dev/block/by-name/${p}\\$(getprop ro.boot.slot_suffix) of=/sdcard/rmx5010-backup/${p}.img\\""
  adb pull "/sdcard/rmx5010-backup/${p}.img" "./rmx5010-backup-${p}.img"
done
```

3. 先确认当前槽位：`fastboot getvar current-slot`。

## 2. 刷写顺序

| 顺序 | 刷什么 | 落点 | 方式 |
|---|---|---|---|
| 1 | `dtbo_hmbird_ext.img` | `dtbo`（A/B） | `fastboot flash dtbo dtbo_hmbird_ext.img` |
| 2 | `%s` | `boot` / `init_boot` | BakaSU/KernelSU 管理器刷 AK3 zip |
| 3 | `%s` | 不写分区 | 管理器安装用户态模块 |
%s
### 第 1 步：DTBO

```bash
fastboot flash dtbo dtbo_hmbird_ext.img
fastboot reboot bootloader
```

### 第 2 步：内核（含内置 hmbird_II）

把 `%s` 推到手机，在 BakaSU/KernelSU 管理器里“安装 → 从本地安装”，重启。
它只写 boot/init_boot；hmbird_II 已编进内核，**不需要再装 hmbird_II 模块**。
内核没起来不要继续装用户态模块。

%s

## 3. 回滚

1. 管理器卸载 `hmbird_userspace`（和可选的 LZ4KDS）模块，重启。
2. 回刷备份：

```bash
fastboot flash dtbo ./rmx5010-backup-dtbo.img
fastboot flash boot ./rmx5010-backup-boot.img
fastboot flash init_boot ./rmx5010-backup-init_boot.img
fastboot flash vendor_boot ./rmx5010-backup-vendor_boot.img
fastboot flash vendor_dlkm ./rmx5010-backup-vendor_dlkm.img
fastboot reboot
```

## 4. 开机验证

```bash
adb shell cat /proc/device-tree/soc/oplus,hmbird/version_type/type   # HMBIRD_OGKI
adb shell cat /proc/device-tree/soc/oplus,hmbird/config_type/type    # HMBIRD_EXT
adb shell uname -r
adb shell su -c 'ls /proc/sys/hmbird_II; cat /proc/sys/hmbird_II/busy_pct; cat /proc/sys/hmbird_II/scx_enabled'
adb shell su -c 'cat /proc/sys/hmbird_II/uclamp_ctrl; ls /proc/sys/hmbird_Camera/camera_sub_scene /proc/sys/hmbird_Camera/kswapd0_boost /proc/oplus_hmbird/params_backup'
adb shell su -c 'cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor'  # hmbird
adb shell su -c 'cat /proc/sys/hmbird/common/hmbird_manager_register'           # 非 none
adb shell su -c 'cat /data/adb/modules/hmbird_userspace/run.log'
adb shell su -c 'dmesg | grep -Ei "hmbird|sched_ext|scx|sched_walt|WALT" | tail -80'
adb shell su -c 'lsmod | grep sched_walt; ls /proc/sys/walt; cat /sys/devices/system/cpu/cpufreq/policy0/scaling_available_governors'
```

- **WALT 已换成内核内实现**：`lsmod` 里 `sched_walt` 的 `Used by` 必须是
  **0**（vendor_boot 的 `modules.dep` 把 `ufs_qcom` 等硬挂在它上面，所以本版
  让 insmod 成功、只跳过 init 并摘掉导出）；`dmesg` 有
  `sched_walt: vendor copy loaded without init`；`/proc/sys/walt` 存在；
  `scaling_available_governors` 仍含 `walt`。若 `Used by` 非 0 或没有那条
  日志，说明 AK3 不是本版（或 `CONFIG_SCHED_WALT` 没生效），不要继续 attach。
- attach 后的崩溃判据用 `/data/persist_log/backup/SYSTEM_LAST_KMSG.txt`
  （本机 pstore 的 `console-ramoops-0` 是损坏副本，`persist...panic.count`
  对这条路径不自增）；稳定判据是 10 分钟内 `boot_id`/`uptime` 不重置。
  窗口与下一步见 `patch/walt612/WALT_VERIFY.md`。
- `/proc/sys/hmbird_II` 与 `busy_pct` 存在 = 内置 hmbird_II 已初始化；
  17.0 还要有 `hmbird_II/uclamp_ctrl`、`hmbird_Camera/camera_sub_scene`、
  `hmbird_Camera/kswapd0_boost`、`oplus_hmbird/params_backup`，缺一个说明
  AK3 还是 16.0 节点集；
- `scaling_governor=hmbird`、`manager_register` 非 none 只说明 manager 注册；
  还要 `cat /proc/sys/hmbird_II/scx_enabled` 为 1，且
  `/proc/oplus_hmbird/scene_stat` 里 hmbird_II 的 load_ret=1，才算 BPF
  调度器真的加载（load_ret=-6 / scx_enabled=0 时 governor 不会切）。
- run.log 出现 `not found in kernel or module BTFs` 说明 kfunc 又没暴露，先查
  `CONFIG_OPLUS_BSP_SCHED_EXT=y` 与 `System.map`。
- run.log 出现 `Cannot find member cgroup_init in kernel BTF` 或
  `failed to load BPF skeleton ...: -95` 说明内核还是旧 AK3（`struct sched_ext_ops`
  的 cgroup 字段没进 BTF），换本清单的 AK3 重刷；这不是用户态/SELinux 问题。
- run.log 出现 `failed to find kernel BTF type ID of 'hmbird_feature_update'` /
  `'hmbird_busy_pct_update'` / `'hmbird_uclamp_ctrl_update'` /
  `'hmbird_update_camera_sub_scene'` = 内核缺对应 tp_btf tracepoint；
  17.0 还需要 `hmbird_task_can_run_on_rq`/`hmbird_dispatch_enqueue_locked`/
  `hmbird_feature_params_update`/`hmbird_config_cam_task_effect` 四个 event；
  `reg type unsupported for arg#...` 或 `bpf_rcu_read_unlock is missing` =
  6.6 verifier 子程序语义未回移。两者都会让 skeleton -22，需要带修复的新 AK3。
- run.log 出现 `R? unbounded memory access` / `failed to load ...: -13` =
  6.6 标量边界比 6.12 粗（boost/load 表下标被当成无界），需要带
  `verifier_jne_bounds.patch` 的新 AK3；`multimedia_tick` 的 load 表下标
  仍可能单独失败，届时看 hmbird_II 是否已 load_ret=1。
- 相机场景：只有 `burstcapture`(90) 是 `hmbird state=true`；4K60(50)
  `state=false`，不能用来判 hmbird。看 `/proc/oplus_hmbird/scene_stat` 与
  `/sys/devices/system/cpu/cpufreq/policy*/hmbird/soft_freq_*`。
- realme 的迅驰闪拍/普通连拍与 `burstcapture` 之间离线没有找到映射；若
  `scene.attached=none`，先看相机侧是否上报 `sceneId=burstcapture`，不要只改 XML。
- hmbird 不是常驻调频：空载 governor 可能是 walt；`scx_enabled=1` 只说明
  struct_ops 已挂载。真正场景要看 `sys_hummingbird_scene_config.xml` 的
  `<hmbird state="true">` 或游戏/云控下发的 scene；当前 ROM XML 只有相机
  burstcapture，游戏 scene 不在包内。进游戏/相机 burst 后再判 governor。
- 游戏场景：OTA 的 `sys_game_manager_config.json` 没有 hmbird 字段；游戏只能靠
  RUS 云 XML 复用 id=10/20/30/40 槽位（需 packagename+activity+delay），或把
  本地 XML 合并到 `/my_product/etc/extension/sys_hummingbird_scene_config.xml`。
  RUS 返回非空时本地文件会被忽略；改 model/SoC 骗云控未验证，不要当确定方案。

### 4.1 WALT 首启判据（第一屏，刷完第 2 步先只看这一节）

本版把 6.12 WALT 编进 vmlinux（`CONFIG_SCHED_WALT=y`），厂商 `sched-walt.ko`
只做空心化。**先确认能过第一屏，再谈 hmbird 是否生效**；刷后 60–90 s 内：

| # | 判据 | 命令（只读） | 期望 |
|---|---|---|---|
| 1 | 第一屏是否过 | 看屏幕 / `adb devices -l` | 60–90 s 内出现设备；屏幕不再停在一屏 |
| 2 | UFS/LPM 加载（空心化没断依赖链） | `adb shell su -c 'grep -E "^(ufs_qcom|qcom_lpm) " /proc/modules'` | 两行都在 |
| 3 | WALT 早期初始化走到哪一步 | `adb shell su -c 'dmesg | grep -E "walt: (init registered|early init done|scheduler takeover done)"'` | full 包三条都在，且 `init_only=0` |
| 4 | WALT 已接管调度 | `adb shell su -c 'ls /proc/sys/walt; cat /proc/sys/walt/sched_ravg_window; cat /sys/devices/system/cpu/cpufreq/policy0/scaling_available_governors'` | `/proc/sys/walt` 在、窗口 20000000、available governors 里有 `walt` |

60–90 s 没有 adb、屏幕 2 min 无变化、第 2 项缺一行，按第 3 节回退，不要再等。
**最短回退是恢复 boot 分区**（已验证两次）：`fastboot flash boot
<备份>.img`，dtbo / vendor_boot 不用动。

<!-- WALT_VARIANT_CRITERIA -->

## 5. 已知边界

- 内置 hmbird_II 用 late_initcall；如果开机早期 dmesg 出现
  `hmbird: sched_ext[init] ... failed`，先查 dtbo `config_type` 与 sched_ext 符号。
- `hb_bpf_boost_soft_min_freq` 仍是安全空实现，topapp boost 表恒空；v2 的
  相机软最低频/top-app boost/LPM 不会生效。`hb_bpf_kick_cpu_if_idle` 已改为
  复用 sched_ext 的 `SCX_KICK_IDLE`（irq_work 延迟取目标 rq 锁），用于唤醒
  目标 idle CPU 进入 `balance_scx()->dispatch()`，不再是空实现。
- 原厂 vendor_boot 的 KO 靠 `CONFIG_MODULE_FORCE_LOAD` 以 taint 方式加载，
  不是 ABI 兼容；保留 boot/dtbo 回退方案。
""" % (
        ak3_name,
        userspace_row,
        lz4_row,
        ctx["dtbo"]["sha256"],
        ctx["ak3"]["sha256"], ak3_name,
        userspace_line,
        lz4_line,
        ctx["dtbo"]["total_size"], _fmt_size(ctx["dtbo"]["bytes"]),
        nodes,
        ak3_name,
        userspace_name,
        "| 4 | `%s` | 不写分区 | 管理器安装（可选） |\n" % lz4_name if ctx.get("lz4") else "",
        ak3_name,
        userspace_step,
    )


def apply_walt_variant(manifest, info):
    """按 AK3 的 walt_init_mode 改写 FLASH.md 的 WALT 首启预期与判据。"""
    mode = info["walt_init_mode"]
    text = WALT_VARIANT_TEXT[mode]
    summary = WALT_VARIANT_SUMMARY.get(mode)
    if summary:
        manifest = manifest.replace(
            "不再有独立 KO |", "不再有独立 KO；%s |" % summary, 1)
    manifest = manifest.replace(
        "full 包三条都在，且 `init_only=0`", text["row3"], 1)
    manifest = manifest.replace(
        "WALT 已接管调度", text["row4_label"], 1)
    manifest = manifest.replace(
        "`/proc/sys/walt` 在、窗口 20000000、available governors 里有 `walt`",
        text["row4"], 1)
    manifest = manifest.replace(DEFAULT_ROW2, text.get("row2", DEFAULT_ROW2), 1)
    intro = ("本版把 6.12 WALT 编进 vmlinux（`CONFIG_SCHED_WALT=y`），厂商 `sched-walt.ko`\n"
             "只做空心化。")
    if mode == "no-exports":
        manifest = manifest.replace(
            intro,
            "本版把 6.12 WALT 编进 vmlinux，但**不导出**它的符号、也**不初始化**\n"
            "（`CONFIG_WALT_NO_EXPORTS=y` + `CONFIG_WALT_COMPILE_ONLY=y`）；厂商\n"
            "`sched-walt.ko` **保持 stock、不空心化**。", 1)
    elif mode == "no-exports-hollow":
        manifest = manifest.replace(
            intro,
            "本版把 6.12 WALT 编进 vmlinux，但**不导出**它的符号、也**不初始化**；\n"
            "厂商 `sched-walt.ko` 仍**空心化**（insmod 成功、跳过 init、摘掉导出）。", 1)
    elif mode == "crc-align":
        manifest = manifest.replace(
            intro,
            "本版把 6.12 WALT 编进 vmlinux 并接管调度，导出保留；链接后把 29 个\n"
            "同名导出的 CRC 对齐厂商 `sched-walt.ko`，厂商 KO 仍空心化。", 1)
    criteria = text["criteria"]
    seg_off = info.get("walt_seg_disable", "none")
    if mode == "segmented" and seg_off and seg_off != "none":
        criteria += ("\n本包 `walt_seg_disable=%s`：被关掉的段不执行，第 3 项应看到\n"
                     "`walt: segment skipped: ...`；关 `sysctl-debugfs` 时 "
                     "`/proc/sys/walt` 不存在。\n" % seg_off)
    manifest = manifest.replace("<!-- WALT_VARIANT_CRITERIA -->", criteria, 1)
    # “WALT 已换成内核内实现”与“空载 governor”两段按 full 写：不注册 governor
    # 的变体照原文检查会把正确的对照包判成“不是本版”。
    original_impl = (
        "`/proc/sys/walt` 存在；\n"
        "  `scaling_available_governors` 仍含 `walt`。若 `Used by` 非 0 或没有那条\n"
        "  日志，说明 AK3 不是本版（或 `CONFIG_SCHED_WALT` 没生效），不要继续 attach。")
    original_bullet = (
        "- **WALT 已换成内核内实现**：`lsmod` 里 `sched_walt` 的 `Used by` 必须是\n"
        "  **0**（vendor_boot 的 `modules.dep` 把 `ufs_qcom` 等硬挂在它上面，所以本版\n"
        "  让 insmod 成功、只跳过 init 并摘掉导出）；`dmesg` 有\n"
        "  `sched_walt: vendor copy loaded without init`；`/proc/sys/walt` 存在；\n"
        "  `scaling_available_governors` 仍含 `walt`。若 `Used by` 非 0 或没有那条\n"
        "  日志，说明 AK3 不是本版（或 `CONFIG_SCHED_WALT` 没生效），不要继续 attach。")
    if mode == "init-only":
        manifest = manifest.replace(
            original_impl,
            "`/proc/sys/walt` 存在（早期初始化已跑），但\n"
            "  `scaling_available_governors` 里**没有** `walt`（本包不注册 walt governor）。\n"
            "  若 `Used by` 非 0 或没有那段日志，说明 AK3 不是本版（或\n"
            "  `CONFIG_SCHED_WALT` 没生效），不要继续 attach。")
    elif mode == "compile-only":
        manifest = manifest.replace(
            original_impl,
            "`/proc/sys/walt` **不存在**、\n"
            "  `scaling_available_governors` 里**没有** `walt`（本包不注册 initcall、\n"
            "  不跑任何早期初始化，也不注册 governor）。若 `Used by` 非 0 或没有\n"
            "  那条日志，说明 AK3 不是本版（或 `CONFIG_SCHED_WALT` 没生效），\n"
            "  不要继续 attach。")
    elif mode == "no-exports":
        manifest = manifest.replace(
            original_bullet,
            "- **本包没有让 in-tree WALT 接管**：厂商 `sched-walt.ko` **原样运行**\n"
            "  （本包不空心化），`lsmod` 里 `sched_walt` 的 `Used by` 应为非 0\n"
            "  （consumer 绑厂商模块）；dmesg **没有**\n"
            "  `vendor copy loaded without init`；`/proc/sys/walt` 存在；\n"
            "  `scaling_available_governors` 仍含 `walt`。in-tree WALT 不导出、不初始化，\n"
            "  `dmesg | grep 'walt:'` 里不应有 in-tree 的 `init registered` 日志。")
    elif mode == "no-exports-hollow":
        manifest = manifest.replace(
            original_bullet,
            "- **本包没有 WALT 提供者**：in-tree 不导出、不初始化，厂商\n"
            "  `sched-walt.ko` 仍空心化：`lsmod` 里 `sched_walt` 的 `Used by` 应为 0；\n"
            "  `/proc/sys/walt` **不存在**；`scaling_available_governors` 里**没有**\n"
            "  `walt`。系统里没有任何 WALT 导出提供者，consumer 若仍需要这些符号\n"
            "  就会加载失败。")
    elif mode == "crc-align":
        manifest = manifest.replace(
            original_impl,
            "`/proc/sys/walt` 存在；\n"
            "  `scaling_available_governors` 仍含 `walt`（in-tree governor）；29 个同名\n"
            "  导出的 CRC 已对齐厂商 `sched-walt.ko`，consumer 应能接受 vmlinux 导出。")
    if mode in ("init-only", "compile-only", "no-exports-hollow"):
        manifest = manifest.replace(
            "- hmbird 不是常驻调频：空载 governor 可能是 walt；`scx_enabled=1` 只说明",
            "- hmbird 不是常驻调频：空载 governor 是 ROM 默认 governor（本包没有 walt "
            "governor）；`scx_enabled=1` 只说明")
    return manifest


UFS_ROW2_CMD = ("`adb shell su -c 'grep -E \"^(ufs_qcom|qcom_lpm) \" "
                "/proc/modules'`")
DEFAULT_ROW2 = ("| 2 | UFS/LPM 加载（空心化没断依赖链） | %s | 两行都在 |"
                % UFS_ROW2_CMD)

WALT_VARIANTS = ("full", "init-only", "skip-cycle-wait", "compile-only", "segmented",
                 "no-exports", "no-exports-hollow", "crc-align")

WALT_VARIANT_SUMMARY = {
    "init-only": "**本包是 WALT init-only 对照包，不接管调度**",
    "skip-cycle-wait": "**本包是 WALT skip-cycle-wait 变体（跳过 cycle-counter 等待）**",
    "compile-only": "**本包是 WALT compile-only 变体（只编进 vmlinux，不跑初始化）**",
    "segmented": "**本包是 WALT segmented 变体（分段开关骨架，默认全开）**",
    "no-exports": "**本包是变体 D（编进 vmlinux、不导出、厂商 sched-walt.ko 原样不空心化）**",
    "no-exports-hollow": "**本包是变体 E（编进 vmlinux、不导出、厂商 sched-walt.ko 仍空心化）**",
    "crc-align": "**本包是变体 F（in-tree 接管、导出保留、CRC 对齐厂商 sched-walt.ko）**",
}

# 每个变体在 FLASH.md 里的首启预期。模板按 full 写，这里按包内
# hmbird_builtin.txt 的 walt_init_mode 改写成该变体的判据。
WALT_VARIANT_TEXT = {
    "full": {
        "row3": "full 包三条都在，且 `init_only=0`",
        "row4_label": "WALT 已接管调度",
        "row4": "`/proc/sys/walt` 在、窗口 20000000、available governors 里有 `walt`",
        "criteria": """本包 `walt_init_mode=full`：完整早期初始化 + 接管调度，是基线包。

- **能过第一屏**（第 1、2 项过）→ 内置 WALT 的早期初始化与调度接管都不致首屏
  卡死；这不是判别变体，回到 hmbird/consumer 侧。
- **还是卡第一屏** → 用 A（`_walt-skip-cycle-wait`）与 B（`_walt-compile-only`）
  区分，见 `patch/walt612/WALT_VERIFY.md` §0.3。
""",
    },
    "init-only": {
        "row3": "**本包是 init-only 对照包**：只有 `walt: init registered` 与 "
                "`walt: early init done`（`init_only=1`），**没有** "
                "`walt: scheduler takeover done`",
        "row4_label": "调度是否被接管（本包预期**不**接管）",
        "row4": "`/proc/sys/walt` 在、窗口 20000000，但 available governors 里**没有** `walt`",
        "criteria": """本包 `walt_init_mode=init-only`（对照变体：做早期初始化，不接管调度）。

- **能过第一屏** → 卡死点在 WALT 接管调度段（hook / stop_machine / governor）；
  共享早期初始化不是原因。下一步走 S2（只放开 `stop_machine` 门）再分 hooks。
- **还是卡第一屏**（与 full 同症状）→ 共享早期初始化（或空心化/consumer 侧）就会
  带死；下一步刷 A（`_walt-skip-cycle-wait`）与 B（`_walt-compile-only`）。
""",
    },
    "skip-cycle-wait": {
        "row3": "三条都在（`init_only=0`），另有 "
                "`walt: cycle-counter segment skipped (CONFIG_WALT_SEG_CYCLE_COUNTER=n)`",
        "row4_label": "WALT 已接管调度（无硬件 cycle counter）",
        "row4": "`/proc/sys/walt` 在、窗口 20000000、available governors 里有 `walt`",
        "criteria": """本包是**变体 A**（`walt_init_mode=skip-cycle-wait`）：完整早期初始化 +
  接管调度，但 `CONFIG_WALT_SEG_CYCLE_COUNTER=n` —— 两个 cycle-counter
  platform driver 不注册，`walt_init_cycle_counter()` 里的
  `wait_for_completion_interruptible(&walt_get_cycle_counts_cb_completion)`
  整段不执行（该等待没有超时，probe 不 `complete()` 就永远睡在这里）。其余
  早期初始化步骤与 full 完全一致，WALT 以“没有硬件 cycle counter”的方式记账。

- **能过第一屏** → 卡死点就是 cycle-counter 的阻塞等待：两个 probe 里任何一条
  提前返回（`-ENODEV`/`-EINVAL`，或 `-EPROBE_DEFER` 后不再重试）都不会
  `complete()` 完成量。下一步给等待加超时并在 probe 失败时 `complete()`，
  本变体可作临时可用版本（代价：`task_exec_scale` 走 `cpu_cur_freq` 回退）。
- **还是卡第一屏** → 不是这个等待；下一步刷 B（`_walt-compile-only`），
  区分“只编进来就死”与“共享早期初始化的其它段”。
""",
    },
    "compile-only": {
        "row3": "**没有任何 `walt:` 日志**（不注册 initcall，WALT 一行都不打印；"
                "`dmesg | grep walt:` 为空是预期）",
        "row4_label": "WALT 是否初始化（本包预期**没有**）",
        "row4": "`/proc/sys/walt` **不存在**、available governors 里**没有** `walt`",
        "criteria": """本包是**变体 B**（`walt_init_mode=compile-only`）：
  `CONFIG_SCHED_WALT=y`、代码编进 vmlinux、导出符号表照旧，但
  `CONFIG_WALT_COMPILE_ONLY=y` 让 `late_initcall_sync()` 不注册 ——
  `walt_init()` 永不运行：不注册任何 hook、不分配 cluster、不初始化
  `walt_rq`、不注册 sysctl/debugfs/cycle counter/governor。预期
  `dmesg | grep 'walt:'` 为空，`/proc/sys/walt` 不存在。

- **能过第一屏** → 光把 in-tree WALT 编进 vmlinux（符号 CRC、结构布局、
  consumer 改绑 vmlinux）不致首屏卡死。结合 A：A 能起 = 等待是杀手；
  A 卡 = 早期初始化的其它段（cluster/topology/config/sysctl）。
- **还是卡第一屏** → 只编进来就已经致命（或空心化/consumer 绑定致命），
  不要再在 `walt_init()` 里猜；按 `dmesg`/`SYSTEM_LAST_KMSG` 定位到
  链接期/consumer 侧。
""",
    },
    "no-exports": {
        "row2": ("| 2 | UFS/LPM 加载（厂商 KO stock，依赖链应完整） | %s | 两行都在 |"
                 % UFS_ROW2_CMD),
        "row3": "**没有任何 in-tree `walt:` 日志**（不注册 initcall，WALT 一行都不跑）；"
                "厂商模块自己的日志不算",
        "row4_label": "WALT 由谁提供（本包预期：厂商 sched-walt.ko 原样运行）",
        "row4": "`/proc/sys/walt` 在（厂商模块注册）、窗口 20000000、"
                "available governors 里有 `walt`",
        "criteria": """本包是**变体 D**（`walt_init_mode=no-exports`）：in-tree WALT 代码编进
  vmlinux，但 29 个与厂商同名的导出全部不进 `__ksymtab`/`__kcrctab`
  （`game_lpm_disable_cpu` 只在 `CONFIG_OPLUS_FEATURE_GEAS` 下编译），且不注册 initcall
  （`CONFIG_WALT_COMPILE_ONLY=y`）；厂商 `sched-walt.ko` 保持原样
  （不应用 `vendor_walt_shim`，仍导出、仍跑 init）。这是“代码在、符号不在、
  厂商模块完全 stock”的等价原厂组合。

- **能过第一屏** → 只把 in-tree WALT 代码编进 vmlinux 不致命；凶手是 vmlinux
  里那套同名导出（consumer 在 `find_symbol()` 命中 vmlinux 后 CRC 与厂商不一致，
  或绑定到未初始化的 vmlinux 副本）。下一步刷 E
  （`_walt-no-exports-hollow`）：E 也不导出但厂商 KO 空心化，用来区分
  “消费者必须绑 vmlinux”与“厂商模块被拒”。
- **还是卡第一屏** → 不是导出集；in-tree 代码/布局本身、或 sched_ext 树对厂商
  KO 的 CRC 拒收仍在。先只读确认 `dmesg | grep -E "sched_walt|disagrees about
  version"` 与 `/proc/modules` 里 `sched_walt`、`ufs_qcom`、`qcom_lpm`；下一个
  实验是“`CONFIG_SCHED_WALT` 关掉、厂商 KO stock”的基线包，先确认整棵树本身
  能不能起（不在本任务范围）。
""",
    },
    "no-exports-hollow": {
        "row2": ("| 2 | UFS/LPM 加载（consumer 可能因缺 WALT 导出失败） | %s | "
                 "**可能缺**；缺时用 `dmesg | grep -E 'Unknown symbol|disagrees about version'` "
                 "确认指向被摘掉的 WALT 导出 |" % UFS_ROW2_CMD),
        "row3": "**没有任何 in-tree `walt:` 日志**；厂商 sched-walt.ko 被空心化，"
                "预期也没有它的 init 日志（只有 `vendor copy loaded without init` 标记）",
        "row4_label": "WALT 是否可用（本包预期：没有任何导出提供者）",
        "row4": "`/proc/sys/walt` **不存在**、available governors 里**没有** `walt`",
        "criteria": """本包是**变体 E**（`walt_init_mode=no-exports-hollow`）：同 D 不导出、
  不初始化，但厂商 `sched-walt.ko` 仍空心化（insmod 成功、init/导出被清）。
  系统里没有任何 WALT 导出提供者：in-tree 不导出，厂商模块的导出也被摘掉。

- **能过第一屏** → consumer 在首屏前并不需要 WALT 导出；那么 D 能起就不能用
  “consumer 一定要绑厂商模块”解释，凶手更可能是 in-tree 导出让 consumer 绑到
  未初始化副本（或 CRC 拒收）。下一步做 F。
- **还是卡第一屏** → 空心化后 consumer 找不到 WALT 导出（或 `modules.dep`
  依赖链断）是致命的；D 能起只是因为厂商模块的原导出/init 还在。下一步不要
  继续空心化：保留厂商模块导出（只跳过 init），或先把 CRC 对齐（F）再空心化。
""",
    },
    "crc-align": {
        "row2": ("| 2 | UFS/LPM 加载（in-tree 接管，consumer 应能绑回 vmlinux） | %s | 两行都在 |"
                 % UFS_ROW2_CMD),
        "row3": "三条都在（`init_only=0`），且 29 个同名导出的 `__kcrctab` 已对齐"
                "厂商 sched-walt.ko",
        "row4_label": "WALT 已由 in-tree 实现接管，consumer 应能接受 vmlinux 导出",
        "row4": "`/proc/sys/walt` 在、窗口 20000000、available governors 里有 `walt`",
        "criteria": """本包是**变体 F**（`walt_init_mode=crc-align`）：in-tree WALT 完整初始化
  并接管调度，导出保留；CI 链接后把 29 个同名导出的 `__kcrctab` 改成厂商
  `sched-walt.ko` 的 CRC（`patch/walt612/vendor_walt_crc.tsv`），厂商 KO 仍
  空心化。

- **能过第一屏** → CRC 对齐足够让 consumer 接受 vmlinux 的导出，可以同时保留
  in-tree 实现与消费者加载；下一步把 F 作为主线，逐个确认 consumer
  （`ufs_qcom`/`qcom_lpm`/`bwmon`/…）真的绑到 vmlinux。
- **还是卡第一屏** → CRC 对齐没覆盖真正的拒收点（`module_layout`/其它符号/
  非 CRC 的版本检查），或还有 in-tree 初始化问题。先看 dmesg 的
  `disagrees about version of symbol` 与 `sched_walt` 是否加载，再决定是否
  扩大 CRC 表或只对 WALT 导出做 force-load。
""",
    },
    "segmented": {
        "row3": "三条都在（`init_only=0`）；被关掉的段另有 "
                "`walt: segment skipped: ...`",
        "row4_label": "WALT 已初始化/接管（按关闭的段判断）",
        "row4": "默认全开时与 full 相同：`/proc/sys/walt` 在、窗口 20000000、"
                "governors 里有 `walt`",
        "criteria": """本包是**变体 C**（`walt_init_mode=segmented`）：分段早期初始化的
  开关骨架，五段默认全开（`init-clusters` / `update-topology` / `config` /
  `cycle-counter` / `sysctl-debugfs`），行为与 full 相同；`.config` 里能直接
  看到五个 `CONFIG_WALT_SEG_*`。

- **能过第一屏** → 与 full 同判；分段开关留给后续二分（`walt_seg_disable`）。
- **还是卡第一屏** → 从后往前关再刷：`sysctl-debugfs` → `cycle-counter` →
  `config` → `update-topology` → `init-clusters`。后段依赖前段，不要跳着关。
""",
    },
}

PANIC_CAPTURE_SECTION = """
### 4.2 观测包（panic capture）取证：先取 SYSTEM_LAST_KMSG 再回刷

本包 `panic_capture=y`：`CONFIG_PANIC_ON_OOPS=y`、`CONFIG_PANIC_TIMEOUT=10`、
`CONFIG_BOOTPARAM_SOFTLOCKUP_PANIC=y`、`CONFIG_BOOTPARAM_HUNG_TASK_PANIC=y`。
oops（含 WALT_PANIC 的 `BUG_ON`）/softlockup/hung task 都会转成 panic，panic
后 10 s 自动重启，失败启动不再是“静默死卡”。

恢复后第一件事（只读，主判据是 SYSTEM_LAST_KMSG，每次重启会被覆盖）：

```bash
adb shell 'su -c "cat /data/persist_log/backup/SYSTEM_LAST_KMSG.txt"' > SYSTEM_LAST_KMSG-e2.txt
adb shell 'su -c "ls -la /sys/fs/pstore/"' > pstore-list-e2.txt
grep -nE 'Kernel panic|kernel BUG at kernel/sched/walt|WALT-BUG|walt: (init registered|early init done|scheduler takeover done)' SYSTEM_LAST_KMSG-e2.txt
```

pstore 只作辅助：本机 `console-ramoops-0` 是字节级损坏副本，不要拿它解析栈
（只看有没有新记录）；DT 的 `qcom,ramoops` 也没有 `record-size`，所以
**不会出现 `dmesg-ramoops-*`**。两者都需要改 dtbo/ramoops 布局，属于另一个
任务。SYSTEM_LAST_KMSG 若是上一次启动的旧内容，说明这次没有 panic（可能是
IRQ 关闭的 hard lockup，本内核没开 `CONFIG_HARDLOCKUP_DETECTOR`），按第 3 节
回退并保留文件。

"""


def apply_panic_capture(manifest, enabled):
    """E2 观测包在 FLASH.md 里补取证说明，并在包首摘要标注 E2。"""
    if not enabled:
        return manifest
    manifest = manifest.replace(
        "## 5. 已知边界",
        PANIC_CAPTURE_SECTION + "## 5. 已知边界", 1)
    # apply_walt_variant() 可能已在摘要行追加了变体说明；在“不再有独立 KO”
    # 到行尾之间补 E2，不依赖具体是哪个变体文案。
    m = re.search(r"^(\|.*?不再有独立 KO[^|\n]*?)(\s*\|)$", manifest, re.M)
    if m:
        manifest = (manifest[:m.end(1)] + "；**带 E2 观测（panic capture）**"
                    + manifest[m.end(1):])
    return manifest


def build(args):
    stock = pathlib.Path(args.stock_dtbo)
    ak3 = pathlib.Path(args.ak3)
    userspace = pathlib.Path(args.hmbird_userspace) if getattr(args, "hmbird_userspace", "") else None
    lz4 = pathlib.Path(args.lz4_ksu) if getattr(args, "lz4_ksu", "") else None
    for p in filter(None, (stock, ak3, userspace, lz4)):
        if not p.is_file():
            die("输入不存在: %s" % p)
    if stock.resolve() in {ak3.resolve(), userspace.resolve() if userspace else None,
                           lz4.resolve() if lz4 else None}:
        die("--stock-dtbo 不能和 AK3/模块是同一个文件")

    out = pathlib.Path(args.out)
    if out.exists() and any(out.iterdir()) and not args.force:
        die("%s 不是空目录；加 --force 覆盖" % out)
    out.mkdir(parents=True, exist_ok=True)

    ak3_info = inspect_ak3(ak3)
    userspace_info = inspect_userspace_ksu(userspace) if userspace else None
    lz4_info = inspect_lz4_ksu(lz4) if lz4 else None

    pad_to = len(stock.read_bytes()) if args.pad_to == "auto" else int(args.pad_to, 0)
    dtbo_out = out / "dtbo_hmbird_ext.img"
    inject_log = inject_dtbo(
        stock, dtbo_out, args.project_id, args.type, args.config_type, args.dtc, pad_to
    )
    dtbo_info = verify_dtbo(dtbo_out, args.project_id, args.type, args.config_type)

    shutil.copy2(ak3, out / ak3.name)
    if userspace:
        shutil.copy2(userspace, out / userspace.name)
    if lz4:
        shutil.copy2(lz4, out / lz4.name)

    ctx = {
        "ak3": ak3_info,
        "userspace": userspace_info,
        "lz4": lz4_info,
        "dtbo": dtbo_info,
        "stock": {"path": str(stock), "sha256": sha256(stock)},
    }
    manifest = apply_walt_variant(render_manifest(ctx), ak3_info)
    manifest = apply_panic_capture(manifest, ak3_info["panic_capture"])
    (out / "FLASH.md").write_text(manifest, encoding="utf-8")

    lines = [
        "# 由 tools/flash/build_flash_kit.py 生成",
        "# stock dtbo  %s  %s" % (ctx["stock"]["sha256"], stock),
        "%s  dtbo_hmbird_ext.img" % dtbo_info["sha256"],
        "%s  %s" % (ak3_info["sha256"], ak3.name),
    ]
    if userspace_info:
        lines.append("%s  %s" % (userspace_info["sha256"], userspace.name))
    if lz4_info:
        lines.append("%s  %s" % (lz4_info["sha256"], lz4.name))
    lines += [
        "%s  FLASH.md" % sha256(out / "FLASH.md"),
    ]
    (out / "sha256sums.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(inject_log)
    print("ok: %s" % out)
    print("  dtbo_hmbird_ext.img  %s" % dtbo_info["sha256"])
    print("  %s  %s" % (ak3.name, ak3_info["sha256"]))
    if userspace_info:
        print("  %s  %s" % (userspace.name, userspace_info["sha256"]))
    print("  FLASH.md")


def main():
    ap = argparse.ArgumentParser(description="组装 RMX5010 可刷组合并生成刷写清单")
    ap.add_argument("--stock-dtbo", required=True, help="原厂 dtbo.img")
    ap.add_argument("--ak3", required=True, help="enable_hmbird_ext=true 的 AK3 zip")
    ap.add_argument("--hmbird-userspace", default="",
                    help="hmbird 用户态 KernelSU 模块 zip（libhmbird_v1/v2 + manager）")
    ap.add_argument("--lz4-ksu", default="", help="可选：LZ4KDS KernelSU 模块 zip（内层）")
    ap.add_argument("--out", required=True, help="输出目录")
    ap.add_argument("--project-id", type=lambda s: int(s, 0), default=0x6018)
    ap.add_argument("--type", default="HMBIRD_OGKI")
    ap.add_argument("--config-type", default="HMBIRD_EXT")
    ap.add_argument("--dtc", default="dtc", help="dtc >= 1.7.1")
    ap.add_argument("--pad-to", default="auto",
                    help="auto=补零到原 dtbo 大小；也可以给字节数")
    ap.add_argument("--force", action="store_true", help="输出目录非空时覆盖")
    build(ap.parse_args())


if __name__ == "__main__":
    main()
