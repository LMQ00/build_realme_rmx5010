#!/usr/bin/env python3
"""build_reboot_nod_kit.py 的离线单元测试。"""
import argparse
import importlib.util
import pathlib
import tempfile
import unittest
import zipfile
from unittest import mock

REPO = pathlib.Path(__file__).resolve().parent.parent.parent
spec = importlib.util.spec_from_file_location(
    "build_reboot_nod_kit", REPO / "tools" / "flash" / "build_reboot_nod_kit.py")
kit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kit)


def make_ak3(path, extra=None):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("anykernel.sh", "properties() { '\ndo.devicecheck=0\n'; }\n")
        z.writestr("tools/ak3-core.sh", "# fake\n")
        z.writestr("payload.7z", b"\x37\x7a\xbc\xaf\x27\x1c")
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return path


class RebootNodKitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.dtbo = self.root / "dtbo.img"
        with open(self.dtbo, "wb") as f:
            f.truncate(kit.DTBO_BYTES)
        self.ak3 = make_ak3(self.root / "AK3_nod.zip")

    def tearDown(self):
        self.tmp.cleanup()

    def _dtbo_info(self, nodes=None):
        return {
            "sha256": kit.STOCK_DTBO_SHA256, "bytes": kit.DTBO_BYTES,
            "total_size": kit.DTBO_BYTES, "entries": 6,
            "targets": [{"entry": 1, "nodes": nodes or {}}],
        }

    def test_rejects_d_marker_ak3(self):
        bad = make_ak3(self.root / "AK3_d.zip",
                       {"hmbird_builtin.txt": "hmbird_builtin=CONFIG_OPLUS_BSP_SCHED_EXT=y\n"})
        with self.assertRaises(SystemExit):
            kit.inspect_nod_ak3(bad)
        bad2 = make_ak3(self.root / "AK3_memcomp.zip",
                        {"memcomp_builtin.txt": "memcomp_builtin=CONFIG_MEMCOMP=y\n"})
        with self.assertRaises(SystemExit):
            kit.inspect_nod_ak3(bad2)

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
            ak3=str(self.ak3), dtbo=str(self.dtbo),
            ci_run="123", ci_branch="sl-test", ci_commit="abcdef",
            out=str(out), force=False)
        with mock.patch.object(kit.flash, "verify_dtbo", return_value=self._dtbo_info()):
            kit.build(args)
        self.assertTrue((out / "dtbo_stock.img").is_file())
        self.assertTrue((out / self.ak3.name).is_file())
        readme = (out / "README.md").read_text(encoding="utf-8")
        self.assertIn("no-D 对照", readme)
        self.assertIn("CONFIG_HMBIRD_SCHED=y", readme)
        self.assertIn("CONFIG_MODULE_FORCE_LOAD", readme)
        self.assertIn("10 分钟", readme)
        self.assertIn("cmd power sleep", readme)
        sums = (out / "sha256sums.txt").read_text(encoding="utf-8")
        self.assertIn("dtbo_stock.img", sums)
        self.assertIn(self.ak3.name, sums)


if __name__ == "__main__":
    unittest.main()
