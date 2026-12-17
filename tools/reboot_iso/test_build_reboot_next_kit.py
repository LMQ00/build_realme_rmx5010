#!/usr/bin/env python3
"""build_reboot_next_kit.py 的离线单元测试。"""
import argparse
import importlib.util
import pathlib
import tempfile
import unittest
import zipfile
from unittest import mock

REPO = pathlib.Path(__file__).resolve().parent.parent.parent
spec = importlib.util.spec_from_file_location(
    "build_reboot_next_kit", REPO / "tools" / "flash" / "build_reboot_next_kit.py")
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
    "cloud_spoof=n",
    "reboot_isolation=none",
])


def make_ak3(path, marker):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("anykernel.sh", "properties() { '\ndo.devicecheck=0\n'; }\n")
        z.writestr("tools/ak3-core.sh", "# fake\n")
        z.writestr("payload.7z", b"\x37\x7a\xbc\xaf\x27\x1c")
        z.writestr("hmbird_builtin.txt", marker)
    return path


class RebootNextKitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.dtbo = self.root / "dtbo.img"
        with open(self.dtbo, "wb") as f:
            f.truncate(kit.DTBO_BYTES)
        self.ak3 = make_ak3(self.root / "AK3_base.zip", D_MARKER)

    def tearDown(self):
        self.tmp.cleanup()

    def _dtbo_info(self, nodes=None):
        return {
            "sha256": kit.STOCK_DTBO_SHA256, "bytes": kit.DTBO_BYTES,
            "total_size": kit.DTBO_BYTES, "entries": 6,
            "targets": [{"entry": 1, "nodes": nodes or {}}],
        }

    def test_baseline_legacy_marker(self):
        info = kit.inspect_variant_ak3(self.ak3, "baseline-d-no-cloud")
        self.assertEqual(info["marker"]["reboot_isolation"], "none")
        with self.assertRaises(SystemExit):
            kit.inspect_variant_ak3(self.ak3, "align-vendor-crc")

    def test_new_marker_checks(self):
        align_marker = D_MARKER.replace("reboot_isolation=none", "reboot_isolation=align-vendor-crc") + \
            "\ncore_walt=yes\ncore_sched_ext=yes\ncore_hmbird_ii=yes\nforce_load=none\ncrc_align=all\n"
        p = make_ak3(self.root / "AK3_align.zip", align_marker)
        kit.inspect_variant_ak3(p, "align-vendor-crc")
        with self.assertRaises(SystemExit):
            kit.inspect_variant_ak3(p, "force-load-stage1-only")

    def test_stock_dtbo_checks(self):
        with mock.patch.object(kit.flash, "verify_dtbo", return_value=self._dtbo_info()):
            kit.inspect_stock_dtbo(self.dtbo)
        with mock.patch.object(kit.flash, "verify_dtbo",
                               return_value=self._dtbo_info({"version_type": "HMBIRD_OGKI"})):
            with self.assertRaises(SystemExit):
                kit.inspect_stock_dtbo(self.dtbo)

    def test_build_writes_kit(self):
        out = self.root / "kit"
        args = argparse.Namespace(
            variant="baseline-d-no-cloud", ak3=str(self.ak3), dtbo=str(self.dtbo),
            ci_run="123", ci_branch="sl-test", ci_commit="abcdef",
            out=str(out), force=False)
        with mock.patch.object(kit.flash, "verify_dtbo", return_value=self._dtbo_info()):
            kit.build(args)
        self.assertTrue((out / "dtbo_stock.img").is_file())
        self.assertTrue((out / self.ak3.name).is_file())
        readme = (out / "README.md").read_text(encoding="utf-8")
        self.assertIn("baseline-d-no-cloud", readme)
        self.assertIn("hmbird_userspace", readme)
        self.assertIn("cmd power sleep", readme)
        self.assertIn("10 分钟", readme)
        sums = (out / "sha256sums.txt").read_text(encoding="utf-8")
        self.assertIn("dtbo_stock.img", sums)
        self.assertIn(self.ak3.name, sums)


if __name__ == "__main__":
    unittest.main()
