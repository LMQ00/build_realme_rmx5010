/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * OnePlus 15 hmbird_II heavy/top-task/camera frequency boost triggers,
 * backported to the 6.6.118 in-tree hmbird scheduler.
 *
 * Copyright (C) 2025 Oplus. All rights reserved.
 */
#ifndef __HMBIRD_BOOST_H__
#define __HMBIRD_BOOST_H__

struct cpufreq_policy;

/*
 * Called by the hmbird_II governor on every WALT window rollover, right
 * after the cluster util has been sampled.
 */
void hmbird_boost_apply(struct cpufreq_policy *policy, unsigned int *perf);

int hmbird_boost_init(void);

#endif /* __HMBIRD_BOOST_H__ */
