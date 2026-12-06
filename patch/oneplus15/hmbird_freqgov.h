/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * OnePlus 15 hmbird frequency governor, backported to the 6.6.118
 * in-tree hmbird scheduler.
 *
 * Copyright (C) 2025 Oplus. All rights reserved.
 */
#ifndef __HMBIRD_FREQGOV_H__
#define __HMBIRD_FREQGOV_H__

#include <linux/bitops.h>
#include <linux/cpumask.h>

/*
 * The on-device userspace asks for "scx" (the name used by the stock
 * OPlus sched_ext governor), so the in-tree port keeps that name.  The
 * implementation below is the OnePlus 15 hmbird_II governor.
 */
#define HMBIRD_GOV_NAME			"scx"
#define HMBIRD_GOV_MAX_CLUSTERS		4
#define HMBIRD_GOV_MAX_PERF		1024

#define HMBIRD_CPUFREQ_HEAVY_BOOST_FLAG	BIT(1)
#define HMBIRD_CPUFREQ_TOP_TASK_BOOST_FLAG	BIT(2)
#define HMBIRD_CPUFREQ_CAMREA_BOOST_FLAG	BIT(3)

struct heavy_boost_params {
	unsigned int type;
	unsigned int bottom_perf;
	unsigned int boost_weight;
};

extern bool hmbird_gov_heavy_boost_flag[HMBIRD_GOV_MAX_CLUSTERS];

int hmbird_freqgov_init(void);
void hmbird_freqgov_select(void);
void hmbird_freqgov_restore(void);
void hmbird_gov_update_all(void);

#endif /* __HMBIRD_FREQGOV_H__ */
