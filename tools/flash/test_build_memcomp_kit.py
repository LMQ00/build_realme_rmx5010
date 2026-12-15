#!/usr/bin/env python3
"""build_accept_kit.py --memcomp 的离线单元测试。"""
import argparse
import importlib.util
import pathlib
import struct
import tempfile
import unittest
import zipfile
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("build_accept_kit", HERE / "build_accept_kit.py")
kit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kit)

D_MARKER = "\n".join([
    "hmbird_builtin=CONFIG_OPLUS_BSP_SCHED_EXT=y",
    "walt_init_mode=no-exports",
    "walt_init_only=n",
    "walt_compile_only=y",
    "walt_no_exports=y",
    "walt_crc_align=n",
    "walt_vendor_ko=stock",
    "walt_cycle_counter=enabled",
    "walt_seg_disable=none",
    "panic_capture=n",
]) + "\n"

MEMCOMP_MARKER = "\n".join([
    "memcomp_builtin=CONFIG_MEMCOMP=y",
    "memcomp_compressor=zstd",
    "zram=n",
    "zswap=n",
]) + "\n"


def fake_elf(machine=183):
    return (
        b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 8 +
        b"\x00\x00" + struct.pack("<H", machine) + b"\x00" * 46 +
        b"name=oplus_bsp_sched_ext\x00"
    )


def make_ak3(path, marker=D_MARKER, memcomp=MEMCOMP_MARKER, with_memcomp=True):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("anykernel.sh", "properties() { '\ndo.devicecheck=0\n'; }\n")
        z.writestr("tools/ak3-core.sh", "# fake\n")
        z.writestr("payload.7z", b"\x37\x7a\xbc\xaf\x27\x1c")
        z.writestr("hmbird_builtin.txt", marker)
        if with_memcomp:
            z.writestr("memcomp_builtin.txt", memcomp)
    return path


def make_userspace17(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("module.prop", "id=hmbird_userspace\nname=test\nversion=0.2-r0\n")
        z.writestr("bin/oplusHmbirdBpfManager",
                   fake_elf() + b"/data/adb/hm/libhmbirdm.so\x00")
        z.writestr("lib/libhmbirdm.so", fake_elf())
    return path


class MemcompKitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.stock = self.root / "dtbo.img"
        self.stock.write_bytes(b"\xd7\xb7\xab\x1e" + b"\x00" * 25165820)
        self.ak3 = make_ak3(self.root / "AK3_35309_realme_GT7pro_walt-no-exports_memcomp_BakaSU.zip")
        self.userspace = make_userspace17(self.root / "hmbird_userspace_ksu-6.6.118-17.zip")

    def tearDown(self):
        self.tmp.cleanup()

    def args(self, out, force=False, **kw):
        vals = dict(
            stock_dtbo=str(self.stock), ak3=str(self.ak3),
            hmbird_userspace=str(self.userspace), lz4_ksu="",
            feeder_module="", out=str(out), force=force, dtc="dtc",
            memcomp=True, ci_run="49500000000", ci_branch="sl-add-memcomp-test",
            ci_commit="d" * 40,
        )
        vals.update(kw)
        return argparse.Namespace(**vals)

    def fake_dtbo(self, out):
        out.write_bytes(b"DTBO" + b"\x00" * 28)
        return {
            "sha256": "c" * 64, "bytes": out.stat().st_size,
            "total_size": 7349316, "entries": 6,
            "targets": [{"entry": 1, "nodes": {
                "version_type": "HMBIRD_OGKI", "config_type": "HMBIRD_EXT"}},
                {"entry": 4, "nodes": {
                    "version_type": "HMBIRD_OGKI", "config_type": "HMBIRD_EXT"}}],
        }

    def patched_build(self, args):
        fake_dtbo = self.fake_dtbo

        def inject(stock, dest, *a, **kw):
            fake_dtbo(dest)
            return "mock inject"

        with mock.patch.object(kit.flash, "inject_dtbo", inject), \
             mock.patch.object(kit, "inspect_dtbo", lambda p: fake_dtbo(p)):
            return kit.build(args)

    def test_rejects_non_d_ak3(self):
        bad = make_ak3(self.root / "full.zip",
                       D_MARKER.replace("walt_init_mode=no-exports", "walt_init_mode=full"))
        with self.assertRaises(SystemExit):
            kit.inspect_memcomp_ak3(bad)

    def test_rejects_ak3_without_memcomp_marker(self):
        bad = make_ak3(self.root / "nomarker.zip", with_memcomp=False)
        with self.assertRaises(SystemExit):
            kit.inspect_memcomp_ak3(bad)

    def test_rejects_bad_memcomp_config(self):
        bad = make_ak3(self.root / "zram.zip",
                       memcomp=MEMCOMP_MARKER.replace("zram=n", "zram=m"))
        with self.assertRaises(SystemExit):
            kit.inspect_memcomp_ak3(bad)
        bad2 = make_ak3(self.root / "zstd.zip",
                        memcomp=MEMCOMP_MARKER.replace("memcomp_compressor=zstd",
                                                       "memcomp_compressor=lz4"))
        with self.assertRaises(SystemExit):
            kit.inspect_memcomp_ak3(bad2)

    def test_rejects_lz4_and_feeder_inputs(self):
        with self.assertRaises(SystemExit):
            self.patched_build(self.args(self.root / "k1", lz4_ksu=str(self.root / "lz4.zip")))
        with self.assertRaises(SystemExit):
            self.patched_build(self.args(self.root / "k2", feeder_module=str(self.root / "f.zip")))

    def test_rejects_16_userspace(self):
        p = self.root / "hmbird_userspace_ksu-6.6.118.zip"
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("module.prop", "id=hmbird_userspace\n")
            z.writestr("bin/oplusHmbirdBpfManager", fake_elf())
            z.writestr("lib/libhmbird_v1.so", fake_elf())
            z.writestr("lib/libhmbird_v2.so", fake_elf())
        with self.assertRaises(SystemExit):
            kit.inspect_userspace(p)

    def test_build_memcomp_outputs_and_docs(self):
        out = self.root / "kit"
        self.patched_build(self.args(out))

        self.assertTrue((out / "dtbo_hmbird_ext.img").is_file())
        self.assertTrue((out / self.ak3.name).is_file())
        self.assertTrue((out / self.userspace.name).is_file())
        self.assertTrue((out / "verify_hmbird.sh").is_file())
        for name in ("FLASH.md", "ARCHIVE.md", "VERIFY.md", "sha256sums.txt"):
            self.assertTrue((out / name).is_file(), name)
        names = [p.name for p in out.iterdir()]
        self.assertFalse([n for n in names if "lz4" in n.lower()])
        self.assertFalse([n for n in names if n.startswith("hmbird_feeder")])

        flash_md = (out / "FLASH.md").read_text(encoding="utf-8")
        archive = (out / "ARCHIVE.md").read_text(encoding="utf-8")
        verify = (out / "VERIFY.md").read_text(encoding="utf-8")
        for text in (flash_md, archive, verify):
            self.assertNotIn("{{", text)
        self.assertIn("D + memcomp", flash_md)
        self.assertIn(self.ak3.name, flash_md)
        self.assertIn(self.userspace.name, flash_md)
        self.assertIn("不包含 feeder", flash_md)
        self.assertIn("/sys/kernel/mm/memcomp/stat", flash_md)
        self.assertIn("sha256sum -c sha256sums.txt", flash_md)
        self.assertIn("不要刷 LZ4KDS", flash_md)
        self.assertIn("CONFIG_MEMCOMP=y", archive)
        self.assertIn("memcomp_builtin.txt", archive)
        self.assertIn("D + memcomp", archive)
        self.assertNotIn("0.5-r0", archive)
        self.assertIn("memcomp/compressor", verify)
        self.assertIn("memcomp/stat", verify)
        self.assertIn("不包含 feeder", verify)
        self.assertNotIn("feeder.sh attach", verify)
        self.assertIn("scx_enabled=0", verify)
        for text in (flash_md, archive, verify):
            self.assertNotIn("0.5-r0", text)

        sums = (out / "sha256sums.txt").read_text(encoding="utf-8")
        self.assertIn("D+memcomp", sums)
        for name in (self.ak3.name, self.userspace.name, "dtbo_hmbird_ext.img",
                     "FLASH.md", "ARCHIVE.md", "VERIFY.md", "verify_hmbird.sh"):
            self.assertIn(name, sums)
        self.assertNotIn("lz4", sums.lower())
        self.assertNotIn("feeder", sums.lower())

    def test_force_removes_stale_lz4_and_feeder(self):
        out = self.root / "kit"
        out.mkdir()
        (out / "lz4kds-ksu-6.6.118.zip").write_bytes(b"old")
        (out / "hmbird_feeder_ksu-6.6.118.zip").write_bytes(b"old")
        self.patched_build(self.args(out, force=True))
        names = [p.name for p in out.iterdir()]
        self.assertFalse([n for n in names if "lz4" in n.lower()])
        self.assertFalse([n for n in names if n.startswith("hmbird_feeder")])

    def test_refuses_nonempty_out_without_force(self):
        out = self.root / "kit"
        out.mkdir()
        (out / "keep").write_text("x")
        with self.assertRaises(SystemExit):
            self.patched_build(self.args(out))


if __name__ == "__main__":
    unittest.main()
