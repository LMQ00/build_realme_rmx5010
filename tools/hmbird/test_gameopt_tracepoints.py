#!/usr/bin/env python3
"""game_opt 两个 scx tracepoint、CRC 对齐与运行期检查的离线断言。"""
import importlib.util
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCHED = ROOT / "patch" / "sched_ext"

# 从 RMX5010 6.6.118 原厂 vendor_dlkm/lib/modules/oplus_bsp_game_opt.ko
# 的 __versions 节解析出的期望值。
VENDOR_CRC = {
    "__tracepoint_android_vh_scx_select_cpu_dfl": 0x76EA25E7,
    "__tracepoint_android_vh_check_preempt_curr_scx": 0x890E50B1,
    "__tracepoint_android_vh_scx_sched_lpm_disallowed_time": 0xE6D5ECB8,
}


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


class GameOptTracepointTests(unittest.TestCase):
    def test_crc_table_matches_vendor_game_opt(self):
        spec = importlib.util.spec_from_file_location(
            "align_export_crc", ROOT / "tools" / "walt" / "align_export_crc.py")
        tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tool)
        table = tool.load_crc_table(SCHED / "vendor_gameopt_crc.tsv")
        got = {name: crc for name, crc, _ in table}
        self.assertEqual(got, VENDOR_CRC)
        self.assertTrue(all(sec == "__ksymtab_gpl" for _, _, sec in table))

    def test_hook_patch_declares_and_exports_both_tracepoints(self):
        patch = (SCHED / "game_opt_hooks.patch").read_text(encoding="utf-8")
        added = "\n".join(
            line[1:] for line in patch.splitlines()
            if line.startswith("+") and not line.startswith("+++"))
        self.assertIn(
            "DECLARE_HOOK(android_vh_scx_select_cpu_dfl,\n"
            "\tTP_PROTO(struct task_struct *p, int *cpu),\n"
            "\tTP_ARGS(p, cpu));", added)
        self.assertIn(
            "DECLARE_HOOK(android_vh_check_preempt_curr_scx,\n"
            "\tTP_PROTO(struct rq *rq, struct task_struct *p, int wake_flags, int *preempt),\n"
            "\tTP_ARGS(rq, p, wake_flags, preempt));", added)
        self.assertIn(
            "EXPORT_TRACEPOINT_SYMBOL_GPL(android_vh_scx_select_cpu_dfl);", added)
        self.assertIn(
            "EXPORT_TRACEPOINT_SYMBOL_GPL(android_vh_check_preempt_curr_scx);", added)

    def test_apply_script_is_idempotent_and_checksums_cover_new_files(self):
        script = (SCHED / "apply_sched_ext.sh").read_text(encoding="utf-8")
        self.assertIn("game_opt_hooks.patch", script)
        self.assertIn("android_vh_check_preempt_curr_scx", script)
        sums = (SCHED / "SHA256SUMS").read_text(encoding="utf-8")
        self.assertRegex(sums, r"(?m)^[0-9a-f]{64}  game_opt_hooks\.patch$")
        self.assertRegex(sums, r"(?m)^[0-9a-f]{64}  vendor_gameopt_crc\.tsv$")

    def test_ext_core_consumes_both_hooks(self):
        ext = read("patch/sched_ext/core/ext.c")
        self.assertIn("trace_android_vh_scx_select_cpu_dfl(p, &gameopt_cpu)",
                      ext)
        self.assertIn("cpu_online(gameopt_cpu) && cpu_active(gameopt_cpu)",
                      ext)
        self.assertIn(
            "trace_android_vh_check_preempt_curr_scx(rq, p, wake_flags, &preempt)",
            ext)
        m = re.search(r"static void wakeup_preempt_scx\(.*?\n\}", ext, re.S)
        self.assertIsNotNone(m)
        self.assertIn("if (preempt)\n\t\tresched_curr(rq);", m.group(0))

    def test_ci_aligns_and_checks_crcs_in_vmlinux_and_image(self):
        yml = read(".github/workflows/Build_rmx5010.yml")
        self.assertIn("Align game_opt tracepoint export CRCs", yml)
        self.assertIn("patch/sched_ext/vendor_gameopt_crc.tsv", yml)
        self.assertIn("--image out/arch/arm64/boot/Image --check", yml)
        for sym in ("__tracepoint_android_vh_scx_select_cpu_dfl",
                    "__tracepoint_android_vh_check_preempt_curr_scx"):
            self.assertIn(sym, yml)
        self.assertIn('for pat in " $s$" " __ksymtab_$s$"; do', yml)
        self.assertIn("trace_android_vh_scx_select_cpu_dfl(p, &gameopt_cpu)",
                      yml)
        self.assertIn(
            "trace_android_vh_check_preempt_curr_scx(rq, p, wake_flags, &preempt)",
            yml)

    def test_verify_script_checks_game_opt_runtime(self):
        script = read("tools/hmbird/verify_hmbird.sh")
        self.assertIn("__tracepoint_android_vh_scx_select_cpu_dfl", script)
        self.assertIn("__tracepoint_android_vh_check_preempt_curr_scx", script)
        self.assertIn("/proc/game_opt/cpu_max_freq", script)
        self.assertIn("/proc/game_opt/cpu_min_freq", script)
        self.assertIn("/sys/module/oplus_bsp_game_opt", script)


if __name__ == "__main__":
    unittest.main()
