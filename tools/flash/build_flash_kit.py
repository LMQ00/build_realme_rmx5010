#!/usr/bin/env python3
"""组装 RMX5010 的可刷组合（内核 + DTBO + hmbird_II 模块）并生成刷写清单。

输入：
  --stock-dtbo   设备当前/OTA 里的原厂 dtbo.img
  --ak3          enable_hmbird_ext=true 构建出的 AK3 zip
  --hmbird-ksu   package_ksu_module.sh 打出的 hmbird_II KernelSU 模块 zip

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
KSU_KO = "payload/oplus_bsp_sched_ext.ko"
KSU_ID = "hmbird_ii"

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
    if "tools/ak3-core.sh" not in names and "tools/ak3-loader" not in names:
        die("%s 里没有 AK3 后端（tools/ak3-core.sh 或 tools/ak3-loader）" % path)
    if "do.devicecheck=0" not in script:
        print("warning: AK3 没关 devicecheck，刷入时可能被机型校验拦住", file=sys.stderr)
    return {"path": str(path), "sha256": sha256(path), "bytes": path.stat().st_size}


def inspect_hmbird_ksu(path):
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        die("%s 不是 zip" % path)
    names = set(z.namelist())
    if "module.prop" not in names:
        die("%s 里没有 module.prop，不是 KernelSU 模块" % path)
    prop = z.read("module.prop").decode("utf-8", "replace")
    m = re.search(r"^id=(.+)$", prop, re.M)
    if not m or m.group(1).strip() != KSU_ID:
        die("%s 的 module.prop id 不是 %s" % (path, KSU_ID))
    if KSU_KO not in names:
        die("%s 里没有 %s" % (path, KSU_KO))
    ko = z.read(KSU_KO)
    if ko[:4] != b"\x7fELF":
        die("%s 里的 KO 不是 ELF" % path)
    if struct.unpack_from("<H", ko, 0x12)[0] != 183:
        die("%s 里的 KO 不是 AArch64（e_machine != 183）" % path)
    if b"name=oplus_bsp_sched_ext" not in ko:
        die("%s 里的 KO 不是 oplus_bsp_sched_ext" % path)
    return {
        "path": str(path),
        "sha256": sha256(path),
        "bytes": path.stat().st_size,
        "ko_sha256": hashlib.sha256(ko).hexdigest(),
    }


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
    for name in ("bin/oplusHmbirdBpfManager",
                 "lib/libhmbird_v1.so", "lib/libhmbird_v2.so"):
        if name not in names:
            die("%s 缺少 %s（manager 的 DT_NEEDED 同时要 v1/v2）" % (path, name))
    return {"path": str(path), "sha256": sha256(path), "bytes": path.stat().st_size}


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
    ksu_name = pathlib.Path(ctx["ksu"]["path"]).name
    if ctx.get("lz4"):
        lz4_name = pathlib.Path(ctx["lz4"]["path"]).name
        lz4_line = "LZ4KDS %s  %s" % (ctx["lz4"]["sha256"], lz4_name)
    else:
        lz4_name = "LZ4KDS_module_realme_GT7pro.zip 里的 lz4kds-ksu-6.6.118.zip"
        lz4_line = "LZ4KDS 未纳入本 kit；基线使用 %s" % lz4_name
    node_lines = []
    for t in ctx["dtbo"]["targets"]:
        n = t["nodes"]
        node_lines.append("- dtbo entry %d：`version_type=%s`，`config_type=%s`"
                          % (t["entry"], n.get("version_type", "缺失"),
                             n.get("config_type", "缺失")))
    nodes = "\n".join(node_lines)
    return """# RMX5010（realme GT7 Pro）刷写清单

本清单由 `tools/flash/build_flash_kit.py` 生成。所有文件只在电脑上组装，
本文中的命令需要你自己在手机上执行；仓库本身不刷机。

## 0. 这套组合是什么

| 组成 | 文件 | 作用 |
|---|---|---|
| DTBO | `dtbo_hmbird_ext.img` | 给 `/soc/oplus,hmbird` 注入 `version_type=HMBIRD_OGKI` 与 `config_type=HMBIRD_EXT` |
| 内核 | `%s` | `enable_hmbird_ext=true` 构建的 sched_ext 内核（含 vendor KO 强制加载补丁） |
| 内存压缩（基线同款，可选） | `%s` | LZ4KDS KernelSU 模块，early-init 替换 zram 驱动；不写分区 |
| 二代风驰 | `%s` | hmbird_II KernelSU 模块，early-init 加载 `oplus_bsp_sched_ext.ko`；不写分区 |

校验和：

```text
dtbo   %s  %s
AK3    %s  %s
%s
hmbird %s  %s
```

`dtbo_hmbird_ext.img` 的 DTBO total_size=%d，文件 %s；目标 entry：

%s

## 1. 已验证基线（真机刷入并开机成功）

用户提供的基线组合是 `%s` + `%s` + `%s`，用于校正本清单：

- 内核版本串 `%s`，构建时间 `Wed Jul 22 09:32:35 UTC 2026`；
  `module_layout=0x4e276f37`，与设备原厂 KO 一致，`wake_up_process` /
  `set_cpus_allowed_ptr` / `sched_show_task` 也与原厂 CRC 一致。说明
  **不开 sched_ext 的普通内核可以和原厂 vendor_boot KO 共存**。
- 基线 dtbo 只在 0x6018 的两个 entry 注入 `version_type=HMBIRD_OGKI`，
  没有 `config_type`；所以它只验证了 Ace 6 in-tree 风驰。**不要直接拿
  `dtbo_hmbird_full_fit.img` 刷 hmbird_II 组合**，它缺少
  `config_type=HMBIRD_EXT`，模块 init 会打印
  `hmbird: sched_ext[init] no config dts.` 并返回 -1。
- 基线 LZ4KDS 模块是 KernelSU 模块（内层 `lz4kds-ksu-6.6.118.zip`），
  early-init 用 bind mount 接管 zram，不改 boot/vendor_dlkm 分区。

本清单里的 sched_ext 内核会给 `task_struct`/`struct rq` 增加字段，并把
`module_layout` 等 CRC 改掉（CI 实测 `0xabd4257a`）。因此内核必须带
`vendor_ko_force_load.patch` + `CONFIG_MODULE_FORCE_LOAD=y`，让原厂
ufs/iommu/clk/pinctrl 等首阶段 KO 以 taint 方式继续加载；同时
`CONFIG_HMBIRD_SCHED` 已关闭，避免 in-tree hmbird 与 hmbird_II 抢
`hmbird` governor。**没有这两项的内核不要刷**，会在挂载 /data 前失败。

## 2. 刷前准备

1. bootloader 已解锁，AVB 验证已关闭（刷 dtbo 会破坏原厂 AVB footer）。
2. 备份当前 boot / init_boot / dtbo / vendor_boot / vendor_dlkm：

```bash
adb shell 'su -c "mkdir -p /sdcard/rmx5010-backup"'
for p in boot init_boot dtbo vendor_boot vendor_dlkm; do
  adb shell "su -c \\\"dd if=/dev/block/by-name/${p}\\$(getprop ro.boot.slot_suffix) of=/sdcard/rmx5010-backup/${p}.img\\\""
  adb pull "/sdcard/rmx5010-backup/${p}.img" "./rmx5010-backup-${p}.img"
done
```

3. 确认 `adb` / `fastboot` 可用，且手机当前槽位：

```bash
fastboot getvar current-slot
```

## 3. 刷写顺序（严格按这个顺序）

| 顺序 | 刷什么 | 到哪个分区 | 怎么刷 | 刷完确认 |
|---|---|---|---|---|
| 1 | `dtbo_hmbird_ext.img` | `dtbo`（A/B：`dtbo_a`/`dtbo_b`） | `fastboot flash dtbo` | 第 5 节 1 条 |
| 2 | `%s` | `boot` / `init_boot`（由 AK3 自己判断） | BakaSU/KernelSU 管理器刷入 AK3 zip | 第 5 节 2、3 条 |
| 3 | `%s` | 不写分区（KernelSU 模块） | 管理器安装模块 | 第 5 节 7 条（可选） |
| 4 | `%s` | 不写分区（KernelSU 模块） | 管理器安装模块 | 第 5 节 4、5、6 条 |

### 第 1 步：dtbo

```bash
fastboot flash dtbo dtbo_hmbird_ext.img
fastboot reboot bootloader
```

`fastboot flash dtbo` 会写到当前槽；要显式指定就先用 `current-slot` 查出来，
再用 `fastboot flash dtbo_a dtbo_hmbird_ext.img`（或 `dtbo_b`）。

### 第 2 步：内核

把 `%s` 推到手机，然后在 BakaSU/KernelSU 管理器里选择“安装 → 从本地
安装”，选这个 zip，装完重启；或者用支持 AnyKernel3 的 recovery 刷入。
这个包只会写 boot/init_boot，不会碰 dtbo 和 vendor_dlkm。

```bash
adb push %s /sdcard/
```

重启后先按第 5 节 2、3 条确认内核；**内核没起来不要继续装模块**。

### 第 3 步：LZ4KDS（基线同款，可选）

从 `LZ4KDS_module_realme_GT7pro` artifact 里解出内层
`lz4kds-ksu-6.6.118.zip`，推进手机，在管理器里安装，重启。它和 hmbird_II
都用 early-init，但两者改的是不同子系统（zram vs sched_ext），互不依赖。

### 第 4 步：hmbird_II

```bash
adb push %s /sdcard/
```

在 BakaSU/KernelSU 管理器里安装这个 zip，重启。安装脚本会检查：
dtbo 的 `config_type` 必须是 `HMBIRD_EXT`，内核 `/proc/kallsyms` 里必须有
`ext_sched_class`，否则直接 abort。模块把 KO 放到
`/metadata/<ksu>/hmbird_ii/`，由 early-init 在 vendor init 之前加载。

## 4. 回滚

1. 管理器里卸载 `hmbird_ii`（和可选的 LZ4KDS）模块，重启。
2. 用第 2 节备份的镜像回刷：

```bash
fastboot flash dtbo ./rmx5010-backup-dtbo.img
fastboot flash boot ./rmx5010-backup-boot.img
fastboot flash init_boot ./rmx5010-backup-init_boot.img
fastboot flash vendor_boot ./rmx5010-backup-vendor_boot.img
fastboot flash vendor_dlkm ./rmx5010-backup-vendor_dlkm.img
fastboot reboot
```

只回刷内核（不换 dtbo）时，Ace 6 内核仍能读到 `version_type`，hmbird_II
不会加载（没有 `sched_ext` 符号），属于安全回退。

## 5. 开机验证（逐条应通过）

以下命令用 `adb shell` 执行；前 4 条在刷完内核第一次开机后就能查。

1. DT 节点（dtbo 是否真的生效）：

```bash
adb shell cat /proc/device-tree/soc/oplus,hmbird/version_type/type   # HMBIRD_OGKI
adb shell cat /proc/device-tree/soc/oplus,hmbird/config_type/type    # HMBIRD_EXT
```

2. 内核版本与强制加载：

```bash
adb shell uname -r
# 默认应为 %s（自定义过 custom_kernel_suffix 则以构建产物为准）
adb shell cat /proc/sys/kernel/tainted
# 非 0 是预期的：原厂 KO 的 CRC 与 sched_ext 内核不一致，被强制加载打上 taint
adb shell dmesg | grep -E "disagrees about version|kernel tainted" | tail
```

3. 首阶段 KO 真的起来了（否则 /data 挂不上）：

```bash
adb shell lsmod | grep -E "ufs|iommu|pinctrl|clk" | head
adb shell dmesg | grep -i "disagrees about version" | tail
# 允许出现 warning/taint；不能出现模块 load 失败导致的 -ENOEXEC 大量报错
```

4. hmbird_II 模块是否加载：

```bash
adb shell lsmod | grep oplus_bsp_sched_ext
adb shell ls /proc/sys/hmbird_II
adb shell cat /data/adb/modules/hmbird_ii/early.log
# 期望最后一行：ok: oplus_bsp_sched_ext loaded
adb shell dmesg | grep -Ei "hmbird|sched_ext" | tail -50
# 不能有：hmbird: sched_ext[init] no config dts.
```

5. 调速器是否被 hmbird_II 注册（注册 ≠ 在工作）：

```bash
adb shell cat /sys/devices/system/cpu/cpufreq/policy0/scaling_available_governors  # 含 hmbird
adb shell cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor            # 由用户态 manager 切换
adb shell cat /proc/sys/hmbird_II/hmbird_debug
```

> realme 原厂只有 manager 壳，缺 `libhmbirdm.so`/`vendor.oplus.hmbird.apex`，且
> manager 的 rc 只在 `ro.kernel.version=6.12/6.18` 启动；在 6.6 上
> `scaling_governor` 通常仍是 `walt`，hmbird 不会调频。原因、场景表和继续移植的
> 顺序见 `patch/sched_ext/RUNTIME.md`；只读判定：
> `adb shell su -c 'sh -s' < tools/hmbird/verify_hmbird.sh`。

6. 风驰控制面与 BPF 调度器：

```bash
adb shell ls /proc/sys/hmbird_II
adb shell cat /proc/sys/hmbird_II/frame_per_sec
adb shell dmesg | grep -Ei "hmbird_II|scx" | tail -50
```

7. 可选：LZ4KDS 生效（如果刷了第 3 步）：

```bash
adb shell cat /sys/block/zram0/comp_algorithm
adb shell cat /data/adb/modules/lz4kds/early.log
```

## 6. 已知边界

- 本文的内核路径是 `enable_hmbird_ext=true`（sched_ext），和基线里不开
  sched_ext 的内核不是同一份 ABI；原厂 vendor KO 是靠强制加载补丁继续工作的，
  这是有意的取舍，不是“ABI 没变”。
- 本组合不改 vendor_dlkm / vendor_boot 分区，所以原厂同名
  `oplus_bsp_sched_ext.ko` 仍在 vendor_boot ramdisk 里；它在 sched_ext 内核上
  会因缺 `hmbird_sched_class` 等符号加载失败，正好由 hmbird_II 模块取代。
- 如果设备升级了 OTA，请用新 ROM 的 `dtbo.img` 重新跑一遍本工具；不要直接
  复用旧 dtbo。
""" % (
        ak3_name,
        lz4_name,
        ksu_name,
        ctx["dtbo"]["sha256"], "dtbo_hmbird_ext.img",
        ctx["ak3"]["sha256"], ak3_name,
        lz4_line,
        ctx["ksu"]["sha256"], ksu_name,
        ctx["dtbo"]["total_size"], _fmt_size(ctx["dtbo"]["bytes"]),
        nodes,
        BASELINE_AK3, BASELINE_DTBO, BASELINE_LZ4,
        BASELINE_VERSION,
        ak3_name,
        lz4_name,
        ksu_name,
        ak3_name,
        ak3_name,
        ksu_name,
        BASELINE_VERSION,
    )


def add_userspace_steps(manifest, ksu_name, userspace_name, userspace_sha, stock_size):
    # 0 节目录表 + 3 节刷写表都补一行。
    combo = ("| 二代风驰 | `%s` | hmbird_II KernelSU 模块，early-init 加载 "
             "`oplus_bsp_sched_ext.ko`；不写分区 |\n" % ksu_name)
    if combo in manifest:
        manifest = manifest.replace(
            combo,
            combo + "| 风驰用户态 | `%s` | manager + `libhmbird_v1/v2.so`，"
            "boot_completed 起 manager；不写分区 |\n" % userspace_name, 1)
    line = [l for l in manifest.splitlines() if l.startswith("hmbird ") and ksu_name in l]
    if line:
        manifest = manifest.replace(
            line[0] + "\n",
            line[0] + "\nuserspace %s  %s\n" % (userspace_sha, userspace_name), 1)
    manifest = manifest.replace(
        "；目标 entry：",
        "；整分区 %d 字节，`0x703000` 的 AVB0 尾部保留，"
        "AVB 尺寸/摘要已更新（签名不重签）；目标 entry：" % stock_size, 1)
    row = ("| 4 | `%s` | 不写分区（KernelSU 模块） | 管理器安装模块 | 第 5 节 4、5、6 条 |\n"
           % ksu_name)
    if row not in manifest:
        die("FLASH.md 模板里找不到 hmbird_II 表格行，无法插入用户态模块")
    manifest = manifest.replace(
        row,
        row + "| 5 | `%s` | 不写分区（KernelSU 模块） | 管理器安装模块 | 第 5 节 8 条 |\n"
        % userspace_name, 1)
    step = """### 第 5 步：hmbird 用户态（manager + libhmbird_v1/v2）

```bash
adb push %s /sdcard/
```

在 BakaSU/KernelSU 管理器里安装这个 zip，重启。它把
`oplusHmbirdBpfManager` 与 `libhmbird_v1.so`/`libhmbird_v2.so` 放在
`/data/adb/modules/hmbird_userspace/`，由模块自己的 initrc 在
`sys.boot_completed=1` 启动 manager；不需要改 /system_ext。

验证：

```bash
adb shell 'su -c "cat /proc/sys/hmbird/common/hmbird_manager_register"'
# 期望不是 none，形如 oplusHmbirdBpfM <pid>（comm 只有 15 字节）
adb shell 'su -c "ls /data/adb/modules/hmbird_userspace/lib"'
adb shell 'su -c "cat /data/adb/modules/hmbird_userspace/run.log"'
adb shell 'su -c "cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor"'
```

""" % userspace_name
    marker = "## 4. 回滚"
    if marker not in manifest:
        die("FLASH.md 模板里找不到回滚章节，无法插入用户态步骤")
    manifest = manifest.replace(marker, step + marker, 1)
    vmark = "## 6. 已知边界"
    if vmark not in manifest:
        die("FLASH.md 模板里找不到已知边界章节，无法插入用户态验证项")
    verify = """8. hmbird 用户态 manager 已注册（如果装了第 5 步）：

```bash
adb shell 'su -c "cat /proc/sys/hmbird/common/hmbird_manager_register"'
# 期望不是 none，形如 oplusHmbirdBpfM <pid>
adb shell 'su -c "cat /data/adb/modules/hmbird_userspace/run.log"'
adb shell 'su -c "cat /proc/sys/hmbird_II/scx_enabled"'
```

"""
    return manifest.replace(vmark, verify + vmark, 1)


def build(args):
    stock = pathlib.Path(args.stock_dtbo)
    ak3 = pathlib.Path(args.ak3)
    ksu = pathlib.Path(args.hmbird_ksu)
    userspace = pathlib.Path(args.hmbird_userspace) if getattr(args, "hmbird_userspace", "") else None
    lz4 = pathlib.Path(args.lz4_ksu) if getattr(args, "lz4_ksu", "") else None
    for p in filter(None, (stock, ak3, ksu, userspace, lz4)):
        if not p.is_file():
            die("输入不存在: %s" % p)
    if stock.resolve() in {ak3.resolve(), ksu.resolve(), lz4.resolve() if lz4 else None}:
        die("--stock-dtbo 不能和 AK3/模块是同一个文件")

    out = pathlib.Path(args.out)
    if out.exists() and any(out.iterdir()) and not args.force:
        die("%s 不是空目录；加 --force 覆盖" % out)
    out.mkdir(parents=True, exist_ok=True)

    ak3_info = inspect_ak3(ak3)
    ksu_info = inspect_hmbird_ksu(ksu)
    userspace_info = inspect_userspace_ksu(userspace) if userspace else None
    lz4_info = inspect_lz4_ksu(lz4) if lz4 else None

    pad_to = len(stock.read_bytes()) if args.pad_to == "auto" else int(args.pad_to, 0)
    dtbo_out = out / "dtbo_hmbird_ext.img"
    inject_log = inject_dtbo(
        stock, dtbo_out, args.project_id, args.type, args.config_type, args.dtc, pad_to
    )
    dtbo_info = verify_dtbo(dtbo_out, args.project_id, args.type, args.config_type)

    shutil.copy2(ak3, out / ak3.name)
    shutil.copy2(ksu, out / ksu.name)
    if userspace:
        shutil.copy2(userspace, out / userspace.name)
    if lz4:
        shutil.copy2(lz4, out / lz4.name)

    ctx = {
        "ak3": ak3_info,
        "ksu": ksu_info,
        "userspace": userspace_info,
        "lz4": lz4_info,
        "dtbo": dtbo_info,
        "stock": {"path": str(stock), "sha256": sha256(stock)},
    }
    manifest = render_manifest(ctx)
    if userspace_info:
        manifest = add_userspace_steps(
            manifest, ksu.name, userspace.name, userspace_info["sha256"],
            len(stock.read_bytes()))
    (out / "FLASH.md").write_text(manifest, encoding="utf-8")

    lines = [
        "# 由 tools/flash/build_flash_kit.py 生成",
        "# stock dtbo  %s  %s" % (ctx["stock"]["sha256"], stock),
        "%s  dtbo_hmbird_ext.img" % dtbo_info["sha256"],
        "%s  %s" % (ak3_info["sha256"], ak3.name),
        "%s  %s" % (ksu_info["sha256"], ksu.name),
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
    print("  %s  %s" % (ksu.name, ksu_info["sha256"]))
    if userspace_info:
        print("  %s  %s" % (userspace.name, userspace_info["sha256"]))
    print("  FLASH.md")


def main():
    ap = argparse.ArgumentParser(description="组装 RMX5010 可刷组合并生成刷写清单")
    ap.add_argument("--stock-dtbo", required=True, help="原厂 dtbo.img")
    ap.add_argument("--ak3", required=True, help="enable_hmbird_ext=true 的 AK3 zip")
    ap.add_argument("--hmbird-ksu", required=True, help="hmbird_II KernelSU 模块 zip")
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
