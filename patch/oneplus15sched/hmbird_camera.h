/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * OnePlus 15 hmbird_CameraScene camera pipeline delay tracker,
 * backported to the 6.6.118 in-tree hmbird scheduler.
 *
 * Copyright (C) 2025 Oplus. All rights reserved.
 */
#ifndef __HMBIRD_CAMERA_H__
#define __HMBIRD_CAMERA_H__

int hmbird_camera_init(void);

/*
 * Return true when the camera pipeline is currently running behind its
 * deadline.  This is the C input the 6.12 userspace BPF scheduler reads
 * through hb_bpf_check_pipeline_delayed() before it raises
 * HMBIRD_CPUFREQ_CAMREA_BOOST_FLAG.
 */
int hmbird_camera_boost_wanted(void);

#endif /* __HMBIRD_CAMERA_H__ */
