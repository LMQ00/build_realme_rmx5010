#!/usr/bin/env python3
"""build_flash_kit.py 的离线单元测试（不需要 dtc / 真机 / 内核源码）。"""
import argparse
import importlib.util
import pathlib
import struct
import tempfile
import unittest
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("build_flash_kit", HERE / "build_flash_kit.py")
kit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kit)


def fake_elf(machine=183):
    # 足够让 inspect_userspace_ksu 通过：ELF magic + AArch64 e_machine。
    return (
        b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 8 +
        b"\x00\x00" + struct.pack("<H", machine) + b"\x00" * 46 +
        b"name=oplus_bsp_sched_ext\x00"
    )


def make_ak3(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("anykernel.sh", "properties() { '\ndo.devicecheck=0\n'; }\n")
        z.writestr("tools/ak3-core.sh", "# fake\n")
        z.writestr("payload.7z", b"\x37\x7a\xbc\xaf\x27\x1c")
        z.writestr("hmbird_builtin.txt", "hmbird_builtin=CONFIG_OPLUS_BSP_SCHED_EXT=y\n")
    return path


def make_userspace(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("module.prop", "id=hmbird_userspace\nname=test\n")
        z.writestr("bin/oplusHmbirdBpfManager", fake_elf())
        z.writestr("lib/libhmbird_v1.so", fake_elf())
        z.writestr("lib/libhmbird_v2.so", fake_elf())
    return path


def make_userspace17(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("module.prop", "id=hmbird_userspace\nname=test\nversion=0.2-r0\n")
        z.writestr("bin/oplusHmbirdBpfManager",
                   fake_elf() + b"/data/adb/hm/libhmbirdm.so\x00")
        z.writestr("lib/libhmbirdm.so", fake_elf())
    return path


def make_lz4(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("module.prop", "id=lz4kds\nname=test\n")
        z.writestr("payload/oplus_bsp_hybridswap_zram.ko", fake_elf())
    return path


class FlashKitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.stock = self.root / "dtbo.img"
        self.stock.write_bytes(b"\xd7\xb7\xab\x1e" + b"\x00" * 25165820)
        self.ak3 = make_ak3(self.root / "AK3_test.zip")
        self.lz4 = make_lz4(self.root / "lz4kds-ksu-6.6.118.zip")
        self.userspace = make_userspace(self.root / "hmbird_userspace_ksu-6.6.118.zip")

    def tearDown(self):
        self.tmp.cleanup()

    def args(self, out, force=False):
        return argparse.Namespace(
            stock_dtbo=str(self.stock), ak3=str(self.ak3),
            lz4_ksu=str(self.lz4),
            hmbird_userspace=str(self.userspace), out=str(out), force=force,
            project_id=0x6018, type="HMBIRD_OGKI", config_type="HMBIRD_EXT",
            dtc="dtc", pad_to="auto",
        )

    def test_inspect_rejects_unmarked_ak3(self):
        bad = self.root / "old.zip"
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("anykernel.sh", "properties() { '\ndo.devicecheck=0\n'; }\n")
            z.writestr("tools/ak3-core.sh", "# fake\n")
            z.writestr("payload.7z", b"\x37\x7a\xbc\xaf\x27\x1c")
        with self.assertRaises(SystemExit):
            kit.inspect_ak3(bad)

    def test_inspect_inputs(self):
        self.assertEqual(kit.inspect_ak3(self.ak3)["bytes"], self.ak3.stat().st_size)
        info = kit.inspect_userspace_ksu(self.userspace)
        self.assertEqual(len(info["sha256"]), 64)

    def test_build_writes_kit_and_manifest(self):
        out = self.root / "kit"
        old_inject, old_verify = kit.inject_dtbo, kit.verify_dtbo

        def fake_inject(stock, out, *a, **kw):
            out.write_bytes(b"DTBO" + b"\x00" * 28)
            return "mock inject"

        def fake_verify(path, *a, **kw):
            return {
                "sha256": "c" * 64, "bytes": path.stat().st_size,
                "total_size": 7348434, "entries": 6,
                "targets": [{"entry": 1, "nodes": {
                    "version_type": "HMBIRD_OGKI", "config_type": "HMBIRD_EXT"}}],
            }

        kit.inject_dtbo, kit.verify_dtbo = fake_inject, fake_verify
        try:
            kit.build(self.args(out))
        finally:
            kit.inject_dtbo, kit.verify_dtbo = old_inject, old_verify

        self.assertTrue((out / "dtbo_hmbird_ext.img").is_file())
        self.assertTrue((out / self.ak3.name).is_file())
        self.assertTrue((out / self.lz4.name).is_file())
        manifest = (out / "FLASH.md").read_text(encoding="utf-8")
        self.assertIn("fastboot flash dtbo", manifest)
        self.assertIn("config_type=HMBIRD_EXT", manifest)
        self.assertIn(self.ak3.name, manifest)
        self.assertIn(self.lz4.name, manifest)
        self.assertIn(self.userspace.name, manifest)
        self.assertIn("hmbird_userspace", manifest)
        self.assertIn("已编进 vmlinux", manifest)
        self.assertIn("cgroup_init", manifest)
        self.assertIn("lsmod | grep sched_walt", manifest)
        self.assertIn("in-tree WALT replaces the vendor module", manifest)
        self.assertIn("SYSTEM_LAST_KMSG.txt", manifest)
        self.assertIn("tail -n 60", manifest)
        self.assertNotIn("hmbird_II_ksu", manifest)
        sums = (out / "sha256sums.txt").read_text(encoding="utf-8")
        self.assertIn(self.userspace.name, sums)
        self.assertIn("dtbo_hmbird_ext.img", sums)

    def test_inspect_userspace17(self):
        p17 = make_userspace17(self.root / "hmbird_userspace_ksu-6.6.118-17.zip")
        info = kit.inspect_userspace_ksu(p17)
        self.assertEqual(info["variant"], "17.0")
        bad = self.root / "bad17.zip"
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("module.prop", "id=hmbird_userspace\n")
            z.writestr("bin/oplusHmbirdBpfManager", fake_elf())
            z.writestr("lib/libhmbirdm.so", fake_elf())
        with self.assertRaises(SystemExit):
            kit.inspect_userspace_ksu(bad)

    def test_build_refuses_nonempty_out(self):
        out = self.root / "kit"
        out.mkdir()
        (out / "keep").write_text("x")
        old_inject, old_verify = kit.inject_dtbo, kit.verify_dtbo
        kit.inject_dtbo, kit.verify_dtbo = lambda *a, **kw: "", lambda *a, **kw: {}
        try:
            with self.assertRaises(SystemExit):
                kit.build(self.args(out))
        finally:
            kit.inject_dtbo, kit.verify_dtbo = old_inject, old_verify


if __name__ == "__main__":
    unittest.main()
