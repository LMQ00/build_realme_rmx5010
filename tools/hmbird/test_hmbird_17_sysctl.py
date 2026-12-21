#!/usr/bin/env python3
"""hmbird_II 17.0 缺失 sysctl 节点与调优能力的离线源码断言。"""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
MOD = ROOT / "patch" / "sched_ext" / "module"


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


class Hmbird17SysctlTests(unittest.TestCase):
    def setUp(self):
        self.sysctl = read(
            "patch/sched_ext/module/hmbird_II/hmbird_II_sysctl.c")
        self.sysctl_h = read(
            "patch/sched_ext/module/hmbird_II/hmbird_II_sysctl.h")
        self.bpf_h = read(
            "patch/sched_ext/module/hmbird_II/hmbird_II_bpf.h")
        self.kfunc = read("patch/sched_ext/module/hmbird_kfunc.c")
        self.iic = read("patch/sched_ext/module/hmbird_II/hmbird_II.c")

    def test_direct_table_has_17_nodes_and_29_total(self):
        seg = self.sysctl[self.sysctl.index("struct ctl_table hmbird_table[]"):]
        seg = seg[:seg.index("static struct ctl_table hmbird_feature_ctl_params_table")]
        names = re.findall(r'\.procname\s*=\s*"([^"]+)"', seg)
        required = {
            "topapp_boost", "lpm_disallow_window", "prefer_pri",
            "prefer_preempt2pri", "prefer_cpu2pri", "boost_uclamp",
            "taskset_affinity",
        }
        self.assertTrue(required.issubset(set(names)), sorted(required - set(names)))
        # 29 个直接节点（22 旧 + 6 缺失直接节点 + stock boost_uclamp）保留 critical_task
        self.assertEqual(29, len(names))
        self.assertEqual(len(names), len(set(names)))

    def test_feature_ctl_params_is_nested_dir(self):
        self.assertIn("hmbird_II/hmbird_feature_ctl_params", self.sysctl)
        self.assertIn('"preempt_protect_threshold"', self.sysctl)
        self.assertIn("register_sysctl(\"hmbird_II/hmbird_feature_ctl_params\"",
                      self.sysctl)
        # 默认值与范围按 stock KO 的 hmbird_param_desc
        self.assertIn(".value\t= 100000", self.sysctl)
        self.assertIn(".min\t= 0", self.sysctl)
        self.assertIn(".max\t= 1000000", self.sysctl)

    def test_cfg_enum_matches_stock_ids(self):
        enum = self.sysctl_h[self.sysctl_h.index("enum cfg_task_sched_prop"):]
        names = re.findall(r"^\s*([A-Z0-9_]+),?\s*$", enum, re.M)
        self.assertEqual([
            "PREFER_IDLE", "PREFER_PREEMPT", "PREFER_PREEMPT2PRI",
            "PREFER_CLUSTER", "PREFER_CPU", "PREFER_PRI", "PREFER_CPU2PRI",
            "SET_UCLAMP", "UCLAMP_KEEP_FREQ", "BOOST_UCLAMP",
            "SCHED_PROP_DIRECTLY", "TASKSET_AFFINITY", "MAX_NR_CFG_TYPE",
        ], names)

    def test_new_sched_prop_bits(self):
        self.assertIn("#define HMBIRD_SCHED_PROP_BOOST_UCLAMP          BIT(22)",
                      self.bpf_h)
        self.assertIn("HMBIRD_SCHED_PROP_PREFER_PRI0           BIT(50)",
                      self.bpf_h)
        self.assertIn("HMBIRD_SCHED_PROP_PREFER_PRI1           BIT(51)",
                      self.bpf_h)
        self.assertIn("HMBIRD_SCHED_PROP_PREFER_PREEMPT_0      (BIT(32) | BIT(51))",
                      self.bpf_h)
        self.assertIn("HMBIRD_SCHED_PROP_PREFER_PREEMPT_1      (BIT(32) | BIT(50))",
                      self.bpf_h)
        self.assertIn("HMBIRD_SCHED_PROP_SCENE_II              BIT(61)",
                      self.bpf_h)
        self.assertIn("HMBIRD_SCHED_PROP_SCENE_CAM             BIT(62)",
                      self.bpf_h)

    def test_handler_cases_and_scene_bit(self):
        for case in ("PREFER_PREEMPT2PRI", "PREFER_PRI", "PREFER_CPU2PRI",
                     "BOOST_UCLAMP", "TASKSET_AFFINITY"):
            self.assertRegex(self.sysctl, r"case %s:" % case)
        self.assertIn("hmbird_sched_prop_set_scene(task, HMBIRD_SCHED_PROP_SCENE_II)",
                      self.sysctl)
        # stock 17.0 对 cpu2pri/taskset 用 %x
        self.assertIn("cfg_type == PREFER_CPU2PRI || cfg_type == TASKSET_AFFINITY",
                      self.sysctl)

    def test_topapp_parser_matches_stock_format(self):
        self.assertIn('sscanf(token, "%hu:%d"', self.sysctl)
        self.assertIn('",%hu:%d:0x%lx"', self.sysctl)
        self.assertIn("demand[parsed] < 0x100", self.sysctl)
        self.assertIn("demand[1] <= demand[0] || cluster[1] <= cluster[0]",
                      self.sysctl)
        self.assertIn("hmbird_get_topapp_boost_tbl(nr_tbl, tbl)", self.kfunc)

    def test_feature_param_kfunc_reads_value(self):
        self.assertIn("return get_hmbird_feature_param(index);", self.kfunc)
        self.assertIn("trace_hmbird_feature_params_update(desc->index, val);",
                      self.sysctl)

    def test_allow_mask_and_taskset_affinity(self):
        self.assertIn("void hmbird_sched_taskset_affinity", self.sysctl)
        self.assertIn("scx->affinity_mask = mask;", self.sysctl)
        self.assertIn("mask->bits[0] = scx->affinity_mask;", self.kfunc)
        self.assertIn("return 2;", self.kfunc)
        self.assertIn("SCX_HMBIRD_AFFINITY", self.sysctl)

    def test_lpm_hook_consumer_and_producer(self):
        self.assertIn("register_trace_android_vh_scx_sched_lpm_disallowed_time",
                      self.iic)
        self.assertIn("hmbird_lpm_disallowed_time(cpu)", self.iic)
        self.assertIn("bool hmbird_lpm_disallowed_time(int cpu)", self.kfunc)
        self.assertIn(".extra2\t\t= SYSCTL_ONE_HUNDRED", self.sysctl)
        walt = read("patch/walt612/walt/sched_avg.c")
        self.assertIn("trace_android_vh_scx_sched_lpm_disallowed_time(cpu, &disallow)",
                      walt)
        hook_patch = read("patch/sched_ext/lpm_disallow_hook.patch")
        self.assertIn("DECLARE_HOOK(android_vh_scx_sched_lpm_disallowed_time",
                      hook_patch)
        self.assertIn("EXPORT_TRACEPOINT_SYMBOL_GPL(android_vh_scx_sched_lpm_disallowed_time)",
                      hook_patch)
        script = read("patch/sched_ext/apply_sched_ext.sh")
        self.assertIn("lpm_disallow_hook.patch", script)

    def test_ux_state_reads_vendor_oplus_task_struct(self):
        self.assertIn("android_oem_data1[0]", self.kfunc)
        self.assertIn("0x17c0f", self.kfunc)
        self.assertIn("0x7c0f", self.kfunc)
        self.assertIn("global_sched_assist_enabled", self.kfunc)
        self.assertIn("hmbird_lookup_kernel_symbol", self.kfunc)
        self.assertIn("void *hmbird_lookup_kernel_symbol", self.iic)
        self.assertNotIn("/* The OPLUS sched_assist module is not part of the "
                         "6.6 backport. */", self.kfunc)

    def test_ext_wakeup_preempt_restores_rt_without_class_exemption(self):
        ext = read("patch/sched_ext/core/ext.c")
        self.assertIn("trace_android_vh_check_preempt_curr_scx(rq, p, wake_flags, &preempt)",
                      ext)
        self.assertIn("if (!preempt && rt_prio(p->prio) && p->prio < rq->curr->prio)", ext)
        self.assertIn("RT wakeup preempt", ext)
        # 5049 只恢复 ext 内 RT 唤醒抢占，不改变 RT 任务的 sched_class。
        self.assertIn("if (hb_task_should_scx(policy) && prio > 10)", self.iic)
        self.assertNotIn("prio >= MAX_RT_PRIO && hb_task_should_scx", self.iic)
        self.assertIn("resched_curr(rq);", ext)

    def test_rt_enqueue_local_bypasses_bpf_dsq(self):
        ext = read("patch/sched_ext/core/ext.c")
        # 5050: ext 内 RT 任务直接按 rtprio 进 local DSQ，并立即抢占 CFS/低优 RT；
        # 仍保留 ext sched_class（不是 5046 全 RT 豁免）。
        self.assertIn("hmbird_rt_enqueue_local(rq, p);", ext)
        self.assertIn("if (rt_prio(p->prio)) {", ext)
        self.assertIn("p->scx.slice = 4000000ULL;", ext)
        self.assertIn("rq->curr->scx.slice = 0;", ext)
        self.assertIn("scx_rt_preempt_log(p, rq);", ext)
        self.assertNotIn('pr_info_once("sched_ext: RT wakeup preempt', ext)
        self.assertIn("if (hb_task_should_scx(policy) && prio > 10)", self.iic)
        self.assertNotIn("prio >= MAX_RT_PRIO && hb_task_should_scx", self.iic)

    def test_rt_local_dsq_keeps_priority_order(self):
        ext = read("patch/sched_ext/core/ext.c")
        seg = ext[ext.index("static void hmbird_rt_enqueue_local"):]
        seg = seg[:seg.index("static void do_enqueue_task")]
        # 插入点必须无条件按 prio 排序；put_prev 重入队不能走绝对队尾捷径，
        # 否则 balance_one 已放入 local DSQ 的 CFS/低优任务会排在 RT 前面。
        before_add = seg[:seg.index("list_add_tail(&p->scx.dsq_list.node, pos);")]
        self.assertIn("if (t->prio > p->prio)", before_add)
        self.assertNotIn("pos = &dsq->list;", before_add)
        self.assertNotIn("p == rq->curr", before_add)

        # 按源码中的比较式模拟 local DSQ 插入顺序：RT(96) 应排在 CFS(110)
        # 和低优 RT(98) 之前；同 prio 的 RT(96) 应排在已排队 96 之后。
        def insert(queue, name, prio):
            pos = len(queue)
            for i, (_, tprio) in enumerate(queue):
                if tprio > prio:
                    pos = i
                    break
            queue.insert(pos, (name, prio))
            return queue

        q = []
        insert(q, "UnityMain-cfs", 110)
        insert(q, "AudioOut_D-rt98", 98)
        insert(q, "FastMixer-rt96", 96)       # put_prev/slice 到期重入队
        self.assertEqual([n for n, _ in q],
                         ["FastMixer-rt96", "AudioOut_D-rt98", "UnityMain-cfs"])
        q = [("FastMixerA-rt96", 96), ("AudioOut_D-rt98", 98)]
        insert(q, "HALwriter-rt96", 96)       # 同 prio 保持 FIFO
        self.assertEqual([n for n, _ in q],
                         ["FastMixerA-rt96", "HALwriter-rt96", "AudioOut_D-rt98"])

    def test_sha_manifests_cover_changed_sources(self):
        for root in ("patch/sched_ext", "patch/walt612"):
            manifest = read(root + "/SHA256SUMS")
            for rel in ("module/hmbird_II/hmbird_II_sysctl.c",
                        "module/hmbird_II/hmbird_II_bpf.h",
                        "module/hmbird_II/hmbird_II.h",
                        "module/hmbird_kfunc.c"):
                if root == "patch/sched_ext":
                    self.assertIn(rel, manifest)
            if root == "patch/walt612":
                self.assertIn("walt/sched_avg.c", manifest)


if __name__ == "__main__":
    unittest.main()
