#!/usr/bin/env python3
"""Apply one-variable isolation patches for the RMX5010 watchdog-reboot triage.

Runs after patch/sched_ext/apply_sched_ext.sh and patch/walt612/apply_walt612.sh
on a prepared 6.6.118 kernel tree.  Every isolation mode changes exactly one
variable relative to the D+cloud crash baseline; `--cloud-spoof true` re-applies
the optional oplusboot.prjname spoof so the isolation variants can keep the rest
of the crash-kernel configuration unchanged.

Only edits files inside the provided kernel tree.  No shell expansion, no device
access, and every replacement asserts the exact source shape it expects.
"""
import argparse
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
CLOUD_SPOOF_PATCH = HERE / "oplusboot_prjname_spoof.patch"

MODES = (
    "none",
    "no-hmbird-init",
    "no-shadow-tick",
    "no-hmbird-hooks",
    "guard-scx-hooks",
    "ignore-crc-no-taint",
)


class IsoError(Exception):
    pass


def die(msg):
    print("error: %s" % msg, file=sys.stderr)
    raise SystemExit(1)


def _replace_once(rel, old, new, marker, tree):
    path = pathlib.Path(tree) / rel
    if not path.is_file():
        raise IsoError("missing %s" % path)
    data = path.read_bytes()
    nl = b"\r\n" if b"\r\n" in data else b"\n"
    if marker.encode() in data:
        raise IsoError("%s 已经包含隔离标记 %r（重复应用？）" % (rel, marker))
    old_b = old.replace("\n", "\n").encode().replace(b"\n", nl)
    new_b = new.replace("\n", "\n").encode().replace(b"\n", nl)
    count = data.count(old_b)
    if count != 1:
        raise IsoError("%s 中期望唯一匹配 '%s'，实际 %d 处" % (rel, old.splitlines()[0], count))
    path.write_bytes(data.replace(old_b, new_b, 1))


def apply_cloud_spoof(tree, enabled):
    tree = pathlib.Path(tree)
    src = tree / "init/main.c"
    if not src.is_file():
        raise IsoError("缺少 %s" % src)
    text = src.read_text(encoding="utf-8", errors="replace")
    if enabled:
        if "oplusboot_prjname_spoof" in text:
            return "already applied"
        if not CLOUD_SPOOF_PATCH.is_file():
            raise IsoError("缺少 %s" % CLOUD_SPOOF_PATCH)
        proc = subprocess.run(
            ["patch", "-d", str(tree), "-p1", "--forward", "-s",
             "-i", str(CLOUD_SPOOF_PATCH)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if proc.returncode != 0:
            raise IsoError("oplusboot_prjname_spoof.patch 应用失败：\n%s" % proc.stdout)
        if "oplusboot_prjname_spoof" not in src.read_text(encoding="utf-8", errors="replace"):
            raise IsoError("cloud spoof 补丁应用后 init/main.c 仍无标记")
        return "applied"
    if "oplusboot_prjname_spoof" in text:
        raise IsoError("--cloud-spoof false 但 init/main.c 已含 oplusboot_prjname_spoof")
    return "absent"


def _apply_no_hmbird_init(tree):
    _replace_once(
        "drivers/oplus/sched_ext/main.c",
        """int hmbird_prepare_and_check(void);
static int __init hmbird_common_init(void)
{
	if (hmbird_prepare_and_check() < 0) {
""",
        """int hmbird_prepare_and_check(void);
/* reboot isolation no-hmbird-init: keep all symbols but never initialize. */
int hmbird_iso_no_init = 1;

static int __init hmbird_common_init(void)
{
	if (hmbird_iso_no_init) {
		pr_info("hmbird: sched_ext[init] skipped (reboot isolation: no-hmbird-init)\\n");
		return 0;
	}
	if (hmbird_prepare_and_check() < 0) {
""",
        "reboot isolation no-hmbird-init", tree)


def _apply_no_shadow_tick(tree):
    _replace_once(
        "drivers/oplus/sched_ext/hmbird_II/hmbird_II.c",
        """int hmbird_II_init(void)
{
	hmbird_build_clusters();
	hmbird_sysctl_init();
	hmbird_freqgov_init();
	hmbird_shadow_tick_init();
	critical_task_monitor_init();
""",
        """/* reboot isolation no-shadow-tick: skip only the shadow-tick/tick-nohz hooks. */
int hmbird_iso_no_shadow_tick = 1;

int hmbird_II_init(void)
{
	hmbird_build_clusters();
	hmbird_sysctl_init();
	hmbird_freqgov_init();
	if (!hmbird_iso_no_shadow_tick)
		hmbird_shadow_tick_init();
	critical_task_monitor_init();
""",
        "reboot isolation no-shadow-tick", tree)


def _apply_no_hmbird_hooks(tree):
    _replace_once(
        "drivers/oplus/sched_ext/hmbird_II/hmbird_II.c",
        """int hmbird_II_init(void)
{
	hmbird_build_clusters();
	hmbird_sysctl_init();
	hmbird_freqgov_init();
	hmbird_shadow_tick_init();
	critical_task_monitor_init();
	hmbird_freq_qos_request_init();
	register_trace_android_vh_task_should_scx(android_vh_task_should_scx, NULL);
	register_trace_android_vh_scx_ops_consider_migration(android_vh_scx_ops_consider_migration, NULL);
	register_trace_android_vh_scx_fix_prev_slice(android_vh_fix_prev_keep_slice, NULL);
	register_trace_android_vh_scx_enabled(android_vh_scx_enabled, NULL);
	register_trace_android_vh_scx_ops_enable_state(android_vh_scx_ops_enable_state, NULL);
	register_trace_android_vh_dup_task_struct(android_vh_dup_task_struct_handler, NULL);
	register_trace_android_vh_scx_task_switch_finish(trace_task_change_cpumask, NULL);
	register_trace_android_vh_scx_set_cpus_allowed(trace_set_cpus_allowed_common, NULL);
	register_trace_android_vh_scx_sched_lpm_disallowed_time(
		android_vh_scx_sched_lpm_disallowed_time_handler, NULL);
#ifdef CONFIG_OPLUS_SYSTEM_KERNEL_QCOM
	register_trace_android_vh_scx_restore_flags(android_vh_scx_restore_flags, NULL);
#endif
	return 0;
}
""",
        """/* reboot isolation no-hmbird-hooks: keep setup/sysctl/freqgov/qos, skip every
 * resident tracepoint hook (including shadow tick) registered by hmbird_II. */
int hmbird_iso_no_hooks = 1;

int hmbird_II_init(void)
{
	hmbird_build_clusters();
	hmbird_sysctl_init();
	hmbird_freqgov_init();
	if (!hmbird_iso_no_hooks)
		hmbird_shadow_tick_init();
	critical_task_monitor_init();
	hmbird_freq_qos_request_init();
	if (!hmbird_iso_no_hooks) {
		register_trace_android_vh_task_should_scx(android_vh_task_should_scx, NULL);
		register_trace_android_vh_scx_ops_consider_migration(android_vh_scx_ops_consider_migration, NULL);
		register_trace_android_vh_scx_fix_prev_slice(android_vh_fix_prev_keep_slice, NULL);
		register_trace_android_vh_scx_enabled(android_vh_scx_enabled, NULL);
		register_trace_android_vh_scx_ops_enable_state(android_vh_scx_ops_enable_state, NULL);
		register_trace_android_vh_dup_task_struct(android_vh_dup_task_struct_handler, NULL);
		register_trace_android_vh_scx_task_switch_finish(trace_task_change_cpumask, NULL);
		register_trace_android_vh_scx_set_cpus_allowed(trace_set_cpus_allowed_common, NULL);
		register_trace_android_vh_scx_sched_lpm_disallowed_time(
			android_vh_scx_sched_lpm_disallowed_time_handler, NULL);
#ifdef CONFIG_OPLUS_SYSTEM_KERNEL_QCOM
		register_trace_android_vh_scx_restore_flags(android_vh_scx_restore_flags, NULL);
#endif
	}
	return 0;
}
""",
        "reboot isolation no-hmbird-hooks", tree)


def _apply_guard_scx_hooks(tree):
    _replace_once(
        "kernel/sched/ext.c",
        """static int scx_pm_handler(struct notifier_block *nb, unsigned long event, void *ptr)
{
	/*
""",
        """/* reboot isolation guard-scx-hooks: do not mutate rq->scx bypass state
 * while no BPF scheduler is enabled. */
static int scx_pm_handler(struct notifier_block *nb, unsigned long event, void *ptr)
{
	if (!scx_enabled())
		return NOTIFY_OK;

	/*
""",
        "reboot isolation guard-scx-hooks: do not mutate rq->scx", tree)
    _replace_once(
        "kernel/sched/ext.c",
        """void scx_rq_activate(struct rq *rq)
{
	handle_hotplug(rq, true);
}

void scx_rq_deactivate(struct rq *rq)
{
	handle_hotplug(rq, false);
}
""",
        """void scx_rq_activate(struct rq *rq)
{
	/* reboot isolation guard-scx-hooks */
	if (scx_enabled())
		handle_hotplug(rq, true);
}

void scx_rq_deactivate(struct rq *rq)
{
	/* reboot isolation guard-scx-hooks */
	if (scx_enabled())
		handle_hotplug(rq, false);
}
""",
        "reboot isolation guard-scx-hooks */", tree)


def _apply_ignore_crc_no_taint(tree):
    _replace_once(
        "kernel/module/version.c",
        """bad_version:
	pr_warn("%s: disagrees about version of symbol %s\\n", info->name, symname);
	/*
	 * RMX5010 sched_ext path: the vendor_boot ramdisk ships KO files built
	 * against the stock 17.0.1.200 tree. Their __versions CRCs (including
	 * module_layout and the sched symbols touched by the sched_ext
	 * backport) do not match this tree, so check_modstruct_version() would
	 * reject ufs/iommu/clk/pinctrl in the first stage and the device would
	 * not mount /data. CONFIG_MODULE_FORCE_LOAD=y turns this into a taint
	 * instead of -ENOEXEC; symbol resolution and module code are unchanged.
	 */
	return try_to_force_load(mod, symname) == 0;
""",
        """bad_version:
	pr_warn("%s: disagrees about version of symbol %s\\n", info->name, symname);
	/*
	 * RMX5010 sched_ext path: the vendor_boot ramdisk ships KO files built
	 * against the stock 17.0.1.200 tree. Their __versions CRCs (including
	 * module_layout and the sched symbols touched by the sched_ext
	 * backport) do not match this tree, so check_modstruct_version() would
	 * reject ufs/iommu/clk/pinctrl in the first stage and the device would
	 * not mount /data.
	 *
	 * reboot isolation ignore-crc-no-taint: still accept the mismatch so all
	 * vendor KOs load, but return true directly instead of calling
	 * try_to_force_load() (no F taint and no taint side effects).
	 */
	return true;
""",
        "reboot isolation ignore-crc-no-taint", tree)


APPLIERS = {
    "no-hmbird-init": _apply_no_hmbird_init,
    "no-shadow-tick": _apply_no_shadow_tick,
    "no-hmbird-hooks": _apply_no_hmbird_hooks,
    "guard-scx-hooks": _apply_guard_scx_hooks,
    "ignore-crc-no-taint": _apply_ignore_crc_no_taint,
}


def apply(tree, mode, cloud_spoof):
    if mode not in MODES:
        raise IsoError("未知隔离模式 %r（可选：%s）" % (mode, "、".join(MODES)))
    tree = pathlib.Path(tree)
    if not (tree / "init/main.c").is_file():
        raise IsoError("%s 不是内核源码树" % tree)
    cloud_state = apply_cloud_spoof(tree, cloud_spoof)
    if mode == "none":
        return {"isolation": "none", "cloud_spoof": cloud_state}
    if not (tree / "drivers/oplus/sched_ext/main.c").is_file():
        raise IsoError("隔离模式 %s 需要先应用 apply_sched_ext.sh（缺 drivers/oplus/sched_ext）" % mode)
    if mode == "guard-scx-hooks" and not (tree / "kernel/sched/ext.c").is_file():
        raise IsoError("guard-scx-hooks 需要 kernel/sched/ext.c")
    APPLIERS[mode](tree)
    return {"isolation": mode, "cloud_spoof": cloud_state}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tree", required=True, help="已应用 sched_ext/walt 补丁的 6.6.118 内核树")
    ap.add_argument("--mode", default="none", choices=MODES)
    ap.add_argument("--cloud-spoof", default="false",
                    choices=("true", "false"), help="是否应用 oplusboot.prjname -> 24831 补丁")
    args = ap.parse_args(argv)
    try:
        result = apply(args.tree, args.mode, args.cloud_spoof == "true")
    except IsoError as exc:
        die(str(exc))
    print("reboot isolation: mode=%s cloud_spoof=%s" % (result["isolation"], result["cloud_spoof"]))


if __name__ == "__main__":
    main()
