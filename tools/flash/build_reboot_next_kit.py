#!/usr/bin/env python3
"""组装 RMX5010 看门狗重启第二轮单变量隔离测试包（D core / force-load）。

新真机结果（17:00 后）：no-cloud-spoof 内核 + 无 HMBIRD_EXT 的 stock dtbo
仍在熄屏 s2idle 阶段同款 QCOM Apps Watchdog bark → panic。因此本轮的对照
基线是「D 无云控 + stock dtbo」，变体只改 D 内核补丁集里的一个块：
force-load/CRC、WALT in-tree、sched_ext core/hmbird_II、guard-scx-hooks。
每个包只带 AK3、stock dtbo、README.md 与 sha256sums.txt；**不带**
hmbird_userspace / lz4kds / feeder。

只写普通文件；不调用 fastboot、不刷机、不碰设备。
"""
import argparse
import hashlib
import importlib.util
import pathlib
import re
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime, timezone

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("build_flash_kit", HERE / "build_flash_kit.py")
flash = importlib.util.module_from_spec(spec)
spec.loader.exec_module(flash)

STOCK_DTBO_SHA256 = "19967135361d4bf89eb0ca1d9bb0c0ef11a7f2a3bcb0e198a297f52efd0a2e1a"
DTBO_BYTES = 25165824
COMMON = {"panic_capture": "n", "cloud_spoof": "n"}
D_OLD = {
    "hmbird_builtin": "CONFIG_OPLUS_BSP_SCHED_EXT=y",
    "walt_init_mode": "no-exports",
    "walt_init_only": "n",
    "walt_compile_only": "y",
    "walt_no_exports": "y",
    "walt_crc_align": "n",
    "walt_vendor_ko": "stock",
    "walt_cycle_counter": "enabled",
    "walt_seg_disable": "none",
}
FULL_CORE = {
    "core_walt": "yes",
    "core_sched_ext": "yes",
    "core_hmbird_ii": "yes",
    "force_load": "all",
    "crc_align": "none",
}

VARIANTS = {
    "baseline-d-no-cloud": {
        "title": "D 无云控 + stock dtbo（当前复现基线，旧 AK3）",
        "one_change": "不改内核：复用 17:00 后已在真机复现同款 bark 的 D 无云控 AK3（run 50003779374）+ stock dtbo（无 HMBIRD_EXT，无 oplus,hmbird 节点）。",
        "expected": dict(D_OLD, **COMMON, reboot_isolation="none"),
        "test_order": "第 0 步：已由用户真机复现（no-cloud + stock dtbo 仍崩），无需重刷；作为其它变体的对照基线。",
        "verify": [
            "`cat /proc/cmdline` 中 `oplusboot.prjname=24600`；`/proc/sys/kernel/tainted` 含 F 位；`/proc/sys/hmbird_II` 不存在；`/proc/device-tree/soc/oplus,hmbird` 不存在。",
            "`dmesg` 可见 `disagrees about version of symbol`；`/proc/modules` 约 694 个模块。",
        ],
    },
    "align-vendor-crc": {
        "title": "去掉 vendor_ko_force_load，改为链接后对齐全部厂商/系统模块 CRC",
        "one_change": "相对 D 无云控基线只改模块加载路径：恢复 kernel/module/version.c 的 stock `bad_version: return 0;`、关闭 CONFIG_MODULE_FORCE_LOAD；链接后按原厂 1082 个 KO 的 __versions 汇总表改写 vmlinux __kcrctab（含 module_layout），让 694 个模块用匹配 CRC 正常加载，无 F taint。",
        "expected": {**D_OLD, **COMMON, **FULL_CORE,
                     "reboot_isolation": "align-vendor-crc",
                     "force_load": "none", "crc_align": "all"},
        "test_order": "第 1 步（最高优先）：先隔离 force-load/CRC 路径；若仍崩，force-load 排除，主因在 D core（继续第 2/3/4 步）；若无法开机，再用第 5 步 fallback。",
        "verify": [
            "`/proc/sys/kernel/tainted` **不含 F 位**；`dmesg` **不再出现** `disagrees about version of symbol`；`/proc/modules` 仍约 694 个模块（全部原厂/系统模块都能加载）。",
            "`/proc/cmdline` 仍是 `oplusboot.prjname=24600`；`/proc/sys/hmbird_II` 与 DT `oplus,hmbird` 节点不存在。",
        ],
    },
    "sched-ext-only": {
        "title": "只保留 sched_ext core + hmbird_II 编入，不应用 in-tree WALT",
        "one_change": "相对 D 无云控基线只去掉 in-tree WALT 这一块：跳过 apply_walt612.sh（无 kernel/sched/walt、无 CONFIG_SCHED_WALT/OPLUS_FEATURE_SCHED_EXT）；保留 sched_ext core 回移（CONFIG_SCHED_CLASS_EXT=y）、内置 hmbird_II 代码（不初始化，stock dtbo）和 force-load。",
        "expected": dict(COMMON,
                         hmbird_builtin="CONFIG_OPLUS_BSP_SCHED_EXT=y",
                         walt_init_mode="none", walt_seg_disable="none",
                         reboot_isolation="sched-ext-only",
                         core_walt="no", core_sched_ext="yes",
                         core_hmbird_ii="yes", force_load="all",
                         crc_align="none"),
        "test_order": "第 2 步：若不再崩，sched_ext core/配置是必要变量（WALT 排除）；若仍崩，继续第 3 步 WALT-only。",
        "verify": [
            "`/proc/sys/kernel/tainted` 含 F 位；`/proc/sys/hmbird_II` 与 DT `oplus,hmbird` 节点不存在；`/proc/cmdline` 为 24600。",
            "AK3 marker `walt_init_mode=none`、`core_walt=no`、`core_sched_ext=yes`、`core_hmbird_ii=yes`；用户态没有直接可读的 WALT 缺席判据，以 marker + CI 源码/符号闸门为准。",
        ],
    },
    "walt-only": {
        "title": "只保留 in-tree WALT compile-only/no-exports，不应用 sched_ext/hmbird_II",
        "one_change": "相对 D 无云控基线只去掉 sched_ext core + hmbird_II 这一块：不跑 apply_sched_ext.sh（无 kernel/sched/ext.c、无 sched_ext kfunc、无内置 hmbird_II，保留原 in-tree hmbird CONFIG_HMBIRD_SCHED=y）；只跑 apply_walt612.sh 的 compile-only/no-exports 模式，并保留 force-load 让 stock 首程 KO 可开机。",
        "expected": dict(COMMON,
                         hmbird_builtin="CONFIG_OPLUS_BSP_SCHED_EXT=n",
                         walt_init_mode="no-exports", walt_compile_only="y",
                         walt_no_exports="y", walt_vendor_ko="stock",
                         walt_seg_disable="none",
                         reboot_isolation="walt-only",
                         core_walt="yes", core_sched_ext="no",
                         core_hmbird_ii="no", force_load="all",
                         crc_align="none"),
        "test_order": "第 3 步：若不再崩，in-tree WALT/配置是必要变量；若仍崩，WALT 排除。",
        "verify": [
            "`/proc/sys/kernel/tainted` 含 F 位；`/proc/sys/hmbird_II` 与 DT `oplus,hmbird` 节点不存在；`/proc/cmdline` 为 24600。",
            "AK3 marker `hmbird_builtin=CONFIG_OPLUS_BSP_SCHED_EXT=n`、`core_walt=yes`、`core_sched_ext=no`、`core_hmbird_ii=no`；`/proc/sys/walt` 仍可能存在（stock vendor sched-walt.ko 的 WALT，不是 in-tree 初始化），不能单凭它判代际。",
        ],
    },
    "guard-scx-hooks-no-cloud": {
        "title": "D 无云控 + scx 常驻 PM/热插拔 hook 加 scx_enabled() 守卫",
        "one_change": "相对 D 无云控基线只改 sched_ext core：scx_pm_handler() 与 scx_rq_activate/deactivate() 在 scx_enabled()==false 时直接返回，不再在未 attach 时改 rq->scx bypass 状态或走 handle_hotplug()。",
        "expected": dict(D_OLD, **COMMON, **FULL_CORE,
                         reboot_isolation="guard-scx-hooks"),
        "test_order": "第 4 步：若不再崩，sched_ext 常驻 PM/热插拔 hook（未启用时执行）是必要变量；仍崩则排除该 hook 假设。",
        "verify": [
            "`/proc/sys/kernel/tainted` 含 F 位；`/proc/sys/hmbird_II` 与 DT `oplus,hmbird` 节点不存在；`/proc/cmdline` 为 24600。",
            "与 baseline 用户态观感相同；以 AK3 marker `reboot_isolation=guard-scx-hooks` + CI 源码闸门为准。",
        ],
    },
    "force-load-stage1-only": {
        "title": "收窄 vendor_ko_force_load：只强载 vendor_boot stage-1 的 149 个模块",
        "one_change": "相对 D 无云控基线只收窄强载白名单：kernel/module/version.c 的 bad_version 仅对 vendor_boot modules.load 里 149 个 stage-1 模块名调用 try_to_force_load()，其余厂商/系统模块 CRC 失配时拒绝加载（仍保留 CONFIG_MODULE_FORCE_LOAD=y）。",
        "expected": {**D_OLD, **COMMON, **FULL_CORE,
                     "reboot_isolation": "force-load-stage1-only",
                     "force_load": "stage1"},
        "test_order": "第 5 步（仅 fallback）：若第 1 步 align-vendor-crc 无法开机，再试这个收窄强载方案；预计非 stage-1 的 vendor_dlkm/system 模块（显示/触控/USB/蓝牙等）会被拒载，若无法进系统或 adb 不可用即说明该方案不可用。",
        "verify": [
            "`/proc/sys/kernel/tainted` 含 F 位（stage-1 白名单模块仍走 force-load）；`/proc/modules` 明显少于 694（大部分 vendor_dlkm/system 模块应被拒载）。",
            "`dmesg` 仍可见非白名单模块的 `disagrees about version of symbol` / 拒载；若还能进系统，`/proc/sys/hmbird_II` 与 DT `oplus,hmbird` 节点不存在。",
        ],
    },
}

COMMON_TEST_CONDITIONS = [
    "保持 **无 HMBIRD_EXT 的 stock dtbo**（sha `19967135…`）："
    "`/proc/device-tree/soc/oplus,hmbird` 不存在、`/proc/sys/hmbird_II` 不存在；不要刷回带 EXT 的 dtbo。",
    "保持 **无云控伪装**：`cat /proc/cmdline` 中 `oplusboot.prjname=24600`；不要刷回 `_cloud` 内核。",
    "`hmbird_userspace`、`lz4kds`、`hmbird_feeder` 必须 **ABSENT/禁用**；不要 attach/投喂场景；不要启用 memcomp。",
    "每个变体只刷本包的 AK3（dtbo 若已是 stock 可跳过）；一次只测一个变体，不要同时叠加。",
]


def die(msg, code=2):
    print("error: %s" % msg, file=sys.stderr)
    raise SystemExit(code)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _fmt_size(n):
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return "%d %s" % (n, unit) if unit == "B" else "%.1f %s" % (n, unit)
        n /= 1024.0


def inspect_variant_ak3(path, variant):
    meta = VARIANTS[variant]
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        die("%s 不是 zip" % path)
    names = set(z.namelist())
    for need in ("anykernel.sh", "hmbird_builtin.txt"):
        if need not in names:
            die("%s 缺少 %s，不是 AnyKernel3 包" % (path, need))
    if not any(n.endswith(".7z") for n in names):
        die("%s 里没有 7z 内核负载" % path)
    if "tools/ak3-core.sh" not in names and "tools/ak3-loader" not in names:
        die("%s 里没有 AK3 后端" % path)
    script = z.read("anykernel.sh").decode("utf-8", "replace")
    if "do.devicecheck=0" not in script:
        print("warning: AK3 没关 devicecheck", file=sys.stderr)
    text = z.read("hmbird_builtin.txt").decode("utf-8", "replace")
    marker = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        marker[k.strip()] = v.strip()
    bad = []
    for k, want in meta["expected"].items():
        got = marker.get(k)
        if got != want:
            bad.append("%s=%s（期望 %s）" % (k, got, want))
    if bad:
        die("%s 的 AK3 marker 不是 %s：\n  %s" % (path, variant, "\n  ".join(bad)))
    return {"sha256": sha256(path), "bytes": pathlib.Path(path).stat().st_size,
            "marker": marker}


def inspect_stock_dtbo(path):
    path = pathlib.Path(path)
    info = flash.verify_dtbo(path, 0x6018, None, None)
    if path.stat().st_size != DTBO_BYTES:
        die("%s 不是整分区 dtbo：%d != %d" % (path, path.stat().st_size, DTBO_BYTES))
    if info["sha256"] != STOCK_DTBO_SHA256:
        die("%s 的 sha256=%s，不是原厂 stock dtbo（期望 %s）"
            % (path, info["sha256"], STOCK_DTBO_SHA256))
    for target in info["targets"]:
        if "version_type" in target["nodes"] or "config_type" in target["nodes"]:
            die("%s 的 entry %d 仍有 oplus,hmbird 节点，不是 stock dtbo"
                % (path, target["entry"]))
    return info


def render_readme(out, ctx):
    v = ctx["variant"]
    meta = VARIANTS[v]
    lines = [
        "# RMX5010 看门狗重启第二轮定位包：%s" % meta["title"],
        "",
        "包名：`%s`　生成：%s" % (out.name, ctx["built_at"]),
        "",
        "## 1. 这个包只改哪一个变量",
        "",
        "- 变体 ID：`%s`" % v,
        "",
        meta["one_change"],
        "",
        "测试顺序位置：%s" % meta["test_order"],
        "",
        "- 内核：D 变体（`walt_init_mode=no-exports` 语义；本轮另按变体跳过/保留 WALT、sched_ext、force-load）",
        "- `ENABLE_CLOUD_SPOOF=false`（`cloud_spoof=n`）",
        "- `REBOOT_ISOLATION=%s`" % meta["expected"]["reboot_isolation"],
        "- dtbo：`dtbo_stock.img`（原厂 stock，无 `oplus,hmbird` 节点，sha256 `%s`）" % STOCK_DTBO_SHA256,
        "- CI 出处：run `%s` / branch `%s` / commit `%s`"
        % (ctx["ci"]["run"], ctx["ci"]["branch"], ctx["ci"]["commit"]),
        "",
        "## 2. 包内文件",
        "",
        "| 文件 | 大小 | sha256 | 作用 |",
        "|---|---|---|---|",
    ]
    for p in ctx["files"]:
        role = "隔离变体内核（AnyKernel3）" if p.name.startswith("AK3_") else "原厂 stock dtbo"
        lines.append("| `%s` | %s | `%s` | %s |"
                     % (p.name, _fmt_size(p.stat().st_size), sha256(p), role))
    lines += [
        "",
        "另含 `README.md`（本文件）与 `sha256sums.txt`（覆盖目录内除自身外全部文件）。",
        "",
        "先自证：",
        "",
        "```bash",
        "cd %s" % out.name,
        "sha256sum -c sha256sums.txt",
        "```",
        "",
        "## 3. 测试条件（必须保持）",
        "",
    ]
    for i, cond in enumerate(COMMON_TEST_CONDITIONS, 1):
        lines.append("%d. %s" % (i, cond))
    lines += [
        "5. 变体生效核对（重启后先确认）：",
        *["   - " + item for item in meta["verify"]],
        "",
        "## 4. 测试窗口与触发方式",
        "",
        "1. 先记录：`/proc/sys/kernel/random/boot_id`、`/proc/uptime`、"
        "`/proc/sys/kernel/tainted`、`/sys/power/suspend_stats/success`、"
        "`/sys/power/suspend_stats/fail`、`/proc/cmdline`、`/proc/modules` 行数、"
        "`/proc/sys/hmbird_II` 与 DT `oplus,hmbird` 是否存在；"
        "确认 `/data/persist_log` 里已有最新 minidump/LAST_KMSG 时间。",
        "2. 熄屏 s2idle 触发：拔掉 USB（电池供电），执行 "
        "`adb shell cmd power wakeup 120000` 后 `adb shell cmd power sleep`"
        "（或 `adb shell input keyevent 223`）；确认 `dmesg` 出现 `PM: suspend entry (s2idle)`，"
        "`/sys/power/suspend_stats/success` 递增。",
        "3. 观察窗口：**至少 10 分钟**、**至少 5–10 次 sleep/wake 循环**"
        "（每次等待 60–120s；醒后确认 boot_id 未变、success 递增再继续），"
        "最好再熄屏电池供电过夜确认；此前复现在触发后约 3–4 分钟内就出现 bark。",
        "4. 若自动重启：记录新的异常计数 `abnormalreboot_count`、"
        "`SYSTEM_LAST_KMSG`/minidump 是否仍是 `QCOM Apps Watchdog bark` → "
        "`qcom_wdt_bark_handler` → `Handle a watchdog bite!`；然后按第 5 节切换下一个变体。",
        "",
        "## 5. 刷写与回退（不自动刷机；由用户在设备侧执行）",
        "",
        "1. 备份当前 boot/dtbo（若还没有备份）。",
        "2. 刷 dtbo（仅当设备当前不是 stock `19967135…`；可用 `sha256sum` 或 "
        "`/proc/device-tree/soc/oplus,hmbird` 不存在来确认）："
        "`adb reboot bootloader && fastboot flash dtbo dtbo_stock.img && fastboot reboot`。",
        "3. 内核 AK3：`adb push %s /sdcard/Download/`，在 KernelSU/BakaSU 管理器里"
        "“安装 → 从本地安装”选择该 AK3，重启。" % ctx["ak3_name"],
        "4. 若卡第一屏超过 90s，回刷测试前的 boot/dtbo（或原厂 boot）。"
        "不要把隔离变体当日常内核长期使用。",
        "",
        "## 6. 判定",
        "",
        "- **仍复现同款 bark/panic**：记录 minidump/LAST_KMSG，说明当前变体去掉的变量不是充分必要条件，按总表继续下一步。",
        "- **多轮/≥10 分钟/过夜均未复现**：`boot_id` 不变、`suspend_stats/success` 递增、"
        "`dmesg` 无 bark/panic、无新 minidump/异常计数不增；说明该变量是必要条件/强相关，回报后缩小下一刀。",
        "",
        "## 7. 只读体检辅助",
        "",
        "```bash",
        "adb shell 'su -c \"cat /proc/sys/kernel/random/boot_id; cat /proc/uptime; cat /proc/sys/kernel/tainted; cat /sys/power/suspend_stats/success; cat /proc/modules | wc -l\"'",
        "adb shell 'su -c \"dmesg | grep -E \\\"gh-watchdog|QCOM Apps Watchdog|Kernel panic|PM: suspend entry|PM: suspend exit|disagrees about version\\\" | tail -40\"'",
        "adb shell 'su -c \"ls /proc/sys/hmbird_II 2>&1; ls /proc/device-tree/soc/oplus,hmbird 2>&1; grep -o oplusboot.prjname=[^ ]* /proc/cmdline\"'",
        "```",
        "",
    ]
    (out / "README.md").write_text("\n".join(lines), encoding="utf-8")


def write_sums(out, title, ci):
    sums = out / "sha256sums.txt"
    lines = [
        "# %s" % title,
        "# kernel CI run %s branch %s commit %s"
        % (ci["run"], ci["branch"], ci["commit"]),
    ]
    names = sorted(p.name for p in out.iterdir() if p.is_file() and p.name != sums.name)
    for name in names:
        lines.append("%s  %s" % (sha256(out / name), name))
    sums.write_text("\n".join(lines) + "\n", encoding="utf-8")
    proc = subprocess.run(["sha256sum", "-c", sums.name], cwd=str(out),
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if proc.returncode != 0:
        die("sha256sum -c 自证失败:\n%s" % proc.stdout)
    print(proc.stdout.strip())


def build(args):
    variant = args.variant
    if variant not in VARIANTS:
        die("未知变体 %s（可选：%s）" % (variant, "、".join(VARIANTS)))
    ak3 = pathlib.Path(args.ak3)
    dtbo = pathlib.Path(args.dtbo)
    for p in (ak3, dtbo):
        if not p.is_file():
            die("输入不存在: %s" % p)
    ci = {"run": args.ci_run, "branch": args.ci_branch, "commit": args.ci_commit}
    for k, v in ci.items():
        if not v:
            die("缺少 --ci-run/--ci-branch/--ci-commit 的 %s" % k)
    out = pathlib.Path(args.out)
    if out.exists() and any(out.iterdir()):
        if not args.force:
            die("%s 不是空目录；加 --force 覆盖" % out)
        shutil.rmtree(out)
    ak3_info = inspect_variant_ak3(ak3, variant)
    dtbo_info = inspect_stock_dtbo(dtbo)
    out.mkdir(parents=True, exist_ok=True)
    dtbo_name = "dtbo_stock.img"
    shutil.copy2(ak3, out / ak3.name)
    shutil.copy2(dtbo, out / dtbo_name)
    ctx = {
        "variant": variant,
        "ak3_name": ak3.name,
        "dtbo_name": dtbo_name,
        "ak3": ak3_info,
        "dtbo": dtbo_info,
        "ci": ci,
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "files": [out / dtbo_name, out / ak3.name],
    }
    render_readme(out, ctx)
    write_sums(out, "rmx5010 reboot next isolation kit: %s" % variant, ci)
    print("ok: %s" % out)
    print("  variant     %s" % variant)
    print("  AK3         %s  %s" % (ak3_info["sha256"], ak3.name))
    print("  dtbo        %s  %s" % (dtbo_info["sha256"], dtbo_name))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="组装 RMX5010 第二轮看门狗重启单变量隔离测试包")
    ap.add_argument("--variant", required=True, choices=sorted(VARIANTS))
    ap.add_argument("--ak3", required=True, help="对应变体的 AK3 zip")
    ap.add_argument("--dtbo", required=True, help="原厂 stock dtbo（sha 19967135…）")
    ap.add_argument("--ci-run", required=True)
    ap.add_argument("--ci-branch", required=True)
    ap.add_argument("--ci-commit", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--force", action="store_true")
    build(ap.parse_args(argv))


if __name__ == "__main__":
    main()
