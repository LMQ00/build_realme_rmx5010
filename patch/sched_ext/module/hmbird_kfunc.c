#include <linux/bpf.h>
#include <linux/btf.h>
#include <linux/btf_ids.h>
#include <linux/cpumask.h>
#include <linux/cpufreq.h>
#include <uapi/linux/bpf.h>
#include <linux/slab.h>
#include <linux/err.h>
#include <linux/mmu_context.h>
#include <kernel/sched/sched.h>
#include <linux/kprobes.h>
#include <linux/string.h>
#include "hmbird_CameraScene/hmbird_CameraScene.h"
#include "hmbird_II/hmbird_II_export.h"
#include "hmbird_II/hmbird_II.h"
#include "hmbird_II/hmbird_II_freqgov.h"
#include "hmbird_II/hmbird_II_legacy.h"
#include "hmbird_kfunc.h"
#include "hmbird_common.h"
#include "hmbird_dfx.h"
#include "hmbird_minidump.h"

extern unsigned int hmbird_bpf_log_level;
#ifdef CONFIG_OPLUS_SYSTEM_KERNEL_MTK
extern int (*addr_get_vip_task_prio)(struct task_struct *p);
#endif
struct scx_dispatch_q *(*addr_find_user_dsq)(u64 dsq_id);
LOOKUP_KERNEL_SYMBOL(find_user_dsq);

static int hmbird_II_lookup_symbols(void)
{
	return lookup_find_user_dsq();
}

/*
 * 6.6 vendor sched_assist keeps its per-task UX state in
 * task->android_oem_data1[0] (base 0xdc0); the two 32-bit UX words are at
 * +0x78/+0x7c. These offsets are the ones oplus_bsp_sched_assist.ko uses and
 * match what the stock 17.0 BPF scheduler reads through hb_bpf_is_ux() /
 * hb_bpf_get_ux_state(). Keep them explicit so a task_struct layout change
 * breaks the build instead of silently turning UX boost off.
 */
struct hb_sched_assist_task_state {
	u8	pad0[0x78];
	u32	ux_state;		/* +0x78 */
	u32	ux_state_hi;		/* +0x7c */
};

_Static_assert(offsetof(struct hb_sched_assist_task_state, ux_state) == 0x78,
	       "sched_assist ux_state offset changed");
_Static_assert(offsetof(struct hb_sched_assist_task_state, ux_state_hi) == 0x7c,
	       "sched_assist ux_state_hi offset changed");
_Static_assert(offsetof(struct task_struct, android_oem_data1) == 0xdc0,
	       "task_struct.android_oem_data1 offset changed");

#define HB_UX_STATE_LOW_MASK		0x7c0fUL
#define HB_UX_STATE_HI_MASK		0x17c0fUL
#define HB_UX_STATE_TYPE_MASK		0xff000000UL
#define HB_UX_STATE_TYPE_FLAG		0x20000UL

static struct hb_sched_assist_task_state *
hb_sched_assist_state(struct task_struct *p)
{
	struct hb_sched_assist_task_state *state;

	if (!p)
		return NULL;

	state = (struct hb_sched_assist_task_state *)(unsigned long)
		READ_ONCE(p->android_oem_data1[0]);
	if (!state || (unsigned long)state >= (unsigned long)-0x1000UL)
		return NULL;

	return state;
}

/* Keep the audio/BT userspace threads out of the scx scheduling latency. */
static bool hb_is_audio_bt_task(struct task_struct *p)
{
	static const char * const prefixes[] = {
		"audio", "gameaudio", "fastmixer", "soundpool",
		"bt_", "btif", "bta_", "btaudio", "a2dp", "lhdc", "ldac",
		"bluetooth", "oplus_a2dp", "oplus_bt", "oplus_audio",
	};
	int i;

	if (!p || p->prio < MAX_RT_PRIO || p->prio >= MAX_PRIO)
		return false;

	for (i = 0; i < ARRAY_SIZE(prefixes); i++) {
		if (strncasecmp(p->comm, prefixes[i], strlen(prefixes[i])) == 0)
			return true;
	}

	return false;
}

__bpf_kfunc_start_defs();

__bpf_kfunc unsigned int hb_bpf_hmbird_bpf_log_level(void)
{
	return hmbird_bpf_log_level;
}

/*
 * 6.6 backport: the OPLUS locking-protection module is not part of the
 * sched_ext backport, so report "not in lock" and skip the systrace mirror.
 */
__bpf_kfunc bool hb_bpf_task_inlock(struct task_struct *p)
{
	return false;
}

__bpf_kfunc void hb_bpf_locking_state_systrace_c(unsigned int cpu, struct task_struct *p)
{
}

__bpf_kfunc u32 hb_bpf_get_tl_from_perf(unsigned int cpu, u32 perf)
{

	return get_tl_from_perf(cpu, perf);
}

/*
 * Read the vendor sched_assist UX state. 17.0 hmbird_II prioritises UX tasks
 * (and checks latency aware in select_cpu/tick) from these same bits; leaving
 * them at zero made every UX/audio-marked thread look like a plain CFS task
 * when the BPF scheduler took over.
 */
__bpf_kfunc bool hb_bpf_is_ux(struct task_struct *p)
{
	struct hb_sched_assist_task_state *state;
	u32 s0, s1, v;

	if (!p || p->prio < MAX_RT_PRIO || p->prio >= MAX_PRIO)
		return false;

	state = hb_sched_assist_state(p);
	if (!state)
		return false;

	s0 = READ_ONCE(state->ux_state);
	s1 = READ_ONCE(state->ux_state_hi);
	v = s0 | ((s1 & HB_UX_STATE_HI_MASK) ? s1 : 0);
	return (v & HB_UX_STATE_LOW_MASK) != 0;
}

__bpf_kfunc int hb_bpf_get_ux_state(struct task_struct *p)
{
	struct hb_sched_assist_task_state *state;
	u32 s0, s1, sel, ret;

	state = hb_sched_assist_state(p);
	if (!state)
		return 0;

	s0 = READ_ONCE(state->ux_state);
	s1 = READ_ONCE(state->ux_state_hi);
	sel = s0 & HB_UX_STATE_HI_MASK;
	if (s1 & HB_UX_STATE_HI_MASK)
		sel = (s0 & HB_UX_STATE_HI_MASK) |
		      (s1 & HB_UX_STATE_LOW_MASK) | HB_UX_STATE_TYPE_FLAG;
	ret = (s0 & HB_UX_STATE_TYPE_MASK) | sel;
	if (!(sel & HB_UX_STATE_LOW_MASK))
		return 0;

	return (int)ret;
}

__bpf_kfunc bool hb_bpf_is_vip_mvp(struct task_struct *p)
{
#ifdef CONFIG_OPLUS_SYSTEM_KERNEL_MTK
	if (addr_get_vip_task_prio && addr_get_vip_task_prio(p) != -1)
		return true;
#endif
	return false;
}

__bpf_kfunc int hb_bpf_tracing_mark_write(const char *buf)
{
	hb_tracing_mark_write(buf);
	return 0;
}

__bpf_kfunc unsigned int hb_bpf_cfg_hmbird_debug(void)
{
	return hmbird_debug;
}

static inline bool ops_cpu_valid(int cpu)
{
	return (cpu >= 0 && cpu < nr_cpu_ids && cpu_possible(cpu));
}

__bpf_kfunc void hb_bpf_cpuperf_set(int cpu, u32 perf, unsigned int flags)
{
	struct rq *rq;
	if (!ops_cpu_valid(cpu)) {
		HMBIRD_ERR("Invalid cpu[%d] from scx_bpf_update_freq", cpu);
		return;
	}

	rq = cpu_rq(cpu);
	rq->scx.cpuperf_target = perf;

	rcu_read_lock_sched_notrace();
	cpufreq_update_util(rq, flags);
	rcu_read_unlock_sched_notrace();
}

__bpf_kfunc int hb_bpf_task_sched_class(struct task_struct *p)
{
	if (addr_ext_sched_class && p->sched_class == addr_ext_sched_class)
		return TASK_EXT_CLASS;
	else if (addr_stop_sched_class && p->sched_class == addr_stop_sched_class)
		return TASK_STOP_CLASS;
	else if (addr_dl_sched_class && p->sched_class == addr_dl_sched_class)
		return TASK_DL_CLASS;
	else if (addr_rt_sched_class && p->sched_class == addr_rt_sched_class)
		return TASK_RT_CLASS;
	else if (addr_fair_sched_class && p->sched_class == addr_fair_sched_class)
		return TASK_FAIR_CLASS;
	else if (is_idle_task(p))
		return TASK_IDLE_CLASS;
	else
		return TASK_UNKNOWN_CLASS;
}

__bpf_kfunc int hb_bpf_scx_enabled(void)
{
	return atomic_read(&__hb_ops_enabled);
}

__bpf_kfunc __nocfi struct scx_dispatch_q *hb_bpf_find_user_dsq(u64 dsq_id)
{
	return addr_find_user_dsq(dsq_id);
}

__bpf_kfunc struct task_struct *hb_bpf_dsq_next_task(struct scx_dispatch_q *dsq, struct task_struct *cur)
{
	struct scx_dsq_list_node *dsq_lnode;
	struct list_head *list_node;

	lockdep_assert_held(&dsq->lock);

	if (cur) {
		if (unlikely(cur->scx.dsq != dsq)) {
			HMBIRD_ERR("task[%s][%d] doesn't belong to dsq=0x%llx\n", cur->comm, cur->pid, dsq->id);
			return NULL;
		}
		list_node = &cur->scx.dsq_list.node;
	} else {
		list_node = &dsq->list;
	}

	list_node = list_node->next;

	if (list_node == &dsq->list)
		return NULL;

	dsq_lnode = container_of(list_node, struct scx_dsq_list_node, node);

	return container_of(dsq_lnode, struct task_struct, scx.dsq_list);
}

__bpf_kfunc struct task_struct *hb_bpf_dsq_first_task(struct scx_dispatch_q *dsq)
{
	return hb_bpf_dsq_next_task(dsq, NULL);
}


__bpf_kfunc int hb_bpf_topology_cluster_id(unsigned int cpu)
{
	if (likely(cpu >= 0 && cpu < MAX_NR_CPUS))
		return topology_cluster_id(cpu);
	return -1;
}

__bpf_kfunc void hb_bpf_set_prefer_cpu(struct task_struct *p, unsigned long cpus)
{
	hmbird_sched_prop_set_prefer_cpu(p, cpus, 1);
}

__bpf_kfunc void hb_bpf_set_prefer_preempt(struct task_struct *p)
{
	hmbird_sched_prop_set_prefer_preempt(p, 1);
}

__bpf_kfunc void hb_bpf_set_prefer_idle(struct task_struct *p)
{
	hmbird_sched_prop_set_prefer_idle(p, 1);
}

__bpf_kfunc u64 hb_bpf_task_sched_prop(struct task_struct *p)
{
	struct scx_entity *scx = get_oplus_ext_entity(p);
	struct hmbird_legacy_entity *legacy;
	u64 prop;
	s32 cpu;
	bool critical = false;

	if (unlikely(!scx))
		return 0;

	prop = READ_ONCE(scx->sched_prop);
	legacy = hmbird_legacy_entity(p);

	/*
	 * oplus_bsp_game_opt.ko's es4g critical-thread path marks threads in
	 * the old hmbird_entity (top_task_prop low byte + critical_affinity_cpu).
	 * Translate them into hmbird_II sched_prop so they get priority and
	 * placement on the BPF scheduler instead of being ignored. The 17.0 BPF
	 * programs gate sched_prop on SCENE_II (bit61), so set it too.
	 */
	if (likely(legacy)) {
		if (READ_ONCE(legacy->top_task_prop) & 0xffUL)
			critical = true;
		cpu = READ_ONCE(legacy->critical_affinity_cpu);
		if (cpu >= 0 && cpu < 8) {
			critical = true;
			prop &= ~HMBIRD_SCHED_PROP_PREFER_CPU_MASK;
			prop |= (((u64)1 << cpu) << HMBIRD_SCHED_PROP_PREFER_CPU_SHIFT) &
				HMBIRD_SCHED_PROP_PREFER_CPU_MASK;
			prop |= HMBIRD_SCHED_PROP_PREFER_CPU_SET;
		}
	}

	/*
	 * Audio production/effect and BT threads are CFS (-16 or 0); when the
	 * BPF scheduler replaces CFS they no longer get CFS nice/RT treatment.
	 * Give them the same preempt/priority class as game critical threads so
	 * the low-latency FAST output and A2DP encoder keep their cadence.
	 */
	if (critical || hb_is_audio_bt_task(p)) {
		prop |= HMBIRD_SCHED_PROP_SCENE_II | HMBIRD_SCHED_PROP_PREFER_PREEMPT;
		if (!(prop & HMBIRD_SCHED_PROP_PREFER_PRI_MASK))
			prop |= HMBIRD_SCHED_PROP_PREFER_PRI1;
	}
	return prop;
}

__bpf_kfunc int hb_bpf_sched_setscheduler(struct task_struct *p, int policy, int sched_priority)
{
	struct sched_param param = { .sched_priority = sched_priority};
	return sched_setscheduler_nocheck(p, policy, &param);
}

__bpf_kfunc int hb_bpf_set_cpus_allowed_ptr(struct task_struct *p, const struct cpumask *new_mask)
{
	return set_cpus_allowed_ptr(p, new_mask);
}

__bpf_kfunc void hb_bpf_register_sched_ext_helper(struct task_struct *p)
{
	sched_ext_helper = p;
}

__bpf_kfunc void hb_bpf_cfg_cpus_get(cpumask_t *cpus_exclusive, cpumask_t *cpus_reserved)
{
	cfg_cpus_get(cpus_exclusive, cpus_reserved);
}

__bpf_kfunc int hb_bpf_cfg_frame_per_sec_get(void)
{
	return cfg_frame_per_sec_get();
}

__bpf_kfunc unsigned long hb_bpf_cfg_coefficient_get(int cluster_id)
{
	return cfg_coefficient_get(cluster_id);
}

__bpf_kfunc unsigned long hb_bpf_cfg_perf_high_ratio_get(int cluster_id)
{
	return cfg_perf_high_ratio_get(cluster_id);
}

__bpf_kfunc unsigned long hb_bpf_cfg_freq_policy_get(int cluster_id)
{
	return cfg_freq_policy_get(cluster_id);
}

/* export cpumask ops */
__bpf_kfunc void hb_bpf_raw_spin_lock_irqsave(raw_spinlock_t *lock, unsigned long *flags)
{
	unsigned long irqflags;
	local_irq_save(irqflags);
	raw_spin_lock(lock);
	*flags = irqflags;
}

__bpf_kfunc void hb_bpf_raw_spin_unlock_irqrestore(raw_spinlock_t *lock, unsigned long flags)
{
	raw_spin_unlock(lock);
	local_irq_restore(flags);
}

__bpf_kfunc void hb_bpf_resched_curr(struct rq *rq)
{
	resched_curr(rq);
}

__bpf_kfunc void hb_bpf_hmbird_II_init_deinit(bool init)
{
	if (init) {
		cpu_rq(0)->scx.flags |= SCX_RQ_BYPASS_HOOK;
		hmbird_enable = HMBIRD_II_SCENE;
	} else {
		hmbird_enable = 0;
		cpu_rq(0)->scx.flags &= ~SCX_RQ_BYPASS_HOOK;
	}
}

__bpf_kfunc void hb_bpf_multimedia_init_deinit(bool init)
{
	if (init) {
		cpu_rq(0)->scx.flags |= SCX_RQ_BYPASS_HOOK;
		hmbird_enable = MULTIMEDIA_SCENE;
	} else {
		hmbird_enable = 0;
		cpu_rq(0)->scx.flags &= ~SCX_RQ_BYPASS_HOOK;
	}
}

__bpf_kfunc unsigned long hb_bpf_check_pipeline_delayed(void)
{
	unsigned long max_delayed;

	if (!boost_enable)
		return 0;

	raw_spin_lock(&pipeline_lock);
	max_delayed = check_pipeline_delayed_locked();
	raw_spin_unlock(&pipeline_lock);
	return max_delayed;
}

__bpf_kfunc void hb_bpf_notify_gpa_exit_hmbird(void)
{
	notify_gpa_exit_hmbird();
}

__bpf_kfunc void hb_bpf_notify_manager_exit(void)
{
	notify_manager_exit();
}

__bpf_kfunc int hb_bpf_exceps_update(int id)
{
	bpf_exceps_update(id, jiffies);
	return 0;
}

__bpf_kfunc int hb_bpf_snap_misc_update(int nr_dsq, int nr_aval_clus)
{
	bpf_snapshot_misc_update(nr_dsq, nr_aval_clus);
	return 0;
}

__bpf_kfunc int hb_bpf_snap_dsq_update(u64 easy_dsq_id, u64 runnable_at, u64 dsq_timeout)
{
	bpf_snapshot_dsq_update(easy_dsq_id, runnable_at, dsq_timeout);
	return 0;
}



/*
 * 16.0 v2 插件（libhmbird_v2.so）比 v1 多用的 8 个 kfunc。
 * 原型/参数按 v2 BPF 对象的 BTF 对齐，语义参考一加15 17.0 stock
 * oplus_bsp_sched_ext.ko（6.12）的反汇编；6.6 上缺少的实现用安全值兜底，
 * 具体降级项见 patch/sched_ext/RUNTIME.md。
 */
unsigned int hb_busy_pct = 100;
unsigned int hb_hmbird_feat;
unsigned int hb_qos_min_boost_khz;

static DEFINE_PER_CPU(unsigned long, hb_lpm_disallow_jiffies);
static DEFINE_PER_CPU(u8, hb_sched_hook_excuting);

__bpf_kfunc unsigned int hb_bpf_cfg_busy_pct_get(void)
{
	return READ_ONCE(hb_busy_pct);
}

__bpf_kfunc unsigned int hb_bpf_cfg_hmbird_feat_get(void)
{
	return READ_ONCE(hb_hmbird_feat);
}

__bpf_kfunc void hb_bpf_get_topapp_boost_tbl(int *nr_tbl,
					     struct topapp_boost_ctl *tbl)
{
	hmbird_get_topapp_boost_tbl(nr_tbl, tbl);
}

__bpf_kfunc int hb_bpf_task_prio_type(struct task_struct *p)
{
	if (!p)
		return 0;

	if (addr_ext_sched_class && p->sched_class == addr_ext_sched_class) {
		if (p->prio < MAX_RT_PRIO) {
			return 8;
		} else if (hb_bpf_is_ux(p)) {
			return 9;
		} else if (hb_bpf_is_vip_mvp(p)) {
			return 10;
		}
		return 7;
	}
	if (addr_stop_sched_class && p->sched_class == addr_stop_sched_class)
		return 1;
	if (addr_dl_sched_class && p->sched_class == addr_dl_sched_class)
		return 2;
	if (addr_rt_sched_class && p->sched_class == addr_rt_sched_class)
		return 3;
	if (addr_fair_sched_class && p->sched_class == addr_fair_sched_class) {
		if (p->prio < MAX_RT_PRIO)
			return 0;
		if (hb_bpf_is_ux(p))
			return 5;
		if (hb_bpf_is_vip_mvp(p))
			return 6;
		return 4;
	}
	if (is_idle_task(p))
		return 11;
	return 0;
}

__bpf_kfunc void hb_bpf_kick_cpu_if_idle(int cpu)
{
	if (!ops_cpu_valid(cpu))
		return;

	/*
	 * BPF 在 enqueue 路径（已持本地 rq->lock）调用本 kfunc；这里不能
	 * 直接取目标 rq 锁，否则与目标 CPU 的 enqueue 路径互相等待（ABBA）。
	 * 复用 sched_ext 的 SCX_KICK_IDLE：irq_work 在 enqueue 返回并释放
	 * 本地 rq 锁后再锁目标 rq，确认 idle 后 resched_curr()。空实现会
	 * 让被派发到远端 per-CPU DSQ 的任务永远等不到 idle CPU 的 dispatch，
	 * 表现为 scx 窗口内普通 SCHED_OTHER 任务整段不运行。
	 */
	scx_kick_cpu_if_idle(cpu);
}

__bpf_kfunc void hb_bpf_lpm_disallow_touch(int cpu)
{
	if (!ops_cpu_valid(cpu))
		return;

	per_cpu(hb_lpm_disallow_jiffies, cpu) = jiffies;
}

bool hmbird_lpm_disallowed_time(int cpu)
{
	unsigned int window = cfg_lpm_disallow_window_get();
	unsigned long last;

	if (!window)
		return false;
	if (!ops_cpu_valid(cpu))
		return false;

	last = per_cpu(hb_lpm_disallow_jiffies, cpu);
	if (!last)
		return false;

	/* 与 stock scx_sched_lpm_disallowed_time_hook 一致：touch 后 window
	 * 个 jiffies 内禁止进入深 C-state。 */
	return (s64)(jiffies - last) < (s64)window;
}

__bpf_kfunc void hb_bpf_sched_hook_excuting(int cpu)
{
	/* 与 17.0 实现一致：标记当前 CPU 正在执行 sched hook，期间不允许抢占。 */
	preempt_disable_notrace();
	__this_cpu_write(hb_sched_hook_excuting, 1);
	preempt_enable_notrace();
}

__bpf_kfunc void hb_bpf_boost_soft_min_freq(int order)
{
	/*
	 * 17.0 的实现按相机 boost ORDER/CANCLE 调整各 cluster 的软最低频。
	 * 6.6 的 hmbird governor 只有 BPF 调度器通过 hb_bpf_cpuperf_set 驱动，
	 * 这里先不复制那套 per-policy 软限逻辑；相机提频仍走 cpuperf_set。
	 */
}

/*
 * 17.0 libhmbirdm 的内嵌 BPF 比 16.0 v2 多调下面 7 个 hb_bpf_*。
 * 原型严格按 17.0 BPF 对象 BTF 对齐；语义按名字 + 17.0 调用点做最小实现，
 * 保证 verifier/attach 能过，尚未搬完整的 17.0 调度行为。
 */
extern unsigned int hb_uclamp_ctrl;

/* /proc/sys/hmbird_Camera/camera_sub_scene 的当前位图（由 sysctl 写）。 */
__bpf_kfunc unsigned long hb_bpf_cfg_camera_sub_scene(void)
{
	return READ_ONCE(hb_camera_sub_scene);
}

/* /proc/sys/hmbird_II/uclamp_ctrl 的当前 0/1 开关。 */
__bpf_kfunc unsigned int hb_bpf_cfg_uclamp_ctrl_get(void)
{
	return READ_ONCE(hb_uclamp_ctrl);
}

__bpf_kfunc unsigned int hb_bpf_get_hmbird_feature_param(unsigned int index)
{
	return get_hmbird_feature_param(index);
}

/*
 * 17.0 的 allow mask：prefer_cluster / taskset_affinity 写入 scx_entity，
 * 返回 0=无额外限制（整机 possible mask）、1=setaffinity 掩码、2=hmbird 掩码。
 * 逻辑对齐 stock hb_bpf_get_allow_mask（含 PREFER_CPU_SET 优先与 scene 门）。
 */
__bpf_kfunc unsigned int hb_bpf_get_allow_mask(struct task_struct *p,
				       struct cpumask *mask, bool check)
{
	struct scx_entity *scx;

	if (!p || !mask)
		return 0;
	scx = get_oplus_ext_entity(p);
	cpumask_clear(mask);
	if (unlikely(!scx)) {
		cpumask_copy(mask, cpu_possible_mask);
		return 0;
	}
	if (!(scx->affinity_flags & (SCX_HMBIRD_USER_AFFINITY | SCX_HMBIRD_AFFINITY))) {
		cpumask_copy(mask, cpu_possible_mask);
		return 0;
	}
	if (!(check && !(hb_camera_sub_scene & scx->sched_prop)) &&
	    (scx->sched_prop & HMBIRD_SCHED_PROP_PREFER_CPU_SET)) {
		cpumask_copy(mask, cpu_possible_mask);
		return 0;
	}
	if (scx->affinity_flags & SCX_HMBIRD_AFFINITY) {
		mask->bits[0] = scx->affinity_mask;
		return 2;
	}
	if (scx->affinity_flags & SCX_HMBIRD_USER_AFFINITY) {
		mask->bits[0] = scx->user_affinity_mask;
		return 1;
	}
	cpumask_copy(mask, cpu_possible_mask);
	return 0;
}

/* 17.0 用来阻止任务在某个 rq 上运行；当前没有消费方，保持空实现。 */
__bpf_kfunc void hb_bpf_disallow_run_rq(struct task_struct *p)
{
	(void)p;
}

/* 17.0 wake boost 的消费标记；当前没有实现 wake boost 来源，返回 0。 */
__bpf_kfunc u8 hb_bpf_consume_wake_boost(struct task_struct *p)
{
	(void)p;
	return 0;
}

/* masked 更新 task 的 sched_prop，语义与 17.0 同名 kfunc 一致。 */
__bpf_kfunc void hb_bpf_sched_prop_update_masked(struct task_struct *p,
						 u64 mask, u64 value)
{
	struct scx_entity *scx;

	if (!p)
		return;

	scx = get_oplus_ext_entity(p);
	if (!scx)
		return;

	scx->sched_prop = (scx->sched_prop & ~mask) | (value & mask);
}

__bpf_kfunc_end_defs();


BTF_SET8_START(hmbird_kfunc_ids_any)
/* hmbird common kfunc interface */
BTF_ID_FLAGS(func, hb_bpf_hmbird_bpf_log_level);
BTF_ID_FLAGS(func, hb_bpf_task_inlock);
BTF_ID_FLAGS(func, hb_bpf_locking_state_systrace_c);
BTF_ID_FLAGS(func, hb_bpf_get_tl_from_perf);
BTF_ID_FLAGS(func, hb_bpf_is_ux);
BTF_ID_FLAGS(func, hb_bpf_get_ux_state);
BTF_ID_FLAGS(func, hb_bpf_is_vip_mvp);
BTF_ID_FLAGS(func, hb_bpf_tracing_mark_write);
BTF_ID_FLAGS(func, hb_bpf_cfg_hmbird_debug);
BTF_ID_FLAGS(func, hb_bpf_exceps_update);
BTF_ID_FLAGS(func, hb_bpf_snap_misc_update);
BTF_ID_FLAGS(func, hb_bpf_snap_dsq_update);
BTF_ID_FLAGS(func, hb_bpf_cpuperf_set);
BTF_ID_FLAGS(func, hb_bpf_task_sched_class);
BTF_ID_FLAGS(func, hb_bpf_scx_enabled);
BTF_ID_FLAGS(func, hb_bpf_cfg_busy_pct_get);
BTF_ID_FLAGS(func, hb_bpf_cfg_hmbird_feat_get);
BTF_ID_FLAGS(func, hb_bpf_get_topapp_boost_tbl);
BTF_ID_FLAGS(func, hb_bpf_task_prio_type);
BTF_ID_FLAGS(func, hb_bpf_kick_cpu_if_idle);
BTF_ID_FLAGS(func, hb_bpf_lpm_disallow_touch);
BTF_ID_FLAGS(func, hb_bpf_sched_hook_excuting);
BTF_ID_FLAGS(func, hb_bpf_boost_soft_min_freq);
BTF_ID_FLAGS(func, hb_bpf_cfg_camera_sub_scene);
BTF_ID_FLAGS(func, hb_bpf_cfg_uclamp_ctrl_get);
BTF_ID_FLAGS(func, hb_bpf_get_hmbird_feature_param);
BTF_ID_FLAGS(func, hb_bpf_get_allow_mask);
BTF_ID_FLAGS(func, hb_bpf_disallow_run_rq);
BTF_ID_FLAGS(func, hb_bpf_consume_wake_boost);
BTF_ID_FLAGS(func, hb_bpf_sched_prop_update_masked);

/* hmbird II bpf kfunc interface */
BTF_ID_FLAGS(func, hb_bpf_find_user_dsq);
BTF_ID_FLAGS(func, hb_bpf_dsq_next_task);
BTF_ID_FLAGS(func, hb_bpf_dsq_first_task);
BTF_ID_FLAGS(func, hb_bpf_topology_cluster_id);
BTF_ID_FLAGS(func, hb_bpf_task_sched_prop);
BTF_ID_FLAGS(func, hb_bpf_sched_setscheduler);
BTF_ID_FLAGS(func, hb_bpf_set_cpus_allowed_ptr);
BTF_ID_FLAGS(func, hb_bpf_register_sched_ext_helper);
BTF_ID_FLAGS(func, hb_bpf_cfg_cpus_get);
BTF_ID_FLAGS(func, hb_bpf_cfg_frame_per_sec_get);
BTF_ID_FLAGS(func, hb_bpf_cfg_coefficient_get);
BTF_ID_FLAGS(func, hb_bpf_cfg_perf_high_ratio_get);
BTF_ID_FLAGS(func, hb_bpf_cfg_freq_policy_get);
BTF_ID_FLAGS(func, hb_bpf_set_prefer_cpu);
BTF_ID_FLAGS(func, hb_bpf_set_prefer_preempt);
BTF_ID_FLAGS(func, hb_bpf_set_prefer_idle);
BTF_ID_FLAGS(func, hb_bpf_raw_spin_lock_irqsave);
BTF_ID_FLAGS(func, hb_bpf_raw_spin_unlock_irqrestore);
BTF_ID_FLAGS(func, hb_bpf_resched_curr);
BTF_ID_FLAGS(func, hb_bpf_hmbird_II_init_deinit);
BTF_ID_FLAGS(func, hb_bpf_multimedia_init_deinit);

/* CameraScene bpf kfunc interface */
BTF_ID_FLAGS(func, hb_bpf_check_pipeline_delayed);

/* DFX bpf kfunc interface */
BTF_ID_FLAGS(func, hb_bpf_notify_gpa_exit_hmbird);
BTF_ID_FLAGS(func, hb_bpf_notify_manager_exit);

BTF_SET8_END(hmbird_kfunc_ids_any)

static const struct btf_kfunc_id_set hmbird_kfunc_set_any = {
	.owner = THIS_MODULE,
	.set = &hmbird_kfunc_ids_any,
};

void pre_hmbird_kfunc_register(void)
{
	hmbird_II_lookup_symbols();
}

void hmbird_kfunc_register(void)
{
	int ret;
	ret = register_btf_kfunc_id_set(BPF_PROG_TYPE_STRUCT_OPS, &hmbird_kfunc_set_any)
		|| register_btf_kfunc_id_set(BPF_PROG_TYPE_TRACING, &hmbird_kfunc_set_any);

	if (ret)
	pr_err("hmbird_kfunc_register fail\n");
}
