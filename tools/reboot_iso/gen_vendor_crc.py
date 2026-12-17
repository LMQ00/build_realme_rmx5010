#!/usr/bin/env python3
"""从一组原厂 .ko 的 __versions 段汇总 symbol→CRC 表（供 align-vendor-crc 变体）。

只读取输入目录里的 *.ko，解析 ELF64 段表；不加载模块、不接触设备。
用法示例（表来源：ColorOS 17.0.1.200 的 vendor_boot/vendor_dlkm/system_dlkm）：
  gen_vendor_crc.py \
    --module-dir tmp/verify-walt3-boot/vendor_ramdisk/root/lib/modules \
    --module-dir tmp/prjname-risk/extract/vendor_dlkm/lib/modules \
    --module-dir tmp/reboot-next/system_dlkm \
    --out patch/reboot_iso/vendor_ko_crc.tsv
"""
import argparse
import collections
import pathlib
import struct
import sys


def sections(data):
    if data[:4] != b"\x7fELF" or data[4:6] != b"\x02\x01":
        raise ValueError("not ELF64 little-endian")
    e_shoff = struct.unpack_from("<Q", data, 0x28)[0]
    e_shentsize = struct.unpack_from("<H", data, 0x3A)[0]
    e_shnum = struct.unpack_from("<H", data, 0x3C)[0]
    e_shstrndx = struct.unpack_from("<H", data, 0x3E)[0]
    secs = []
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        name, typ, flags, addr, offset, size, link, info, align, entsize = \
            struct.unpack_from("<IIQQQQIIQQ", data, off)
        secs.append((name, offset, size))
    shoff = secs[e_shstrndx][1]
    out = {}
    for name_off, offset, size in secs:
        end = data.index(b"\0", shoff + name_off)
        name = data[shoff + name_off:end].decode()
        out[name] = (offset, size)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--module-dir", action="append", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    crcs = collections.defaultdict(set)
    files = 0
    for d in args.module_dir:
        for p in sorted(pathlib.Path(d).glob("*.ko")):
            files += 1
            data = p.read_bytes()
            secs = sections(data)
            ver = secs.get("__versions")
            if not ver:
                continue
            raw = data[ver[0]:ver[0] + ver[1]]
            if len(raw) % 64:
                print("error: %s __versions 不是 64 字节项" % p, file=sys.stderr)
                return 2
            for i in range(len(raw) // 64):
                crc, = struct.unpack_from("<Q", raw, i * 64)
                name = raw[i * 64 + 8:i * 64 + 64].split(b"\0")[0].decode()
                crcs[name].add(crc)
    conflicts = {s: v for s, v in crcs.items() if len(v) > 1}
    if conflicts:
        print("error: 同一符号在原厂模块间 CRC 冲突：%s"
              % list(conflicts.items())[:5], file=sys.stderr)
        return 2
    lines = [
        "# RMX5010 ColorOS 17.0.1.200 原厂 vendor_boot/vendor_dlkm/system_dlkm 模块 __versions 汇总。",
        "# 来源：%d 个 .ko；共 %d 个被导入符号；同一符号在所有模块中 CRC 一致。"
        % (files, len(crcs)),
        "# 对齐 vmlinux __kcrctab 用；第三列只作占位，align_export_crc.py 按 vmlinux 实际段匹配。",
        "# symbol\\tcrc\\tksymtab_section",
    ]
    for sym in sorted(crcs):
        lines.append("%s\t0x%08x\t__ksymtab" % (sym, next(iter(crcs[sym]))))
    pathlib.Path(args.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("ok: %d files, %d symbols -> %s" % (files, len(crcs), args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
