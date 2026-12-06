// SPDX-License-Identifier: GPL-2.0-only
/*
 * OnePlus 15 hmbird_II critical task monitor, backported to the
 * 6.6.118 in-tree hmbird scheduler.
 *
 * Source: OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8850,
 * branch oneplus/sm8850_b_16.0.0_oneplus_15,
 * vendor/oplus/kernel/cpu/sched_ext/hmbird_II/hmbird_II_critical_task_monitor.c
 *
 * The userspace interface is kept: /proc/sys/hmbird_II/critical_task takes
 * '# separated' records of "type pid name sched_prop sched_prop_mask".
 * The 6.6 in-tree hmbird only understands the deadline bits of sched_prop
 * (SCHED_PROP_DEADLINE_MASK), so the low byte of sched_prop is applied as
 * the task's hmbird deadline level.
 *
 * Copyright (C) 2024-2025 Oplus. All rights reserved.
 */

#include <linux/jiffies.h>
#include <linux/list.h>
#include <linux/list_sort.h>
#include <linux/pid.h>
#include <linux/rcupdate.h>
#include <linux/sched.h>
#include <linux/sched/signal.h>
#include <linux/sched/task.h>
#include <linux/slab.h>
#include <linux/spinlock.h>
#include <linux/string.h>
#include <linux/sysctl.h>
#include <linux/timer.h>
#include <linux/types.h>

#include "hmbird_critmon.h"

#define MAX_CRITICAL_NUM	10
#define MAX_NODE_COUNT		64
#define TASK_COMM_MIN_LEN	3
#define MIN_WAKE_CNT		10
#define UTIL_INTERVAL_JIFF	msecs_to_jiffies(8000)
#define RESULT_PAGE_SIZE	1024

#define SF_NAME			"surfaceflinger"

#define CTM_INFO(fmt, ...)	\
	pr_info("critical_task_monitor: [%s][%d]: " fmt, __func__, __LINE__, ##__VA_ARGS__)

enum ctm_type_flag {
	CTM_DISABLE_FLAG,
	APP_MAIN_TGID,
	SF_TYPE,
	SYS_UI_MAIN,
	CTM_TYPE_MAX
};

enum policy_cfged_flag {
	NOT_CONFIG,
	CONFIGED,
	NEED_CANCEL_CONFIG,
	NEED_REMOVE,
	MAX_NR_CFG_FLAG_TYPE
};

struct sched_prop_map {
	u64 sched_prop;
	u64 sched_prop_mask;
};

struct critical_task_params {
	int param_nums;
	int type;
	pid_t pid;
	struct sched_prop_map sched_map;
	char name[TASK_COMM_LEN];
};

struct cand_crit_node {
	pid_t pid;
	u32 waker_count;
	u32 wakee_count;
	int configed;
	struct list_head list_node;
};

struct uset_crit_task {
	char name[TASK_COMM_LEN + 1];
	struct sched_prop_map sched_map;
	struct list_head cand_list;
};

struct uset_crit_pid {
	int u_pid;
	struct sched_prop_map sched_map;
	int configed;
	char p_comm[TASK_COMM_LEN + 1];
};

static atomic_t g_ctm_enable = ATOMIC_INIT(0);
static atomic_t target_tgid = ATOMIC_INIT(-1);
static int need_search_sf;
static struct timer_list ctm_timer;
static int task_node_cnt;

static struct uset_crit_task u_crit_tasks[MAX_CRITICAL_NUM];
static int u_crit_cnt;
static struct uset_crit_pid u_crit_pids[MAX_CRITICAL_NUM];
static int u_pid_cnt;
static struct uset_crit_pid sf_search_prop;

static DEFINE_RWLOCK(uset_crit_task_rwlock);
static DEFINE_RWLOCK(cand_task_rwlock);

static void ctm_reset_ilocked(void);
static void remove_all_list_node_ilocked(void);
static void add_to_cand_ilocked(struct list_head *cand_list_p, pid_t pid);
static void update_cand_first_policy(int filter_min_wake_cnt);

static void ctm_apply_sched_prop(pid_t pid, struct sched_prop_map sched_map)
{
	struct task_struct *task;
	unsigned long level;

	if (!(sched_map.sched_prop_mask & SCHED_PROP_DEADLINE_MASK))
		return;

	level = sched_map.sched_prop & SCHED_PROP_DEADLINE_MASK;
	if (level > SCHED_PROP_DEADLINE_LEVEL9)
		level = SCHED_PROP_DEADLINE_LEVEL9;

	rcu_read_lock();
	task = find_task_by_vpid(pid);
	if (task)
		hmbird_set_sched_prop(task, level);
	rcu_read_unlock();
}

static void ctm_clear_sched_prop(pid_t pid)
{
	struct task_struct *task;

	rcu_read_lock();
	task = find_task_by_vpid(pid);
	if (task)
		hmbird_set_sched_prop(task, 0);
	rcu_read_unlock();
}

/* enable/disable of the monitor, caller must hold cand_task_rwlock */
static void ctm_switch(int enable)
{
	if (enable) {
		atomic_set(&g_ctm_enable, 1);
		mod_timer(&ctm_timer, jiffies + UTIL_INTERVAL_JIFF);
		CTM_INFO("ctm enabled\n");
	} else {
		atomic_set(&g_ctm_enable, 0);
		remove_all_list_node_ilocked();
		ctm_reset_ilocked();
		del_timer(&ctm_timer);
		CTM_INFO("ctm disabled\n");
	}
}

static int set_target_tgid(int cfg_type, pid_t pid)
{
	struct task_struct *task;

	if (cfg_type == CTM_DISABLE_FLAG) {
		write_lock(&cand_task_rwlock);
		ctm_switch(0);
		write_unlock(&cand_task_rwlock);
		return 0;
	}

	rcu_read_lock();
	task = get_pid_task(find_vpid(pid), PIDTYPE_PID);
	if (!task) {
		rcu_read_unlock();
		CTM_INFO("task not found\n");
		return -1;
	}
	rcu_read_unlock();

	if (task->tgid != task->pid) {
		CTM_INFO("task is not main thread\n");
		put_task_struct(task);
		return -1;
	}

	atomic_set(&target_tgid, task->tgid);
	CTM_INFO("target_tgid= %d has set\n", task->tgid);
	put_task_struct(task);

	if (atomic_read(&target_tgid) > 0 && atomic_read(&g_ctm_enable) == 0)
		ctm_switch(1);

	return 0;
}

static int get_task_name_len(const char *name)
{
	int name_len = strlen(name);

	if (name_len > TASK_COMM_LEN)
		return TASK_COMM_LEN;
	if (name_len < TASK_COMM_MIN_LEN)
		return -1;
	return name_len;
}

static int add_critical_name(pid_t pid, const char *name,
			     struct sched_prop_map sched_map)
{
	int i, name_len, ret = 0;

	if (atomic_read(&target_tgid) <= 0 || atomic_read(&g_ctm_enable) == 0)
		return -1;
	if (u_crit_cnt >= MAX_CRITICAL_NUM - 1)
		return -1;

	name_len = get_task_name_len(name);
	if (name_len <= 0)
		return -1;

	write_lock(&uset_crit_task_rwlock);
	for (i = 0; i < u_crit_cnt; i++) {
		if (!strncmp(u_crit_tasks[i].name, name, name_len)) {
			ret = -1;
			goto unlock;
		}
	}
	strscpy(u_crit_tasks[u_crit_cnt].name, name,
		sizeof(u_crit_tasks[u_crit_cnt].name));
	u_crit_tasks[u_crit_cnt].sched_map = sched_map;
	u_crit_cnt++;
unlock:
	write_unlock(&uset_crit_task_rwlock);
	return ret;
}

static int add_critical_pid(pid_t pid, struct sched_prop_map sched_map)
{
	struct task_struct *task;
	int i, ret = 0;

	if (atomic_read(&g_ctm_enable) == 0)
		return -1;
	if (u_pid_cnt >= MAX_CRITICAL_NUM - 1)
		return -1;

	for (i = 0; i < u_pid_cnt; i++) {
		if (pid == u_crit_pids[i].u_pid)
			return -1;
	}

	rcu_read_lock();
	task = get_pid_task(find_vpid(pid), PIDTYPE_PID);
	if (!task) {
		rcu_read_unlock();
		CTM_INFO("task not found\n");
		return -1;
	}
	rcu_read_unlock();

	u_crit_pids[u_pid_cnt].u_pid = pid;
	u_crit_pids[u_pid_cnt].sched_map = sched_map;
	strscpy(u_crit_pids[u_pid_cnt].p_comm, task->comm,
		sizeof(u_crit_pids[u_pid_cnt].p_comm));

	ctm_apply_sched_prop(pid, sched_map);
	u_crit_pids[u_pid_cnt].configed = CONFIGED;
	u_pid_cnt++;
	put_task_struct(task);

	CTM_INFO("critical pid(%d) has set %llx, %llx\n", pid,
		 sched_map.sched_prop, sched_map.sched_prop_mask);
	return ret;
}

static int set_critical_task(struct critical_task_params *params)
{
	if (params->type == CTM_DISABLE_FLAG &&
	    (params->param_nums == 1 || params->param_nums == 2)) {
		write_lock(&cand_task_rwlock);
		ctm_switch(0);
		write_unlock(&cand_task_rwlock);
	} else if (params->type == APP_MAIN_TGID && params->param_nums == 2) {
		set_target_tgid(params->type, params->pid);
	} else if (params->param_nums == 5) {
		if (params->type == APP_MAIN_TGID) {
			if (params->pid <= 0)
				add_critical_name(params->pid, params->name,
						  params->sched_map);
			else
				add_critical_pid(params->pid, params->sched_map);
		} else if (params->type == SF_TYPE) {
			if (params->pid <= 0) {
				need_search_sf = 1;
				sf_search_prop.u_pid = -1;
				sf_search_prop.sched_map = params->sched_map;
			} else {
				need_search_sf = 0;
				add_critical_pid(params->pid, params->sched_map);
				CTM_INFO("set surfaceflinger %d to critical_pid\n",
					 params->pid);
			}
		}
	} else {
		pr_warn("critical_task got unexpected input\n");
		return -1;
	}
	return 0;
}

static int get_critical_task_list(char *result_buf, int buf_size)
{
	int i, len = 0;
	struct cand_crit_node *entry;

	if (atomic_read(&g_ctm_enable) == 0) {
		len += scnprintf(result_buf + len, buf_size - len,
				 "critical task monitor off\n");
		return len;
	}

	read_lock(&cand_task_rwlock);
	len += scnprintf(result_buf + len, buf_size - len, "CriticalTasks\n");
	for (i = 0; i < u_crit_cnt; i++) {
		len += scnprintf(result_buf + len, buf_size - len, " %s:\n",
				 u_crit_tasks[i].name);
		list_for_each_entry(entry, &u_crit_tasks[i].cand_list, list_node) {
			len += scnprintf(result_buf + len, buf_size - len,
					 " %d\t %u\t %u\t %llx\t %llx\t %d\n",
					 entry->pid, entry->wakee_count, entry->waker_count,
					 u_crit_tasks[i].sched_map.sched_prop,
					 u_crit_tasks[i].sched_map.sched_prop_mask,
					 entry->configed);
		}
	}
	if (u_pid_cnt > 0)
		len += scnprintf(result_buf + len, buf_size - len, "CriticalPids\n");
	for (i = 0; i < u_pid_cnt; i++) {
		len += scnprintf(result_buf + len, buf_size - len,
				 " %d\t %s %llx\t %llx\t %d\n",
				 u_crit_pids[i].u_pid, u_crit_pids[i].p_comm,
				 u_crit_pids[i].sched_map.sched_prop,
				 u_crit_pids[i].sched_map.sched_prop_mask,
				 u_crit_pids[i].configed);
	}
	read_unlock(&cand_task_rwlock);

	if (need_search_sf) {
		len += scnprintf(result_buf + len, buf_size - len,
				 "Find surfaceflinger: %d\t %llx\t %llx\t %d\n",
				 sf_search_prop.u_pid, sf_search_prop.sched_map.sched_prop,
				 sf_search_prop.sched_map.sched_prop_mask,
				 sf_search_prop.configed);
	}
	return len;
}

static void init_cand_node(struct cand_crit_node *new_node, pid_t pid)
{
	new_node->pid = pid;
	new_node->waker_count = 0;
	new_node->wakee_count = 0;
	new_node->configed = NOT_CONFIG;
}

static void ctm_reset_ilocked(void)
{
	int i;

	for (i = 0; i < MAX_CRITICAL_NUM; i++) {
		u_crit_tasks[i].sched_map.sched_prop = 0;
		u_crit_tasks[i].sched_map.sched_prop_mask = 0;
		u_crit_tasks[i].name[0] = '\0';
		if (u_crit_pids[i].configed == CONFIGED)
			ctm_clear_sched_prop(u_crit_pids[i].u_pid);
		u_crit_pids[i].configed = NOT_CONFIG;
	}
	u_crit_cnt = 0;
	u_pid_cnt = 0;
	task_node_cnt = 0;
	atomic_set(&target_tgid, -1);
}

static void update_hmbird_II_policy_ilocked(struct cand_crit_node *cand_tmp,
					    struct sched_prop_map sched_map,
					    int filter_min_wake_cnt)
{
	if (!cand_tmp)
		return;
	if (cand_tmp->waker_count + cand_tmp->wakee_count < filter_min_wake_cnt)
		return;
	if (cand_tmp->configed == CONFIGED)
		return;

	ctm_apply_sched_prop(cand_tmp->pid, sched_map);
	cand_tmp->configed = CONFIGED;
}

/* cmp for sorting candidates, order by wake_count */
static int cand_crit_wake_cmp(void *priv, const struct list_head *a,
			      const struct list_head *b)
{
	struct cand_crit_node *ia = list_entry(a, struct cand_crit_node, list_node);
	struct cand_crit_node *ib = list_entry(b, struct cand_crit_node, list_node);
	u32 ca = ia->wakee_count + ia->waker_count;
	u32 cb = ib->wakee_count + ib->waker_count;

	if (ca > cb)
		return -1;
	if (ca < cb)
		return 1;
	return 0;
}

static void add_to_cand_ilocked(struct list_head *cand_list_p, pid_t pid)
{
	struct cand_crit_node *new_node;

	if (task_node_cnt >= MAX_NODE_COUNT)
		return;

	new_node = kzalloc(sizeof(*new_node), GFP_ATOMIC);
	if (!new_node) {
		CTM_INFO("no mem alloced\n");
		return;
	}

	init_cand_node(new_node, pid);
	list_add(&new_node->list_node, cand_list_p);
	task_node_cnt++;
}

static struct cand_crit_node *query_repeat_cand(struct list_head *head, pid_t target_pid)
{
	struct cand_crit_node *entry;

	list_for_each_entry(entry, head, list_node) {
		if (entry->pid == target_pid)
			return entry;
	}
	return NULL;
}

static void find_sf_update_policy(void)
{
	struct task_struct *task_sf;
	pid_t sf_pid_new = -1;

	rcu_read_lock();
	task_sf = find_task_by_vpid(sf_search_prop.u_pid);
	if (task_sf && !strncmp(task_sf->comm, SF_NAME, strlen(SF_NAME))) {
		rcu_read_unlock();
		return;
	}

	for_each_process(task_sf) {
		if (!strncmp(task_sf->comm, SF_NAME, strlen(SF_NAME))) {
			sf_pid_new = task_sf->pid;
			break;
		}
	}
	rcu_read_unlock();

	if (sf_pid_new > 0) {
		sf_search_prop.u_pid = sf_pid_new;
		ctm_apply_sched_prop(sf_pid_new, sf_search_prop.sched_map);
		sf_search_prop.configed = CONFIGED;
		CTM_INFO("found new surfaceflinger %d\n", sf_pid_new);
	}
}

static void remove_cand_node_ilocked(struct cand_crit_node *cand_to_rm)
{
	if (!cand_to_rm)
		return;
	list_del(&cand_to_rm->list_node);
	kfree(cand_to_rm);
	task_node_cnt--;
}

static void remove_all_list_node_ilocked(void)
{
	struct cand_crit_node *cand_tmp, *cand_tmp_safe;
	int i;

	for (i = 0; i < u_crit_cnt; i++) {
		list_for_each_entry_safe(cand_tmp, cand_tmp_safe,
					 &u_crit_tasks[i].cand_list, list_node) {
			if (cand_tmp->configed == CONFIGED)
				ctm_clear_sched_prop(cand_tmp->pid);
			remove_cand_node_ilocked(cand_tmp);
		}
	}
}

static void find_invalid_cand_tasks_ilocked(struct list_head *cand_list_p)
{
	struct cand_crit_node *cand_tmp, *cand_tmp_safe;
	struct task_struct *task;

	rcu_read_lock();
	list_for_each_entry_safe(cand_tmp, cand_tmp_safe, cand_list_p, list_node) {
		task = find_task_by_vpid(cand_tmp->pid);
		if (!task)
			cand_tmp->configed = NEED_REMOVE;
	}
	rcu_read_unlock();
}

static void remove_invalid_cand_ilocked(struct list_head *cand_list_p)
{
	struct cand_crit_node *cand_tmp, *cand_tmp_safe;

	list_for_each_entry_safe(cand_tmp, cand_tmp_safe, cand_list_p, list_node) {
		if (cand_tmp->configed == NEED_REMOVE)
			remove_cand_node_ilocked(cand_tmp);
	}
}

static void reset_wake_counts_ilocked(struct list_head *cand_list_p)
{
	struct cand_crit_node *cand_tmp;

	list_for_each_entry(cand_tmp, cand_list_p, list_node) {
		cand_tmp->wakee_count = 0;
		cand_tmp->waker_count = 0;
	}
}

static int init_u_crit_list_head(void)
{
	int i;

	for (i = 0; i < MAX_CRITICAL_NUM; i++)
		INIT_LIST_HEAD(&u_crit_tasks[i].cand_list);
	return 0;
}

#define MAX_CACHED_TASK		10
struct task_cache {
	pid_t pids[MAX_CACHED_TASK];
	int count;
};

static void cache_matching_task(struct task_struct *task, struct task_cache caches[])
{
	int i;

	for (i = 0; i < u_crit_cnt; i++) {
		if (caches[i].count >= MAX_CACHED_TASK ||
		    query_repeat_cand(&u_crit_tasks[i].cand_list, task->pid))
			continue;
		if (!strncmp(u_crit_tasks[i].name, task->comm,
			     strlen(u_crit_tasks[i].name)))
			caches[i].pids[caches[i].count++] = task->pid;
	}
}

static void process_cached_tasks(struct task_cache *caches)
{
	int i, j;

	for (i = 0; i < u_crit_cnt; i++)
		find_invalid_cand_tasks_ilocked(&u_crit_tasks[i].cand_list);

	for (i = 0; i < u_crit_cnt; i++) {
		remove_invalid_cand_ilocked(&u_crit_tasks[i].cand_list);
		for (j = 0; j < caches[i].count; j++)
			add_to_cand_ilocked(&u_crit_tasks[i].cand_list, caches[i].pids[j]);
		list_sort(NULL, &u_crit_tasks[i].cand_list, cand_crit_wake_cmp);
	}
}

static void update_cand_first_policy(int filter_min_wake_cnt)
{
	struct cand_crit_node *cand_tmp;
	int i;

	for (i = 0; i < u_crit_cnt; i++) {
		cand_tmp = list_first_entry_or_null(&u_crit_tasks[i].cand_list,
						    struct cand_crit_node, list_node);
		update_hmbird_II_policy_ilocked(cand_tmp, u_crit_tasks[i].sched_map,
						filter_min_wake_cnt);
		reset_wake_counts_ilocked(&u_crit_tasks[i].cand_list);
	}
}

static void ctm_timer_handler(struct timer_list *timer)
{
	struct task_cache task_caches[MAX_CRITICAL_NUM] = { };
	struct task_struct *root_task, *task;

	if (atomic_read(&g_ctm_enable)) {
		if (need_search_sf)
			find_sf_update_policy();

		rcu_read_lock();
		root_task = find_task_by_vpid(atomic_read(&target_tgid));
		if (!root_task) {
			rcu_read_unlock();
			write_lock(&cand_task_rwlock);
			ctm_switch(0);
			write_unlock(&cand_task_rwlock);
			CTM_INFO("Target tgid not found, CTM exit.\n");
			return;
		}

		read_lock(&uset_crit_task_rwlock);
		read_lock(&cand_task_rwlock);
		for_each_thread(root_task, task)
			cache_matching_task(task, task_caches);
		read_unlock(&cand_task_rwlock);
		read_unlock(&uset_crit_task_rwlock);
		rcu_read_unlock();

		write_lock(&cand_task_rwlock);
		process_cached_tasks(task_caches);
		update_cand_first_policy(MIN_WAKE_CNT);
		write_unlock(&cand_task_rwlock);
	}

	mod_timer(&ctm_timer, jiffies + UTIL_INTERVAL_JIFF);
}

static int ctm_set_finish_trigger(void)
{
	if (u_crit_cnt > 0 && atomic_read(&g_ctm_enable) != 0) {
		write_lock(&cand_task_rwlock);
		update_cand_first_policy(0);
		write_unlock(&cand_task_rwlock);
	}
	return 0;
}

void hmbird_critmon_note_wakeup(struct task_struct *p)
{
	struct cand_crit_node *cand;
	int i;

	if (atomic_read(&g_ctm_enable) == 0)
		return;
	if (!write_trylock(&cand_task_rwlock))
		return;

	for (i = 0; i < u_crit_cnt; i++) {
		cand = query_repeat_cand(&u_crit_tasks[i].cand_list, p->pid);
		if (cand)
			cand->wakee_count++;
		cand = query_repeat_cand(&u_crit_tasks[i].cand_list, current->pid);
		if (cand)
			cand->waker_count++;
	}
	write_unlock(&cand_task_rwlock);
}

static int cfg_critical_task_list_handler(struct ctl_table *table, int write,
					  void *buffer, size_t *lenp, loff_t *ppos)
{
	struct critical_task_params crit_tsk_param;
	char buf[RESULT_PAGE_SIZE] = { };
	char *token, *input_copy, *cur;
	struct ctl_table tmp = {
		.data	= buf,
		.maxlen	= sizeof(buf),
		.mode	= table->mode,
	};
	int ret;

	if (!write) {
		get_critical_task_list(buf, sizeof(buf));
		return proc_dostring(&tmp, 0, buffer, lenp, ppos);
	}

	if (*lenp >= RESULT_PAGE_SIZE) {
		pr_warn("critical_task input too long, max %d chars\n",
			RESULT_PAGE_SIZE);
		return -EINVAL;
	}

	input_copy = kstrndup(buffer, *lenp, GFP_KERNEL);
	if (!input_copy)
		return -ENOMEM;

	cur = input_copy;
	while ((token = strsep(&cur, "#")) != NULL && *token != '\0') {
		crit_tsk_param.param_nums = sscanf(token, "%d %d %15s %llx %llx",
						   &crit_tsk_param.type,
						   &crit_tsk_param.pid,
						   crit_tsk_param.name,
						   &crit_tsk_param.sched_map.sched_prop,
						   &crit_tsk_param.sched_map.sched_prop_mask);
		set_critical_task(&crit_tsk_param);
	}
	ctm_set_finish_trigger();
	kfree(input_copy);
	ret = 0;

	return ret;
}

static struct ctl_table hmbird_critmon_table[] = {
	{
		.procname	= "critical_task",
		.data		= NULL,
		.maxlen		= sizeof(int),
		.mode		= 0644,
		.proc_handler	= cfg_critical_task_list_handler,
	},
};

static struct ctl_table_header *hmbird_critmon_hdr;

int hmbird_critmon_init(void)
{
	ctm_reset_ilocked();
	init_u_crit_list_head();
	timer_setup(&ctm_timer, ctm_timer_handler, 0);

	hmbird_critmon_hdr = register_sysctl("hmbird_II", hmbird_critmon_table);
	if (!hmbird_critmon_hdr) {
		CTM_INFO("failed to register /proc/sys/hmbird_II\n");
		return -ENOMEM;
	}

	return 0;
}

void hmbird_critmon_deinit(void)
{
	del_timer_sync(&ctm_timer);
	unregister_sysctl_table(hmbird_critmon_hdr);
	hmbird_critmon_hdr = NULL;
}
