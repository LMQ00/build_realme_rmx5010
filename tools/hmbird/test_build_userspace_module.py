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


def fake_elf(marker=b"hmbird_plugin_main", machine=183):
    return (
        b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 8 +
        b"\x00\x00" + struct.pack("<H", machine) + b"\x00" * 46 +
        marker + b"\x00"
    )


class BuilderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.manager = self.root / "oplusHmbirdBpfManager"
        self.manager.write_bytes(fake_elf(b"hmbird_plugin_main"))
        self.lib = self.root / "libhmbird_v2.so"
        self.lib.write_bytes(fake_elf(b"hmbird_plugin_main\x00hmbird_plugin_get_version\x00libhmbird_v2.so\x00"))
        self.lib_v1 = self.root / "libhmbird_v1.so"
        self.lib_v1.write_bytes(fake_elf(b"hmbird_plugin_main\x00hmbird_plugin_get_version\x00libhmbird_v1.so\x00"))
        self.out = self.root / "out"

    def tearDown(self):
        self.tmp.cleanup()

    def run_builder(self, *extra):
        argv = ["--manager", str(self.manager), "--lib", str(self.lib),
                "--out", str(self.out), *extra]
        return mod.main(argv)

    def test_v1_module_layout(self):
        argv = ["--manager", str(self.manager), "--lib", str(self.lib_v1),
                "--out", str(self.out)]
        mod.main(argv)
        zpath = self.out / "hmbird_userspace_ksu-6.6.118.zip"
        self.assertTrue(zpath.is_file())
        with zipfile.ZipFile(zpath) as z:
            names = set(z.namelist())
            self.assertIn("bin/oplusHmbirdBpfManager", names)
            self.assertIn("lib/libhmbird_v1.so", names)
            self.assertIn("initrc/hmbird_userspace.rc", names)
            self.assertIn("module.prop", names)
            self.assertIn("customize.sh", names)
            rc = z.read("initrc/hmbird_userspace.rc").decode()
            self.assertIn("service hmbird_userspace", rc)
            self.assertIn("seclabel u:r:ksu:s0", rc)
            self.assertIn("sys.boot_completed=1", rc)
            prop = z.read("module.prop").decode()
            self.assertIn("id=hmbird_userspace", prop)
            run = z.read("run.sh").decode()
            self.assertIn("libhmbird_v1.so", run)
            self.assertIn("LD_LIBRARY_PATH", run)
            custom = z.read("customize.sh").decode()
            self.assertIn("libhmbird_v1.so", custom)
            self.assertIn("bpf_iter_bits_new", custom)

    def test_v2_name(self):
        self.run_builder()
        with zipfile.ZipFile(self.out / "hmbird_userspace_ksu-6.6.118.zip") as z:
            self.assertIn("lib/libhmbird_v2.so", z.namelist())
            self.assertNotIn("lib/libhmbird_v1.so", z.namelist())
            post = z.read("post-fs-data.sh").decode()
            self.assertIn("force_version true", post)
            self.assertIn("force_version_num 2", post)
            self.assertIn("hb_bpf_task_prio_type", z.read("customize.sh").decode())

    def test_rejects_version_mismatch(self):
        with self.assertRaises(SystemExit):
            self.run_builder("--version", "1")

    def test_rejects_x86(self):
        self.lib.write_bytes(fake_elf(b"hmbird_plugin_main\x00libhmbird_v2.so\x00", machine=62))
        with self.assertRaises(SystemExit):
            self.run_builder()

    def test_rejects_wrong_marker(self):
        self.manager.write_bytes(fake_elf(b"not-a-manager"))
        with self.assertRaises(SystemExit):
            self.run_builder()


if __name__ == "__main__":
    unittest.main()
