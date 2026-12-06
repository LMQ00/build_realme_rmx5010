# 二代风驰：6.12 sched_ext 回移 + hmbird_II 模块

把一加15（6.12）的 sched_ext 内核侧回移到 RMX5010 的 6.6.118 源码，并基于
OnePlusOSS `vendor/oplus/kernel/cpu/sched_ext` 源码编译出
`oplus_bsp_sched_ext.ko`。

## 内容

```text
patch/sched_ext/
├── apply_sched_ext.sh              # 安装到内核树（幂等）
├── sched_ext_core.patch            # 对 6.6.118 现有文件的改动
├── core/                           # 新增的 6.12 文件
│   ├── ext.c                       # 6.12 kernel/sched/ext.c
│   ├── kernel_sched_ext.h          # 6.12 kernel/sched/ext.h
│   ├── include_linux_sched_ext.h   # 6.12 include/linux/sched/ext.h
│   ├── include_linux_sched_ext_ops.h  # sched_ext_ops（6.6 struct_ops 静态注册需要）
│   └── include_trace_events_sched_ext.h
├── module/                         # hmbird_II 模块源码（drivers/oplus/sched_ext）
└── SHA256SUMS
```

`apply_sched_ext.sh <内核树>` 做四件事：

1. 校验 `SHA256SUMS`；
2. 把 `core/` 拷成 `kernel/sched/ext.c`、`kernel/sched/ext.h`、
   `include/linux/sched/ext.h`、`include/trace/events/sched_ext.h`；
3. 用 `patch -p1` 应用 `sched_ext_core.patch`（已应用则跳过）；
4. 把 `module/` 拷到 `drivers/oplus/sched_ext/`，并在 `gki_defconfig` 追加
   `CONFIG_SCHED_CLASS_EXT=y`、`CONFIG_OPLUS_BSP_SCHED_EXT=m`。

## 回移的 sched_ext 核心

- `kernel/sched/ext.c`：6.12 的 7400 行 sched_ext 核心（DSQ、dispatch、
  ops enable/disable、kfunc、struct_ops、sysrq/debugfs、PM notifier）。
- `include/linux/sched/ext.h`：`sched_ext_entity`、DSQ/状态枚举。额外增加
  `struct scx_entity` 并内嵌进 `sched_ext_entity`，用于承载 hmbird_II 的
  `sched_prop`/cpuset 备份，避免依赖 6.12 的 `oplus_task_struct` ABI。
- `kernel/sched/ext.h`：调度类接入声明。
- sched core 接入（`sched_ext_core.patch`）：
  - `struct rq` 增加 `scx_rq`，`task_struct` 增加 `sched_ext_entity`；
  - 调度类顺序 `fair → hmbird → ext → idle`，`next_active_class()` 同时跳过
    未启用的 hmbird/ext；
  - `sched_fork/sched_cgroup_fork/sched_post_fork/sched_cancel_fork`、
    `__setscheduler_prio`、`scheduler_tick`、`__pick_next_task`、
    `sched_can_stop_tick`、`ttwu_queue_cond`、`sched_show_task`、CPU
    hotplug 接入；
  - 新增 `sched_deq_and_put_task()`/`sched_enq_and_set_task()` 和
    `check_class_changing()`（`switching_to` 回调）；
  - BPF：`struct bpf_struct_ops` 注册改为 6.6 的
    `bpf_struct_ops_types.h` 静态注册，`.reg/.unreg/.update` 去掉 6.12 的
    `bpf_link` 参数，`bpf_struct_ops_find()` 用 6.6 签名；
  - Android vendor hooks：补 `android_vh_task_should_scx`、
    `android_vh_scx_*`（enable/state/set_cpus_allowed/consider_migration/
    fix_prev_slice/task_switch_finish/restore_flags/switching_to_scx），
    供 hmbird_II 模块注册；
  - `update_curr_common()`、`update_other_load_avgs()`、`task_allowed_on_cpu()`
    等 6.12 辅助函数按 6.6 能力补齐。

### 与 6.12 的刻意差异

- `SCHED_EXT` 与 6.6 既有的 `SCHED_HMBIRD` 都等于 7；hmbird_II 的
  userspace 调度器把任务交给 vendor hook（`android_vh_task_should_scx`）
  强制进 ext class，因此不走独立的 policy 号。
- 6.6 没有 per-rq deadline server（`rq->fair_server`），
  `replenish_fair_dl_server()` 置空。
- 6.6 的 `put_prev_task()` 没有 next 参数，`put_prev_task_scx()` 不做
  `SCX_ENQ_LAST` 判定，统一按普通入队处理。
- 6.6 的 `check_class_changed()` 不是全局符号，本次提升为全局并在
  `switching_to` 回调里补 `scx_ops_enable_task()`。

## hmbird_II 模块

模块源码来自 OnePlusOSS
`android_kernel_modules_and_devicetree_oneplus_sm8850`
（`oneplus/sm8850_b_16.0.0_oneplus_15`）的
`vendor/oplus/kernel/cpu/sched_ext`，落到 `drivers/oplus/sched_ext/`，
Kbuild 编成 `oplus_bsp_sched_ext.ko`：

- kfunc：全部 `hb_bpf_*`（`register_btf_kfunc_id_set(BPF_PROG_TYPE_STRUCT_OPS)`
  和 `BPF_PROG_TYPE_TRACING`）；
- 频率调速器：`hmbird_II_freqgov.c`（`hmbird_freqgov` 与 sysfs
  `scaling_governor`）；
- 控制面：`/proc/hmbird_II/*`、`/proc/hmbird_Camera`、CameraScene、
  critical task monitor、shadow tick、minidump/dfx；
- DT 判定：`/soc/oplus,hmbird/config_type` 的 `type` 必须为 `HMBIRD_EXT`。

编译适配（都记在 `module/` 源码里）：

- include 统一为 `<kernel/sched/sched.h>`，Kbuild 加
  `-I$(srctree) -I$(srctree)/kernel/sched` 和模块目录；
- `-DOPLUS_BSP_SCHED_EXT_KO`：编译模块时不引入 6.6 in-tree hmbird 头，
  否则 `hmbird_switch_t`/`meta_desc_t` 等类型与模块自带 minidump 定义冲突；
- `get_oplus_ext_entity()` 改为取内嵌的 `p->scx.oplus`，不再依赖
  `oplus_task_struct`（6.6 里该结构没有 6.12 的 `cpus_mask_back/need_back`）；
- 6.6 没有 `oplus sched_assist` 模块的符号：`hb_bpf_task_inlock`/
  `hb_bpf_is_ux`/`hb_bpf_get_ux_state` 返回安全默认值，
  `hb_tracing_mark_write()` 用 `trace_printk` 兜底；
- `set_ttwu_callback()` 改为 `symbol_get()` 运行时解析，模块不再对
  `oplus_bsp_waker_identify.ko` 产生链接依赖；
- proc handler 的 `const struct ctl_table *` 按 6.6 改为 `struct ctl_table *`。

## 编译验证（本地，6.6.118 稀疏源码树）

```bash
# 1. 准备源码（cctv18 6.6.118，commit 2a4726b115）
# 2. 应用
bash patch/sched_ext/apply_sched_ext.sh <tree>
bash patch/sched_ext/apply_sched_ext.sh <tree>   # 第二次必须“已存在，跳过”

# 3. kernel/sched（带 CONFIG_SCHED_CLASS_EXT=y）
make -j16 ARCH=arm64 LLVM=1 HOSTCC=gcc O=out kernel/sched/
# → 退出码 0

# 4. 模块
make ARCH=arm64 LLVM=1 O=out modules_prepare
make -j16 ARCH=arm64 LLVM=1 O=out KBUILD_MODPOST_WARN=1 \
     M=drivers/oplus/sched_ext modules
# → oplus_bsp_sched_ext.ko
```

本地稀疏树没有完整 vmlinux，因此 modpost 用 `KBUILD_MODPOST_WARN=1` 跳过
未解析符号；CI 里先 `cp out/vmlinux.symvers out/Module.symvers` 再做真正的
modpost。`llvm-nm` 可确认模块里含 `hb_bpf_*`、`hmbird_II_init`、
`hmbird_freqgov_init` 等符号。

## CI

`.github/workflows/Build_rmx5010.yml` 新增输入 `enable_hmbird_ext`：

- `true`：应用本目录、跳过 Ace 6，构建后检查 `ext_sched_class`/
  `bpf_sched_ext_ops`/`scx_pre_fork`，编译并上传
  `hmbird_II_module_<device>`（`oplus_bsp_sched_ext.ko`）；
- `false`：保持原来的 Ace 6 路径不变。

## 风险（必读）

1. **KMI/ABI**：回移给 `task_struct`、`struct rq` 增加字段，并新增调度类。
   原厂预编译的厂商 KO（`oplus_bsp_sched_assist.ko`、
   `oplus_bsp_waker_identify.ko` 等）按 6.6 原布局编译，直接访问
   `task_struct`/`rq`/`oplus_task_struct` 的模块可能与新内核不兼容；
   本仓库的 CRC 预检只覆盖导出符号，不覆盖结构体偏移。
2. **调度栈替换**：6.6 原厂 `oplus_bsp_sched_ext.ko` 是 in-tree hmbird 的
   控制模块，与本次编出的同名模块不是同一实现；同机只能保留一个，刷入/侧载
   时必须替换，不能共存。
3. **sched_assist 功能降级**：`hb_bpf_task_inlock`、`hb_bpf_is_ux`、
   `hb_bpf_get_ux_state` 在没有 6.12 sched_assist/锁保护模块时返回 0，
   BPF 调度器的 UX/lock 感知失效；`set_ttwu_callback` 不存在时 ttwu 统计关闭。
4. **未验证运行期**：本仓库不刷机。调度切换、提频、sysctl、CameraScene
   等行为仍需真机验证；`/proc/hmbird_II` 出现且 `dmesg` 无
   `hmbird_prepare_and_check failed` 只能说明初始化路径走通。
5. **DTBO**：必须注入 `config_type=HMBIRD_EXT`（见
   `tools/dtbo/README.md`），否则模块 `hmbird_common_init()` 直接返回
   `-1`，不会注册 kfunc。
6. **用户态**：`libhmbirdm.so`/APEX 的管理器与云控不在本目录范围内。
