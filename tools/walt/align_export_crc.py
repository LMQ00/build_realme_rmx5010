#!/usr/bin/env python3
"""把 vmlinux 里 WALT 的导出 CRC 改成厂商 sched-walt.ko 记录的值（变体 F）。

CONFIG_MODVERSIONS 下，consumer 模块的 __versions 记录的是它编译时绑定的
导出方 CRC。in-tree WALT 的声明即使与厂商模块等价，genksyms 也可能算出不同
CRC，导致 consumer 在 find_symbol() 命中 vmlinux 后以
"disagrees about version of symbol" 被拒收。这个工具只改 __kcrctab 里的
4 字节 CRC，不动符号地址、代码与导出名。

用法：
  align_export_crc.py --vmlinux out/vmlinux --crc-table patch/walt612/vendor_walt_crc.tsv
  align_export_crc.py --vmlinux out/vmlinux --crc-table ... --check
  align_export_crc.py --vmlinux out/vmlinux --crc-table ... --dry-run

--check 只读并返回非零（有差异/缺符号）；CI 在链接后用它自证。
"""
import argparse
import pathlib
import struct
import sys

EM_AARCH64 = 183
SHT_PROGBITS = 1
PT_LOAD = 1
SHF_ALLOC = 0x2


def die(msg):
    print("error: %s" % msg, file=sys.stderr)
    raise SystemExit(2)


class Elf:
    def __init__(self, path):
        self.path = pathlib.Path(path)
        self.data = bytearray(self.path.read_bytes())
        if self.data[:4] != b"\x7fELF" or self.data[4:6] != b"\x02\x01":
            die("%s 不是 ELF64 little-endian" % path)
        self.e_machine = struct.unpack_from("<H", self.data, 0x12)[0]
        if self.e_machine != EM_AARCH64:
            die("%s 不是 AArch64（e_machine=%d）" % (path, self.e_machine))
        e_shoff = struct.unpack_from("<Q", self.data, 0x28)[0]
        e_shentsize = struct.unpack_from("<H", self.data, 0x3A)[0]
        e_shnum = struct.unpack_from("<H", self.data, 0x3C)[0]
        e_shstrndx = struct.unpack_from("<H", self.data, 0x3E)[0]
        e_phoff = struct.unpack_from("<Q", self.data, 0x20)[0]
        e_phentsize = struct.unpack_from("<H", self.data, 0x36)[0]
        e_phnum = struct.unpack_from("<H", self.data, 0x38)[0]

        self.sections = []
        for i in range(e_shnum):
            off = e_shoff + i * e_shentsize
            name, typ, flags, addr, offset, size, link, info, align, entsize = \
                struct.unpack_from("<IIQQQQIIQQ", self.data, off)
            self.sections.append({
                "name_off": name, "type": typ, "flags": flags, "addr": addr,
                "offset": offset, "size": size, "entsize": entsize,
            })
        if not 0 <= e_shstrndx < len(self.sections):
            die("ELF section 名表索引越界")
        shstr = self.sections[e_shstrndx]
        for s in self.sections:
            end = self.data.index(b"\0", shstr["offset"] + s["name_off"])
            s["name"] = bytes(
                self.data[shstr["offset"] + s["name_off"]:end]).decode()

        self.segments = []
        for i in range(e_phnum):
            off = e_phoff + i * e_phentsize
            p_type, p_flags, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_align = \
                struct.unpack_from("<IIQQQQQQ", self.data, off)
            self.segments.append({
                "type": p_type, "offset": p_offset, "vaddr": p_vaddr,
                "filesz": p_filesz,
            })

    def section(self, name):
        for candidate in (name, "_" + name):
            for s in self.sections:
                if s["name"] == candidate:
                    return s
        return None

    def vaddr_to_off(self, addr):
        for seg in self.segments:
            if seg["type"] != PT_LOAD:
                continue
            if seg["vaddr"] <= addr < seg["vaddr"] + seg["filesz"]:
                return seg["offset"] + (addr - seg["vaddr"])
        die("虚拟地址 0x%x 不在任何 PT_LOAD 段里" % addr)

    def read_cstr(self, addr):
        off = self.vaddr_to_off(addr)
        end = self.data.index(b"\0", off)
        return bytes(self.data[off:end]).decode("utf-8", "replace")


def load_crc_table(path):
    table = []
    seen = set()
    for lineno, line in enumerate(pathlib.Path(path).read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) != 3:
            die("%s:%d 不是 symbol\\tcrc\\tsection 格式" % (path, lineno))
        name, crc, sec = fields
        if sec not in ("__ksymtab", "__ksymtab_gpl"):
            die("%s:%d 未知 ksymtab 段 %s" % (path, lineno, sec))
        if name in seen:
            die("%s:%d 重复的符号 %s" % (path, lineno, name))
        seen.add(name)
        try:
            value = int(crc, 0)
        except ValueError:
            die("%s:%d CRC 不是整数：%s" % (path, lineno, crc))
        if not 0 <= value <= 0xFFFFFFFF:
            die("%s:%d CRC 超出 32 位：%s" % (path, lineno, crc))
        table.append((name, value, sec))
    if not table:
        die("%s 里没有 CRC 记录" % path)
    return table


def ksymtab_entries(elf, secname):
    sec = elf.section(secname)
    if sec is None:
        die("vmlinux 里没有 %s 段" % secname)
    if sec["size"] % 12:
        die("%s 大小 %d 不是 12 的倍数" % (secname, sec["size"]))
    entries = []
    for i in range(sec["size"] // 12):
        entry_addr = sec["addr"] + i * 12
        # struct kernel_symbol：value_offset/name_offset/namespace_offset，
        # 都是相对各自字段地址的 PREL32。name 字段在 entry+4。
        name_off = struct.unpack_from("<i", elf.data, sec["offset"] + i * 12 + 4)[0]
        name_addr = entry_addr + 4 + name_off
        entries.append((i, elf.read_cstr(name_addr)))
    return entries


def crctab_section(elf, secname):
    sec = elf.section(secname)
    if sec is None:
        die("vmlinux 里没有 %s 段" % secname)
    if sec["size"] % 4:
        die("%s 大小 %d 不是 4 的倍数" % (secname, sec["size"]))
    return sec


def align(elf, table, write, quiet=False, allow_missing=False):
    # 符号实际落在 __ksymtab 还是 __ksymtab_gpl 以 vmlinux 为准；TSV 的第三列
    # 只记录厂商 KO 的归属，不作为匹配条件（sched_ravg_window 在厂商侧是
    # 非 GPL，in-tree 已按同一 license 导出）。
    index = {}
    for secname in ("__ksymtab", "__ksymtab_gpl"):
        ksym = ksymtab_entries(elf, secname)
        crc_sec = crctab_section(elf, secname.replace("ksymtab", "kcrctab"))
        if crc_sec["size"] // 4 != len(ksym):
            die("%s 有 %d 项但 %s 有 %d 项（索引无法对齐）"
                % (secname, len(ksym), crc_sec["name"], crc_sec["size"] // 4))
        for idx, name in ksym:
            index[name] = (secname, idx)

    missing = [name for name, _, _ in table if name not in index]
    if missing and not allow_missing:
        die("CRC 表里有符号不在 vmlinux 的 __ksymtab 中：%s" % "、".join(missing))
    if missing and not quiet:
        sample = "、".join(missing[:8])
        print("skip %d 个不在 vmlinux __ksymtab 中的符号（由厂商/系统模块自行提供）：%s%s"
              % (len(missing), sample, "…" if len(missing) > 8 else ""))

    mismatches = []
    patched = 0
    for name, crc, _ in table:
        if name not in index:
            if allow_missing:
                continue
            die("CRC 表里有符号不在 vmlinux 的 __ksymtab 中：%s" % name)
        secname, idx = index[name]
        crc_sec = crctab_section(elf, secname.replace("ksymtab", "kcrctab"))
        off = crc_sec["offset"] + idx * 4
        old = struct.unpack_from("<I", elf.data, off)[0]
        if old != crc:
            mismatches.append((name, old, crc))
            if write:
                struct.pack_into("<I", elf.data, off, crc)
                patched += 1

    if not quiet:
        for name, old, new in mismatches:
            print("%-42s 0x%08x -> 0x%08x" % (name, old, new))
    if write and patched:
        elf.path.write_bytes(elf.data)
    return mismatches, patched


def verify_image(elf, table, image_path, allow_missing=False):
    """确认最终 Image（objcopy -O binary 的平铺镜像）里也是对齐后的 CRC。"""
    image = pathlib.Path(image_path).read_bytes()
    base = min(seg["vaddr"] for seg in elf.segments if seg["type"] == PT_LOAD)
    index = {}
    for secname in ("__ksymtab", "__ksymtab_gpl"):
        crc_sec = crctab_section(elf, secname.replace("ksymtab", "kcrctab"))
        for idx, name in ksymtab_entries(elf, secname):
            index[name] = (crc_sec, idx)
    mismatches = []
    for name, crc, _ in table:
        if name not in index:
            if allow_missing:
                continue
            die("CRC 表里有符号不在 vmlinux 的 __ksymtab 中：%s" % name)
        crc_sec, idx = index[name]
        off = crc_sec["addr"] + idx * 4 - base
        if off < 0 or off + 4 > len(image):
            die("%s 在 Image 里的偏移 0x%x 越界（Image %d 字节）"
                % (name, off, len(image)))
        got = struct.unpack_from("<I", image, off)[0]
        if got != crc:
            mismatches.append((name, got, crc, off))
    return mismatches


def main():
    ap = argparse.ArgumentParser(description="对齐 vmlinux 的 WALT 导出 CRC")
    ap.add_argument("--vmlinux", required=True)
    ap.add_argument("--crc-table", required=True)
    ap.add_argument("--image", default="",
                    help="可选：objcopy 后的 arch/arm64/boot/Image，一并自证 CRC 已进产物")
    ap.add_argument("--check", action="store_true",
                    help="只读自证：有差异或缺失就返回非零")
    ap.add_argument("--dry-run", action="store_true", help="只打印差异，不写文件")
    ap.add_argument("--allow-missing", action="store_true",
                    help="跳过不在 vmlinux __ksymtab 中的表项（由厂商/系统模块自行提供的符号）")
    args = ap.parse_args()

    elf = Elf(args.vmlinux)
    table = load_crc_table(args.crc_table)
    write = not args.check and not args.dry_run
    mismatches, patched = align(elf, table, write=write, allow_missing=args.allow_missing)
    if args.image:
        image_mismatches = verify_image(elf, table, args.image,
                                        allow_missing=args.allow_missing)
        if image_mismatches:
            for name, got, want, off in image_mismatches:
                print("%-42s Image[0x%x] 0x%08x != 0x%08x" % (name, off, got, want))
            die("%d 个导出 CRC 没进 %s（Image 没从改写的 vmlinux 重新生成？）"
                % (len(image_mismatches), args.image))
    if args.check:
        if mismatches:
            die("%d 个导出 CRC 与厂商模块记录不一致" % len(mismatches))
        print("ok: %d 个导出 CRC 与厂商模块记录一致%s"
              % (len(table), "（vmlinux 与 Image）" if args.image else ""))
    elif write:
        print("ok: 改写 %d 项，%d 项已一致（%s）"
              % (patched, len(table) - patched, args.vmlinux))
    else:
        print("dry-run: %d 项需要改写" % len(mismatches))


if __name__ == "__main__":
    main()
