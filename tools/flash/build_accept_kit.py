#!/usr/bin/env python3
"""组装 RMX5010 hmbird **D 验收整包**或 **D + memcomp 整包**
（dtbo + 内核 + 17.0 用户态 + feeder）。

与 `build_flash_kit.py` 的区别：
  * 只接受 D（`walt_init_mode=no-exports` + 厂商 sched-walt.ko stock）的 AK3；
    `--memcomp` 还要求 AK3 带 `memcomp_builtin.txt`（CONFIG_MEMCOMP=y、
    zram=n、zswap=n、zstd），并且拒绝 LZ4KDS/zram 模块入包；
  * dtbo 重新从原厂镜像注入并断言 sha256 = 9364ec93…（D 基线已验证值）；
  * 额外放入 FLASH.md / ARCHIVE.md / VERIFY.md、只读体检脚本和一个可安装的
    KernelSU 场景投喂工具（feeder），并生成覆盖除自身外全部文件的
    sha256sums.txt；`--memcomp` 包不包含 feeder（不带王者荣耀本地守护模块）。

只写普通文件；不调用 fastboot、不刷机、不启动手机上的进程。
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
REPO = HERE.parent.parent
TEMPLATES = HERE / "acceptance"
VERIFY_SH = REPO / "tools" / "hmbird" / "verify_hmbird.sh"

spec = importlib.util.spec_from_file_location("build_flash_kit", HERE / "build_flash_kit.py")
flash = importlib.util.module_from_spec(spec)
spec.loader.exec_module(flash)

# CI 在 D 构建上写入的完整标记；任何一项不符都说明不是这次验证过的 D。
D_MARKER = {
    "hmbird_builtin": "CONFIG_OPLUS_BSP_SCHED_EXT=y",
    "walt_init_mode": "no-exports",
    "walt_init_only": "n",
    "walt_compile_only": "y",
    "walt_no_exports": "y",
    "walt_crc_align": "n",
    "walt_vendor_ko": "stock",
    "walt_cycle_counter": "enabled",
    "walt_seg_disable": "none",
    "panic_capture": "n",
}

# D 基线 dtbo：整分区 25,165,824B，entry 1/4 注入 HMBIRD_OGKI+HMBIRD_EXT。
EXPECTED_DTBO_SHA256 = "9364ec93e092d8b684e8995dd70e0d8f9c055b5f99c21ad697e317d6c6ea22a1"
EXPECTED_DTBO_BYTES = 25165824
STOCK_DTBO_SHA256 = "19967135361d4bf89eb0ca1d9bb0c0ef11a7f2a3bcb0e198a297f52efd0a2e1a"
# 本包引用的 D 内核 CI 出处（在 D+ 回滚修复/17.0 节点上补 6.6 ext balance 派发）；换内核重新出包时同步改这三行。
CI_RUN = "49466355702"
CI_BRANCH = "sl-scx-starve-2-d991445b975f"
CI_COMMIT = "302c3b3fb9bf9b52bc3726a0a33e4ae058fa1562"

# --memcomp：CI 在 AK3 内写入的 memcomp 标记；必须全部匹配（硬互斥配置）。
MEMCOMP_MARKER = {
    "memcomp_builtin": "CONFIG_MEMCOMP=y",
    "memcomp_compressor": "zstd",
    "zram": "n",
    "zswap": "n",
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


def _marker(path):
    try:
        with zipfile.ZipFile(path) as z:
            return z.read("hmbird_builtin.txt").decode("utf-8", "replace")
    except (KeyError, zipfile.BadZipFile):
        die("%s 里没有可读的 hmbird_builtin.txt" % path)


def inspect_d_ak3(path):
    info = flash.inspect_ak3(path)
    marker = {}
    for line in _marker(path).splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        marker[k.strip()] = v.strip()
    bad = []
    for k, want in D_MARKER.items():
        got = marker.get(k)
        if got != want:
            bad.append("%s=%s（期望 %s）" % (k, got, want))
    if bad:
        die("%s 不是 D 基线 AK3：\n  %s" % (path, "\n  ".join(bad)))
    return dict(info, marker=marker)


def _parse_marker_text(text, path, name):
    marker = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        marker[k.strip()] = v.strip()
    if not marker:
        die("%s 里的 %s 为空" % (path, name))
    return marker


def inspect_memcomp_ak3(path):
    info = inspect_d_ak3(path)
    try:
        with zipfile.ZipFile(path) as z:
            text = z.read("memcomp_builtin.txt").decode("utf-8", "replace")
    except (KeyError, zipfile.BadZipFile):
        die("%s 不是 memcomp AK3（缺 memcomp_builtin.txt 标记）" % path)
    marker = _parse_marker_text(text, path, "memcomp_builtin.txt")
    bad = []
    for k, want in MEMCOMP_MARKER.items():
        got = marker.get(k)
        if got != want:
            bad.append("%s=%s（期望 %s）" % (k, got, want))
    if bad:
        die("%s 不是 D+memcomp AK3 标记：\n  %s" % (path, "\n  ".join(bad)))
    return dict(info, memcomp_marker=marker)


def inspect_dtbo(path):
    info = flash.verify_dtbo(path, 0x6018, "HMBIRD_OGKI", "HMBIRD_EXT")
    if pathlib.Path(path).stat().st_size != EXPECTED_DTBO_BYTES:
        die("%s 不是整分区 dtbo：%d != %d"
            % (path, pathlib.Path(path).stat().st_size, EXPECTED_DTBO_BYTES))
    if info["sha256"] != EXPECTED_DTBO_SHA256:
        die("%s 的 sha256=%s，不是 D 基线 dtbo（期望 %s）"
            % (path, info["sha256"], EXPECTED_DTBO_SHA256))
    return info


def inspect_userspace(path):
    info = flash.inspect_userspace_ksu(path)
    if info.get("variant") != "17.0":
        die("%s 不是 17.0 用户态模块（stub+libhmbirdm.so）" % path)
    return info


def inspect_lz4(path):
    return flash.inspect_lz4_ksu(path)


def inspect_feeder(path):
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            for name in ("module.prop", "feeder.sh", "scene_game.xml", "bin/feeder.dex"):
                if name not in names:
                    die("%s 缺少 %s（不是 feeder 模块）" % (path, name))
            prop = z.read("module.prop").decode("utf-8", "replace")
            if not re.search(r"^id=hmbird_feeder$", prop, re.M):
                die("%s 的 module.prop id 不是 hmbird_feeder" % path)
            dex = z.read("bin/feeder.dex")
            if not dex.startswith(b"dex\n"):
                die("%s 的 bin/feeder.dex 不是 dex" % path)
            script = z.read("feeder.sh").decode("utf-8", "replace")
            if "HmClient" not in script or "app_process" not in script:
                die("%s 的 feeder.sh 不像投喂脚本" % path)
            if "HmHeartbeat" not in script or "HMBIRD_SCENE_HEARTBEAT" not in script:
                die("%s 的 feeder.sh 不含客户端场景心跳（attach 需 HmHeartbeat/type=9）" % path)
            if b"HmHeartbeat" not in dex:
                die("%s 的 bin/feeder.dex 不含 HmHeartbeat 类（旧版一次性投喂包？）" % path)
            xml = z.read("scene_game.xml").decode("utf-8", "replace")
            if 'description="hmbird_game"' not in xml or '<hmbird state="true"' not in xml:
                die("%s 的 scene_game.xml 不是 hmbird_game 场景" % path)
    except zipfile.BadZipFile:
        die("%s 不是 zip" % path)
    return {"path": str(path), "sha256": sha256(path), "bytes": path.stat().st_size}


def _fmt_size(n):
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return "%d %s" % (n, unit) if unit == "B" else "%.1f %s" % (n, unit)
        n /= 1024.0


def _role(name):
    if name.startswith("AK3_"):
        return "D 内核（AnyKernel3）"
    if name.startswith("dtbo"):
        return "dtbo（HMBIRD_OGKI + HMBIRD_EXT）"
    if name.startswith("hmbird_userspace"):
        return "17.0 用户态 manager（KernelSU 模块）"
    if name.startswith("hmbird_feeder"):
        return "场景投喂工具（KernelSU 模块）"
    if name.startswith("lz4kds"):
        return "LZ4KDS（可选）"
    if name == "verify_hmbird.sh":
        return "只读体检脚本"
    return "文档"


def _inventory(files):
    rows = ["| 文件 | 大小 | sha256 | 作用 |", "|---|---|---|---|"]
    for p in files:
        rows.append("| `%s` | %s | `%s` | %s |"
                    % (p.name, _fmt_size(p.stat().st_size), sha256(p), _role(p.name)))
    return "\n".join(rows)


def render_docs(out, ctx):
    order = ["dtbo_hmbird_ext.img", ctx["ak3_name"], ctx["userspace_name"],
             ctx["lz4_name"], ctx["feeder_name"], "verify_hmbird.sh"]
    files = [out / name for name in order]
    repl = {
        "{{KIT_NAME}}": out.name,
        "{{BUILT_AT}}": ctx["built_at"],
        "{{AK3}}": ctx["ak3_name"],
        "{{AK3_SHA256}}": ctx["ak3"]["sha256"],
        "{{AK3_BYTES}}": _fmt_size(ctx["ak3"]["bytes"]),
        "{{DTBO}}": "dtbo_hmbird_ext.img",
        "{{DTBO_SHA256}}": ctx["dtbo"]["sha256"],
        "{{DTBO_BYTES}}": _fmt_size(ctx["dtbo"]["bytes"]),
        "{{DTBO_TOTAL}}": str(ctx["dtbo"]["total_size"]),
        "{{USERSPACE}}": ctx["userspace_name"],
        "{{USERSPACE_SHA256}}": ctx["userspace"]["sha256"],
        "{{LZ4}}": ctx["lz4_name"],
        "{{LZ4_SHA256}}": ctx["lz4"]["sha256"],
        "{{FEEDER}}": ctx["feeder_name"],
        "{{FEEDER_SHA256}}": ctx["feeder"]["sha256"],
        "{{VERIFY_SH_SHA256}}": ctx["verify_sh_sha256"],
        "{{STOCK_DTBO_SHA256}}": ctx["stock_sha256"],
        "{{CI_RUN}}": CI_RUN,
        "{{CI_BRANCH}}": CI_BRANCH,
        "{{CI_COMMIT}}": CI_COMMIT,
        "{{INVENTORY}}": _inventory(files),
    }
    templates = {
        "FLASH.md": "FLASH_D.md",
        "ARCHIVE.md": "ARCHIVE_D.md",
        "VERIFY.md": "VERIFY_D.md",
    }
    for name, tpl_name in templates.items():
        tpl = (TEMPLATES / tpl_name).read_text(encoding="utf-8")
        for k, v in repl.items():
            tpl = tpl.replace(k, v)
        left = re.findall(r"\{\{[A-Z0-9_]+\}\}", tpl)
        if left:
            die("%s 里还有未替换的占位符：%s" % (tpl_name, ", ".join(sorted(set(left)))))
        (out / name).write_text(tpl, encoding="utf-8")


def render_memcomp_docs(out, ctx):
    order = ["dtbo_hmbird_ext.img", ctx["ak3_name"], ctx["userspace_name"],
             "verify_hmbird.sh"]
    files = [out / name for name in order]
    repl = {
        "{{KIT_NAME}}": out.name,
        "{{BUILT_AT}}": ctx["built_at"],
        "{{AK3}}": ctx["ak3_name"],
        "{{AK3_SHA256}}": ctx["ak3"]["sha256"],
        "{{AK3_BYTES}}": _fmt_size(ctx["ak3"]["bytes"]),
        "{{DTBO}}": "dtbo_hmbird_ext.img",
        "{{DTBO_SHA256}}": ctx["dtbo"]["sha256"],
        "{{DTBO_BYTES}}": _fmt_size(ctx["dtbo"]["bytes"]),
        "{{DTBO_TOTAL}}": str(ctx["dtbo"]["total_size"]),
        "{{USERSPACE}}": ctx["userspace_name"],
        "{{USERSPACE_SHA256}}": ctx["userspace"]["sha256"],
        "{{VERIFY_SH_SHA256}}": ctx["verify_sh_sha256"],
        "{{STOCK_DTBO_SHA256}}": ctx["stock_sha256"],
        "{{CI_RUN}}": ctx["ci"]["run"],
        "{{CI_BRANCH}}": ctx["ci"]["branch"],
        "{{CI_COMMIT}}": ctx["ci"]["commit"],
        "{{INVENTORY}}": _inventory_memcomp(files),
    }
    templates = {
        "FLASH.md": "FLASH_MEMCOMP.md",
        "ARCHIVE.md": "ARCHIVE_MEMCOMP.md",
        "VERIFY.md": "VERIFY_MEMCOMP.md",
    }
    for name, tpl_name in templates.items():
        tpl = (TEMPLATES / tpl_name).read_text(encoding="utf-8")
        for k, v in repl.items():
            tpl = tpl.replace(k, v)
        left = re.findall(r"\{\{[A-Z0-9_]+\}\}", tpl)
        if left:
            die("%s 里还有未替换的占位符：%s" % (tpl_name, ", ".join(sorted(set(left)))))
        (out / name).write_text(tpl, encoding="utf-8")


def _role_memcomp(name):
    if name.startswith("AK3_"):
        return "D + memcomp 内核（AnyKernel3）"
    if name.startswith("dtbo"):
        return "dtbo（HMBIRD_OGKI + HMBIRD_EXT）"
    if name.startswith("hmbird_userspace"):
        return "17.0 用户态 manager（KernelSU 模块）"
    if name == "verify_hmbird.sh":
        return "只读体检脚本"
    return "文档"


def _inventory_memcomp(files):
    rows = ["| 文件 | 大小 | sha256 | 作用 |", "|---|---|---|---|"]
    for p in files:
        rows.append("| `%s` | %s | `%s` | %s |"
                    % (p.name, _fmt_size(p.stat().st_size), sha256(p),
                       _role_memcomp(p.name)))
    return "\n".join(rows)


def write_sums(out, title="rmx5010 hmbird D acceptance kit", ci=None):
    sums = out / "sha256sums.txt"
    if ci is None:
        ci = {"run": CI_RUN, "branch": CI_BRANCH, "commit": CI_COMMIT}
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
    memcomp = bool(getattr(args, "memcomp", False))
    stock = pathlib.Path(args.stock_dtbo)
    ak3 = pathlib.Path(args.ak3)
    userspace = pathlib.Path(args.hmbird_userspace)
    lz4_arg = getattr(args, "lz4_ksu", "") or ""
    feeder_arg = getattr(args, "feeder_module", "") or ""
    if memcomp:
        if lz4_arg:
            die("memcomp 与 LZ4KDS/zram 互斥：--memcomp 不能传 --lz4-ksu")
        if feeder_arg:
            die("按当前需求，memcomp 包不包含 feeder/王者荣耀本地守护模块，不能传 --feeder-module")
        ci = {
            "run": getattr(args, "ci_run", "") or "",
            "branch": getattr(args, "ci_branch", "") or "",
            "commit": getattr(args, "ci_commit", "") or "",
        }
        for k, v in ci.items():
            if not v:
                die("--memcomp 需要 --ci-run/--ci-branch/--ci-commit（文档写明内核出处），缺少 %s" % k)
        feeder = None
        inputs = (stock, ak3, userspace)
    else:
        if not lz4_arg:
            die("D 验收包必须提供 --lz4-ksu（memcomp 包才不带 LZ4KDS）")
        if not feeder_arg:
            die("D 验收包必须提供 --feeder-module")
        lz4 = pathlib.Path(lz4_arg)
        feeder = pathlib.Path(feeder_arg)
        ci = None
        inputs = (stock, ak3, userspace, lz4, feeder)
    for p in inputs:
        if not p.is_file():
            die("输入不存在: %s" % p)

    out = pathlib.Path(args.out)
    if out.exists() and any(out.iterdir()) and not args.force:
        die("%s 不是空目录；加 --force 覆盖" % out)
    if memcomp and out.exists() and args.force:
        # 避免旧 LZ4KDS 或其他残留文件混进 memcomp 刷机包。
        shutil.rmtree(out)

    ak3_info = inspect_memcomp_ak3(ak3) if memcomp else inspect_d_ak3(ak3)
    userspace_info = inspect_userspace(userspace)
    lz4_info = None if memcomp else inspect_lz4(lz4)
    feeder_info = None if memcomp else inspect_feeder(feeder)
    stock_sha = sha256(stock)
    if stock_sha != STOCK_DTBO_SHA256:
        print("warning: 原厂 dtbo sha256=%s 与 D 基线的 %s 不同，仍按输出哈希校验"
              % (stock_sha, STOCK_DTBO_SHA256), file=sys.stderr)

    out.mkdir(parents=True, exist_ok=True)
    dtbo_out = out / "dtbo_hmbird_ext.img"
    inject_log = flash.inject_dtbo(stock, dtbo_out, 0x6018, "HMBIRD_OGKI",
                                   "HMBIRD_EXT", args.dtc, EXPECTED_DTBO_BYTES)
    dtbo_info = inspect_dtbo(dtbo_out)
    shutil.copy2(ak3, out / ak3.name)
    shutil.copy2(userspace, out / userspace.name)
    if lz4_info:
        shutil.copy2(lz4, out / lz4.name)
    if feeder:
        shutil.copy2(feeder, out / feeder.name)
    shutil.copy2(VERIFY_SH, out / "verify_hmbird.sh")

    ctx = {
        "ak3": ak3_info, "ak3_name": ak3.name,
        "userspace": userspace_info, "userspace_name": userspace.name,
        "lz4": lz4_info, "lz4_name": lz4.name if lz4_info else "",
        "feeder": feeder_info, "feeder_name": feeder.name if feeder else "",
        "dtbo": dtbo_info, "stock_sha256": stock_sha,
        "verify_sh_sha256": sha256(out / "verify_hmbird.sh"),
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "ci": ci or {"run": CI_RUN, "branch": CI_BRANCH, "commit": CI_COMMIT},
    }
    if memcomp:
        render_memcomp_docs(out, ctx)
        write_sums(out, title="rmx5010 hmbird D+memcomp kit", ci=ci)
    else:
        render_docs(out, ctx)
        write_sums(out)
    if memcomp:
        leftovers = [p.name for p in out.iterdir()
                     if "lz4" in p.name.lower() or p.name.startswith("hmbird_feeder")]
        if leftovers:
            die("memcomp 包里出现禁止的 LZ4KDS/feeder 残留：%s" % ", ".join(leftovers))

    print(inject_log)
    print("ok: %s" % out)
    print("  dtbo        %s" % dtbo_info["sha256"])
    print("  AK3         %s  %s" % (ak3_info["sha256"], ak3.name))
    print("  userspace   %s  %s" % (userspace_info["sha256"], userspace.name))
    if feeder_info:
        print("  feeder      %s  %s" % (feeder_info["sha256"], feeder.name))
    if lz4_info:
        print("  lz4         %s  %s" % (lz4_info["sha256"], lz4.name))
    if memcomp:
        print("  memcomp     CONFIG_MEMCOMP=y compressor=zstd zram=n zswap=n (no LZ4KDS)")
    print("  docs        FLASH.md ARCHIVE.md VERIFY.md sha256sums.txt")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="组装 RMX5010 hmbird D / D+memcomp 整包")
    ap.add_argument("--stock-dtbo", required=True, help="原厂 dtbo.img（整分区）")
    ap.add_argument("--ak3", required=True, help="D 变体 AK3（walt_init_mode=no-exports；--memcomp 时还要 memcomp_builtin.txt）")
    ap.add_argument("--hmbird-userspace", required=True, help="17.0 用户态 KernelSU 模块 zip")
    ap.add_argument("--lz4-ksu", default="", help="LZ4KDS KernelSU 模块 zip（D 包必填；--memcomp 禁止）")
    ap.add_argument("--feeder-module", default="", help="hmbird_feeder_ksu-*.zip（D 包必填；--memcomp 包禁止携带）")
    ap.add_argument("--out", required=True, help="输出目录")
    ap.add_argument("--dtc", default="dtc", help="dtc >= 1.7.1")
    ap.add_argument("--force", action="store_true", help="输出目录非空时覆盖")
    ap.add_argument("--memcomp", action="store_true", help="组装 D + memcomp 包（不含 LZ4KDS/zram，文档写 memcomp 校验）")
    ap.add_argument("--ci-run", default="", help="--memcomp 必填：产出该 AK3 的 CI run id")
    ap.add_argument("--ci-branch", default="", help="--memcomp 必填：CI 分支")
    ap.add_argument("--ci-commit", default="", help="--memcomp 必填：CI commit")
    build(ap.parse_args(argv))


if __name__ == "__main__":
    main()
