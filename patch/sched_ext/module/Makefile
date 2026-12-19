# SPDX-License-Identifier: GPL-2.0-only
#
# oplus_bsp_sched_ext - OPLUS hmbird_II sched_ext helpers (DDK upstream),
# built into vmlinux (CONFIG_OPLUS_BSP_SCHED_EXT=y) against the backported
# sched_ext core.

obj-$(CONFIG_OPLUS_BSP_SCHED_EXT) += oplus_bsp_sched_ext.o

oplus_bsp_sched_ext-y := \
	main.o \
	hmbird_compat.o \
	hmbird_common_sysctl.o \
	hmbird_dfx.o \
	hmbird_kfunc.o \
	hmbird_minidump.o \
	hmbird_CameraScene/hmbird_CameraScene.o \
	hmbird_CameraScene/hmbird_CameraScene_sysctl.o \
	hmbird_II/hmbird_II.o \
	hmbird_II/hmbird_II_critical_task_monitor.o \
	hmbird_II/hmbird_II_freqgov.o \
	hmbird_II/hmbird_II_legacy.o \
	hmbird_II/hmbird_II_shadow_tick.o \
	hmbird_II/hmbird_II_sysctl.o

ccflags-y += -I$(srctree) -I$(srctree)/kernel/sched
ccflags-y += -I$(srctree)/drivers/oplus/sched_ext
ccflags-y += -I$(srctree)/drivers/oplus/sched_ext/hmbird_II
ccflags-y += -I$(srctree)/drivers/oplus/sched_ext/hmbird_CameraScene
# The in-tree OPLUS hmbird class (Ace 6) and the 6.12 sched_ext module use
# conflicting type/enum names. Skip the in-tree hmbird headers for this
# translation unit; the module only needs the sched_ext core interfaces.
ccflags-y += -DOPLUS_BSP_SCHED_EXT_KO
# RMX5010 is QCOM; the module gates RT<->ext move_entity handling on this.
ccflags-y += -DCONFIG_OPLUS_SYSTEM_KERNEL_QCOM
