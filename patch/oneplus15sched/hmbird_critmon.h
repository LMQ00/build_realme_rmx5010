/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * OnePlus 15 hmbird_II critical task monitor, backported to the
 * 6.6.118 in-tree hmbird scheduler.
 *
 * Copyright (C) 2024-2025 Oplus. All rights reserved.
 */
#ifndef __HMBIRD_CRITMON_H__
#define __HMBIRD_CRITMON_H__

struct task_struct;

int hmbird_critmon_init(void);
void hmbird_critmon_deinit(void);

/*
 * Called from enqueue_task_hmbird() for wakeup enqueues.  The 6.12 module
 * gets the same event from oplus_bsp_waker_identify.ko through
 * set_ttwu_callback(); 6.6.118 has no such module, so hmbird's own enqueue
 * path is the wakeup source.
 */
void hmbird_critmon_note_wakeup(struct task_struct *p);

#endif /* __HMBIRD_CRITMON_H__ */
