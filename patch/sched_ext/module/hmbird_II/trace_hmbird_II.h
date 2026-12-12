/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Copyright (C) 2024 Oplus. All rights reserved.
 */
#undef TRACE_SYSTEM
#define TRACE_SYSTEM hmbird_II

#if !defined(_TRACE_HMBIRD_II_H) || defined(TRACE_HEADER_MULTI_READ)
#define _TRACE_HMBIRD_II_H

#include <linux/sched.h>
#include <linux/types.h>
#include <linux/tracepoint.h>

DECLARE_EVENT_CLASS(hmbird_cfg_val,

	TP_PROTO(unsigned int val),

	TP_ARGS(val),

	TP_STRUCT__entry(
		__field(unsigned int, val)),

	TP_fast_assign(
		__entry->val = val;),

	TP_printk("val=%u",
		__entry->val)
);

DEFINE_EVENT(hmbird_cfg_val, hmbird_debug_update,
	TP_PROTO(unsigned int hmbird_debug),
	TP_ARGS(hmbird_debug));

DEFINE_EVENT(hmbird_cfg_val, hmbird_frame_update,
	TP_PROTO(unsigned int frame),
	TP_ARGS(frame));

/* 16.0 v2 插件用 tp_btf/hmbird_feature_update 和
 * tp_btf/hmbird_busy_pct_update 把 sysctl 写到 BPF 全局；6.6 回移版原先
 * 没有这两个 tracepoint，libbpf 报 "failed to find kernel BTF type ID"。
 */
DEFINE_EVENT(hmbird_cfg_val, hmbird_feature_update,
	TP_PROTO(unsigned int feature),
	TP_ARGS(feature));

DEFINE_EVENT(hmbird_cfg_val, hmbird_busy_pct_update,
	TP_PROTO(unsigned int busy_pct),
	TP_ARGS(busy_pct));

/* 17.0 libhmbirdm 的 tp_btf 程序名：hmbird_uclamp_ctrl_update /
 * hmbird_feature_params_update。缺了这两个 tracepoint，17.0 的
 * hmbird_II skeleton 在 attach 阶段会报 failed to find kernel BTF type ID。
 */
DEFINE_EVENT(hmbird_cfg_val, hmbird_uclamp_ctrl_update,
	TP_PROTO(unsigned int enable),
	TP_ARGS(enable));

DECLARE_EVENT_CLASS(hmbird_feature_param,

	TP_PROTO(unsigned int index, unsigned int value),

	TP_ARGS(index, value),

	TP_STRUCT__entry(
		__field(unsigned int, index)
		__field(unsigned int, value)),

	TP_fast_assign(
		__entry->index = index;
		__entry->value = value;),

	TP_printk("index=%u value=%u",
		__entry->index, __entry->value)
);

DEFINE_EVENT(hmbird_feature_param, hmbird_feature_params_update,
	TP_PROTO(unsigned int index, unsigned int value),
	TP_ARGS(index, value));

/* 17.0 内嵌源码的原型（必须逐字对上，否则 verifier 按 tracepoint BTF
 * 检查 kfunc 参数时会 -22）：
 *   int BPF_PROG(btf_hmbird_dispatch_enqueue_locked,
 *                struct scx_dispatch_q *dsq, struct task_struct *p)
 *   int BPF_PROG(btf_hmbird_task_can_run_on_rq,
 *                struct task_struct *p, struct rq *rq)
 * 两个事件当前都没有内核调用点，只用于生成 btf_trace_* 让 tp_btf attach。
 */
struct scx_dispatch_q;
struct rq;

TRACE_EVENT(hmbird_dispatch_enqueue_locked,

	TP_PROTO(struct scx_dispatch_q *dsq, struct task_struct *p),

	TP_ARGS(dsq, p),

	TP_STRUCT__entry(
		__field(unsigned long, dsq)
		__field(pid_t, pid)),

	TP_fast_assign(
		__entry->dsq = (unsigned long)dsq;
		__entry->pid = p ? p->pid : 0;),

	TP_printk("dsq=%lx pid=%d", __entry->dsq, __entry->pid)
);

TRACE_EVENT(hmbird_task_can_run_on_rq,

	TP_PROTO(struct task_struct *p, struct rq *rq),

	TP_ARGS(p, rq),

	TP_STRUCT__entry(
		__field(pid_t, pid)
		__field(unsigned long, rq)),

	TP_fast_assign(
		__entry->pid = p ? p->pid : 0;
		__entry->rq = (unsigned long)rq;),

	TP_printk("pid=%d rq=%lx", __entry->pid, __entry->rq)
);

/* 16.0 v2 与 17.0 的内嵌源码都是
 *   int BPF_PROG(btf_hb_sched_switch, u32 sched_mode,
 *                struct task_struct *prev, struct task_struct *next)
 * 6.6 原实现多了 prev_state 且首参是 bool，按插件原型收敛成 3 参；
 * 插件只读第 3 个参数 next，sched_mode 只做类型占位。
 */
TRACE_EVENT(hb_sched_switch,

	TP_PROTO(u32 sched_mode, struct task_struct *prev,
		 struct task_struct *next),

	TP_ARGS(sched_mode, prev, next),

	TP_STRUCT__entry(
		__field(u32, sched_mode)
		__field(pid_t, prev_pid)
		__field(pid_t, next_pid)),

	TP_fast_assign(
		__entry->sched_mode = sched_mode;
		__entry->prev_pid = prev->pid;
		__entry->next_pid = next->pid;),

	TP_printk("mode=%u prev=%d next=%d",
		__entry->sched_mode, __entry->prev_pid,
		__entry->next_pid)
);

TRACE_EVENT(hmbird_cfg_coefficient,

	TP_PROTO(int cluster_id, unsigned long coefficient),

	TP_ARGS(cluster_id, coefficient),

	TP_STRUCT__entry(
		__field(int, cluster_id)
		__field(unsigned long, coefficient)),

	TP_fast_assign(
		__entry->cluster_id = cluster_id;
		__entry->coefficient = coefficient;),

	TP_printk("cfg_coefficient:cluster=%d, coefficient=%lu",
		__entry->cluster_id, __entry->coefficient)
);

TRACE_EVENT(hmbird_cfg_perf_high_ratio,

	TP_PROTO(int cluster_id, unsigned long perf_high_ratio),

	TP_ARGS(cluster_id, perf_high_ratio),

	TP_STRUCT__entry(
		__field(int, cluster_id)
		__field(unsigned long, perf_high_ratio)),

	TP_fast_assign(
		__entry->cluster_id = cluster_id;
		__entry->perf_high_ratio = perf_high_ratio;),

	TP_printk("cfg_perf_high_ratio:cluster=%d, perf_high_ratio=%lu",
		__entry->cluster_id, __entry->perf_high_ratio)
);

TRACE_EVENT(hmbird_cfg_freq_policy,

	TP_PROTO(int cluster_id, unsigned long freq_policy),

	TP_ARGS(cluster_id, freq_policy),

	TP_STRUCT__entry(
		__field(int, cluster_id)
		__field(unsigned long, freq_policy)),

	TP_fast_assign(
		__entry->cluster_id = cluster_id;
		__entry->freq_policy = freq_policy;),

	TP_printk("cfg_freq_policy:cluster=%d, freq_policy=%lu",
		__entry->cluster_id, __entry->freq_policy)
);

#endif /*_TRACE_HMBIRD_II_H */

#undef TRACE_INCLUDE_PATH
#define TRACE_INCLUDE_PATH ./hmbird_II

#undef TRACE_INCLUDE_FILE
#define TRACE_INCLUDE_FILE trace_hmbird_II
/* This part must be outside protection */
#include <trace/define_trace.h>
