// SPDX-License-Identifier: GPL-2.0-only
/*
 * OnePlus 15 hmbird_CameraScene camera pipeline delay tracker,
 * backported to the 6.6.118 in-tree hmbird scheduler.
 *
 * Source: OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8850,
 * branch oneplus/sm8850_b_16.0.0_oneplus_15,
 * vendor/oplus/kernel/cpu/sched_ext/hmbird_CameraScene/hmbird_CameraScene_sysctl.c
 *
 * The 6.12 module keeps the pipeline state in kernel memory and lets the
 * userspace BPF scheduler poll it through a kfunc.  The 6.6.118 in-tree
 * hmbird has no BPF scheduler, so the same state is polled directly by the
 * hmbird_II frequency governor (see hmbird_boost.c).
 *
 * Copyright (C) 2025 Oplus. All rights reserved.
 */

#include <linux/jiffies.h>
#include <linux/ktime.h>
#include <linux/limits.h>
#include <linux/spinlock.h>
#include <linux/string.h>
#include <linux/sysctl.h>

#include "hmbird_camera.h"

#define MAX_NR_PIPELINE		(8)
#define JIFFIES_MS		(MSEC_PER_SEC / HZ)

#define CAMERA_INFO(fmt, ...)	pr_info("hmbird_camera: " fmt, ##__VA_ARGS__)

typedef struct pipeline_status {
	unsigned long long	start_time;
	unsigned long		start_jiffies;
	unsigned long long	stage;
	bool			finished;
	unsigned long		delayed_tick_count;
} pipeline_status_t;

enum {
	PIPELINE_DELAYED = 0,
	PIPELINE_NDELAYED,
	PIPELINE_SLOWPATH,
};

static unsigned long		key_info[2];
static unsigned int		boost_threshold = 30 * NSEC_PER_MSEC;
static unsigned int		jiffies_delay = 8;
static int			boost_enable;
static raw_spinlock_t		pipeline_lock;
static pipeline_status_t	g_pipeline[MAX_NR_PIPELINE];

static inline unsigned int check_jiffies_delayed(unsigned long start_jiffies)
{
	if (jiffies - start_jiffies < jiffies_delay - 1)
		return PIPELINE_NDELAYED;
	else if (jiffies - start_jiffies > jiffies_delay)
		return PIPELINE_DELAYED;
	else
		return PIPELINE_SLOWPATH;
}

static bool __check_pipeline_delayed_locked_slowpath(pipeline_status_t *pipeline)
{
	unsigned long now = ktime_get_ns();

	return now >= pipeline->start_time + boost_threshold;
}

static unsigned long check_pipeline_delayed_locked(void)
{
	unsigned long max_delayed = 0;
	int i;

	for (i = 0; i < MAX_NR_PIPELINE; i++) {
		unsigned long flag;

		if (g_pipeline[i].finished || g_pipeline[i].stage != 0)
			continue;

		flag = check_jiffies_delayed(g_pipeline[i].start_jiffies);
		if (flag == PIPELINE_NDELAYED)
			continue;
		if (flag == PIPELINE_SLOWPATH &&
		    !__check_pipeline_delayed_locked_slowpath(&g_pipeline[i]))
			continue;

		g_pipeline[i].delayed_tick_count++;
		max_delayed = max(max_delayed, g_pipeline[i].delayed_tick_count);
	}
	return max_delayed;
}

static void track_camera_pipeline_status_locked(int pipeline, int stage)
{
	unsigned long long now = ktime_get_ns();

	if (g_pipeline[pipeline].stage == 1 && stage == 0) {
		g_pipeline[pipeline].start_time = now;
		g_pipeline[pipeline].start_jiffies = jiffies;
		g_pipeline[pipeline].stage = 0;
		g_pipeline[pipeline].finished = false;
	} else if (g_pipeline[pipeline].stage == 0 && stage == 1) {
		g_pipeline[pipeline].stage = 1;
		g_pipeline[pipeline].finished = true;
		g_pipeline[pipeline].delayed_tick_count = 0;
	} else if (printk_ratelimit()) {
		pr_err("hmbird camera boost err: pipeline[%d].stage:%llu, new stage:%d\n",
		       pipeline, g_pipeline[pipeline].stage, stage);
	}
}

static int cfg_key_info_handler(struct ctl_table *table, int write,
				void *buffer, size_t *lenp, loff_t *ppos)
{
	int pipeline_and_state[2] = { -1, -1 };
	struct ctl_table tmp = {
		.data	= pipeline_and_state,
		.maxlen	= sizeof(pipeline_and_state),
		.mode	= table->mode,
	};
	unsigned long flags;
	int ret, pipeline;

	if (!READ_ONCE(boost_enable))
		return -EPERM;

	if (!write) {
		tmp.data = key_info;
		return proc_dointvec(&tmp, write, buffer, lenp, ppos);
	}

	ret = proc_dointvec(&tmp, write, buffer, lenp, ppos);
	if (ret)
		return ret;

	pipeline = pipeline_and_state[1] % MAX_NR_PIPELINE;
	if (pipeline < 0)
		return -EINVAL;

	key_info[0] = pipeline_and_state[0];
	key_info[1] = pipeline_and_state[1];

	raw_spin_lock_irqsave(&pipeline_lock, flags);
	track_camera_pipeline_status_locked(pipeline, pipeline_and_state[0]);
	raw_spin_unlock_irqrestore(&pipeline_lock, flags);

	return 0;
}

static int cfg_boost_threshold_handler(struct ctl_table *table, int write,
				       void *buffer, size_t *lenp, loff_t *ppos)
{
	unsigned int val = boost_threshold;
	struct ctl_table tmp = {
		.data	= &val,
		.maxlen	= sizeof(val),
		.mode	= table->mode,
	};
	int ret;

	ret = proc_dointvec(&tmp, write, buffer, lenp, ppos);
	if (ret || !write)
		return ret;

	if (val < 4 * NSEC_PER_MSEC)
		val = 4 * NSEC_PER_MSEC;
	boost_threshold = val;
	jiffies_delay = DIV_ROUND_UP(val / NSEC_PER_MSEC, JIFFIES_MS);

	return 0;
}

static int cfg_boost_enable_handler(struct ctl_table *table, int write,
				    void *buffer, size_t *lenp, loff_t *ppos)
{
	int val = READ_ONCE(boost_enable);
	struct ctl_table tmp = {
		.data	= &val,
		.maxlen	= sizeof(val),
		.mode	= table->mode,
	};
	int ret;

	ret = proc_dointvec(&tmp, write, buffer, lenp, ppos);
	if (ret)
		return ret;

	if (write)
		WRITE_ONCE(boost_enable, val);

	return 0;
}

static struct ctl_table hmbird_camera_table[] = {
	{
		.procname	= "key_info",
		.data		= &key_info,
		.maxlen		= sizeof(key_info),
		.mode		= 0666,
		.proc_handler	= cfg_key_info_handler,
	},
	{
		.procname	= "boost_threshold",
		.data		= &boost_threshold,
		.maxlen		= sizeof(boost_threshold),
		.mode		= 0644,
		.proc_handler	= cfg_boost_threshold_handler,
	},
	{
		.procname	= "boost_enable",
		.data		= &boost_enable,
		.maxlen		= sizeof(boost_enable),
		.mode		= 0644,
		.proc_handler	= cfg_boost_enable_handler,
	},
};

static void camera_boost_reset(void)
{
	unsigned long flags;
	int i;

	raw_spin_lock_init(&pipeline_lock);

	raw_spin_lock_irqsave(&pipeline_lock, flags);
	for (i = 0; i < MAX_NR_PIPELINE; i++) {
		g_pipeline[i].stage = 1;
		g_pipeline[i].delayed_tick_count = 0;
		g_pipeline[i].start_time = 0;
		g_pipeline[i].finished = true;
	}
	raw_spin_unlock_irqrestore(&pipeline_lock, flags);
}

static struct ctl_table_header *hmbird_camera_hdr;

int hmbird_camera_init(void)
{
	camera_boost_reset();

	hmbird_camera_hdr = register_sysctl("hmbird_Camera", hmbird_camera_table);
	if (!hmbird_camera_hdr) {
		CAMERA_INFO("failed to register /proc/sys/hmbird_Camera\n");
		return -ENOMEM;
	}

	return 0;
}

int hmbird_camera_boost_wanted(void)
{
	unsigned long flags;
	unsigned long delayed;

	if (!READ_ONCE(boost_enable))
		return 0;

	raw_spin_lock_irqsave(&pipeline_lock, flags);
	delayed = check_pipeline_delayed_locked();
	raw_spin_unlock_irqrestore(&pipeline_lock, flags);

	return delayed > 0;
}
