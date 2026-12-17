#!/usr/bin/env python3
"""align_export_crc.py 的离线单元测试（不需要内核树或真机）。"""
import importlib.util
import pathlib
import struct
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("align_export_crc", HERE / "align_export_crc.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

BASE = 0x400000
SEG_OFF = 0x1000
SECTIONS = [
    # name, vaddr, file_off, data
    ("__ksymtab_strings", BASE, SEG_OFF, None),
    ("__ksymtab", BASE + 0x1000, SEG_OFF + 0x1000, None),
    ("__ksymtab_gpl", BASE + 0x2000, SEG_OFF + 0x2000, None),
    ("__kcrctab", BASE + 0x3000, SEG_OFF + 0x3000, None),
    ("__kcrctab_gpl", BASE + 0x4000, SEG_OFF + 0x4000, None),
]


def build_elf(path, exports, in_tree_crcs):
    """exports: [(name, section, name_index)]；in_tree_crcs: {name: crc}."""
    strings = b""
    name_off = {}
    for name, _, _ in exports:
        name_off[name] = len(strings)
        strings += name.encode() + b"\0"
    tmp = pathlib.Path(str(path) + ".shstr")
    # 段数据：每段先占位，之后按名字回填 name_offset。
    ksym = {"__ksymtab": bytearray(), "__ksymtab_gpl": bytearray()}
    index = {"__ksymtab": 0, "__ksymtab_gpl": 0}
    entry_vaddr = {s[0]: s[1] for s in SECTIONS}
    for name, sec, _ in exports:
        idx = index[sec]
        index[sec] += 1
        eaddr = entry_vaddr[sec] + idx * 12
        noff = (BASE + name_off[name]) - (eaddr + 4)
        ksym[sec] += struct.pack("<iii", 0, noff, 0)
    crc = {"__ksymtab": bytearray(), "__ksymtab_gpl": bytearray()}
    for name, sec, _ in exports:
        crc[sec] += struct.pack("<I", in_tree_crcs[name])
    data = {
        "__ksymtab_strings": strings,
        "__ksymtab": bytes(ksym["__ksymtab"]),
        "__ksymtab_gpl": bytes(ksym["__ksymtab_gpl"]),
        "__kcrctab": bytes(crc["__ksymtab"]),
        "__kcrctab_gpl": bytes(crc["__ksymtab_gpl"]),
    }
    shstr = b"\0"
    shstr_off = {}
    for name, _, _, _ in SECTIONS:
        shstr_off[name] = len(shstr)
        shstr += name.encode() + b"\0"
    shstr += b".shstrtab\0"
    shstrtab_name = len(shstr) - len(b".shstrtab\0")

    file_size = 0x8000
    buf = bytearray(file_size)
    for name, vaddr, off, _ in SECTIONS:
        buf[off:off + len(data[name])] = data[name]
    shstr_off_file = 0x7000
    buf[shstr_off_file:shstr_off_file + len(shstr)] = shstr

    phoff = 64
    shoff = 0x7800
    e_shnum = len(SECTIONS) + 2  # null + 5 + shstrtab
    buf[0:16] = b"\x7fELF\x02\x01\x01\x00" + b"\0" * 8
    struct.pack_into("<HHIQQQIHHHHHH", buf, 16,
                     2, 183, 1, 0, phoff, shoff, 0, 64, 56, 1, 64, e_shnum,
                     e_shnum - 1)
    # PT_LOAD 覆盖 0x1000..0x5004
    struct.pack_into("<IIQQQQQQ", buf, phoff,
                     1, 4, SEG_OFF, BASE, BASE, 0x4004, 0x4004, 0x1000)
    # null section
    # 5 个数据 section
    for i, (name, vaddr, off, _) in enumerate(SECTIONS, start=1):
        struct.pack_into("<IIQQQQIIQQ", buf, shoff + i * 64,
                         shstr_off[name], 1, 2, vaddr, off,
                         len(data[name]), 0, 0, 1, 0)
    # shstrtab
    struct.pack_into("<IIQQQQIIQQ", buf, shoff + (e_shnum - 1) * 64,
                     shstrtab_name, 3, 0, 0, shstr_off_file, len(shstr), 0, 0, 1, 0)
    pathlib.Path(path).write_bytes(buf)
    return pathlib.Path(path)


class AlignCrcTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.exports = [
            ("sched_ravg_window", "__ksymtab", 0),
            ("walt_rq", "__ksymtab_gpl", 0),
            ("walt_cl_update_util_ops", "__ksymtab_gpl", 0),
        ]
        self.vmlinux = build_elf(self.root / "vmlinux", self.exports,
                                 {"sched_ravg_window": 0x11111111,
                                  "walt_rq": 0x22222222,
                                  "walt_cl_update_util_ops": 0x33333333})
        self.table = self.root / "crc.tsv"
        self.table.write_text(
            "# symbol\tcrc\tsection\n"
            "sched_ravg_window\t0x75071d3a\t__ksymtab\n"
            "walt_rq\t0xaf4e0da5\t__ksymtab_gpl\n"
            "walt_cl_update_util_ops\t0xec0d4c84\t__ksymtab_gpl\n",
            encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_patch_then_check(self):
        elf = tool.Elf(self.vmlinux)
        table = tool.load_crc_table(self.table)
        mismatches, patched = tool.align(elf, table, write=True, quiet=True)
        self.assertEqual(patched, 3)
        self.assertEqual(len(mismatches), 3)
        elf = tool.Elf(self.vmlinux)
        mismatches, patched = tool.align(elf, table, write=False, quiet=True)
        self.assertEqual(mismatches, [])
        self.assertEqual(patched, 0)

    def test_check_detects_mismatch(self):
        elf = tool.Elf(self.vmlinux)
        table = tool.load_crc_table(self.table)
        mismatches, patched = tool.align(elf, table, write=False, quiet=True)
        self.assertEqual(len(mismatches), 3)
        self.assertEqual(patched, 0)

    def _write_image(self, path, crcs):
        data = bytearray(0x5000)
        normal = [crcs["sched_ravg_window"]]
        gpl = [crcs["walt_rq"], crcs["walt_cl_update_util_ops"]]
        for i, v in enumerate(normal):
            struct.pack_into("<I", data, 0x3000 + i * 4, v)
        for i, v in enumerate(gpl):
            struct.pack_into("<I", data, 0x4000 + i * 4, v)
        pathlib.Path(path).write_bytes(data)
        return pathlib.Path(path)

    def test_image_check(self):
        elf = tool.Elf(self.vmlinux)
        table = tool.load_crc_table(self.table)
        image = self._write_image(self.root / "Image", {
            "sched_ravg_window": 0x11111111,
            "walt_rq": 0x22222222,
            "walt_cl_update_util_ops": 0x33333333,
        })
        self.assertEqual(len(tool.verify_image(elf, table, image)), 3)
        tool.align(elf, table, write=True, quiet=True)
        image = self._write_image(self.root / "Image", {
            "sched_ravg_window": 0x75071d3a,
            "walt_rq": 0xaf4e0da5,
            "walt_cl_update_util_ops": 0xec0d4c84,
        })
        self.assertEqual(tool.verify_image(tool.Elf(self.vmlinux), table, image), [])

    def test_rejects_unknown_symbol(self):
        table = self.table.read_text(encoding="utf-8") + \
            "register_scx_sched_gki_ops\t0x79d4dbee\t__ksymtab_gpl\n"
        self.table.write_text(table, encoding="utf-8")
        elf = tool.Elf(self.vmlinux)
        with self.assertRaises(SystemExit):
            tool.align(elf, tool.load_crc_table(self.table), write=False, quiet=True)

    def test_allow_missing_symbol(self):
        table = self.table.read_text(encoding="utf-8") + \
            "vendor_private_symbol\t0x79d4dbee\t__ksymtab\n"
        self.table.write_text(table, encoding="utf-8")
        elf = tool.Elf(self.vmlinux)
        mismatches, patched = tool.align(elf, tool.load_crc_table(self.table),
                                         write=False, quiet=True, allow_missing=True)
        self.assertEqual(patched, 0)
        self.assertEqual(len(mismatches), 3)


if __name__ == "__main__":
    unittest.main()
