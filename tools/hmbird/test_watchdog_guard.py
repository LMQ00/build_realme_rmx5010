#!/usr/bin/env python3
"""离线静态检查：看门狗内核修复补丁与约束（不改 wakeup_enable）。"""
import hashlib
import pathlib
import re
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent.parent
WDIR = REPO / "patch" / "watchdog"
PATCH = WDIR / "qcom_wdt_s2idle_guard.patch"
APPLY = WDIR / "apply_watchdog_guard.sh"
SUMS = WDIR / "SHA256SUMS"


class WatchdogGuardTest(unittest.TestCase):
    def setUp(self):
        self.patch = PATCH.read_text(encoding="utf-8")
        self.apply = APPLY.read_text(encoding="utf-8")

    def _added_code(self):
        out = []
        for line in self.patch.splitlines():
            if not line.startswith("+") or line.startswith("+++"):
                continue
            code = line[1:].strip()
            if not code or code.startswith(("/*", "*", "//")):
                continue
            out.append(code)
        return "\n".join(out)

    def test_patch_arms_and_disarms_around_s2idle(self):
        text = self.patch.split("@@ -444", 1)[1]
        code = self._added_code()
        arm = code.find("qcom_gh_wdt_s2idle_guard(true);")
        disarm = code.find("qcom_gh_wdt_s2idle_guard(false);")
        self.assertGreaterEqual(arm, 0)
        self.assertGreater(disarm, arm)
        hunk = text.splitlines()
        order = [i for i, l in enumerate(hunk)
                 if "qcom_gh_wdt_s2idle_guard(true)" in l
                 or "s2idle_loop();" in l
                 or "qcom_gh_wdt_s2idle_guard(false)" in l]
        self.assertEqual(len(order), 3, order)
        self.assertIn("qcom_gh_wdt_s2idle_guard(true)", hunk[order[0]])
        self.assertIn("s2idle_loop();", hunk[order[1]])
        self.assertIn("qcom_gh_wdt_s2idle_guard(false)", hunk[order[2]])
        self.assertIn("pm->resume_early(dev)", code)
        self.assertIn("pm->suspend_late(dev)", code)
        self.assertIn('"gh-watchdog"', code)

    def test_never_touches_wakeup_enable_or_sysfs(self):
        code = self._added_code()
        for bad in ('wakeup_enable', 'wakeup_enable_store', '/wakeup_enable',
                    'filp_open', 'kernel_write', 'sysfs'):
            self.assertNotIn(bad, code, "看门狗守卫不得改写 wakeup_enable / 写 sysfs")

    def test_apply_script_is_idempotent_and_guarded(self):
        self.assertIn("qcom_gh_wdt_s2idle_guard", self.apply)
        self.assertIn("sha256sum -c SHA256SUMS", self.apply)
        self.assertIn("--dry-run", self.apply)
        self.assertIn("不得改写 wakeup_enable", self.apply)
        self.assertRegex(self.apply, re.compile(r"grep -q '\"wakeup_enable\""))

    def test_checksums_match(self):
        entries = {}
        for line in SUMS.read_text(encoding="utf-8").splitlines():
            digest, name = line.split(None, 1)
            entries[name.strip()] = digest
        self.assertIn("qcom_wdt_s2idle_guard.patch", entries)
        self.assertIn("apply_watchdog_guard.sh", entries)
        for name, digest in entries.items():
            actual = hashlib.sha256((WDIR / name).read_bytes()).hexdigest()
            self.assertEqual(actual, digest, name)


if __name__ == "__main__":
    unittest.main()
