#!/usr/bin/env python3
"""组装 RMX5010 看门狗重启定位用的单变量隔离测试包。

每个包只带：一个 D 内核 AK3、一个已校验 sha256 的 dtbo、README.md（测试条件、
刷写与判定）和 sha256sums.txt。**不带** hmbird_userspace / lz4kds / feeder：
崩溃复现时这些模块均为 ABSENT，测试时必须保持禁用/不存在，也不要投喂场景。

只写普通文件；不调用 fastboot、不刷机、不碰设备。
"""
import argparse
import hashlib
import importlib.util
import pathlib
import shutil
import subprocess
import sys
from datetime import datetime, timezone

HERE = pathlib.Path(__file__).resolve().parent

spec = importlib.util.spec_from_file_location("build_flash_kit", HERE / "build_flash_kit.py")
flash = importlib.util.module_from_spec(spec)
spec.loader.exec_module(flash)

spec2 = importlib.util.spec_from_file_location("build_accept_kit", HERE / "build_accept_kit.py")
accept = importlib.util.module_from_spec(spec2)
spec2.loader.exec_module(accept)

EXT_DTBO_SHA256 = accept.EXPECTED_DTBO_SHA256
# 由原厂 dtbo.img（19967135…）注入 version_type=HMBIRD_OGKI、不注入
# config_type、按 dtc 1.7.1 重算 AVBf/hash descriptor 后的整分区镜像。
OGKI_ONLY_DTBO_SHA256 = "c433791b4f81026fe2140aaccab492ab3b3cdd8603e6575be5e9eccf194bcb5a"
DTBO_BYTES = 25165824

VARIANTS = {
    "baseline-d-cloud": {
        "title": "D+云控基线（对照）",
        "one_change": "与崩溃内核基线等价：D（walt_init_mode=no-exports）+ oplusboot.prjname→24831 云控伪装 + HMBIRD_EXT dtbo；用于确认本分支可复现，以及搭配无 EXT dtbo 做 dtbo 单变量测试。",
        "isolation": "none",
        "cloud_spoof": "y",
        "dtbo_kind": "ext",
        "test_order": "第 0 步对照；配合 dtbo_hmbird_ogki.img 即为变体 no-ext-dtbo。",
        "verify": [
            "`cat /proc/cmdline` 中 `oplusboot.prjname=24831`；`/proc/sys/kernel/tainted` 含 F 位；`/proc/sys/hmbird_II` 存在；`config_type/type` = `HMBIRD_EXT`。",
        ],
    },
    "no-cloud-spoof": {
        "title": "纯 D（去云控项目号伪装）",
        "one_change": "相对 D+云控崩溃基线只去掉内核 oplusboot.prjname=24831 伪装；D/WALT/force-load/hmbird_II/HMBIRD_EXT dtbo 全部保留。",
        "isolation": "none",
        "cloud_spoof": "n",
        "dtbo_kind": "ext",
        "test_order": "第 1 步（先验证云控伪装是否参与）。",
        "verify": [
            "`cat /proc/cmdline` 中 `oplusboot.prjname=24600`（不再伪装）；`/proc/sys/kernel/tainted` 仍含 F 位；`/proc/sys/hmbird_II` 存在；`config_type/type` 仍为 `HMBIRD_EXT`。",
        ],
    },
    "no-ext-dtbo": {
        "title": "D+云控 + 无 HMBIRD_EXT 的 dtbo（HMBIRD_OGKI only）",
        "one_change": "相对 D+云控崩溃基线只把 dtbo 换成无 HMBIRD_EXT 的 HMBIRD_OGKI-only 镜像（0x6018 两个 entry 只有 version_type，无 config_type；由原厂 dtbo 重新注入并更新 AVB 摘要）：内核 D+云控与 AK3 完全不变，仅 hmbird_II 因 DT config_type 缺失不初始化。",
        "isolation": "none",
        "cloud_spoof": "y",
        "dtbo_kind": "ogki-only",
        "test_order": "第 2 步（只换 dtbo；与 baseline-d-cloud 同内核）。",
        "verify": [
            "`/proc/sys/hmbird_II` 不存在；`config_type/type` 不存在；`cmdline` 仍是 `oplusboot.prjname=24831`；`/proc/sys/kernel/tainted` 含 F 位（内核和 AK3 与 baseline-d-cloud 相同）。",
        ],
    },
    "no-hmbird-init": {
        "title": "D+云控 + 跳过 hmbird_II 全部初始化",
        "one_change": "相对 D+云控崩溃基线保持 HMBIRD_EXT dtbo 与全部 D 特性不变，只在 hmbird_common_init() 入口返回：保留符号但不做 hmbird_II/kfunc/sysctl/minidump 初始化。",
        "isolation": "no-hmbird-init",
        "cloud_spoof": "y",
        "dtbo_kind": "ext",
        "test_order": "第 3 步（与 no-ext-dtbo 互证 hmbird_II 初始化这一变量）。",
        "verify": [
            "`/proc/sys/hmbird_II` 不存在（`hmbird_common_init` 没有初始化任何节点）；`config_type/type` 仍是 `HMBIRD_EXT`；`cmdline` 仍是 24831；taint 仍含 F 位。",
        ],
    },
    "no-shadow-tick": {
        "title": "D+云控 + 只关 hmbird_II shadow-tick 常驻 hook",
        "one_change": "相对 D+云控崩溃基线只跳过 hmbird_shadow_tick_init()：不注册 android_vh_scheduler_tick / sched_switch / android_vh_tick_nohz_idle_stop_tick 三个常驻 hook，其余 hmbird_II 初始化不变。",
        "isolation": "no-shadow-tick",
        "cloud_spoof": "y",
        "dtbo_kind": "ext",
        "test_order": "第 4 步（若第 3 步不崩，本步定位到 shadow-tick/tick-nohz 常驻 hook）。",
        "verify": [
            "`/proc/sys/hmbird_II` 存在、`config_type/type` = `HMBIRD_EXT`；taint 仍含 F 位。该变体只关 3 个 tracepoint hook，用户态无法直接读 hook 列表，以 AK3 内 `reboot_isolation=no-shadow-tick` 标记和 CI 源码闸门为准。",
        ],
    },
    "no-hmbird-hooks": {
        "title": "D+云控 + 关 hmbird_II 全部常驻 tracepoint hook",
        "one_change": "相对 D+云控崩溃基线保留 hmbird_II 的 sysctl/freqgov/freq_qos/ctm/dfx/minidump/kfunc 初始化，只跳过 shadow-tick 与 hmbird_II_init 里的全部 register_trace_* 常驻 hook。",
        "isolation": "no-hmbird-hooks",
        "cloud_spoof": "y",
        "dtbo_kind": "ext",
        "test_order": "第 5 步（与 no-shadow-tick 对比，区分 shadow-tick 与其它 hmbird 常驻 hook）。",
        "verify": [
            "`/proc/sys/hmbird_II` 存在、`config_type/type` = `HMBIRD_EXT`；taint 仍含 F 位。以 AK3 内 `reboot_isolation=no-hmbird-hooks` 标记和 CI 源码闸门为准。",
        ],
    },
    "guard-scx-hooks": {
        "title": "D+云控 + scx 常驻 PM/热插拔 hook 加 scx_enabled() 守卫",
        "one_change": "相对 D+云控崩溃基线只改 sched_ext：scx_pm_handler() 与 scx_rq_activate/deactivate() 在 scx_enabled()==false 时直接返回，不再在未 attach 时改 rq->scx bypass 状态或走 handle_hotplug。",
        "isolation": "guard-scx-hooks",
        "cloud_spoof": "y",
        "dtbo_kind": "ext",
        "test_order": "第 6 步（检验 sched_ext 常驻 PM/热插拔 hook 假设）。",
        "verify": [
            "`/proc/sys/hmbird_II` 存在、`config_type/type` = `HMBIRD_EXT`；taint 仍含 F 位。以 AK3 内 `reboot_isolation=guard-scx-hooks` 标记和 CI 源码闸门为准。",
        ],
    },
    "ignore-crc-no-taint": {
        "title": "D+云控 + 接受 CRC mismatch 但不调用 try_to_force_load（无 F taint）",
        "one_change": "相对 D+云控崩溃基线只把 check_version() 的 bad_version 返回值从 try_to_force_load() 改成直接 true：仍然加载全部 CRC 不匹配的厂商 KO，但不打 F taint、不调用 force-load 路径。",
        "isolation": "ignore-crc-no-taint",
        "cloud_spoof": "y",
        "dtbo_kind": "ext",
        "test_order": "第 7 步（检验 force-load/taint 路径；仍加载全部 CRC 不匹配 KO，只去掉 F taint）。",
        "verify": [
            "`/proc/sys/kernel/tainted` **不含 F 位**（CRC mismatch 仍加载但不走 `try_to_force_load`）；`dmesg` 仍可见 `disagrees about version of symbol`；`/proc/sys/hmbird_II` 存在、`config_type/type` = `HMBIRD_EXT`。",
        ],
    },
}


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
    info = accept.inspect_d_ak3(path)
    marker = info["marker"]
    bad = []
    got_iso = marker.get("reboot_isolation")
    if got_iso != meta["isolation"]:
        bad.append("reboot_isolation=%s（期望 %s）" % (got_iso, meta["isolation"]))
    got_cloud = marker.get("cloud_spoof")
    if got_cloud != meta["cloud_spoof"]:
        bad.append("cloud_spoof=%s（期望 %s）" % (got_cloud, meta["cloud_spoof"]))
    if bad:
        die("%s 的隔离标记不是 %s：\n  %s" % (path, variant, "\n  ".join(bad)))
    return dict(info, marker=marker)


def inspect_variant_dtbo(path, kind):
    path = pathlib.Path(path)
    if kind == "ext":
        want = EXT_DTBO_SHA256
        info = flash.verify_dtbo(path, 0x6018, "HMBIRD_OGKI", "HMBIRD_EXT")
        for target in info["targets"]:
            if target["nodes"].get("config_type") != "HMBIRD_EXT":
                die("%s 的 entry %d 缺少 HMBIRD_EXT" % (path, target["entry"]))
    elif kind == "ogki-only":
        want = OGKI_ONLY_DTBO_SHA256
        info = flash.verify_dtbo(path, 0x6018, "HMBIRD_OGKI", None)
        for target in info["targets"]:
            if "config_type" in target["nodes"]:
                die("%s 的 entry %d 仍有 config_type=%s（不是无 EXT 的旧 dtbo）"
                    % (path, target["entry"], target["nodes"]["config_type"]))
    else:
        die("未知 dtbo kind: %s" % kind)
    if path.stat().st_size != DTBO_BYTES:
        die("%s 不是整分区 dtbo：%d != %d" % (path, path.stat().st_size, DTBO_BYTES))
    if info["sha256"] != want:
        die("%s 的 sha256=%s，期望 %s" % (path, info["sha256"], want))
    return info


def _inventory(paths):
    rows = ["| 文件 | 大小 | sha256 | 作用 |", "|---|---|---|---|"]
    for p in paths:
        role = "隔离变体内核（AnyKernel3）" if p.name.startswith("AK3_") else "dtbo 镜像"
        rows.append("| `%s` | %s | `%s` | %s |"
                    % (p.name, _fmt_size(p.stat().st_size), sha256(p), role))
    return "\n".join(rows)


def render_readme(out, ctx):
    v = ctx["variant"]
    meta = VARIANTS[v]
    dtbo_name = ctx["dtbo_name"]
    lines = [
        "# RMX5010 看门狗重启定位测试包：%s" % meta["title"],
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
        "- 内核：D（`walt_init_mode=no-exports`，厂商 `sched-walt.ko` stock，`hmbird_II` 内置）",
        "- `ENABLE_CLOUD_SPOOF`：`%s`（`cloud_spoof=%s`）"
        % ("true" if meta["cloud_spoof"] == "y" else "false", meta["cloud_spoof"]),
        "- `REBOOT_ISOLATION`：`%s`" % meta["isolation"],
        "- dtbo：`%s`，%s"
        % (dtbo_name, "含 `config_type=HMBIRD_EXT`" if meta["dtbo_kind"] == "ext"
           else "只有 `version_type=HMBIRD_OGKI`，无 `config_type`（sha `c433791b…`）"),
        "- CI 出处：run `%s` / branch `%s` / commit `%s`"
        % (ctx["ci"]["run"], ctx["ci"]["branch"], ctx["ci"]["commit"]),
        "",
        "## 2. 包内文件",
        "",
        _inventory(ctx["files"]),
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
        "1. `hmbird_userspace`、`lz4kds`、`hmbird_feeder` 必须**不存在或禁用**（没有 `/data/adb/modules/hmbird_userspace`、"
        "`/data/adb/modules/lz4kds`、`/data/adb/modules/hmbird_feeder`）；测试期间不要 attach/投喂场景。"
        "崩溃复现时这三个模块均为 ABSENT。",
        "2. 不要启用 memcomp；本包内核是 D，不含 memcomp 节点。",
        "3. DT 检查（刷完 dtbo 重启后）：",
        "   - `EXT` 包：`cat /proc/device-tree/soc/oplus,hmbird/config_type/type` = `HMBIRD_EXT`；"
        "`/proc/sys/hmbird_II` 存在（除非本变体是 `no-hmbird-init`，那个变体节点应不存在）。",
        "   - `no-ext-dtbo` 包：`/proc/device-tree/soc/oplus,hmbird/version_type/type` = `HMBIRD_OGKI`，"
        "`config_type/type` 不存在，`/proc/sys/hmbird_II` 不存在。",
        "4. 变体生效核对（重启后先确认）：",
        *["   - " + line for line in meta["verify"]],
        "5. 熄屏 s2idle 触发：保持电池供电（USB 仅用于 adb 记录，触发前拔线）；"
        "`adb shell cmd power wakeup 30000` 后 `adb shell cmd power sleep`（或 `input keyevent 223` 熄屏），"
        "静置 45–90s；重复 3–5 轮，或熄屏电池供电观察 1 夜。"
        "崩溃历史均发生在进入 s2idle 后极短时间内的 QCOM Apps Watchdog bark。",
        "6. 每次测试前记录 `boot_id`、`/sys/power/suspend_stats/success`、"
        "`/data/persist_log/backup/SYSTEM_LAST_KMSG.txt` 与 `/data/persist_log/DCS/minidump` 日期；"
        "用 `/sys/power/suspend_stats` 确认确实进入过内核 suspend（`success` 递增）。",
        "",
        "## 4. 刷写（不自动刷机；由用户在设备侧执行）",
        "",
        "1. 备份当前 boot/dtbo（若还没有）：`fastboot getvar current-slot`，"
        "`fastboot dump` 或按既有备份流程保留 `boot.img`/`dtbo.img`。",
        "2. 如果本包 dtbo 与设备当前 dtbo 不同（或需要确保变量），刷 dtbo：",
        "   `adb reboot bootloader && fastboot flash dtbo %s && fastboot reboot`" % dtbo_name,
        "   （`no-ext-dtbo` 就是只刷这个无 EXT 的 dtbo；其它变体刷 `dtbo_hmbird_ext.img`，sha256 与设备当前 `9364ec93…` 相同时可跳过。）",
        "3. 内核 AK3：`adb push %s /sdcard/Download/`，在 KernelSU/BakaSU 管理器里"
        "“安装 → 从本地安装”选择该 AK3，重启。AK3 只写 boot/init_boot，不写 dtbo。"
        % ctx["ak3_name"],
        "4. 重启后先只读确认身份/DT/节点/模块，再开始熄屏测试。"
        "若卡第一屏超过 90s，按既有备份回刷 boot/dtbo。",
        "",
        "## 5. 判定与回退",
        "",
        "- **复现崩溃**：`boot_id` 变化、`reboot` 原因/异常计数增加、新 minidump 或 `SYSTEM_LAST_KMSG` 含 "
        "`QCOM Apps Watchdog bark`/`Handle a watchdog bite`/`cpuidle_enter_s2idle`；"
        "→ 当前变体的那个变量不足以避免问题，按测试顺序做下一步。",
        "- **未复现**：多轮/过夜 `boot_id` 不变、`suspend_stats/success` 递增、`taint` 无新增、"
        "dmesg 无 bark/panic、无新 minidump；→ 该变量是必要条件/强相关，回报后缩小下一刀。",
        "- 回退：刷回测试前的 boot 与 dtbo（或原厂 boot）。不要用本包做长期日用；这只是定位变体。",
        "",
        "## 6. 只读体检辅助",
        "",
        "```bash",
        "adb shell 'su -c \"cat /proc/sys/kernel/random/boot_id; cat /proc/uptime; cat /proc/sys/kernel/tainted; "
        "cat /sys/power/suspend_stats/success; cat /sys/power/suspend_stats/fail\"'",
        "adb shell 'su -c \"dmesg | grep -E \\\"gh-watchdog|QCOM Apps Watchdog|Kernel panic|PM: suspend entry|PM: suspend exit\\\" | tail -30\"'",
        "adb shell 'su -c \"ls /proc/sys/hmbird_II 2>&1; cat /proc/device-tree/soc/oplus,hmbird/config_type/type 2>&1\"'",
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
    meta = VARIANTS[variant]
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
    dtbo_info = inspect_variant_dtbo(dtbo, meta["dtbo_kind"])
    out.mkdir(parents=True, exist_ok=True)
    dtbo_name = "dtbo_hmbird_ext.img" if meta["dtbo_kind"] == "ext" else "dtbo_hmbird_ogki.img"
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
    }
    ctx["files"] = [out / dtbo_name, out / ak3.name]
    render_readme(out, ctx)
    write_sums(out, "rmx5010 reboot isolation kit: %s" % variant, ci)
    print("ok: %s" % out)
    print("  variant     %s" % variant)
    print("  AK3         %s  %s" % (ak3_info["sha256"], ak3.name))
    print("  dtbo        %s  %s" % (dtbo_info["sha256"], dtbo_name))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="组装 RMX5010 看门狗重启定位隔离测试包")
    ap.add_argument("--variant", required=True, choices=sorted(VARIANTS))
    ap.add_argument("--ak3", required=True, help="对应变体的 AK3 zip")
    ap.add_argument("--dtbo", required=True,
                    help="已校验 dtbo 镜像：EXT 用 9364ec93…，无 EXT 用 c433791b…")
    ap.add_argument("--ci-run", required=True)
    ap.add_argument("--ci-branch", required=True)
    ap.add_argument("--ci-commit", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--force", action="store_true")
    build(ap.parse_args(argv))


if __name__ == "__main__":
    main()
