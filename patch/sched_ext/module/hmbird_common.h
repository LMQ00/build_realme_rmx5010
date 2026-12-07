/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * Copyright (C) 2025 Oplus. All rights reserved.
 */
#ifndef _HMBIRD_COMMON_H_
#define _HMBIRD_COMMON_H_

#include <linux/sched.h>
#include <linux/sched/ext.h>

extern struct task_struct *sched_ext_helper;

noinline int hb_tracing_mark_write(const char *buf);

static inline struct scx_entity *get_oplus_ext_entity(struct task_struct *p)
{
	return &p->scx.oplus;
}

#endif /* _HMBIRD_COMMON_H_ */
