#!/usr/bin/env python3
"""Check KCFI type hashes of the legacy hmbird_ops facade in vmlinux.

sched_assist.ko and game_opt.ko load the function pointers from
rq->android_oem_data1[14] and verify the 4-byte KCFI type word immediately
before each target.  The prototypes in hmbird_II_legacy.c must therefore
produce the exact stock hashes:

  bool (*)(void)         0x7f318e9b
  int  (*)(void)         0x36b1c5a6
  unsigned int (*)(void) 0x837de525

The vmlinux ELF parser is deliberately minimal (only section headers are
needed) so CI does not depend on pyelftools.
"""
import argparse
import struct
import sys

EXPECTED = {
    "hmbird_II_legacy_scx_enable": 0x7f318e9b,
    "hmbird_II_legacy_boost_enable": 0x36b1c5a6,
    "hmbird_II_legacy_boost_bottom_freq": 0x837de525,
    "hmbird_II_legacy_boost_weight": 0x36b1c5a6,
}


def load_map(path):
    symbols = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            parts = line.split()
            if len(parts) < 3:
                continue
            try:
                addr = int(parts[0], 16)
            except ValueError:
                continue
            symbols[parts[2]] = addr
    return symbols


def load_alloc_sections(path):
    data = open(path, "rb").read()
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        raise ValueError("不是 64-bit little-endian ELF: %s" % path)
    e_shoff = struct.unpack_from("<Q", data, 0x28)[0]
    e_shentsize = struct.unpack_from("<H", data, 0x3A)[0]
    e_shnum = struct.unpack_from("<H", data, 0x3C)[0]
    sections = []
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        if off + 64 > len(data):
            raise ValueError("ELF section header out of range")
        sh_addr, sh_offset, sh_size = struct.unpack_from("<QQQ", data, off + 16)
        if sh_addr and sh_size:
            sections.append((sh_addr, sh_addr + sh_size, sh_offset))
    return data, sections


def read_vaddr(data, sections, addr, size):
    for start, end, foff in sections:
        if start <= addr and addr + size <= end:
            pos = foff + (addr - start)
            return data[pos:pos + size]
    raise ValueError("vaddr 0x%x not in any allocated section" % addr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--vmlinux", required=True)
    ap.add_argument("--map", required=True)
    args = ap.parse_args()

    symbols = load_map(args.map)
    data, sections = load_alloc_sections(args.vmlinux)
    failed = False
    for name, expected in EXPECTED.items():
        if name not in symbols:
            print("::error::System.map 缺少 %s" % name)
            failed = True
            continue
        addr = symbols[name]
        raw = read_vaddr(data, sections, addr - 4, 4)
        got = struct.unpack("<I", raw)[0]
        if got != expected:
            print("::error::%s KCFI hash 0x%08x != 期望 0x%08x" %
                  (name, got, expected))
            failed = True
        else:
            print("%s: KCFI 0x%08x OK (addr 0x%x)" % (name, got, addr))
    if failed:
        return 1
    print("legacy hmbird_ops KCFI hashes match vendor expectations")
    return 0


if __name__ == "__main__":
    sys.exit(main())
