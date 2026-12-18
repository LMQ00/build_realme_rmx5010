#!/usr/bin/env python3
"""组装 RMX5010 看门狗重启第三轮：真正同条件 no-D 对照内核包。

由当前 D 分支/workflow/基础补丁以 `enable_hmbird_ext=false` 构建：
- 不跑 patch/sched_ext/apply_sched_ext.sh（无 sched_ext core、无内置 hmbird_II、
  无 vendor_ko_force_load、无 lpm_disallow_hook/BPF verifier/kfunc 回移）；
- 不跑 patch/walt612/apply_walt612.sh（无 in-tree WALT/源码/配置）；
- 无 CONFIG_MODULE_FORCE_LOAD，模块按原厂匹配 CRC 加载；
- 保持同一 KSU/SUSFS/Adios 等基础补丁、stock dtbo、无用户态/feeder/memcomp。
只带 AK3 + stock dtbo + README.md + sha256sums.txt；不刷机、不碰设备。
"""
import argparse
import hashlib
import importlib.util
import pathlib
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


def inspect_nod_ak3(path):
    path = pathlib.Path(path)
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        die("%s 不是 zip" % path)
    names = set(z.namelist())
    if "anykernel.sh" not in names:
        die("%s 缺少 anykernel.sh，不是 AnyKernel3 包" % path)
    if not any(n.endswith(".7z") for n in names):
        die("%s 里没有 7z 内核负载" % path)
    if "tools/ak3-core.sh" not in names and "tools/ak3-loader" not in names:
        die("%s 里没有 AK3 后端" % path)
    if "hmbird_builtin.txt" in names:
        die("%s 含 hmbird_builtin.txt，是 D/hmbird AK3，不是 no-D 对照" % path)
    if "memcomp_builtin.txt" in names:
        die("%s 含 memcomp_builtin.txt，不是纯 no-D 对照" % path)
    script = z.read("anykernel.sh").decode("utf-8", "replace")
    if "do.devicecheck=0" not in script:
        print("warning: AK3 没关 devicecheck", file=sys.stderr)
    return {"sha256": sha256(path), "bytes": path.stat().st_size}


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
    lines = [
        "# RMX5010 真正同条件 no-D 对照内核包",
        "",
        "包名：`%s`　生成：%s" % (out.name, ctx["built_at"]),
        "",
        "## 1. 这个包是什么 / 改了什么",
        "",
        "- 由当前 D 定位分支与当前 CI workflow、**同一套基础补丁**构建；"
        "相对 D 崩溃内核只去掉整个 D 补丁块（不是单个 hook/CRC 变体）。",
        "- **不应用** `patch/sched_ext/apply_sched_ext.sh`：没有 6.12 sched_ext core、"
        "没有内置 hmbird_II、没有 `vendor_ko_force_load.patch`、没有 "
        "`lpm_disallow_hook.patch`、没有 BPF verifier/kfunc 回移。",
        "- **不应用** `patch/walt612/apply_walt612.sh`：没有 `kernel/sched/walt`、"
        "没有 `CONFIG_SCHED_WALT`/`WALT_COMPILE_ONLY`/`WALT_NO_EXPORTS`/"
        "`OPLUS_FEATURE_SCHED_EXT`。",
        "- **无** `CONFIG_MODULE_FORCE_LOAD`；厂商/系统 KO 按原厂匹配 CRC 正常加载，"
        "不会出现 F taint 或 `disagrees about version of symbol`。",
        "- 保持基础配置与补丁：`CONFIG_HMBIRD_SCHED=y`（原厂 in-tree hmbird）、"
        "KSU/SUSFS/Adios/LZ4KDS 等基础路径与 D 变体同源；`enable_susfs=true`、"
        "`enable_Adios=true`、`enable_bbg=false`、`enable_scx=false`、"
        "`enable_memcomp=false`、`enable_cloud_spoof=false`（cmdline prjname=24600）、"
        "`walt_init_mode` 不生效（WALT 步骤跳过）。",
        "- dtbo：**原厂 stock dtbo**（无 `oplus,hmbird` 节点）；不带 "
        "hmbird_userspace、lz4kds、hmbird_feeder、memcomp。",
        "- CI 出处：run `%s` / branch `%s` / commit `%s`"
        % (ctx["ci"]["run"], ctx["ci"]["branch"], ctx["ci"]["commit"]),
        "",
        "## 2. 包内文件",
        "",
        "| 文件 | 大小 | sha256 | 作用 |",
        "|---|---|---|---|",
        "| `dtbo_stock.img` | %s | `%s` | 原厂 stock dtbo（无 HMBIRD_EXT） |"
        % (_fmt_size(ctx["dtbo"]["bytes"]), ctx["dtbo"]["sha256"]),
        "| `%s` | %s | `%s` | no-D 对照内核（AnyKernel3） |"
        % (ctx["ak3_name"], _fmt_size(ctx["ak3"]["bytes"]), ctx["ak3"]["sha256"]),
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
        "## 3. 生效核对（刷完重启后，用 root/adb 只读检查）",
        "",
        "```bash",
        "adb shell 'su -c \"cat /proc/sys/kernel/tainted; cat /proc/modules | wc -l; "
        "cat /proc/cmdline | grep -o oplusboot.prjname=[^ ]*\"'",
        "adb shell 'su -c \"cat /proc/config.gz | gzip -d | grep -E "
        "\\\"CONFIG_HMBIRD_SCHED|CONFIG_SCHED_WALT|CONFIG_WALT_COMPILE_ONLY|"
        "CONFIG_WALT_NO_EXPORTS|CONFIG_SCHED_CLASS_EXT|CONFIG_OPLUS_BSP_SCHED_EXT|"
        "CONFIG_MODULE_FORCE_LOAD\\\"\"'",
        "adb shell 'su -c \"ls /proc/sys/hmbird_II 2>&1; ls /proc/device-tree/soc/oplus,hmbird 2>&1\"'",
        "adb shell 'su -c \"cat /sys/devices/platform/hypervisor/hypervisor:qcom,gh-watchdog/wakeup_enable\"'",
        "adb shell 'su -c \"dmesg | grep -E \\\"disagrees about version|Unknown symbol|"
        "QCOM Apps Watchdog|Kernel panic\\\" | tail -20\"'",
        "```",
        "",
        "期望：",
        "- `/proc/sys/kernel/tainted` = `4608`（`W O`，**无 F**；不含 G/F）；",
        "- `/proc/modules` 约 698 个，无 `(F)/(FO)` 模块；`dmesg` 无 `disagrees about version` / `Unknown symbol`；",
        "- `/proc/config.gz`：`CONFIG_HMBIRD_SCHED=y`，`# CONFIG_MODULE_FORCE_LOAD is not set`，"
        "且无 `CONFIG_SCHED_WALT=y`、`CONFIG_SCHED_CLASS_EXT=y`、`CONFIG_OPLUS_BSP_SCHED_EXT=y`、"
        "`CONFIG_WALT_COMPILE_ONLY=y`、`CONFIG_WALT_NO_EXPORTS=y`；",
        "- `/proc/sys/hmbird_II` 与 `/proc/device-tree/soc/oplus,hmbird` 均不存在；"
        "`cmdline` 为 `oplusboot.prjname=24600`；",
        "- 模块/用户态：`hmbird_userspace`、`lz4kds`、`hmbird_feeder` ABSENT/禁用；"
        "厂商 `sched-walt.ko`/`oplus_bsp_sched_ext.ko` 以 stock 方式加载。",
        "",
        "## 4. 与历史稳定基线、D 崩溃内核的异同",
        "",
        "| 项目 | 历史稳定基线（boot_a `79dbd825…`，15h38m / 722 suspend） | 本包 no-D 对照 | D 崩溃变体（align-vendor-crc / sched-ext-only / walt-only 等） |",
        "|---|---|---|---|",
        "| 内核补丁 | 无 D 补丁，原厂配置重编 | 当前分支同源基础补丁，`enable_hmbird_ext=false`，无 D 补丁 | 应用 sched_ext 和/或 WALT 及共享 D 补丁 |",
        "| sched_ext / hmbird_II | 无 | 无 | 有（`SCHED_CLASS_EXT=y`、`OPLUS_BSP_SCHED_EXT=y`、内置 hmbird_II 等） |",
        "| in-tree WALT | 无 | 无 | 有（`SCHED_WALT=y`、`WALT_COMPILE_ONLY=y`、`WALT_NO_EXPORTS=y` 等） |",
        "| force-load/CRC | 无 force-load，模块匹配 CRC | 无 force-load，模块匹配 CRC | 有 `vendor_ko_force_load`+F taint（align-vendor-crc 变体除外，但仍有其他 D 改动） |",
        "| `lpm_disallow_hook` tracepoint | 无 | **无**（本包也去掉了这个三变体共有的 D 改动） | 有（三个已崩 D 变体都加了它） |",
        "| dtbo | 旧 `fae3baf7…`（OGKI-only，无 config_type） | stock `19967135…`（无 `oplus,hmbird` 节点） | stock 或旧 OGKI-only（均无 HMBIRD_EXT） |",
        "| 云控/模块 | prjname=24600，无 userspace/lz4kds/feeder | 相同 | 相同（无云控/无用户态测试） |",
        "",
        "**结论用途**：历史稳定基线曾在无 D 补丁时稳定 15h+；本包把它带到**当前 D 分支与当前 workflow/基础补丁**上重做，"
        "用来区分“D 补丁本身”还是“当前分支基础环境/构建路径”导致 bark。",
        "",
        "## 5. 刷写与回退（不自动刷机；用户侧执行）",
        "",
        "1. 备份当前 boot/dtbo；确认设备当前为 stock dtbo（`/proc/device-tree/soc/oplus,hmbird` 不存在，"
        "dtbo sha 若可见应为 `19967135…`）；若不是，先刷本包 `dtbo_stock.img`：",
        "   `adb reboot bootloader && fastboot flash dtbo dtbo_stock.img && fastboot reboot`。",
        "2. 安装内核：`adb push %s /sdcard/Download/`，在 KernelSU/BakaSU 管理器“安装 → 从本地安装”选择该 AK3，重启。"
        % ctx["ak3_name"],
        "3. 重启后先做第 3 节生效核对，再开始休眠测试；若卡第一屏超过 90s，按备份回刷 boot/dtbo。",
        "",
        "## 6. 判定标准（同条件触发）",
        "",
        "1. 记录初始：`boot_id`、`/proc/uptime`、`tainted`、`/sys/power/suspend_stats/success`、"
        "`/sys/power/suspend_stats/fail`、`/data/persist_log` 最新 minidump/异常重启计数（`abnormalreboot_count`），"
        "以及 `/sys/devices/platform/hypervisor/hypervisor:qcom,gh-watchdog/wakeup_enable` 的当前值"
        "（**只读记录，不要写入修改**；重启后应恢复默认，预计默认值为 1，原厂默认值以另一任务核实为准）。",
        "2. 触发：拔 USB（电池供电），`adb shell cmd power wakeup 120000` 后 "
        "`adb shell cmd power sleep`（或 `adb shell input keyevent 223`）；确认 `dmesg` 有 "
        "`PM: suspend entry (s2idle)` 且 `suspend_stats/success` 递增。",
        "3. **观察窗口：至少 10 分钟、至少 5–10 次 sleep/wake 循环（每次 60–120s），最好再熄屏电池供电过夜**；"
        "历史 D 复现常见在触发后几分钟内 bark，D 变体也已多次在数分钟内复现。",
        "4. 判定：",
        "   - **仍同款 `QCOM Apps Watchdog bark → qcom_wdt_bark_handler → Handle a watchdog bite!`**："
        "记录新 minidump/异常计数；说明并非 D 补丁独有，需检查当前分支基础补丁/构建/测试条件共同因素。",
        "   - **≥10 分钟、5–10 循环/过夜均无 bark，`boot_id` 不变、success 递增、无新 minidump/异常计数不增**："
        "说明 D 补丁块是必要条件；结合已测 D 变体，下一步缩小到三变体共有改动（尤其 `lpm_disallow_hook`）或进一步机理定位。",
        "   - **wakeup_enable 对照观察（最新线索，仅记录不要改）**：同一 `walt-only` 崩溃内核上，"
        "运行时把 `wakeup_enable` 由 1 改为 0 后约 6 分钟内 17 次 s2idle 成功、无 bark/panic、`boot_id` 未变；"
        "而默认 1 时同内核数分钟内即 bark。刷入本 no-D 内核后首次启动应恢复默认值（预计 1；原厂默认值待另一任务核实），"
        "测试时只读记录该值并按原计划熄屏测试，**不要改动它**；若 no-D 在默认值下也不 bark，则进一步支持"
        "问题与 D 侧改动有关。",
        "",
        "## 7. 只读辅助",
        "",
        "```bash",
        "adb shell 'su -c \"cat /proc/sys/kernel/random/boot_id; cat /proc/uptime; cat /proc/sys/kernel/tainted; "
        "cat /sys/power/suspend_stats/success; cat /sys/power/suspend_stats/fail\"'",
        "adb shell 'su -c \"dmesg | grep -E \\\"gh-watchdog|QCOM Apps Watchdog|Kernel panic|PM: suspend entry|PM: suspend exit\\\" | tail -30\"'",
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
    ak3_info = inspect_nod_ak3(ak3)
    dtbo_info = inspect_stock_dtbo(dtbo)
    out.mkdir(parents=True, exist_ok=True)
    dtbo_name = "dtbo_stock.img"
    shutil.copy2(ak3, out / ak3.name)
    shutil.copy2(dtbo, out / dtbo_name)
    ctx = {
        "ak3_name": ak3.name,
        "dtbo_name": dtbo_name,
        "ak3": ak3_info,
        "dtbo": dtbo_info,
        "ci": ci,
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    }
    render_readme(out, ctx)
    write_sums(out, "rmx5010 reboot no-D control kit", ci)
    print("ok: %s" % out)
    print("  AK3   %s  %s" % (ak3_info["sha256"], ak3.name))
    print("  dtbo  %s  %s" % (dtbo_info["sha256"], dtbo_name))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="组装 RMX5010 真正同条件 no-D 对照内核包")
    ap.add_argument("--ak3", required=True)
    ap.add_argument("--dtbo", required=True, help="原厂 stock dtbo（sha 19967135…）")
    ap.add_argument("--ci-run", required=True)
    ap.add_argument("--ci-branch", required=True)
    ap.add_argument("--ci-commit", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--force", action="store_true")
    build(ap.parse_args(argv))


if __name__ == "__main__":
    main()
