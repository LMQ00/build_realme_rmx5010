// SPDX-License-Identifier: GPL-2.0-only
/*
 * OnePlus 15 hmbird_II heavy/top-task/camera frequency boost triggers,
 * backported to the 6.6.118 in-tree hmbird scheduler.
 *
 * In the 6.12 OnePlus 15 stack the three HMBIRD_CPUFREQ_*_BOOST_FLAG bits
 * are raised by the userspace BPF scheduler through hb_bpf_cpuperf_set():
 *
 *   - HMBIRD_CPUFREQ_HEAVY_BOOST_FLAG: a heavy/critical task became
 *     runnable (critical_task_monitor tags it with a deadline sched_prop).
 *   - HMBIRD_CPUFREQ_TOP_TASK_BOOST_FLAG: the top-app load on the cluster
 *     crossed TOP_TASK_BOOST_THRESHOLD.
 *   - HMBIRD_CPUFREQ_CAMREA_BOOST_FLAG: hb_bpf_check_pipeline_delayed()
 *     reported a camera pipeline behind its deadline.
 *
 * 6.6.118 has no sched_ext/BPF scheduler, so this file derives the same
 * three conditions from the in-tree hmbird state at window rollover:
 * the running top-app task, tasks carrying a hmbird deadline sched_prop
 * (critical task monitor output), and hmbird_CameraScene's delayed
 * pipeline state.
 *
 * Copyright (C) 2025 Oplus. All rights reserved.
 */

#include <linux/arch_topology.h>
#include <linux/cgroup.h>
#include <linux/cpufreq.h>
#include <linux/cpumask.h>
#include <linux/ktime.h>
#include <linux/sched.h>
#include <linux/sysctl.h>
#include <linux/types.h>

#include "hmbird_boost.h"
#include "hmbird_camera.h"
#include "hmbird_critmon.h"
#include "hmbird_freqgov.h"

#define BOOST_INFO(fmt, ...)	pr_info("hmbird_boost: " fmt, ##__VA_ARGS__)

/*
 * heavy_boost_param / get_boost_cpuperf() / hmbird_gov_heavy_boost_flag
 * are defined in hmbird_freqgov.c, which is compiled into the same
 * translation unit just before this file.
 */
extern struct heavy_boost_params heavy_boost_param;
extern bool hmbird_gov_heavy_boost_flag[HMBIRD_GOV_MAX_CLUSTERS];

/*
 * The 6.12 BPF scheduler gets the top-app signal from its own
 * hmbird_top_task_load() accounting.  6.6.118's in-tree hmbird already
 * classifies the Android cgroup hierarchy by name (see cgrp_name_to_idx()
 * and cgroup_ids_table in hmbird.c), so use the same top-app/ss-top
 * cgroups as the C side top-app predicate.
 */
static bool hmbird_task_in_top_app(struct task_struct *p)
{
	struct task_group *tg = p->sched_task_group;
	const char *name;

	if (!tg || !tg->css.cgroup || !tg->css.cgroup->kn)
		return false;

	name = tg->css.cgroup->kn->name;
	return !strcmp(name, "top-app") || !strcmp(name, "ss-top");
}

static bool hmbird_boost_has_top_task(struct cpufreq_policy *policy)
{
	unsigned int cpu;

	for_each_cpu(cpu, policy->cpus) {
		struct task_struct *p = READ_ONCE(cpu_rq(cpu)->curr);

		if (p && !is_idle_task(p) && hmbird_task_in_top_app(p))
			return true;
	}
	return false;
}

static bool hmbird_boost_has_critical_task(struct cpufreq_policy *policy)
{
	unsigned int cpu;

	for_each_cpu(cpu, policy->cpus) {
		struct task_struct *p = READ_ONCE(cpu_rq(cpu)->curr);
		struct hmbird_entity *entity;

		if (!p || is_idle_task(p))
			continue;

		entity = get_hmbird_ts(p);
		if (entity && (entity->sched_prop & SCHED_PROP_DEADLINE_MASK))
			return true;
	}
	return false;
}

void hmbird_boost_apply(struct cpufreq_policy *policy, unsigned int *perf)
{
	unsigned int type = READ_ONCE(heavy_boost_param.type);
	unsigned int flag = 0;
	int cluster = topology_cluster_id(policy->cpu);

	if (!type)
		return;

	if ((type & HMBIRD_CPUFREQ_CAMREA_BOOST_FLAG) &&
	    hmbird_camera_boost_wanted())
		flag |= HMBIRD_CPUFREQ_CAMREA_BOOST_FLAG;
	if ((type & HMBIRD_CPUFREQ_TOP_TASK_BOOST_FLAG) &&
	    hmbird_boost_has_top_task(policy))
		flag |= HMBIRD_CPUFREQ_TOP_TASK_BOOST_FLAG;
	if ((type & HMBIRD_CPUFREQ_HEAVY_BOOST_FLAG) &&
	    hmbird_boost_has_critical_task(policy))
		flag |= HMBIRD_CPUFREQ_HEAVY_BOOST_FLAG;

	if (!flag) {
		if (cluster >= 0 && cluster < HMBIRD_GOV_MAX_CLUSTERS)
			hmbird_gov_heavy_boost_flag[cluster] = false;
		return;
	}

	get_boost_cpuperf(perf);
	if (cluster >= 0 && cluster < HMBIRD_GOV_MAX_CLUSTERS)
		hmbird_gov_heavy_boost_flag[cluster] = true;

	if (unlikely(hmbirdcore_debug & DEBUG_INFO_SYSTRACE))
		hmbird_output_systrace("C|9999|Cpu%d_heavy_boost_freq|%u\n",
				       policy->cpu, *perf);
}

static int cfg_heavy_boost_handler(struct ctl_table *table, int write,
				   void *buffer, size_t *lenp, loff_t *ppos)
{
	unsigned int type, bottom_perf, boost_weight;
	char buf[128];
	char *input;
	struct ctl_table tmp = {
		.data	= buf,
		.maxlen	= sizeof(buf),
		.mode	= table->mode,
	};

	if (!write) {
		scnprintf(buf, sizeof(buf),
			  "type=%u, bottom_perf=%u, boost_weight=%u",
			  heavy_boost_param.type, heavy_boost_param.bottom_perf,
			  heavy_boost_param.boost_weight);
		return proc_dostring(&tmp, 0, buffer, lenp, ppos);
	}

	input = kstrndup(buffer, *lenp, GFP_KERNEL);
	if (!input)
		return -ENOMEM;

	if (sscanf(input, "%u %u %u", &type, &bottom_perf, &boost_weight) != 3) {
		kfree(input);
		return -EINVAL;
	}
	kfree(input);

	WRITE_ONCE(heavy_boost_param.type, type);
	WRITE_ONCE(heavy_boost_param.bottom_perf, bottom_perf);
	WRITE_ONCE(heavy_boost_param.boost_weight, boost_weight);

	return 0;
}

static struct ctl_table hmbird_boost_table[] = {
	{
		.procname	= "heavy_boost",
		.data		= NULL,
		.maxlen		= sizeof(int),
		.mode		= 0644,
		.proc_handler	= cfg_heavy_boost_handler,
	},
};

static struct ctl_table_header *hmbird_boost_hdr;

int hmbird_boost_init(void)
{
	int ret;

	ret = hmbird_camera_init();
	if (ret)
		return ret;

	ret = hmbird_critmon_init();
	if (ret)
		return ret;

	hmbird_boost_hdr = register_sysctl("hmbird_II", hmbird_boost_table);
	if (!hmbird_boost_hdr) {
		BOOST_INFO("failed to register /proc/sys/hmbird_II/heavy_boost\n");
		return -ENOMEM;
	}

	return 0;
}

late_initcall(hmbird_boost_init);
