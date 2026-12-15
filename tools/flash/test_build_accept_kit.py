#!/usr/bin/env python3
"""build_accept_kit.py 的离线单元测试（不需要 dtc / 真机 / 内核源码）。"""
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


def fake_elf(machine=183):
    return (
        b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 8 +
        b"\x00\x00" + struct.pack("<H", machine) + b"\x00" * 46 +
        b"name=oplus_bsp_sched_ext\x00"
    )


def make_ak3(path, marker=D_MARKER):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("anykernel.sh", "properties() { '\ndo.devicecheck=0\n'; }\n")
        z.writestr("tools/ak3-core.sh", "# fake\n")
        z.writestr("payload.7z", b"\x37\x7a\xbc\xaf\x27\x1c")
        z.writestr("hmbird_builtin.txt", marker)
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


def make_feeder(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("module.prop", "id=hmbird_feeder\nname=test\n")
        z.writestr("feeder.sh",
                   "#!/system/bin/sh\napp_process /system/bin HmClient\n"
                   "# HmHeartbeat type=9 HMBIRD_SCENE_HEARTBEAT\n")
        z.writestr("scene_game.xml", '<scene description="hmbird_game">'
                                    '<hmbird state="true"/></scene>')
        z.writestr("bin/feeder.dex", b"dex\n035\x00LHmHeartbeat;")
    return path


class AcceptKitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.stock = self.root / "dtbo.img"
        self.stock.write_bytes(b"\xd7\xb7\xab\x1e" + b"\x00" * 25165820)
        self.ak3 = make_ak3(self.root / "AK3_d.zip")
        self.userspace = make_userspace17(self.root / "hmbird_userspace_ksu-6.6.118-17.zip")
        self.lz4 = make_lz4(self.root / "lz4kds-ksu-6.6.118.zip")
        self.feeder = make_feeder(self.root / "hmbird_feeder_ksu-6.6.118.zip")

    def tearDown(self):
        self.tmp.cleanup()

    def args(self, out, force=False):
        return argparse.Namespace(
            stock_dtbo=str(self.stock), ak3=str(self.ak3),
            hmbird_userspace=str(self.userspace), lz4_ksu=str(self.lz4),
            feeder_module=str(self.feeder), out=str(out), force=force,
            dtc="dtc",
        )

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

    def test_rejects_non_d_marker(self):
        bad = make_ak3(self.root / "e.zip", D_MARKER.replace(
            "walt_init_mode=no-exports", "walt_init_mode=no-exports-hollow"))
        with self.assertRaises(SystemExit):
            kit.inspect_d_ak3(bad)

    def test_rejects_hollow_vendor_ko(self):
        bad = make_ak3(self.root / "e2.zip", D_MARKER.replace(
            "walt_vendor_ko=stock", "walt_vendor_ko=hollow"))
        with self.assertRaises(SystemExit):
            kit.inspect_d_ak3(bad)

    def test_rejects_16_userspace(self):
        p = self.root / "hmbird_userspace_ksu-6.6.118.zip"
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("module.prop", "id=hmbird_userspace\n")
            z.writestr("bin/oplusHmbirdBpfManager", fake_elf())
            z.writestr("lib/libhmbird_v1.so", fake_elf())
            z.writestr("lib/libhmbird_v2.so", fake_elf())
        with self.assertRaises(SystemExit):
            kit.inspect_userspace(p)

    def test_rejects_feeder_without_dex(self):
        bad = self.root / "bad-feeder.zip"
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("module.prop", "id=hmbird_feeder\n")
            z.writestr("feeder.sh", "app_process HmClient\n")
            z.writestr("scene_game.xml", 'description="hmbird_game"')
        with self.assertRaises(SystemExit):
            kit.inspect_feeder(bad)

    def test_rejects_feeder_without_heartbeat(self):
        bad = self.root / "old-feeder.zip"
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("module.prop", "id=hmbird_feeder\n")
            z.writestr("feeder.sh", "#!/system/bin/sh\napp_process /system/bin HmClient\n")
            z.writestr("scene_game.xml", '<scene description="hmbird_game">'
                                        '<hmbird state="true"/></scene>')
            z.writestr("bin/feeder.dex", b"dex\n035\x00")
        with self.assertRaises(SystemExit):
            kit.inspect_feeder(bad)

    def test_build_writes_docs_and_self_check(self):
        out = self.root / "kit"
        fake_dtbo = self.fake_dtbo

        def inject(stock, dest, *a, **kw):
            fake_dtbo(dest)
            return "mock inject"

        with mock.patch.object(kit.flash, "inject_dtbo", inject), \
             mock.patch.object(kit, "inspect_dtbo", lambda p: fake_dtbo(p)):
            kit.build(self.args(out))

        self.assertTrue((out / "dtbo_hmbird_ext.img").is_file())
        self.assertTrue((out / self.ak3.name).is_file())
        self.assertTrue((out / self.userspace.name).is_file())
        self.assertTrue((out / self.lz4.name).is_file())
        self.assertTrue((out / self.feeder.name).is_file())
        self.assertTrue((out / "verify_hmbird.sh").is_file())
        flash_md = (out / "FLASH.md").read_text(encoding="utf-8")
        self.assertIn("D 验收包", flash_md)
        self.assertIn(self.ak3.name, flash_md)
        self.assertIn(self.userspace.name, flash_md)
        self.assertIn(self.feeder.name, flash_md)
        self.assertIn("feeder.sh attach", flash_md)
        self.assertIn("sha256sum -c sha256sums.txt", flash_md)
        self.assertIn("sched_ravg_window", flash_md)
        self.assertIn("先启动 `HmHeartbeat`", flash_md)
        self.assertIn("hb_bpf_kick_cpu_if_idle", flash_md)
        self.assertIn("SCX_KICK_IDLE", flash_md)
        self.assertIn("29 个直接节点", flash_md)
        self.assertIn("topapp_boost", flash_md)
        archive = (out / "ARCHIVE.md").read_text(encoding="utf-8")
        self.assertIn(kit.CI_RUN, archive)
        self.assertIn("walt_vendor_ko=stock", archive)
        self.assertIn("idle-kick", archive)
        self.assertIn("5a83247", archive)
        verify = (out / "VERIFY.md").read_text(encoding="utf-8")
        self.assertIn("失败映射表", verify)
        self.assertIn("attach_ret", verify)
        self.assertIn("HMBIRD_SCENE_HEARTBEAT", verify)
        self.assertIn("bpf_status", verify)
        self.assertIn("detach_ret", verify)
        self.assertIn("E9", verify)
        self.assertIn("idle-kick", verify)
        self.assertIn("topapp_boost", verify)
        self.assertIn("HMBIRD_SCENE_HEARTBEAT", archive)
        self.assertNotIn("{{", flash_md + archive + verify)
        sums = (out / "sha256sums.txt").read_text(encoding="utf-8")
        for name in (self.ak3.name, self.userspace.name, self.feeder.name,
                     "dtbo_hmbird_ext.img", "FLASH.md", "ARCHIVE.md",
                     "VERIFY.md", "verify_hmbird.sh"):
            self.assertIn(name, sums)

    def test_build_refuses_nonempty_out(self):
        out = self.root / "kit"
        out.mkdir()
        (out / "keep").write_text("x")
        with self.assertRaises(SystemExit):
            kit.build(self.args(out))


if __name__ == "__main__":
    unittest.main()
