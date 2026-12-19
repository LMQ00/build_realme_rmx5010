/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * Compatibility bridge for vendor modules written against the old in-tree
 * hmbird (RMX5010 stock has CONFIG_HMBIRD_SCHED=y, our tree uses hmbird_II).
 */
#ifndef _HMBIRD_II_LEGACY_H_
#define _HMBIRD_II_LEGACY_H_

#include <linux/compiler.h>
#include <linux/sched.h>
#include <linux/stddef.h>
#include <linux/types.h>

#define HMBIRD_LEGACY_OPS_IDX		14
#define HMBIRD_LEGACY_RQ_IDX		15
#define HMBIRD_LEGACY_ENTITY_SIZE	0x120
#define HMBIRD_LEGACY_RQ_SIZE		0x100

/*
 * Prefix of stock struct hmbird_entity (kernel/sched/hmbird.h). Only the
 * fields read/written by oplus_bsp_game_opt.ko and sched_assist are named;
 * padding preserves the exact offsets expected by the stock vendor modules.
 */
struct hmbird_legacy_entity {
	u8			pad0[0xb0];
	unsigned long		sched_prop;		/* 0xb0 */
	unsigned long		top_task_prop;		/* 0xb8 */
	u8			pad1[0x10c - 0xc0];
	s32			critical_affinity_cpu;	/* 0x10c */
	int			dsq_sync_ux;		/* 0x110 */
	int			tick_hit_count;		/* 0x114 */
	unsigned long		start_jiffies;		/* 0x118 */
};

_Static_assert(offsetof(struct hmbird_legacy_entity, sched_prop) == 0xb0,
	       "hmbird_entity.sched_prop offset changed");
_Static_assert(offsetof(struct hmbird_legacy_entity, top_task_prop) == 0xb8,
	       "hmbird_entity.top_task_prop offset changed");
_Static_assert(offsetof(struct hmbird_legacy_entity, critical_affinity_cpu) == 0x10c,
	       "hmbird_entity.critical_affinity_cpu offset changed");
_Static_assert(offsetof(struct hmbird_legacy_entity, dsq_sync_ux) == 0x110,
	       "hmbird_entity.dsq_sync_ux offset changed");
_Static_assert(sizeof(struct hmbird_legacy_entity) == HMBIRD_LEGACY_ENTITY_SIZE,
	       "hmbird_entity size changed");

/*
 * Prefix of stock struct hmbird_rq (per-CPU rq->android_oem_data1[15]).
 * game_opt reads/writes pipeline/exclusive/period_disallow/nonperiod_disallow
 * at +0xe0..+0xe3; the rest is zeroed private storage.
 */
struct hmbird_legacy_rq {
	u8			pad0[0xe0];
	bool			pipeline;
	bool			exclusive;
	bool			period_disallow;
	bool			nonperiod_disallow;
	u8			pad1[0x100 - 0xe4];
};

_Static_assert(offsetof(struct hmbird_legacy_rq, pipeline) == 0xe0,
	       "hmbird_rq.pipeline offset changed");
_Static_assert(offsetof(struct hmbird_legacy_rq, nonperiod_disallow) == 0xe3,
	       "hmbird_rq.nonperiod_disallow offset changed");
_Static_assert(sizeof(struct hmbird_legacy_rq) == HMBIRD_LEGACY_RQ_SIZE,
	       "hmbird_rq size changed");

static inline struct hmbird_legacy_entity *
hmbird_legacy_entity(struct task_struct *p)
{
	struct hmbird_legacy_entity *entity;

	if (!p)
		return NULL;

	entity = (struct hmbird_legacy_entity *)(unsigned long)
		READ_ONCE(p->android_oem_data1[1]);
	if ((unsigned long)entity >= (unsigned long)-4095)
		return NULL;

	return entity;
}

void hmbird_II_legacy_bridge_init(void);
void hmbird_legacy_task_fork(struct task_struct *tsk);
void hmbird_legacy_task_free_hook(void *unused, struct task_struct *p);

#endif /* _HMBIRD_II_LEGACY_H_ */
