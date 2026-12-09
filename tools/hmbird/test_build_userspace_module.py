#!/usr/bin/env python3
"""build_userspace_module.py 的离线单元测试（不需要真机/OTA/erofs 工具）。"""
import importlib.util
import pathlib
import struct
import tempfile
import unittest
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    "build_userspace_module", HERE / "build_userspace_module.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def fake_elf(markers, machine=183):
    if isinstance(markers, bytes):
        markers = [markers]
    return (
        b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 8 +
        b"\x00\x00" + struct.pack("<H", machine) + b"\x00" * 46 +
        b"\x00".join(markers) + b"\x00"
    )


class BuilderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.manager = self.root / "oplusHmbirdBpfManager"
        # manager 的 DT_NEEDED 同时包含 v1/v2，两个库都必须打进模块。
        self.manager.write_bytes(fake_elf([
            b"hmbird_plugin_main", b"libhmbird_v1.so", b"libhmbird_v2.so"]))
        self.lib_v1 = self.root / "libhmbird_v1.so"
        self.lib_v1.write_bytes(fake_elf([b"hmbird_plugin_main", b"libhmbird_v1.so"]))
        self.lib_v2 = self.root / "libhmbird_v2.so"
        self.lib_v2.write_bytes(fake_elf([b"hmbird_plugin_main", b"libhmbird_v2.so"]))
        self.out = self.root / "out"

    def tearDown(self):
        self.tmp.cleanup()

    def run_builder(self, *extra):
        argv = ["--manager", str(self.manager),
                "--lib-v1", str(self.lib_v1),
                "--lib-v2", str(self.lib_v2),
                "--out", str(self.out), *extra]
        return mod.main(argv)

    def test_v2_module_layout(self):
        self.run_builder()
        zpath = self.out / "hmbird_userspace_ksu-6.6.118.zip"
        self.assertTrue(zpath.is_file())
        with zipfile.ZipFile(zpath) as z:
            names = set(z.namelist())
            self.assertIn("bin/oplusHmbirdBpfManager", names)
            self.assertIn("lib/libhmbird_v1.so", names)
            self.assertIn("lib/libhmbird_v2.so", names)
            self.assertIn("initrc/hmbird_userspace.rc", names)
            rc = z.read("initrc/hmbird_userspace.rc").decode()
            self.assertIn("service hmbird_userspace", rc)
            self.assertIn("seclabel u:r:ksu:s0", rc)
            self.assertIn("disabled", rc)
            self.assertIn("sys.boot_completed=1", rc)
            prop = z.read("module.prop").decode()
            self.assertIn("id=hmbird_userspace", prop)
            self.assertIn("libhmbird_v1/v2.so", prop)
            post = z.read("post-fs-data.sh").decode()
            self.assertIn("force_version true", post)
            self.assertIn("force_version_num 2", post)
            self.assertIn("sys.oplus.hmbird.manager.enable", post)
            custom = z.read("customize.sh").decode()
            self.assertIn("libhmbird_v1.so", custom)
            self.assertIn("libhmbird_v2.so", custom)
            self.assertIn("hb_bpf_task_prio_type", custom)

    def test_v1_selection_keeps_both_libs(self):
        self.run_builder("--version", "1")
        with zipfile.ZipFile(self.out / "hmbird_userspace_ksu-6.6.118.zip") as z:
            names = set(z.namelist())
            self.assertIn("lib/libhmbird_v1.so", names)
            self.assertIn("lib/libhmbird_v2.so", names)
            self.assertIn("force_version_num 1", z.read("post-fs-data.sh").decode())

    def test_rejects_wrong_soname(self):
        self.lib_v2.write_bytes(fake_elf([b"hmbird_plugin_main", b"libhmbird_v1.so"]))
        with self.assertRaises(SystemExit):
            self.run_builder()

    def test_rejects_manager_without_needed(self):
        self.manager.write_bytes(fake_elf([b"hmbird_plugin_main", b"libhmbird_v1.so"]))
        with self.assertRaises(SystemExit):
            self.run_builder()

    def test_rejects_x86(self):
        self.lib_v1.write_bytes(fake_elf([b"hmbird_plugin_main", b"libhmbird_v1.so"],
                                         machine=62))
        with self.assertRaises(SystemExit):
            self.run_builder()

    def test_rejects_wrong_marker(self):
        self.manager.write_bytes(fake_elf([b"not-a-manager",
                                          b"libhmbird_v1.so", b"libhmbird_v2.so"]))
        with self.assertRaises(SystemExit):
            self.run_builder()


if __name__ == "__main__":
    unittest.main()
