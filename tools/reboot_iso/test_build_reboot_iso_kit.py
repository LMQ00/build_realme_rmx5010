#!/usr/bin/env python3
"""build_reboot_iso_kit.py 的离线单元测试。"""
import argparse
import importlib.util
import pathlib
import tempfile
import unittest
import zipfile
from unittest import mock

REPO = pathlib.Path(__file__).resolve().parent.parent.parent
spec = importlib.util.spec_from_file_location(
    "build_reboot_iso_kit", REPO / "tools" / "flash" / "build_reboot_iso_kit.py")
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
])


def make_ak3(path, isolation="none", cloud_spoof="y"):
    marker = D_MARKER + "\ncloud_spoof=%s\nreboot_isolation=%s\n" % (cloud_spoof, isolation)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("anykernel.sh", "properties() { '\ndo.devicecheck=0\n'; }\n")
        z.writestr("tools/ak3-core.sh", "# fake\n")
        z.writestr("payload.7z", b"\x37\x7a\xbc\xaf\x27\x1c")
        z.writestr("hmbird_builtin.txt", marker)
    return path


class RebootIsoKitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.ext = self.root / "dtbo_ext.img"
        self.ogki = self.root / "dtbo_ogki.img"
        for p in (self.ext, self.ogki):
            with open(p, "wb") as f:
                f.truncate(kit.DTBO_BYTES)
        self.ak3 = make_ak3(self.root / "AK3_d_iso.zip")

    def tearDown(self):
        self.tmp.cleanup()

    def test_ak3_marker_checks(self):
        kit.inspect_variant_ak3(self.ak3, "baseline-d-cloud")
        with self.assertRaises(SystemExit):
            kit.inspect_variant_ak3(self.ak3, "no-cloud-spoof")
        bad = make_ak3(self.root / "bad.zip", isolation="no-hmbird-init", cloud_spoof="y")
        with self.assertRaises(SystemExit):
            kit.inspect_variant_ak3(bad, "no-shadow-tick")

    def test_dtbo_kind_checks(self):
        ext_info = {
            "sha256": kit.EXT_DTBO_SHA256, "bytes": kit.DTBO_BYTES,
            "total_size": kit.DTBO_BYTES, "entries": 6,
            "targets": [{"entry": 1, "nodes": {"version_type": "HMBIRD_OGKI",
                                               "config_type": "HMBIRD_EXT"}}],
        }
        ogki_info = {
            "sha256": kit.OGKI_ONLY_DTBO_SHA256, "bytes": kit.DTBO_BYTES,
            "total_size": kit.DTBO_BYTES, "entries": 6,
            "targets": [{"entry": 1, "nodes": {"version_type": "HMBIRD_OGKI"}}],
        }
        with mock.patch.object(kit.flash, "verify_dtbo", return_value=ext_info):
            kit.inspect_variant_dtbo(self.ext, "ext")
            with self.assertRaises(SystemExit):
                kit.inspect_variant_dtbo(self.ext, "ogki-only")
        with mock.patch.object(kit.flash, "verify_dtbo", return_value=ogki_info):
            kit.inspect_variant_dtbo(self.ogki, "ogki-only")

    def test_build_writes_kit(self):
        out = self.root / "kit"
        args = argparse.Namespace(
            variant="baseline-d-cloud", ak3=str(self.ak3), dtbo=str(self.ext),
            ci_run="123", ci_branch="sl-test", ci_commit="abcdef", out=str(out),
            force=False,
        )
        ext_info = {
            "sha256": kit.EXT_DTBO_SHA256, "bytes": kit.DTBO_BYTES,
            "total_size": kit.DTBO_BYTES, "entries": 6,
            "targets": [{"entry": 1, "nodes": {"version_type": "HMBIRD_OGKI",
                                               "config_type": "HMBIRD_EXT"}}],
        }
        with mock.patch.object(kit.flash, "verify_dtbo", return_value=ext_info):
            kit.build(args)
        self.assertTrue((out / "dtbo_hmbird_ext.img").is_file())
        self.assertTrue((out / self.ak3.name).is_file())
        readme = (out / "README.md").read_text(encoding="utf-8")
        self.assertIn("baseline-d-cloud", readme)
        self.assertIn("no-ext-dtbo", readme)
        self.assertIn("hmbird_userspace", readme)
        self.assertIn("cmd power sleep", readme)
        sums = (out / "sha256sums.txt").read_text(encoding="utf-8")
        self.assertIn("dtbo_hmbird_ext.img", sums)
        self.assertIn(self.ak3.name, sums)


if __name__ == "__main__":
    unittest.main()
