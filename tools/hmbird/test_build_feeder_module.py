#!/usr/bin/env python3
"""build_feeder_module.py 的离线单元测试（不需要 JDK/d8/真机）。"""
import argparse
import importlib.util
import pathlib
import tempfile
import unittest
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    "build_feeder_module", HERE / "build_feeder_module.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class FeederModuleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.dex = self.root / "classes.dex"
        self.dex.write_bytes(b"dex\n035\x00" + b"\x00" * 32)
        self.out = self.root / "out"

    def tearDown(self):
        self.tmp.cleanup()

    def test_build_module_layout(self):
        zpath = mod.build(argparse.Namespace(
            out=str(self.out), dex=str(self.dex), javac="javac", d8="d8",
            android_jar=""))
        self.assertTrue(zpath.is_file())
        with zipfile.ZipFile(zpath) as z:
            names = set(z.namelist())
            for name in ("module.prop", "customize.sh", "uninstall.sh",
                         "README.md", "feeder.sh", "scene_game.xml",
                         "bin/feeder.dex"):
                self.assertIn(name, names)
            prop = z.read("module.prop").decode()
            self.assertIn("id=hmbird_feeder", prop)
            self.assertIn("不自动运行", prop)
            script = z.read("feeder.sh").decode()
            self.assertIn("HmClient", script)
            self.assertIn("app_process", script)
            self.assertIn("attach", script)
            self.assertIn("HmHeartbeat", script)
            self.assertIn("HMBIRD_SCENE_HEARTBEAT", script)
            readme = z.read("README.md").decode()
            self.assertIn("HmHeartbeat", readme)
            self.assertIn("type=9", readme)
            xml = z.read("scene_game.xml").decode()
            self.assertIn('description="hmbird_game"', xml)
            self.assertIn('<hmbird state="true"', xml)
            custom = z.read("customize.sh").decode()
            self.assertIn("feeder.dex", custom)
            self.assertIn("不会自动启动", custom)

    def test_rejects_bad_dex(self):
        bad = self.root / "bad.dex"
        bad.write_bytes(b"not-a-dex")
        with self.assertRaises(SystemExit):
            mod.build(argparse.Namespace(
                out=str(self.out), dex=str(bad), javac="javac", d8="d8",
                android_jar=""))

    def test_inspect_dex(self):
        info = mod.inspect_dex(self.dex)
        self.assertEqual(len(info["sha256"]), 64)
        self.assertEqual(info["bytes"], self.dex.stat().st_size)


if __name__ == "__main__":
    unittest.main()
