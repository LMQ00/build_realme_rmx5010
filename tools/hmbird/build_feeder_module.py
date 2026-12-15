#!/usr/bin/env python3
"""把 D 验收用的 hmbird 场景投喂工具打成 KernelSU 模块。

输入是 `tools/hmbird/feeder/` 下的 Java 源码、场景 XML 和 feeder.sh。默认用
javac + d8 现场编译 classes.dex；也可以用 --dex 传一个已编好的 dex。

模块只放文件，不注册任何 post-fs-data/service 脚本——投喂是手动动作，避免
开机自动 attach。安装后由用户执行：

    su -c 'sh /data/adb/modules/hmbird_feeder/feeder.sh help'

只写普通文件；不连真机、不刷机、不启动任何进程。
"""
import argparse
import hashlib
import pathlib
import shutil
import subprocess
import sys
import tempfile
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
FEEDER_DIR = HERE / "feeder"
SRC = ("HmClient.java", "HmOsense.java", "HmHeartbeat.java")
ZIP_NAME = "hmbird_feeder_ksu-6.6.118.zip"

MODULE_PROP = """id=hmbird_feeder
name=风驰 hmbird 场景投喂（验证工具）
version=0.3-r0
versionCode=3
author=LMQ00
description=手动给 17.0 manager 先起 type=9 场景心跳再发 HMBIRD_II_ENTER（type=1）；不自动运行，安装后手动执行 feeder.sh attach/exit。配合 D+ 验收包使用。
"""

CUSTOMIZE = """#!/system/bin/sh
# 只安装文件；不注册开机服务，不自动投喂。
ui_print "- hmbird 场景投喂工具（手动执行，不自动运行）"
for f in bin/feeder.dex scene_game.xml feeder.sh; do
	[ -f "$MODPATH/$f" ] || abort "模块包缺少 $f"
done
grep -q '^dex' "$MODPATH/bin/feeder.dex" 2>/dev/null || \\
	abort "bin/feeder.dex 不是 dex 文件"
set_perm_recursive "$MODPATH" 0 0 0755 0644
for f in feeder.sh customize.sh uninstall.sh; do
	[ -f "$MODPATH/$f" ] && set_perm "$MODPATH/$f" 0 0 0755
done
ui_print "- 安装完成；本模块不会自动启动"
ui_print "- 用法: su -c 'sh /data/adb/modules/hmbird_feeder/feeder.sh help'"
ui_print "- 先确认 hmbird_userspace 的 manager 已经起来（feeder.sh status）"
"""

UNINSTALL = """#!/system/bin/sh
# 不自动退出场景：卸载前如果还 attach 着，先手动跑 feeder.sh exit。
exit 0
"""

README = """# hmbird_feeder

手动给 17.0 hmbird manager 投喂场景的 KernelSU 模块。

- 不注册 post-fs-data/service，不会开机自动运行；
- `bin/feeder.dex`：HmClient（binder 事务）/ HmHeartbeat（type=9 场景心跳循环）/ HmOsense（osense 事件）；
- `scene_game.xml`：hmbird_game（scene 0，hmbird state=true）；
- `feeder.sh`：status / feed / attach / exit / watch / load / collect。

用法：

```sh
su -c 'sh /data/adb/modules/hmbird_feeder/feeder.sh status'
su -c 'sh /data/adb/modules/hmbird_feeder/feeder.sh attach 60'
su -c 'sh /data/adb/modules/hmbird_feeder/feeder.sh load 3'
su -c 'sh /data/adb/modules/hmbird_feeder/feeder.sh exit'
```

`attach` 先拉起后台 `HmHeartbeat`（每秒发一次
`notifyInfoSync(type=9 HMBIRD_SCENE_HEARTBEAT)` 续 manager 的 5s 场景看门狗），
再发一次 `notifyInfoSync(type=1)`，并观察 6s 确认没有自动 detach 才返回；`exit` 停心跳、发 `type=2` 并按包内口径
报 `bpf_status` / `detach_ret` / `scene.attached`。投喂会改变 manager 的场景状态
和 governor；失败不要连续重试。失败后先 `collect`，再按验收包 VERIFY.md 的失败
映射表定位。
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


def build_dex(dest, javac, d8, android_jar):
    """javac + d8 编出 classes.dex；失败时把工具输出带出来。"""
    sources = [FEEDER_DIR / name for name in SRC]
    for src in sources:
        if not src.is_file():
            die("缺少源码 %s" % src)
    if not android_jar:
        die("没有 --dex 时必须给 --android-jar（例如 $ANDROID_HOME/platforms/android-36/android.jar）")
    with tempfile.TemporaryDirectory(prefix="hmbird-feeder-dex-") as tmp:
        tmp = pathlib.Path(tmp)
        classes = tmp / "classes"
        dexdir = tmp / "dex"
        classes.mkdir()
        dexdir.mkdir()
        cmd = [javac, "-source", "8", "-target", "8", "-Xlint:-options",
               "-bootclasspath", str(android_jar), "-d", str(classes)]
        cmd += [str(s) for s in sources]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if proc.returncode != 0:
            die("javac 失败:\n%s" % proc.stdout)
        class_files = sorted(str(p) for p in classes.glob("*.class"))
        if not class_files:
            die("javac 没有产出 class 文件")
        cmd = [d8, "--lib", str(android_jar), "--output", str(dexdir)] + class_files
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if proc.returncode != 0:
            die("d8 失败:\n%s" % proc.stdout)
        produced = dexdir / "classes.dex"
        if not produced.is_file():
            die("d8 没有产出 classes.dex")
        shutil.copy2(produced, dest)


def inspect_dex(path):
    if not path.is_file():
        die("dex 不存在: %s" % path)
    data = path.read_bytes()
    if not data.startswith(b"dex\n"):
        die("%s 不是 dex（magic 不是 dex\\n）" % path)
    return {"path": str(path), "sha256": sha256(path), "bytes": len(data)}


def build(args):
    feeder = FEEDER_DIR
    for name in ("feeder.sh", "scene_game.xml"):
        if not (feeder / name).is_file():
            die("缺少 %s" % (feeder / name))
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    zpath = out / ZIP_NAME

    with tempfile.TemporaryDirectory(prefix="hmbird-feeder-") as tmp:
        tmp = pathlib.Path(tmp)
        dex = tmp / "feeder.dex"
        if args.dex:
            shutil.copy2(args.dex, dex)
        else:
            build_dex(dex, args.javac, args.d8, args.android_jar)
        inspect_dex(dex)

        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("module.prop", MODULE_PROP)
            z.writestr("customize.sh", CUSTOMIZE)
            z.writestr("uninstall.sh", UNINSTALL)
            z.writestr("README.md", README)
            z.write(feeder / "scene_game.xml", "scene_game.xml")
            z.write(feeder / "feeder.sh", "feeder.sh")
            z.write(dex, "bin/feeder.dex")

    print("ok: %s" % zpath)
    print("  sha256 %s" % sha256(zpath))
    print("  bytes  %d" % zpath.stat().st_size)
    return zpath


def main(argv=None):
    ap = argparse.ArgumentParser(description="打包 hmbird 场景投喂 KernelSU 模块")
    ap.add_argument("--out", required=True, help="输出目录（写 hmbird_feeder_ksu-6.6.118.zip）")
    ap.add_argument("--dex", default="", help="可选：已编好的 classes.dex；不给则用 javac+d8")
    ap.add_argument("--javac", default="javac")
    ap.add_argument("--d8", default="d8")
    ap.add_argument("--android-jar", default="", help="android.jar（使用 --dex 时不需要）")
    return build(ap.parse_args(argv))


if __name__ == "__main__":
    main()
