// SPDX-License-Identifier: GPL-2.0-only
/*
 * Compatibility bridge for vendor modules expecting the old in-tree hmbird
 * (rq->android_oem_data1[14]/[15] and task->android_oem_data1[1]).
 */
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/sched.h>
#include <linux/sched/signal.h>
#include <linux/slab.h>
#include <linux/percpu.h>
#include <linux/rcupdate.h>
#include <linux/spinlock.h>
#include <linux/stddef.h>
#include <kernel/sched/sched.h>
#include <trace/hooks/sched.h>
#include "hmbird_II.h"
#include "hmbird_II_freqgov.h"
#include "hmbird_II_legacy.h"

extern atomic_t __hb_ops_enabled;
extern struct heavy_boost_params heavy_boost_param;

/*
 * Stock struct hmbird_ops (kernel/sched/hmbird.h). sched_assist only calls
 * ops[0] (scx_enable) via KCFI hash 0x7f318e9b; game_opt also calls the
 * boost getters at +0x28/+0x30/+0x38 when its scx governor code runs.
 */
struct hmbird_legacy_ops {
	bool (*scx_enable)(void);
	bool (*check_non_task)(void);
	void (*do_sched_yield_before)(long *skip);
	void (*window_rollover_run_once)(struct rq *rq);
	void (*hmbird_get_md_info)(unsigned long *vaddr, unsigned long *size);
	int (*hmbird_get_boost_enable)(void);
	unsigned int (*hmbird_get_boost_bottom_freq)(void);
	int (*hmbird_get_boost_weight)(void);
};

_Static_assert(offsetof(struct hmbird_legacy_ops, scx_enable) == 0x00,
	       "hmbird_ops.scx_enable offset changed");
_Static_assert(offsetof(struct hmbird_legacy_ops, hmbird_get_boost_enable) == 0x28,
	       "hmbird_ops.hmbird_get_boost_enable offset changed");
_Static_assert(offsetof(struct hmbird_legacy_ops, hmbird_get_boost_bottom_freq) == 0x30,
	       "hmbird_ops.hmbird_get_boost_bottom_freq offset changed");
_Static_assert(offsetof(struct hmbird_legacy_ops, hmbird_get_boost_weight) == 0x38,
	       "hmbird_ops.hmbird_get_boost_weight offset changed");
_Static_assert(sizeof(struct hmbird_legacy_ops) == 0x40,
	       "hmbird_ops size changed");

/*
 * Vendor modules address these OEM slots by hard-coded offset. Lock the
 * layout so a struct rq/task_struct change breaks the build before flashing.
 */
_Static_assert(offsetof(struct rq, android_oem_data1) == 0xe60,
	       "rq.android_oem_data1 base offset changed");
_Static_assert(offsetof(struct rq, android_oem_data1) +
	       HMBIRD_LEGACY_OPS_IDX * sizeof(u64) == 0xed0,
	       "rq.android_oem_data1[14] offset changed");
_Static_assert(offsetof(struct rq, android_oem_data1) +
	       HMBIRD_LEGACY_RQ_IDX * sizeof(u64) == 0xed8,
	       "rq.android_oem_data1[15] offset changed");
_Static_assert(offsetof(struct task_struct, android_oem_data1) == 0xdc0,
	       "task_struct.android_oem_data1 offset changed");
_Static_assert(offsetof(struct task_struct, android_oem_data1) +
	       sizeof(u64) == 0xdc8,
	       "task_struct.android_oem_data1[1] offset changed");

/*
 * Prototypes must match stock struct hmbird_ops exactly: the vendor modules
 * check the preceding KCFI type word:
 *   bool(void)          -> 0x7f318e9b
 *   int(void)           -> 0x36b1c5a6
 *   unsigned int(void)  -> 0x837de525
 */
noinline bool hmbird_II_legacy_scx_enable(void)
{
	return atomic_read(&__hb_ops_enabled) != 0;
}

noinline bool hmbird_II_legacy_check_non_task(void)
{
	return false;
}

noinline void hmbird_II_legacy_sched_yield_before(long *skip)
{
	(void)skip;
}

noinline void hmbird_II_legacy_window_rollover(struct rq *rq)
{
	(void)rq;
}

noinline void hmbird_II_legacy_get_md_info(unsigned long *vaddr, unsigned long *size)
{
	if (vaddr)
		*vaddr = 0;
	if (size)
		*size = 0;
}

noinline int hmbird_II_legacy_boost_enable(void)
{
	return 0;
}

noinline unsigned int hmbird_II_legacy_boost_bottom_freq(void)
{
	return READ_ONCE(heavy_boost_param.bottom_perf);
}

noinline int hmbird_II_legacy_boost_weight(void)
{
	return READ_ONCE(heavy_boost_param.boost_weight);
}

const struct hmbird_legacy_ops hmbird_II_legacy_ops = {
	.scx_enable = hmbird_II_legacy_scx_enable,
	.check_non_task = hmbird_II_legacy_check_non_task,
	.do_sched_yield_before = hmbird_II_legacy_sched_yield_before,
	.window_rollover_run_once = hmbird_II_legacy_window_rollover,
	.hmbird_get_md_info = hmbird_II_legacy_get_md_info,
	.hmbird_get_boost_enable = hmbird_II_legacy_boost_enable,
	.hmbird_get_boost_bottom_freq = hmbird_II_legacy_boost_bottom_freq,
	.hmbird_get_boost_weight = hmbird_II_legacy_boost_weight,
};

static DEFINE_PER_CPU(struct hmbird_legacy_rq, hmbird_II_legacy_rq);
static atomic_t hmbird_legacy_entity_failures = ATOMIC_INIT(0);

static bool hmbird_legacy_entity_install(struct task_struct *p, gfp_t gfp)
{
	struct hmbird_legacy_entity *entity;

	if (!p)
		return true;
	if (READ_ONCE(p->android_oem_data1[1]))
		return true;

	entity = kzalloc(sizeof(*entity), gfp);
	if (!entity) {
		if (atomic_inc_return(&hmbird_legacy_entity_failures) == 1)
			pr_err("hmbird_II: legacy task entity allocation failed for %s/%d (gfp=%x)\n",
			       p->comm, p->pid, gfp);
		return false;
	}
	entity->critical_affinity_cpu = -1;
	WRITE_ONCE(p->android_oem_data1[1], (u64)entity);
	return true;
}

void hmbird_legacy_task_fork(struct task_struct *tsk)
{
	/*
	 * dup_task_struct() already cleared android_oem_data1 before the hook,
	 * so the child never shares the parent's compatibility entity.
	 */
	if (!tsk)
		return;
	hmbird_legacy_entity_install(tsk, GFP_KERNEL);
}

void hmbird_legacy_task_free_hook(void *unused, struct task_struct *p)
{
	struct hmbird_legacy_entity *entity;

	(void)unused;
	if (!p)
		return;

	entity = (struct hmbird_legacy_entity *)(unsigned long)
		READ_ONCE(p->android_oem_data1[1]);
	if (!entity)
		return;

	WRITE_ONCE(p->android_oem_data1[1], 0);
	kfree(entity);
}

void hmbird_II_legacy_bridge_init(void)
{
	struct task_struct *p, *t;
	struct rq *rq;
	bool complete = true;
	int cpu;
	int installed = 0;

	rcu_read_lock();
	for_each_process_thread(p, t) {
		if (t->flags & PF_EXITING)
			continue;
		if (hmbird_legacy_entity_install(t, GFP_ATOMIC))
			installed++;
		else
			complete = false;
	}
	rcu_read_unlock();

	for_each_possible_cpu(cpu) {
		struct task_struct *idle = cpu_rq(cpu)->idle;

		if (idle) {
			if (hmbird_legacy_entity_install(idle, GFP_ATOMIC))
				installed++;
			else
				complete = false;
		}
	}
	if (hmbird_legacy_entity_install(&init_task, GFP_ATOMIC))
		installed++;
	else
		complete = false;

	for_each_possible_cpu(cpu) {
		rq = cpu_rq(cpu);
		WRITE_ONCE(rq->android_oem_data1[HMBIRD_LEGACY_OPS_IDX],
			   (u64)&hmbird_II_legacy_ops);
		if (complete)
			WRITE_ONCE(rq->android_oem_data1[HMBIRD_LEGACY_RQ_IDX],
				   (u64)&per_cpu(hmbird_II_legacy_rq, cpu));
	}

	if (complete)
		pr_info("hmbird_II: legacy bridge installed (rq[14]=ops facade, rq[15]=compat, task entities seeded=%d)\n",
			installed);
	else
		pr_err("hmbird_II: legacy bridge partial (rq[14]=ops facade, rq[15] left 0, task entities seeded=%d, failures=%d)\n",
		       installed, atomic_read(&hmbird_legacy_entity_failures));
}
