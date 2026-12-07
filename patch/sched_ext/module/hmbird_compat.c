// SPDX-License-Identifier: GPL-2.0-only
/*
 * 6.6 backport glue for hmbird_II.
 *
 * The 6.12 vendor tree gets this from the OPLUS sched_assist/locking modules.
 * Those modules are not part of this backport, so provide the small set of
 * symbols the scheduler module still references.
 */
#include <linux/kernel.h>
#include <linux/sched.h>

noinline int hb_tracing_mark_write(const char *buf)
{
	trace_printk("%s", buf);
	return 0;
}
