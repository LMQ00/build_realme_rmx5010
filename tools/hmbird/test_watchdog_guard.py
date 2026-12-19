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
        self.lines = [l for l in self.patch.splitlines()
                      if not l.startswith(("---", "+++"))]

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

    def _idx(self, needle):
        hits = [i for i, l in enumerate(self.lines) if needle in l]
        self.assertEqual(len(hits), 1, (needle, hits))
        return hits[0]

    def test_patch_wraps_dpm_suspend_resume_in_suspend_devices(self):
        arm = self._idx("qcom_gh_wdt_s2idle_guard(true);")
        susp = self._idx("error = dpm_suspend_start(PMSG_SUSPEND);")
        close_lbl = self._idx(" Close:")
        disarm = self._idx("qcom_gh_wdt_s2idle_guard(false);")
        close = self._idx("platform_resume_end(state);")
        self.assertLess(arm, susp)
        self.assertLess(susp, close_lbl)
        self.assertLess(close_lbl, disarm)
        self.assertLess(disarm, close)
        code = self._added_code()
        self.assertIn("if (state == PM_SUSPEND_TO_IDLE)", code)
        self.assertIn("wdt_guard_armed = true;", code)
        self.assertIn("if (wdt_guard_armed)", code)
        self.assertIn("bool wdt_guard_armed = false;", code)

    def test_patch_uses_vendor_hibernation_flag_and_drvdata(self):
        code = self._added_code()
        self.assertIn("QCOM_GH_WDT_HIBERNATION_OFFSET", code)
        self.assertIn("#define QCOM_GH_WDT_HIBERNATION_OFFSET", code)
        self.assertRegex(code, r"QCOM_GH_WDT_HIBERNATION_OFFSET\s+0x408")
        self.assertIn("dev_get_drvdata(dev)", code)
        self.assertIn("platform_bus_type", code)
        self.assertIn('"gh-watchdog"', code)
        self.assertIn("WRITE_ONCE(wd[QCOM_GH_WDT_HIBERNATION_OFFSET], 1);", code)
        self.assertIn("WRITE_ONCE(wd[QCOM_GH_WDT_HIBERNATION_OFFSET], 0);", code)
        self.assertIn("gh-watchdog s2idle guard:", code)
        self.assertIn("wakeup_enable=%u kept", code)
        self.assertNotIn("pm->resume_early(dev)", code)
        self.assertNotIn("pm->suspend_late(dev)", code)
        self.assertNotIn("s2idle_loop();", self.patch.split("qcom_gh_wdt_s2idle_guard(true);", 1)[1])

    def test_never_writes_wakeup_enable_or_sysfs(self):
        code = self._added_code()
        for bad in ('wakeup_enable_store', '/wakeup_enable', 'filp_open',
                    'kernel_write', 'sysfs'):
            self.assertNotIn(bad, code)
        self.assertNotIn("WRITE_ONCE(wd[QCOM_GH_WDT_WAKEUP_ENABLE_OFFSET]",
                         code)
        self.assertNotIn("wd[QCOM_GH_WDT_WAKEUP_ENABLE_OFFSET] =", code)
        # 唯一一次写操作必须是 hibernation offset。
        writes = re.findall(r"WRITE_ONCE\([^,]+,\s*[^)]+\)", code)
        self.assertEqual(len(writes), 2, writes)
        for w in writes:
            self.assertIn("QCOM_GH_WDT_HIBERNATION_OFFSET", w)

    def test_apply_script_is_idempotent_and_guarded(self):
        for need in ("qcom_gh_wdt_s2idle_guard(true);",
                     "qcom_gh_wdt_s2idle_guard(false);",
                     "QCOM_GH_WDT_HIBERNATION_OFFSET",
                     "dev_get_drvdata(dev)",
                     "gh-watchdog s2idle guard:",
                     "sha256sum -c SHA256SUMS",
                     "--dry-run"):
            self.assertIn(need, self.apply)
        self.assertIn("不得改写 wakeup_enable", self.apply)
        self.assertIn("WRITE_ONCE(wd\\[QCOM_GH_WDT_WAKEUP_ENABLE_OFFSET\\]", self.apply)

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
