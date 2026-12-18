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
        self.manager17 = self.root / "oplusHmbirdBpfManager17"
        self.manager17.write_bytes(fake_elf([
            b"hmbird_plugin_main",
            b"/system_ext/lib64/libhmbirdm.so"]))
        self.lib_hmbirdm = self.root / "libhmbirdm.so"
        self.lib_hmbirdm.write_bytes(fake_elf([
            b"hmbird_plugin_main", b"libhmbirdm.so"]) +
            b"\x7fELF" * 3 + b"fake bpf objects" +
            b"".join(old for old, _ in mod._MULTIMEDIA_CLAMP_PATCHES))

    def tearDown(self):
        self.tmp.cleanup()

    def run_builder(self, *extra):
        argv = ["--manager", str(self.manager),
                "--lib-v1", str(self.lib_v1),
                "--lib-v2", str(self.lib_v2),
                "--out", str(self.out), *extra]
        return mod.main(argv)

    def run_builder17(self, *extra):
        argv = ["--manager17", str(self.manager17),
                "--lib-hmbirdm", str(self.lib_hmbirdm),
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
            self.assertIn("__tracepoint_android_vh_scx_select_cpu_dfl", custom)
            self.assertIn("__tracepoint_android_vh_check_preempt_curr_scx", custom)
            self.assertIn("sepolicy.rule", names)
            sepolicy = z.read("sepolicy.rule").decode()
            self.assertIn("allow ksu sysfs_devices_system_cpu file", sepolicy)
            self.assertIn("allow hal_gameopt_oplus_aidl default_android_service service_manager find;", sepolicy)
            self.assertIn("allow hal_gameopt_oplus_aidl ksu binder { call transfer };", sepolicy)
            self.assertIn("allow ksu hal_gameopt_oplus_aidl binder { call transfer };", sepolicy)
            self.assertNotIn("sysfs_devices_system_cpu:", sepolicy)
            post = z.read("post-fs-data.sh").decode()
            self.assertIn("/vendor_dlkm/lib/modules/oplus_bsp_game_opt.ko", post)
            self.assertIn("/vendor/lib/modules/oplus_bsp_game_opt.ko", post)
            self.assertIn("insmod \"$_ko\"", post)
            self.assertIn("load_vendor_game_opt", post)
            self.assertNotRegex(post, r"(?m)^\s*(?:/[^ ]*/)?modprobe\b")
            self.assertNotIn("insmod /vendor_dlkm/lib/modules/oplus_bsp_sched_ext.ko", post)
            run = z.read("run.sh").decode()
            self.assertIn("scaling_governor", run)
            self.assertIn("load_vendor_game_opt", run)
            self.assertIn("oplus_bsp_game_opt.ko", run)
            self.assertNotRegex(run, r"(?m)^\s*(?:/[^ ]*/)?modprobe\b")
            rc = z.read("initrc/hmbird_userspace.rc").decode()
            self.assertIn("SYS_MODULE", rc)

    def test_v1_selection_keeps_both_libs(self):
        self.run_builder("--version", "1")
        with zipfile.ZipFile(self.out / "hmbird_userspace_ksu-6.6.118.zip") as z:
            names = set(z.namelist())
            self.assertIn("lib/libhmbird_v1.so", names)
            self.assertIn("lib/libhmbird_v2.so", names)
            self.assertIn("force_version_num 1", z.read("post-fs-data.sh").decode())

    def test_17_module_layout(self):
        self.run_builder17()
        zpath = self.out / "hmbird_userspace_ksu-6.6.118-17.zip"
        self.assertTrue(zpath.is_file())
        with zipfile.ZipFile(zpath) as z:
            names = set(z.namelist())
            self.assertIn("bin/oplusHmbirdBpfManager", names)
            self.assertIn("lib/libhmbirdm.so", names)
            self.assertNotIn("lib/libhmbird_v2.so", names)
            stub = z.read("bin/oplusHmbirdBpfManager")
            self.assertIn(b"/data/adb/hm/libhmbirdm.so\x00", stub)
            self.assertNotIn(b"/system_ext/lib64/libhmbirdm.so", stub)
            lib = z.read("lib/libhmbirdm.so")
            for old, new in mod._MULTIMEDIA_CLAMP_PATCHES:
                self.assertNotIn(old, lib)
                self.assertIn(new, lib)
            prop = z.read("module.prop").decode()
            self.assertIn("id=hmbird_userspace", prop)
            self.assertIn("17.0", prop)
            custom = z.read("customize.sh").decode()
            for sym in ("hb_bpf_cfg_camera_sub_scene",
                        "hb_bpf_get_allow_mask",
                        "hb_bpf_sched_prop_update_masked"):
                self.assertIn(sym, custom)
            self.assertIn("__tracepoint_android_vh_scx_select_cpu_dfl", custom)
            self.assertIn("__tracepoint_android_vh_check_preempt_curr_scx", custom)
            for node in ("/proc/sys/hmbird_II/uclamp_ctrl",
                         "/proc/sys/hmbird_Camera/camera_sub_scene",
                         "/proc/sys/hmbird_Camera/kswapd0_boost",
                         "/proc/oplus_hmbird/params_backup"):
                self.assertIn(node, custom)
            post = z.read("post-fs-data.sh").decode()
            self.assertIn("manager.enable", post)
            self.assertIn("manager.start.time.count 1", post)
            self.assertIn("/data/adb/hm/libhmbirdm.so", post)
            self.assertIn("/vendor_dlkm/lib/modules/oplus_bsp_game_opt.ko", post)
            self.assertIn("/vendor/lib/modules/oplus_bsp_game_opt.ko", post)
            self.assertIn("load_vendor_game_opt", post)
            self.assertNotRegex(post, r"(?m)^\s*(?:/[^ ]*/)?modprobe\b")
            self.assertNotIn("insmod /vendor_dlkm/lib/modules/oplus_bsp_sched_ext.ko", post)
            run = z.read("run.sh").decode()
            self.assertIn("17.0 libhmbirdm.so", run)
            self.assertIn("/data/adb/hm/libhmbirdm.so", run)
            self.assertIn("scaling_governor", run)
            self.assertIn("load_vendor_game_opt", run)
            self.assertIn("oplus_bsp_game_opt.ko", run)
            self.assertNotRegex(run, r"(?m)^\s*(?:/[^ ]*/)?modprobe\b")
            self.assertIn("sepolicy.rule", names)
            sepolicy = z.read("sepolicy.rule").decode()
            self.assertIn("allow ksu sysfs_devices_system_cpu file", sepolicy)
            self.assertIn("allow hal_gameopt_oplus_aidl default_android_service service_manager find;", sepolicy)
            self.assertIn("allow hal_gameopt_oplus_aidl ksu binder { call transfer };", sepolicy)
            self.assertIn("allow ksu hal_gameopt_oplus_aidl binder { call transfer };", sepolicy)
            self.assertNotIn("sysfs_devices_system_cpu:", sepolicy)
            rc = z.read("initrc/hmbird_userspace.rc").decode()
            self.assertIn("SYS_MODULE", rc)

    def test_17_rejects_stub_without_fixed_path(self):
        self.manager17.write_bytes(fake_elf([b"hmbird_plugin_main"]))
        with self.assertRaises(SystemExit):
            self.run_builder17()

    def test_17_rejects_lib_without_bpf_objects(self):
        self.lib_hmbirdm.write_bytes(fake_elf([
            b"hmbird_plugin_main", b"libhmbirdm.so"]))
        with self.assertRaises(SystemExit):
            self.run_builder17()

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
