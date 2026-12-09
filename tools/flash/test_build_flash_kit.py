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
    # 足够让 inspect_hmbird_ksu 通过：ELF magic + AArch64 e_machine + 模块名字符串。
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
    return path


def make_ksu(path, module_id="hmbird_ii", machine=183):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("module.prop", "id=%s\nname=test\n" % module_id)
        z.writestr("payload/oplus_bsp_sched_ext.ko", fake_elf(machine))
    return path


def make_userspace(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("module.prop", "id=hmbird_userspace\nname=test\n")
        z.writestr("bin/oplusHmbirdBpfManager", fake_elf())
        z.writestr("lib/libhmbird_v1.so", fake_elf())
        z.writestr("lib/libhmbird_v2.so", fake_elf())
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
        self.ksu = make_ksu(self.root / "hmbird_II_ksu-6.6.118.zip")
        self.lz4 = make_lz4(self.root / "lz4kds-ksu-6.6.118.zip")
        self.userspace = make_userspace(self.root / "hmbird_userspace_ksu-6.6.118.zip")

    def tearDown(self):
        self.tmp.cleanup()

    def args(self, out, force=False):
        return argparse.Namespace(
            stock_dtbo=str(self.stock), ak3=str(self.ak3),
            hmbird_ksu=str(self.ksu), lz4_ksu=str(self.lz4),
            hmbird_userspace=str(self.userspace), out=str(out), force=force,
            project_id=0x6018, type="HMBIRD_OGKI", config_type="HMBIRD_EXT",
            dtc="dtc", pad_to="auto",
        )

    def test_inspect_inputs(self):
        self.assertEqual(kit.inspect_ak3(self.ak3)["bytes"], self.ak3.stat().st_size)
        info = kit.inspect_hmbird_ksu(self.ksu)
        self.assertEqual(len(info["ko_sha256"]), 64)

    def test_inspect_rejects_wrong_module_id(self):
        bad = make_ksu(self.root / "bad.zip", module_id="other")
        with self.assertRaises(SystemExit):
            kit.inspect_hmbird_ksu(bad)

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
        self.assertTrue((out / self.ksu.name).is_file())
        self.assertTrue((out / self.lz4.name).is_file())
        manifest = (out / "FLASH.md").read_text(encoding="utf-8")
        self.assertIn("fastboot flash dtbo", manifest)
        self.assertIn("config_type=HMBIRD_EXT", manifest)
        self.assertIn(kit.BASELINE_VERSION, manifest)
        self.assertIn(self.ak3.name, manifest)
        self.assertIn(self.lz4.name, manifest)
        self.assertIn(self.userspace.name, manifest)
        self.assertIn("hmbird_userspace", manifest)
        sums = (out / "sha256sums.txt").read_text(encoding="utf-8")
        self.assertIn(self.userspace.name, sums)
        self.assertIn("dtbo_hmbird_ext.img", sums)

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
