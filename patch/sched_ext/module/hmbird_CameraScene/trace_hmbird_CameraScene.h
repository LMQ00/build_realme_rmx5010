/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Copyright (C) 2024 Oplus. All rights reserved.
 */
#undef TRACE_SYSTEM
#define TRACE_SYSTEM hmbird_CameraScene

#if !defined(_TRACE_HMBIRD_CAMERASCENE_H) || defined(TRACE_HEADER_MULTI_READ)
#define _TRACE_HMBIRD_CAMERASCENE_H

#include <linux/sched.h>
#include <linux/types.h>
#include <linux/tracepoint.h>

DECLARE_EVENT_CLASS(hmbird_camerascene_val,

	TP_PROTO(unsigned int val),

	TP_ARGS(val),

	TP_STRUCT__entry(
	__field(unsigned int, val)),

	TP_fast_assign(
	__entry->val = val;),

TP_printk("val=%u",
__entry->val)
);

DEFINE_EVENT(hmbird_camerascene_val, hmbird_crit_bias_update,
	TP_PROTO(unsigned int crit_bias),
	TP_ARGS(crit_bias));

DEFINE_EVENT(hmbird_camerascene_val, hmbird_synergy_update,
	TP_PROTO(unsigned int synergy),
	TP_ARGS(synergy));

DEFINE_EVENT(hmbird_camerascene_val, hmbird_eas_bias_update,
	TP_PROTO(unsigned int eas_bias),
	TP_ARGS(eas_bias));

DEFINE_EVENT(hmbird_camerascene_val, hmbird_core_ctrl_update,
	TP_PROTO(unsigned int core_ctrl),
	TP_ARGS(core_ctrl));

DEFINE_EVENT(hmbird_camerascene_val, hmbird_crit_ordi_ratio_update,
	TP_PROTO(unsigned int crit_ordi_ratio),
	TP_ARGS(crit_ordi_ratio));

/* 17.0 libhmbirdm 的 tp_btf 程序：camera sub scene 变化与 cam task effect。
 * 前者由 /proc/sys/hmbird_Camera/camera_sub_scene 的写入触发；后者当前
 * 没有内核调用点，只提供 tracepoint 让 tp_btf 能 attach。
 */
TRACE_EVENT(hmbird_update_camera_sub_scene,

	TP_PROTO(u64 sub_scene_bit),

	TP_ARGS(sub_scene_bit),

	TP_STRUCT__entry(
		__field(u64, sub_scene_bit)),

	TP_fast_assign(
		__entry->sub_scene_bit = sub_scene_bit;),

	TP_printk("sub_scene_bit=0x%llx", __entry->sub_scene_bit)
);

TRACE_EVENT(hmbird_config_cam_task_effect,

	TP_PROTO(struct task_struct *p, unsigned int effect),

	TP_ARGS(p, effect),

	TP_STRUCT__entry(
		__field(pid_t, pid)
		__field(unsigned int, effect)),

	TP_fast_assign(
		__entry->pid = p ? p->pid : 0;
		__entry->effect = effect;),

	TP_printk("pid=%d effect=%u", __entry->pid, __entry->effect)
);

#endif /*_TRACE_HMBIRD_CAMERASCENE_H */

#undef TRACE_INCLUDE_PATH
#define TRACE_INCLUDE_PATH hmbird_CameraScene

#undef TRACE_INCLUDE_FILE
#define TRACE_INCLUDE_FILE trace_hmbird_CameraScene
/* This part must be outside protection */
#include <trace/define_trace.h>
