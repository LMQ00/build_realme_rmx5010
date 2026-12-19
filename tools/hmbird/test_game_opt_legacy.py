#!/usr/bin/env python3
"""离线断言：hmbird_II 与旧 hmbird ABI / game_opt OGKI init 的兼容桥。"""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
PATCH = ROOT / "patch" / "sched_ext"


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


class GameOptLegacyBridgeTests(unittest.TestCase):
    def setUp(self):
        self.legacy = read("patch/sched_ext/module/hmbird_II/hmbird_II_legacy.c")
        self.legacy_h = read("patch/sched_ext/module/hmbird_II/hmbird_II_legacy.h")
        self.iic = read("patch/sched_ext/module/hmbird_II/hmbird_II.c")
        self.kfunc = read("patch/sched_ext/module/hmbird_kfunc.c")
        self.freqgov = read("patch/sched_ext/module/hmbird_II/hmbird_II_freqgov.c")
        self.apply = read("patch/sched_ext/apply_sched_ext.sh")
        self.cpufreq_patch = read("patch/sched_ext/scx_gov_conflict.patch")
        self.sha = read("patch/sched_ext/SHA256SUMS")
        self.yml = read(".github/workflows/Build_rmx5010.yml")
        self.verify = read("tools/hmbird/verify_hmbird.sh")
        self.makefile = read("patch/sched_ext/module/Makefile")
        self.kcfi = read("tools/hmbird/check_kcfi.py")

    def test_legacy_indices_and_offsets_are_locked(self):
        self.assertEqual(14, int(re.search(
            r"#define HMBIRD_LEGACY_OPS_IDX\s+(\d+)", self.legacy_h).group(1)))
        self.assertEqual(15, int(re.search(
            r"#define HMBIRD_LEGACY_RQ_IDX\s+(\d+)", self.legacy_h).group(1)))
        for field, off in (("sched_prop", "0xb0"), ("top_task_prop", "0xb8"),
                           ("critical_affinity_cpu", "0x10c"),
                           ("dsq_sync_ux", "0x110")):
            self.assertIn("offsetof(struct hmbird_legacy_entity, %s) == %s" %
                          (field, off), self.legacy_h)
        self.assertIn("sizeof(struct hmbird_legacy_entity) == HMBIRD_LEGACY_ENTITY_SIZE",
                      self.legacy_h)
        self.assertIn("offsetof(struct hmbird_legacy_rq, pipeline) == 0xe0",
                      self.legacy_h)
        for pat in (
                r"offsetof\(struct rq, android_oem_data1\) == 0xe60",
                r"HMBIRD_LEGACY_OPS_IDX \* sizeof\(u64\) == 0xed0",
                r"HMBIRD_LEGACY_RQ_IDX \* sizeof\(u64\) == 0xed8",
                r"offsetof\(struct task_struct, android_oem_data1\) == 0xdc0",
                r"offsetof\(struct task_struct, android_oem_data1\) \+\s*\n?\s*sizeof\(u64\) == 0xdc8"):
            self.assertRegex(self.legacy, pat)

    def test_ops_facade_layout_prototypes_and_kcfi_hash_targets(self):
        for off in ("0x00", "0x28", "0x30", "0x38"):
            self.assertRegex(
                self.legacy,
                r"offsetof\(struct hmbird_legacy_ops, \w+\) == %s" % off)
        self.assertIn("sizeof(struct hmbird_legacy_ops) == 0x40", self.legacy)
        for proto in (
                "noinline bool hmbird_II_legacy_scx_enable(void)",
                "noinline bool hmbird_II_legacy_check_non_task(void)",
                "noinline void hmbird_II_legacy_sched_yield_before(long *skip)",
                "noinline void hmbird_II_legacy_window_rollover(struct rq *rq)",
                "noinline void hmbird_II_legacy_get_md_info(unsigned long *vaddr, unsigned long *size)",
                "noinline int hmbird_II_legacy_boost_enable(void)",
                "noinline unsigned int hmbird_II_legacy_boost_bottom_freq(void)",
                "noinline int hmbird_II_legacy_boost_weight(void)"):
            self.assertIn(proto, self.legacy)
        self.assertIn("atomic_read(&__hb_ops_enabled) != 0", self.legacy)
        self.assertIn("0x7f318e9b", self.legacy)
        self.assertIn("0x36b1c5a6", self.legacy)
        self.assertIn("0x837de525", self.legacy)
        self.assertIn("const struct hmbird_legacy_ops hmbird_II_legacy_ops", self.legacy)
        for name, expected in (
                ("hmbird_II_legacy_scx_enable", "0x7f318e9b"),
                ("hmbird_II_legacy_boost_enable", "0x36b1c5a6"),
                ("hmbird_II_legacy_boost_bottom_freq", "0x837de525"),
                ("hmbird_II_legacy_boost_weight", "0x36b1c5a6")):
            self.assertRegex(self.kcfi,
                             r'"%s": %s' % (name, expected))

    def test_bridge_task_entity_lifecycle(self):
        self.assertIn("hmbird_legacy_task_fork(tsk);", self.iic)
        self.assertIn(
            "register_trace_android_vh_free_task(hmbird_legacy_task_free_hook, NULL);",
            self.iic)
        self.assertIn("hmbird_II_legacy_bridge_init();", self.iic)
        self.assertLess(self.iic.index("register_trace_android_vh_dup_task_struct"),
                        self.iic.index("hmbird_II_legacy_bridge_init()"))
        self.assertIn("entity->critical_affinity_cpu = -1;", self.legacy)
        self.assertIn("for_each_process_thread(p, t)", self.legacy)
        self.assertIn("struct task_struct *idle = cpu_rq(cpu)->idle;", self.legacy)
        self.assertIn("WRITE_ONCE(p->android_oem_data1[1], 0);", self.legacy)
        self.assertIn("kfree(entity);", self.legacy)
        # rq[15] gate only opens when every task already has a compat entity.
        self.assertRegex(self.legacy,
                         r"if \(complete\)\s*\n\s*WRITE_ONCE\(rq->android_oem_data1\[HMBIRD_LEGACY_RQ_IDX\]")
        self.assertIn("rq[15] left 0", self.legacy)
        self.assertIn("hmbird_II: legacy bridge installed", self.legacy)

    def test_kfunc_maps_game_opt_critical_threads(self):
        self.assertIn('#include "hmbird_II/hmbird_II_legacy.h"', self.kfunc)
        body = self.kfunc[self.kfunc.index("hb_bpf_task_sched_prop"):]
        body = body[:body.index("\n}") + 2]
        self.assertIn("hmbird_legacy_entity(p)", body)
        self.assertIn("top_task_prop", body)
        self.assertIn("HMBIRD_SCHED_PROP_SCENE_II", body)
        self.assertIn("HMBIRD_SCHED_PROP_PREFER_PREEMPT", body)
        self.assertIn("HMBIRD_SCHED_PROP_PREFER_PRI1", body)
        self.assertIn("top_task_prop) & 0xffUL", body)
        self.assertIn("critical_affinity_cpu", body)
        self.assertIn("HMBIRD_SCHED_PROP_PREFER_CPU_SET", body)
        self.assertIn("cpu >= 0 && cpu < 8", body)

    def test_audio_path_rt_exempt_prio_boost_and_ux_state(self):
        # AudioFlinger FastMixer/AudioOut_* and BT RT threads must stay on the
        # core RT class when hmbird_II is attached.
        hook = self.iic[self.iic.index("android_vh_task_should_scx("):]
        hook = hook[:hook.index("\n}") + 2]
        self.assertIn("prio >= MAX_RT_PRIO && hb_task_should_scx(policy)", hook)
        self.assertNotIn("prio > 10", self.iic)
        # CFS audio/effect/BT threads get the same preempt/priority class as
        # game critical threads.
        self.assertIn("hb_is_audio_bt_task", self.kfunc)
        body = self.kfunc[self.kfunc.index("hb_bpf_task_sched_prop"):]
        body = body[:body.index("\n}") + 2]
        self.assertIn("hb_is_audio_bt_task(p)", body)
        self.assertIn("critical || hb_is_audio_bt_task(p)", body)
        for prefix in ('"audio"', '"fastmixer"', '"a2dp"', '"lhdc"', '"oplus_a2dp"'):
            self.assertIn(prefix, self.kfunc)
        # UX kfuncs read the 6.6 vendor sched_assist task state, not stubs.
        self.assertIn("offsetof(struct hb_sched_assist_task_state, ux_state) == 0x78",
                      self.kfunc)
        self.assertIn("offsetof(struct hb_sched_assist_task_state, ux_state_hi) == 0x7c",
                      self.kfunc)
        self.assertIn("offsetof(struct task_struct, android_oem_data1) == 0xdc0",
                      self.kfunc)
        self.assertIn("hb_sched_assist_state(p)", self.kfunc)
        self.assertIn("p->android_oem_data1[0]", self.kfunc)
        self.assertNotIn("/* The OPLUS sched_assist module is not part of the 6.6 backport. */",
                         self.kfunc)

    def test_heavy_boost_default_and_real_triggers(self):
        self.assertIn(
            ".type = HMBIRD_CPUFREQ_HEAVY_BOOST_FLAG | HMBIRD_CPUFREQ_TOP_TASK_BOOST_FLAG,",
            self.freqgov)
        # 17.0 BPF never sends flags 2/4; the governor must synthesize both
        # boost branches from scheduler state or heavy_boost is a no-op.
        self.assertIn("static bool hmbird_curr_is_top_task(struct rq *rq)", self.freqgov)
        self.assertIn("hmbird_curr_is_top_task(rq)", self.freqgov)
        self.assertIn("HMBIRD_CPUFREQ_TOP_TASK_BOOST_FLAG) &&", self.freqgov)
        self.assertIn("HMBIRD_CPUFREQ_HEAVY_BOOST_FLAG) &&", self.freqgov)
        self.assertIn("rq->scx.cpuperf_target >= heavy_boost_param.bottom_perf",
                      self.freqgov)
        self.assertIn("get_boost_cpuperf(rq);", self.freqgov)

    def test_cpufreq_conflict_guard_and_apply_order(self):
        self.assertIn('if (!strcmp(governor->name, "scx"))', self.cpufreq_patch)
        self.assertIn("legacy scx governor hidden", self.cpufreq_patch)
        self.assertIn("legacy scx governor unregister skipped", self.cpufreq_patch)
        self.assertIn("return 0;", self.cpufreq_patch)
        self.assertNotIn("return -EEXIST;", self.cpufreq_patch)
        self.assertIn("cluster_head", self.cpufreq_patch)
        self.assertIn("scx_gov_conflict.patch 已存在", self.apply)
        self.assertIn("legacy scx governor hidden", self.apply)
        self.assertIn("hmbird_II/hmbird_II_legacy.o", self.makefile)
        for path in ("module/hmbird_II/hmbird_II_legacy.c",
                     "module/hmbird_II/hmbird_II_legacy.h",
                     "scx_gov_conflict.patch"):
            self.assertRegex(self.sha, r"[0-9a-f]{64}  %s" % re.escape(path))

    def test_ci_and_verify_gates(self):
        for text in (
                "check_kcfi.py",
                "hmbird_II_legacy_bridge_init",
                "hmbird_II_legacy_scx_enable",
                "legacy scx governor hidden",
                "HMBIRD_SCHED_PROP_SCENE_II",
                "HMBIRD_SCHED_PROP_PREFER_PREEMPT",
                "HMBIRD_CPUFREQ_HEAVY_BOOST_FLAG | HMBIRD_CPUFREQ_TOP_TASK_BOOST_FLAG",
                "hmbird_curr_is_top_task",
                "sched_assist_handshake=ops_facade_rq14",
                "game_opt_es4g_compat=rq15_task_entity",
                "heavy_boost_default=type6",
                "audio_path_guard=rt_exempt+prio_boost+ux_state",
                "prio >= MAX_RT_PRIO && hb_task_should_scx(policy)",
                "hb_is_audio_bt_task(p)",
                "offsetof(struct hb_sched_assist_task_state, ux_state) == 0x78"):
            self.assertIn(text, self.yml)
        for text in (
                "/proc/game_opt/es4g/es4ga_ctrl",
                "hmbird_II_legacy_bridge_init",
                "heavy_boost 已开启 HEAVY|TOP_TASK boost",
                "available governors 未出现旧 scx"):
            self.assertIn(text, self.verify)


if __name__ == "__main__":
    unittest.main()
