#!/usr/bin/env python3
"""云控接入（oplusboot.prjname 伪装一加15）的离线源码/集成断言。"""
import hashlib
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


class CloudSpoofTests(unittest.TestCase):
    def setUp(self):
        self.patch = read("patch/sched_ext/oplusboot_prjname_spoof.patch")
        self.apply = read("patch/sched_ext/apply_sched_ext.sh")
        self.sums = read("patch/sched_ext/SHA256SUMS")
        self.workflow = read(".github/workflows/Build_rmx5010.yml")

    def test_patch_rewrites_only_prjname_token_before_setup_command_line(self):
        self.assertIn("+static void __init oplusboot_prjname_spoof(char *cmdline)",
                      self.patch)
        self.assertIn('const char prefix[] = "oplusboot.prjname=";', self.patch)
        self.assertIn('const char spoof[] = "24831";', self.patch)
        self.assertIn("oplusboot_prjname_spoof(boot_command_line);", self.patch)
        self.assertIn("if (command_line != boot_command_line)", self.patch)
        self.assertIn("oplusboot_prjname_spoof(command_line);", self.patch)
        # 伪装必须发生在 setup_command_line 复制 saved/static 命令行之前
        self.assertLess(self.patch.index("oplusboot_prjname_spoof(boot_command_line);"),
                        self.patch.index("\tsetup_command_line(command_line);"))
        # 不能按整串硬编码 24600：其他构建/未来 OTA 改项目号时仍按 5 位值替换
        self.assertNotIn('"oplusboot.prjname=24600"', self.patch)

    def test_apply_script_is_idempotent_and_hashed(self):
        self.assertIn("oplusboot_prjname_spoof.patch", self.apply)
        self.assertIn("grep -q 'oplusboot_prjname_spoof' \"$KDIR/init/main.c\"",
                      self.apply)
        self.assertIn("oplusboot_prjname_spoof.patch 已存在，跳过", self.apply)
        self.assertIn("oplusboot_prjname_spoof.patch 已应用", self.apply)
        h = hashlib.sha256(
            (ROOT / "patch/sched_ext/oplusboot_prjname_spoof.patch").read_bytes()
        ).hexdigest()
        self.assertIn(f"{h}  oplusboot_prjname_spoof.patch", self.sums)

    def test_ci_static_gate_checks_spoof(self):
        self.assertIn("oplusboot_prjname_spoof", self.workflow)
        self.assertIn("ro.boot.prjname", self.workflow)
        self.assertIn("setup_command_line", self.workflow)
        self.assertIn("cloud spoof: oplusboot.prjname -> 24831", self.workflow)

    def test_docs_and_readonly_verify_cover_cloud_path(self):
        doc = read("patch/sched_ext/CLOUD_CONTROL.md")
        self.assertIn("74765317", doc)
        self.assertIn("oplusboot.prjname=24831", doc)
        self.assertIn("guard-stop", doc)
        self.assertIn("CLOUD_CONTROL.md", read("README.md"))
        self.assertIn("CLOUD_CONTROL.md", read("patch/sched_ext/README.md"))
        self.assertIn("CLOUD_CONTROL.md", read("tools/hmbird/README.md"))
        self.assertIn("CLOUD_CONTROL.md", read("FLASH.md"))
        verify = read("tools/hmbird/verify_hmbird.sh")
        self.assertIn("ro.boot.prjname", verify)
        self.assertIn("24831", verify)
        self.assertRegex(verify, r"section \"云控项目号")


if __name__ == "__main__":
    unittest.main()
