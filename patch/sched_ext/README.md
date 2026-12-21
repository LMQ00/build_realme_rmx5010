# 二代风驰：6.12 sched_ext 回移 + 内置 hmbird_II

把一加15（6.12）的 sched_ext 内核侧回移到 RMX5010 的 6.6.118 源码，并基于
OnePlusOSS `vendor/oplus/kernel/cpu/sched_ext` 源码把 hmbird_II
**编进 vmlinux**（`CONFIG_OPLUS_BSP_SCHED_EXT=y`），不再产出独立 KO。

## 内容

```text
patch/sched_ext/
├── apply_sched_ext.sh              # 安装到内核树（幂等）
├── sched_ext_core.patch            # 对 6.6.118 现有文件的改动
├── sched_ext_hmbird_off.patch      # 让 sched_fork/scheduler_tick 在 CONFIG_HMBIRD_SCHED=n 下可用
├── sched_ext_layout.patch          # 把 scx 字段挪到 task_struct/rq 末尾（保 vendor KO 偏移）
├── vendor_ko_force_load.patch      # check_version() 的 CRC mismatch 改为强制加载（taint）
├── bpf_core_kfuncs.patch           # 6.6 补 bpf_iter_bits*/bpf_cpumask_weight（hmbird BPF 调度器要用）
├── verifier_subprog_args.patch     # 6.6 补 6.12 的静态子程序指针参数 / 子程序 RCU 退出语义
├── lpm_disallow_hook.patch         # 17.0 LPM 消费 hook（android_vh_scx_sched_lpm_disallowed_time）
├── game_opt_hooks.patch            # 原厂 game_opt.ko 需要的两个 scx tracepoint 声明与导出
├── vendor_gameopt_crc.tsv          # 原厂 game_opt.ko 的 __versions 期望 CRC 表
├── core/                           # 新增的 6.12 文件
│   ├── ext.c                       # 6.12 kernel/sched/ext.c
│   ├── kernel_sched_ext.h          # 6.12 kernel/sched/ext.h
│   ├── include_linux_sched_ext.h   # 6.12 include/linux/sched/ext.h
│   ├── include_linux_sched_ext_ops.h  # sched_ext_ops（6.6 struct_ops 静态注册需要）
│   └── include_trace_events_sched_ext.h
├── module/                         # hmbird_II 源码（编进 drivers/oplus/sched_ext）
├── RUNTIME.md                      # 运行期调用链 / 场景 / 真机生效判定与差距
├── ROLLBACK_DOUBLE_ADD.md          # D 基线 attach 回滚 double list_add 的根因、反汇编对位与修法
├── SCX_DISPATCH_STARVE.md          # scx 窗口普通任务不派发（6.6 balance 范围漏 ext）的根因与修法
└── SHA256SUMS

# WALT 共存（独立目录）
patch/walt612/                      # 6.12 kernel/sched/walt 进树，取代厂商 sched-walt.ko
├── README.md                       # 移植口径 / 厂商 KO 处置 / 6.6 适配
└── WALT_VERIFY.md                  # 真机只读取证（SYSTEM_LAST_KMSG + bootreason）
```

`apply_sched_ext.sh <内核树>` 做的事：

1. 校验 `SHA256SUMS`；
2. 把 `core/` 拷成 `kernel/sched/ext.c`、`kernel/sched/ext.h`、
   `include/linux/sched/ext.h`、`include/trace/events/sched_ext.h`；
3. 用 `patch -p1` 应用 `sched_ext_core.patch`（已应用则跳过）；
4. 用 `sched_ext_hmbird_off.patch` 把 `sched_fork` 的 ext 类选择和
   `scheduler_tick` 的收尾括号从 `CONFIG_HMBIRD_SCHED` 里解耦，保证
   HMBIRD 关闭时 ext 类仍会被选中、代码也能编译；
5. 用 `sched_ext_layout.patch` 把 `task_struct.scx` 和 `struct rq.scx`
   移到两个结构体的末尾：只增加大小，不移动既有字段，让 stock vendor_boot
   里的 KO 读到的偏移不变；
6. 用 `vendor_ko_force_load.patch` 把 `check_version()` 的 CRC mismatch 从
   `-ENOEXEC` 改成 `try_to_force_load()`（taint，要求
   `CONFIG_MODULE_FORCE_LOAD=y`）；
7. 用 `bpf_core_kfuncs.patch` 给 6.6.118 补 `bpf_iter_bits_{new,next,destroy}`
   和 `bpf_cpumask_weight`：一加 15 的 `libhmbird_v1/v2.so` 与
   `libhmbirdm.so` 内嵌的 BPF 调度器都会调用这四个 kfunc，6.6 原树只有
   `bpf_iter_num_*` 和其余 `bpf_cpumask_*`，缺了会在 verifier 阶段报
   unknown kfunc；
7.1 用 `verifier_subprog_args.patch` 补 6.12 的两条 verifier 语义：静态
   子程序可按 BTF 类型接收指针参数；RCU/spin lock 只在最外层退出检查。
   v2 的 `multimedia_select_cpu` 和 `hmbird_II` 子程序缺这两条会 -22。
7.1a 用 `lpm_disallow_hook.patch` 补 `android_vh_scx_sched_lpm_disallowed_time`；
   用 `game_opt_hooks.patch` 补原厂 `oplus_bsp_game_opt.ko` 注册的
   `android_vh_scx_select_cpu_dfl` 与 `android_vh_check_preempt_curr_scx`
   声明并在 `kernel/sched/vendor_hooks.c` 导出；core/ext.c 在
   `scx_select_cpu_dfl()` 里询问首选取核、在 `wakeup_preempt_scx()` 里询问
   是否立即抢占；5049 另在 `wakeup_preempt_scx()` 增加
   `!preempt && rt_prio(p->prio) && p->prio < rq->curr->prio` 的 core RT 唤醒抢占回退
   （hmbird_II 用 `prio > 10` 把 RT 音频/BT 线程收入 ext，而 game_opt
   critical_task 不含音频 tid；不回退则 RT 线程唤醒无法抢占游戏 CFS 任务）。
   原厂 sched_ext KO 与本树 genksyms 算出的两个
   `__tracepoint_*` CRC 不同，CI 在链接后用
   `tools/walt/align_export_crc.py --crc-table patch/sched_ext/vendor_gameopt_crc.tsv`
   对齐 `__kcrctab_gpl` 并重新 objcopy 出 Image（同时 `--check` vmlinux/Image）。
7.2 WALT 共存不再走 hook guard，改为把 6.12 WALT 源码并进内核：
   `patch/walt612/apply_walt612.sh` 在 `apply_sched_ext.sh` 之后执行，
   安装 `kernel/sched/walt/`、打开 `CONFIG_SCHED_WALT=y` 与
   `CONFIG_OPLUS_FEATURE_SCHED_EXT=y`，并让厂商 `sched_walt.ko` 空心化
   （insmod 成功、跳过 init、摘掉导出，避免 libmodprobe 硬依赖断链）；
   详见 [../walt612/README.md](../walt612/README.md)；
8. 把 `module/` 拷到 `drivers/oplus/sched_ext/`，并在 `gki_defconfig` 打开
   `CONFIG_SCHED_CLASS_EXT=y`、`CONFIG_OPLUS_BSP_SCHED_EXT=y`（编进
   vmlinux，`late_initcall`）、`CONFIG_MODULE_FORCE_LOAD=y`，关闭
   `CONFIG_HMBIRD_SCHED`（hmbird_II 自己注册 `hmbird` governor，in-tree
   再注册会 `-EEXIST`）。

第二次运行时靠 `sched_cancel_fork` / `pre_forked __maybe_unused` /
结构体末尾位置 / `RMX5010 sched_ext path` 注释判断已应用，不会重复打补丁。
WALT 目录由 `patch/walt612/apply_walt612.sh` 单独幂等安装。

## 回移的 sched_ext 核心

- `kernel/sched/ext.c`：6.12 的 7400 行 sched_ext 核心（DSQ、dispatch、
  ops enable/disable、kfunc、struct_ops、sysrq/debugfs、PM notifier）。
- `include/linux/sched/ext.h`：`sched_ext_entity`、DSQ/状态枚举。额外增加
  `struct scx_entity` 并内嵌进 `sched_ext_entity`，用于承载 hmbird_II 的
  `sched_prop`/cpuset 备份，避免依赖 6.12 的 `oplus_task_struct` ABI。
- `kernel/sched/ext.h`：调度类接入声明。
- sched core 接入（`sched_ext_core.patch`）：
  - `struct rq` 增加 `scx_rq`，`task_struct` 增加 `sched_ext_entity`；
  - 调度类顺序 `fair → hmbird → ext → idle`，`next_active_class()` 跳过
    未启用的 ext；`put_prev_task_balance()` 在 `CONFIG_SCHED_CLASS_EXT` 下
    仅在 `scx_enabled()` 时把低于 ext 的 prev（idle）钳到 ext 起点，并在
    `scx_switched_all()` 时跳过 fair，保证每次调度（含 idle 唤醒/RT 退出）
    都先跑 `balance_scx()` → `ops.dispatch()`；scx 未启用时不改变起点；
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
    供内置 hmbird_II 注册；
  - `update_curr_common()`、`update_other_load_avgs()`、`task_allowed_on_cpu()`
    等 6.12 辅助函数按 6.6 能力补齐；
  - verifier 补 `KF_RCU_PROTECTED`：`mark_stack_slots_iter()` 按是否在 RCU
    临界区把 iterator 栈槽标成 `MEM_RCU`/`PTR_UNTRUSTED`，
    `bpf_iter_scx_dsq_next()` 据此把返回的 task 指针标成 `MEM_RCU`，
    避免在 RCU 临界区外持有/解引用 DSQ 里的 task。

### 与 6.12 的刻意差异

- `SCHED_EXT` 与 6.6 既有的 `SCHED_HMBIRD` 都等于 7；hmbird_II 的
  userspace 调度器把任务交给 vendor hook（`android_vh_task_should_scx`）
  强制进 ext class，因此不走独立的 policy 号。
- 6.6 没有 per-rq deadline server（`rq->fair_server`），
  `replenish_fair_dl_server()` 置空。
- 6.6 的 `put_prev_task()` 没有 next 参数，`put_prev_task_scx()` 用
  “local DSQ 为空”代替 6.12 的 `sched_class_above(&ext_sched_class,
  next->sched_class)` 判定，为空时向 `ops.enqueue()` 传 `SCX_ENQ_LAST`；
  这也是 OPLUS 6.6.118 自带 sched_ext 回移的做法。`switch_class()` 的
  `cpu_release` 通知同样依赖 next，6.6 路径不发。
- 6.6 的 `check_class_changed()` 不是全局符号，本次提升为全局并在
  `switching_to` 回调里补 `scx_ops_enable_task()`。

## 内置 hmbird_II

源码来自 OnePlusOSS
`android_kernel_modules_and_devicetree_oneplus_sm8850`
（`oneplus/sm8850_b_16.0.0_oneplus_15`）的
`vendor/oplus/kernel/cpu/sched_ext`，落到 `drivers/oplus/sched_ext/`，
Kbuild 以 `CONFIG_OPLUS_BSP_SCHED_EXT=y` 编进 vmlinux：

- kfunc：全部 `hb_bpf_*`（`register_btf_kfunc_id_set(BPF_PROG_TYPE_STRUCT_OPS)`
  和 `BPF_PROG_TYPE_TRACING`）；
- 频率调速器：`hmbird_II_freqgov.c`（`hmbird_freqgov` 与 sysfs
  `scaling_governor`）；
- 控制面：`/proc/sys/hmbird_II/*`、`/proc/sys/hmbird_Camera`、CameraScene、
  critical task monitor、shadow tick、minidump/dfx；
- 17.0 用户态补点（2026-12-11）：`/proc/sys/hmbird_II/uclamp_ctrl`、
  `/proc/sys/hmbird_Camera/{camera_sub_scene,kswapd0_boost}`、
  `/proc/oplus_hmbird/params_backup`、`policyN/hmbird/soft_freq_min_ua`，
  以及 7 个 17.0 `hb_bpf_*` kfunc 与 6 个 tp_btf tracepoint；语义和降级项见
  [RUNTIME.md](RUNTIME.md#510-17-0-managerlibhmbirdmso切换与内核补点2026-12-11)；
- DT 判定：`/soc/oplus,hmbird/config_type` 的 `type` 必须为 `HMBIRD_EXT`。

编译适配（都记在 `module/` 源码里）：

- include 统一为 `<kernel/sched/sched.h>`，Kbuild 加
  `-I$(srctree) -I$(srctree)/kernel/sched` 和模块目录；
- `-DOPLUS_BSP_SCHED_EXT_KO`：编译模块时不引入 6.6 in-tree hmbird 头，
  否则 `hmbird_switch_t`/`meta_desc_t` 等类型与模块自带 minidump 定义冲突；
- `get_oplus_ext_entity()` 改为取内嵌的 `p->scx.oplus`，不再依赖
  `oplus_task_struct`（6.6 里该结构没有 6.12 的 `cpus_mask_back/need_back`）；
- 6.6 没有 `oplus sched_assist` 的导出符号：`hb_bpf_is_ux`/
  `hb_bpf_get_ux_state` 直接读取 RMX5010 原厂 `oplus_task_struct`
  （`task->android_oem_data1[0]`，+0x78/+0x7c）的 UX 状态，并在 BPF
  ops.init 解析 `global_sched_assist_enabled` 做与 stock 一致的开关门控；
  `hb_bpf_task_inlock` 仍返回 `false`，`hb_tracing_mark_write()` 用
  `trace_printk` 兜底；
- `set_ttwu_callback()` 改为 `symbol_get()` 运行时解析，模块不再对
  `oplus_bsp_waker_identify.ko` 产生链接依赖；
- Kbuild 显式加 `-DCONFIG_OPLUS_SYSTEM_KERNEL_QCOM`：模块用这个配置区分
  QCOM/MTK，`move_entity()` 的 RT↔ext 切换处理和
  `android_vh_scx_restore_flags` 注册都在 QCOM 分支里；RMX5010 是 QCOM，
  不定义会把这些逻辑整段编掉；
- proc handler 的 `const struct ctl_table *` 按 6.6 改为 `struct ctl_table *`。

## 编译验证（Docker，完整 6.6.118 源码树）

按项目要求不在宿主机裸编译，验证全部在 Docker 里跑。镜像定义见
`docker/Dockerfile`（Ubuntu 24.04 + clang/lld 18 + pahole/dtc，与 CI 的
clang 18 对齐）：

```bash
docker build -t rmx-kbuild:clang18 patch/sched_ext/docker
# 该 Dockerfile 已实测可构建（Ubuntu 24.04 + clang 18.1.3，apt 用 HTTP 镜像，
# 先装 ca-certificates 再使用；本地镜像名 rmx-kbuild:verify 验证过模块构建）

# 完整源码：cctv18 6.6.118，commit 2a4726b115（CI 用的同一归档）
bash patch/sched_ext/apply_sched_ext.sh <tree>
bash patch/sched_ext/apply_sched_ext.sh <tree>   # 第二次输出“已存在，跳过”

docker run --rm -v <tree>:/work -w /work rmx-kbuild:clang18 bash -lc '
  export PATH=/usr/lib/llvm-18/bin:$PATH
  make ARCH=arm64 LLVM=1 HOSTCC=gcc HOSTCXX=g++ O=out \
       KCFLAGS+=-O2 KCFLAGS+=-Wno-error gki_defconfig
  make -j8 ARCH=arm64 LLVM=1 HOSTCC=gcc HOSTCXX=g++ O=out \
       KCFLAGS+=-O2 KCFLAGS+=-Wno-error Image
'
```

结果（本仓库本轮实测）：

- `gki_defconfig`、`Image` 退出码 0，`out/System.map` 含 `ext_sched_class`、
  `bpf_sched_ext_ops`、`scx_pre_fork`；
- `kernel/bpf/bpf_struct_ops.o` 单独重编通过（`sched_ext_ops` 的完整类型在
  `include/linux/sched/ext_ops.h`，避免 6.6 静态注册看不到类型）；
- 因为 hmbird_II 现在 `CONFIG_OPLUS_BSP_SCHED_EXT=y` 编进 vmlinux，不再有
  `oplus_bsp_sched_ext.ko`；构建只跑 `Image`；
- `out/System.map` 可确认 `hb_bpf_cfg_coefficient_get`、`hb_bpf_task_prio_type`、
  `hmbird_prepare_and_check` 等内置符号；CI 对这些符号做断言；
- `kernel/bpf/verifier.o` 在补 `KF_RCU_PROTECTED` 后单独重编通过。

踩到并修掉的两个真实 modpost 缺口（都已进 `sched_ext_core.patch`）：

1. 6.6.118 的 `arch/arm64/kernel/cpufeature.c` 没有导出
   `arm64_mismatched_32bit_el0`，而模块里的 `task_cpu_possible_mask()` 内联会
   引用它 → 补 `EXPORT_SYMBOL_GPL`（与 OnePlus 6.12 一致）；
2. clang 默认生成 outline atomics，模块会引用 libgcc 的
   `__aarch64_cas*`（内核没有这些符号）→ 在 `arch/arm64/Makefile` 加
   `-mno-outline-atomics`（新内核的常规做法）。

## CI

`.github/workflows/Build_rmx5010.yml` 新增输入 `enable_hmbird_ext`：

- `true`：应用本目录、跳过 Ace 6，构建后检查 `ext_sched_class`/
  `bpf_sched_ext_ops`/`scx_pre_fork`，ABI precheck 以告警（continue-on-error）
  方式运行，并检查 `out/.config` 里 `CONFIG_MODULE_FORCE_LOAD=y`、
  `# CONFIG_HMBIRD_SCHED is not set`，以及 `task_struct.scx` 在结构体末尾；
  并断言 `CONFIG_OPLUS_BSP_SCHED_EXT=y` 与 System.map 里的内置
  `hb_bpf_*`/`hmbird_prepare_and_check` 符号；不再上传 hmbird_II 模块。
  该路径不启用 in-tree hmbird，LZ4KDS
  步骤里的 `LZ4KDS_HMBIRD_SELECT_GUARD` 检查会跳过（guard 是 Ace 6
  hmbird 的选择保护，此路径不使用 in-tree hmbird）；
- `false`：保持原来的 Ace 6 路径不变。

另外，`Check sched_ext symbols` 步骤现在还会静态核对 D 基线回滚双插闸门
（见 [ROLLBACK_DOUBLE_ADD.md](ROLLBACK_DOUBLE_ADD.md)）：`kernel/sched/fair.c`
里 `trace_android_rvh_replace_next_task_fair()` 只允许出现在
`fair_pick_replace_next_task()` 里，且该 wrapper 必须带 `!scx_enabled()`
判据；`pick_next_task_fair()` 的 `done` 路径 `list_move` 必须有
`if (p->se.on_rq)` 守卫。任一不满足 CI 直接失败。

同一检查步骤还固定了 scx 普通任务派发闸门（见
[SCX_DISPATCH_STARVE.md](SCX_DISPATCH_STARVE.md)）：
`kernel/sched/core.c` 的 `put_prev_task_balance()` 在
`CONFIG_SCHED_CLASS_EXT` 下必须在 `scx_enabled() && prev->sched_class >
&ext_sched_class` 时钳到 `&ext_sched_class` 起点（未启用时不起点 ext），
同一 balance 循环必须在 `scx_switched_all()` 时跳过 fair；同时保留
idle kick 闸门：`ext.c` 的 `scx_kick_cpu_if_idle()` 必须走
`scx_bpf_kick_cpu(cpu, SCX_KICK_IDLE)`，`hb_bpf_kick_cpu_if_idle()` 必须调用
它，不能退回空实现。

## 可刷组合（vendor KO 强制加载 + 内置 hmbird_II）

`tools/flash/build_flash_kit.py` 把下面三件产物组装成一个目录并生成
`FLASH.md`：

| 文件 | 生成方式 | 落点 |
|---|---|---|
| `dtbo_hmbird_ext.img` | `tools/dtbo/patch_hmbird_dtbo.py` 注入 `HMBIRD_OGKI` + `HMBIRD_EXT` | `fastboot flash dtbo` |
| `AK3_...zip` | CI `enable_hmbird_ext=true` 产物 | AK3 刷 boot/init_boot |
| `hmbird_userspace_ksu-6.6.118.zip` | `tools/hmbird/build_userspace_module.py` | KernelSU 管理器，boot_completed 启动 manager；不写分区 |

hmbird_II 已编进内核，不需要侧载 KO；原厂 vendor_boot 的同名
`oplus_bsp_sched_ext.ko` 在 sched_ext 内核上会因缺 `hmbird_sched_class` 等
符号加载失败，不会和内置实现抢名字。

### 基线证据（真机已开机）

用户提供的 `AK3_35262_realme_GT7pro_BakaSU.zip` /
`dtbo_hmbird_full_fit.img` / `LZ4KDS_module_realme_GT7pro.zip` 已在真机刷入
开机，分析结果：

- 内核版本串 `6.6.118-android15-8-g9bc34d5b0c79-abogki537459655-4k`，
  构建时间 `Wed Jul 22 09:32:35 UTC 2026`；其自带 LZ4KDS KO 的
  `__versions` 里 `module_layout=0x4e276f37`，`wake_up_process=0xa9b03a93`、
  `set_cpus_allowed_ptr=0x1f57234f`、`sched_show_task=0x9d154c19`，与设备
  原厂 KO 完全一致。**这是不开 sched_ext 的 Ace 6 内核**，不是本目录的 ABI。
- dtbo 只在 0x6018 的两个 entry 注入 `version_type=HMBIRD_OGKI`（fragment@147），
  没有 `config_type`；所以基线只验证了 Ace 6 in-tree 风驰。
- LZ4KDS 是外层 artifact 里套 `lz4kds-ksu-6.6.118.zip` 的 KernelSU 模块，
  early-init bind mount 接管 zram，不改分区。

本目录的 sched_ext 内核实测 `module_layout=0xabd4257a`，与 stock 不同；因此
`vendor_ko_force_load.patch` + `CONFIG_MODULE_FORCE_LOAD=y` 是开机必需项，
且开机后 `/proc/sys/kernel/tainted` 非 0 是预期现象。

## 启动期崩溃修复（2026-12-09 补回）

本分支此前缺少 `sl-fix-boot-failure` 里的首启修复，`enable_hmbird_ext=true`
的内核刷入后会无限重启（卡在 `init` 之前）。现已补回三处：

1. `kernel/sched/core.c` 的 `sched_init()`：`CONFIG_SCHED_CLASS_EXT=y` 且
   `CONFIG_HMBIRD_SCHED=n` 时不再走旧的
   `BUG_ON(&idle_sched_class != &fair_sched_class + 1 ...)`；ext 类插在
   fair 和 idle 之间，类地址不连续，会 `kernel BUG at kernel/sched/core.c`。
   改成 `#elif defined(CONFIG_SCHED_CLASS_EXT)` 下的 WARN 检查。
2. `kernel/sched/sched.h` 的 `for_class_range()`：`!scx_enabled()` 时跳过
   `ext_sched_class`，避免 `put_prev_task_balance()` 调 `balance_scx()` 去
   解引用 `scx_ops_enable()` 还没分配的 `global_dsqs`。
3. `task_struct.scx` 放到 `thread_struct` 之后（整个结构体最后），既有字段
   （含 `thread`）偏移不变；旧版放在 `thread` 前面会移动 `thread` 偏移。

CI 已加源码断言；QEMU 复现记录见
[sl-fix-boot-failure 分支的说明](https://github.com/LMQ00/build_realme_rmx5010/commit/e06b778)：
修复前两个 panic 都在 `init` 之前，修复后能走到 `Run /init`。

## 16.0 与 17.0 用户态：先用哪个

两版一加 15 固件解出的插件不是同一套：16.0.10.502 用
`system_ext/lib64/libhmbird_v1.so`/`libhmbird_v2.so`，17.0.1.201 用
`vendor.oplus.hmbird.apex` 里的 `libhmbirdm.so`。本仓库 16.0 模块的
`hb_bpf_*` 与 16.0 v1 **完全对齐（差集为空）**，16.0 v2 差 8 个，17.0 差 15 个；
三者的共同前提是本轮补的 `bpf_iter_bits*` + `bpf_cpumask_weight`。

16.0 v1 同样带 `hmbird_II_ops`/`multimedia_ops`/`CameraScene_ops` 三套 BPF
调度器，但 v2 在这三个 object 里加了 per-CPU DSQ（`hmbird_create_pcp_dsq`、
`pcp_dsqc_id_to_idx`）、超时扫描（`scan_timeout_dsqs`）、`cpu_cluster_id`、
`btf_hb_sched_switch`，17 再往上有 camera subscene/uclamp/feature_params。
所以 v1 落后的是调度器内部机制 + 调参，不只是“调参/新场景”。本轮按“要 v2”
的决定，在模块里补了 v2 多用的 8 个 `hb_bpf_*` 和
`busy_pct`/`feature`/`scx_enabled`/`qos_min_boost_khz` 入口，用户态构建器
默认打 `libhmbird_v2.so`；实现与降级项见
[RUNTIME.md](RUNTIME.md#51-v2-kfunc-的实现与降级项)。

## 运行期：调频到底有没有在跑（2026-12-09 真机只读采集）

`hmbird` governor 注册成功不等于在调频。真机（RMX5010，6.6.118，sched_ext 内核 +
内置 hmbird_II + HMBIRD_EXT dtbo）实测：

- `/proc/sys/hmbird_II`、`/proc/sys/hmbird_Camera`、`ext_sched_class`、模块都在；
  `scaling_available_governors` 含 `hmbird`；
- 但 `scaling_governor=walt`、`hmbird_manager_register=none`、
  `oplusHmbirdBpfManager` 未运行、没有 BPF struct_ops；
- realme 原厂只有 manager 壳，没有 `libhmbirdm.so`/`vendor.oplus.hmbird.apex`；
  manager 的 rc 又只在 `ro.kernel.version=6.12/6.18` 时启动。

也就是说现在**只有调速器注册，没有调速器在工作**，风驰调度也没启用。调用链、
场景表、与一加 15 17.0.1 用户态的 kfunc/`bpf_iter_bits` 差距，以及继续移植的顺序，
见 [RUNTIME.md](RUNTIME.md)。

只读判定命令（不写 sysctl、不加载模块、不启动服务）：

```bash
adb shell su -c 'sh -s' < tools/hmbird/verify_hmbird.sh
```

## 与 WALT 的共存（patch/walt612，取代旧的 hook guard）

6.12 的 `kernel/sched/walt` 在 ravg/放置路径上有 21 处 `task_on_scx()` 过滤。
2026-12-12 的真机 panic（`fixup_cumulative_runnable_avg ← update_history ←
walt_update_task_ravg ← walt_irq_work`）证明厂商预编译 `sched-walt.ko`
的 irq_work 内部路径盖不到，所以本仓库改为：

1. 把 6.12 WALT 源码按需并入 `kernel/sched/walt/`，编进 vmlinux
   （`CONFIG_SCHED_WALT=y`），过滤用 6.12 原样的
   `CONFIG_OPLUS_FEATURE_SCHED_EXT`；
2. `kernel/module/main.c` 让厂商 `sched_walt` 空心化（清空 init/exit、摘掉
   导出表）；vendor_boot 的 `modules.dep` 把它硬挂在 `ufs_qcom` 等模块上，
   不能让它 insmod 失败；这样也避免两套 WALT 共用
   `walt_task_struct`/`walt_rq`/`walt` governor；
3. 结构体布局按“6.6 前缀不动、6.12 新字段追加到末尾”适配，导出
   `sched_ravg_window`/`waltgov_cb_data`/`walt_trig_cpufreq_update` 等厂商
   KO 依赖的符号。

旧的 `walt_scx_guards.patch` 已删除（它只盖内核核心的 vendor hook 调用点，
对 KO 内部的 `walt_irq_work` 路径无效）；`WALT_VERIFY.md` 也移到
[../walt612/WALT_VERIFY.md](../walt612/WALT_VERIFY.md)。移植口径、逐文件
6.6 适配、厂商 KO 影响面见 [../walt612/README.md](../walt612/README.md)。

## D 基线：attach 回滚的 `list_add double add`（2026-12-14）

D 保留 stock `sched-walt.ko`（不空心化）时，它把 fair 的 next-task 选择
转发给同样没有 `task_on_scx()` 过滤的 stock `sched_assist.ko`；后者会把
已经被 sched_ext 接管的 ext 任务交给 fair，`pick_next_task_fair()` 的
`done` 路径把这个 `se->on_rq == 0` 的 `group_node` `list_move()` 进
`rq->cfs_tasks`。回滚时 `enqueue_task_fair() -> account_entity_enqueue()`
对同一节点再 `list_add()` → `lib/list_debug.c` 的
`list_add double add` panic。

修法（`sched_ext_core.patch`，`kernel/sched/fair.c`）：`scx_enabled()` 时
跳过厂商 next-task 替换钩子（`fair_pick_replace_next_task()`）；同时把
fair 的 MRU `list_move` 收在 `if (p->se.on_rq)` 里，并对 ext 任务留一次
`WARN_ON_ONCE`。不 attach 的日常使用不变。反汇编对位、排除项、以后同类
问题的查法和上机验证顺序见
[ROLLBACK_DOUBLE_ADD.md](ROLLBACK_DOUBLE_ADD.md)。

## scx 窗口普通 SCHED_OTHER 任务不派发（2026-12-15）

现象：scx 开启窗口内普通 `SCHED_OTHER` 任务整段得不到调度，只有 RT 类
（manager `SCHED_FIFO 89` 看门狗）还能跑，5s 看门狗自动 detach。

第一版归因（idle kick）已被真机复测推翻：反汇编 + BTF.ext 行号对位确认
`hb_bpf_kick_cpu_if_idle()` 只在 `hmbird_II_enqueue` 内联的 top-app boost
路径（`hmbird_II.bpf.c:95-155`，要求 `top_app_boost` 非 0 且
`is_top_app(p) && demand_scaled > topapp_boost_tbl[0].demand`）调用，
`topapp_boost` 默认 0，普通任务 enqueue 根本不经过它；普通任务走
per-cluster 用户 DSQ，靠 `hmbird_II_dispatch` → `scx_bpf_consume()` 搬到
local DSQ。

真正根因：6.6 core 的 `put_prev_task_balance()` 在
`CONFIG_HMBIRD_SCHED=n` 下走 `for_class_range(class, prev->sched_class,
&idle_sched_class)`，prev 是 idle 时起点==终点，循环为空，`balance_scx()`
根本不被调用；同时 balance 循环没在 `scx_switched_all()` 时跳过 fair，
`balance_fair()` 见 `rq->nr_running`（含 ext 任务）返回 1 就 break，也会截断
`balance_scx()`。`ext_sched_class.pick_next_task` 只从 local DSQ
取任务，不负责 dispatch，于是 per-cluster DSQ 里的普通任务永远不被消费。

修法：`put_prev_task_balance()` 在 `CONFIG_SCHED_CLASS_EXT` 下把
`prev->sched_class > &ext_sched_class` 钳到 `&ext_sched_class` 起点；
balance 循环在 `scx_switched_all()` 时跳过 fair。idle-kick 的
`SCX_KICK_IDLE` 实现保留（top-app boost 路径语义正确）。根因证据、反汇编
对位、验证路径与残留风险见
[SCX_DISPATCH_STARVE.md](SCX_DISPATCH_STARVE.md)。

## game_opt tracepoint（2026-12-16）

真机 SELinux 修复后 gameopt 能发 hmbird type=1，但 FreqControl 因
`/proc/game_opt` 不存在失败并立即发 type=2 detach。根因链：

- 原厂 `oplus_bsp_game_opt.ko` 的 189 个 UND 中只缺
  `__tracepoint_android_vh_scx_select_cpu_dfl` 与
  `__tracepoint_android_vh_check_preempt_curr_scx`；这两个在原厂由
  `oplus_bsp_sched_ext.ko` 定义并导出，内置 hmbird_II 取代厂商 sched_ext
  后缺失。
- 本目录用 `game_opt_hooks.patch` 在 `include/trace/hooks/sched.h` 补
  `DECLARE_HOOK`，在 `kernel/sched/vendor_hooks.c` 用
  `EXPORT_TRACEPOINT_SYMBOL_GPL` 导出；`core/ext.c` 的
  `scx_select_cpu_dfl()` 消费 `(task_struct *p, int *cpu)`，
  `wakeup_preempt_scx()` 消费 `(struct rq *rq, struct task_struct *p,
  int wake_flags, int *preempt)`。厂商 game_opt 注册的 probe 参数位置与
  原厂 sched_ext 调用点一致。
- 5049 单变量（H2）：`hmbird_II` 的 `android_vh_task_should_scx()` 用
  `prio > 10` 把 FIFO 音频/BT 线程（FastMixer p->prio 96、AudioOut_D 98、
  bt_main_thread 98、sgame AudioTrack 97）收入 ext；game_opt 的
  `critical_task` 不含这些音频 tid，`android_vh_check_preempt_curr_scx`
  返回 preempt=0，而 BPF 对 sched_prop=0 的 RT 任务在 select_cpu 里把
  task_ctx->prio_type 置 -1、enqueue 不 resched_curr。于是 RT 音频线程
  唤醒后不能抢占正在运行的游戏 CFS 任务，只能等下一次 tick/dispatch，
  对应实测 HAL write 32–36ms timeout。`wakeup_preempt_scx()` 在 game_opt
  hook 之后补 `if (!preempt && rt_prio(p->prio) && p->prio < rq->curr->prio)
  resched_curr(rq)`（并 `pr_info_once` 打出首次
  `sched_ext: RT wakeup preempt` 便于真机确认），**不改变 RT/BT 线程的
  sched_class**，不重复 5046 全 RT 豁免导致的 runnable/DSQ 记账变化。
- 5050 单变量（H2 续）：5049 真机 14min attach 无 stall、RT wakeup preempt
  路径已触发，但 HAL write timeout 未减少（output13 32–36ms，HAL writer/rt3
  schedstat wait 最大 85–125ms）——RT 任务虽被唤醒抢占，仍要经 BPF 全局 RT
  DSQ 排队/ops.dispatch 拉取。`do_enqueue_task()` 对 `rt_prio(p->prio)` 的 ext
  任务改走 `hmbird_rt_enqueue_local()`：直接插入目标 rq 的 local DSQ（唤醒、
  迁移和 put_prev 重入队都按 rtprio 升序插到第一个更低优先级任务前，同 prio
  用严格 `>` 插在同 prio 之后保持 FIFO/轮转，避免 put_prev 前 balance_one
  已放入的 CFS 任务造成优先级反转），slice=4ms；若当前是 ext 的 CFS/低优 RT（`p->prio
  < rq->curr->prio`）则清当前 slice 并 `resched_curr()`。**不改 sched_class、
  不把 RT/BT 排除出 ext**（避免 5046 式 runnable/DSQ 记账变化），BPF 的
  select_cpu/runnable/running/stopping/tick 仍照常调用；5049 的
  `pr_info_once` 改为累计计数限频日志（首次 + 每 5s 输出 `#count`）。
- CRC：原厂 `oplus_bsp_game_opt.ko` 的 `__versions` 期望
  `__tracepoint_android_vh_scx_select_cpu_dfl=0x76ea25e7`、
  `__tracepoint_android_vh_check_preempt_curr_scx=0x890e50b1`；本树 genksyms
  算出 `0x88476e06`/`0xd8535ade`（与 lpm hook 一样受声明/配置影响）。
  `vendor_gameopt_crc.tsv` 记录期望值，CI 的 “Align game_opt tracepoint export
  CRCs” 步骤只改写 `__kcrctab_gpl` 的 4 字节 CRC 并用 llvm-objcopy 从改写后的
  vmlinux 重新生成 Image，再由 `Check sched_ext symbols` 的 `--check` 同时校验
  vmlinux 与 Image。不要把 `make Image` 放在改写之后（会重新 link 覆盖）。
- 加载：原厂 `vendor_dlkm/lib/modules/modules.dep` 里 game_opt 依赖
  `oplus_bsp_sched_ext`，libmodprobe 可能因同名依赖失败而跳过 game_opt。
  KernelSU 用户态模块 `hmbird_userspace` 的 `post-fs-data.sh` 与 `run.sh`
  现在绕过 modprobe，显式 `insmod` 原厂
  `/vendor_dlkm/lib/modules/oplus_bsp_game_opt.ko`（兼容
  `/vendor/lib/modules/oplus_bsp_game_opt.ko`），**不加载**冲突的厂商
  `oplus_bsp_sched_ext.ko`；`initrc` 服务增加 `SYS_MODULE` 能力，日志见
  `/data/adb/modules/hmbird_userspace/game_opt.log`。
- 模块模板的 `sepolicy.rule` 保留 3240e2d 的修复：KernelSU 语法
  `allow ... dir/file ...`（无冒号），以及
  `allow hal_gameopt_oplus_aidl default_android_service service_manager find;`、
  `allow hal_gameopt_oplus_aidl ksu binder { call transfer };`、
  `allow ksu hal_gameopt_oplus_aidl binder { call transfer };`；避免新整包覆盖
  设备上已应用的最小 SELinux 修复。
- 真机待验证（本轮不改设备）：`insmod` 后 dmesg 无 `Unknown symbol` /
  `disagrees about version of symbol __tracepoint_*`；
  `/sys/module/oplus_bsp_game_opt` 出现；`/proc/game_opt/cpu_max_freq`、
  `/proc/game_opt/cpu_min_freq`（及 `/proc/game_opt` 其他节点）可读；gameopt
  绑定 hmbird 后不再因 `/proc/game_opt` 缺失退出，FreqControl watchdog 恢复，
  `scx_enabled` 在 attach 窗口内保持；`tools/hmbird/verify_hmbird.sh` 新增
  game_opt 一节应全 PASS。注意：如果厂商 sched_ext 之前被加载/残留，先确认
  `/sys/kernel/btf/oplus_bsp_sched_ext` 与 `/sys/module/oplus_bsp_sched_ext/sections`
  不存在。

## 旧 hmbird ABI 兼容桥（2026-12-19）

`hmbird_II_legacy.c` 把内置 hmbird_II 接到原厂 sched_assist/game_opt 期望
的旧 hmbird 槽位：

- `rq->android_oem_data1[14]`：指向 8 项 `hmbird_legacy_ops` facade
  （`ops[0].scx_enable` 返回 `__hb_ops_enabled`，其余按 stock 原型和 KCFI
  hash 实现）；sched_assist `is_hmbird_enable()` 据此让位。
- `rq->android_oem_data1[15]`：每 possible CPU 零初始化
  `hmbird_legacy_rq`（`+0xe0..+0xe3` 供 game_opt es4g 隔离标志）；只有所有
  已有任务都拿到兼容实体时才填，避免 game_opt 解引用空任务实体。
- `task->android_oem_data1[1]`：`0x120` 字节 `hmbird_legacy_entity`
  （`sched_prop` 0xb0、`top_task_prop` 0xb8、`critical_affinity_cpu` 0x10c
  初始 -1），`dup_task_struct` 分配、`android_vh_free_task` 释放，
  late_initcall 预置已有任务/idle/init_task。
- `hb_bpf_task_sched_prop()` 把旧 entity 的 `top_task_prop & 0xff` /
  `critical_affinity_cpu` 识别为 critical，置 `SCENE_II`（17.0 BPF 按
  bit61 门控）、`PREFER_PREEMPT`/`PREFER_PRI1`，并把 CPU 映射为
  `PREFER_CPU` 位，game_opt 的 critical thread 才真正进入 hmbird_II 调度。
- `scx_gov_conflict.patch` 在 `cpufreq_register_governor()` 把 game_opt 的旧
  `scx` governor 从 governor list 隐藏但返回成功，避免与 hmbird_II 的
  `hmbird` governor 冲突，同时让 `hmbird_cpufreq_init()` 继续初始化
  `cluster_head`（否则 pipeline 路径空指针）；unregister 也跳过隐藏项。
- `hmbird_II_freqgov.c` 的 heavy_boost 默认 type 打开
  `HEAVY|TOP_TASK` (6)。17.0 BPF 只发 1/3/5，所以 governor 在正常更新里
  从 `rq->curr` 的 legacy top task 合成 TOP_TASK boost、从高
  `cpuperf_target` window rollover 合成 HEAVY boost（BPF 显式 2/4 仍保留）。
- 布局偏移用 `_Static_assert` 锁定；CI 增加 `check_kcfi.py`、
  System.map/源码断言和 AK3 标记；离线测试见
  `tools/hmbird/test_game_opt_legacy.py`，细节与残余风险见
  [RUNTIME.md](RUNTIME.md) §5.13。pipeline swap 仍未启用，HAL/manager 若
  写 `pipeline=true` 属未验证路径。

## 风险（必读）

1. **KMI/ABI：强制加载不是“ABI 没变”**：genksyms 的符号 CRC 会递归包含
   结构体布局。回移给 `task_struct`（`scx`）和 `struct rq`（`scx`）加字段后，
   `set_cpus_allowed_ptr`、`wake_up_process`、`sched_show_task` 等导出符号
   的 CRC 都会变化（本仓库实测：`0x1f57234f → 0xa06f4352`、
   `0xa9b03a93 → 0xee0013c4`、`0x9d154c19 → 0x4bc4ed8e`），
   `module_layout` 也从 `0x4e276f37` 变成 `0xabd4257a`。
   `CONFIG_MODULE_FORCE_LOAD` + `check_version()` 的 force-load 只让原厂 KO
   越过版本比对；结构体字段偏移靠 `sched_ext_layout.patch` 保持，但类型
   定义/配置差异仍可能让某个厂商 KO 行为异常。CI 的 ABI precheck 仍是
   `continue-on-error` 告警，不代表兼容。真机使用要么接受 taint 和这个风险，
   要么同步重编所有依赖的厂商 KO，并保留 `boot`/`dtbo` 回退原厂内核的方案。
   不要把 CRC 预检或“能开机”当作结构体没变的证据。
2. **调度栈替换**：vendor_boot ramdisk 里还有原厂同名
   `oplus_bsp_sched_ext.ko`，与内置实现不是同一份；原厂那份在 sched_ext
   内核上会因缺符号加载失败，不会和内置实现抢名字。如果它意外加载成功，
   `/proc/sys/hmbird_II` 和 governor 会冲突。
3. **sched_assist 功能降级（行为差距）**：RMX5010 原厂
   `oplus_bsp_sched_assist.ko` 仍在运行并维护 `oplus_task_struct`，但 6.6
   树没有它的可链接导出符号：
   - `hb_bpf_task_inlock()` 仍 → `false`：BPF 调度器无法识别锁保护中的任务，
     “持锁任务优先/不迁移”一类策略不会生效；
   - `hb_bpf_is_ux()` / `hb_bpf_get_ux_state()` 已按 stock 17.0 的位运算读取
     `task->android_oem_data1[0]` 指向的 `oplus_task_struct` (+0x78/+0x7c)，
     并在 BPF attach 时解析 `global_sched_assist_enabled` 门控；5048 已验证
     6m07s 连续 attach 无 runnable task stall，但未消除 HAL write timeout；
     affinity/can_run_on/priq 等其余 17.0 hook 仍未接；
   - 5049 在 `wakeup_preempt_scx()` 恢复 ext 内 RT 线程的唤醒抢占（仅
     `rt_prio && prio < curr->prio`）；5050 进一步让 ext 内 RT 任务在
     `do_enqueue_task()` 直接进目标 rq 的 local DSQ（按 rtprio 排序、4ms
     slice、清当前 slice 立即抢占），绕过 BPF 全局 RT DSQ 排队，针对 5048/5049
     后仍存在的蓝牙电流音/HAL write timeout（H2），不修改 RT 线程
     sched_class；其余 5046 式全 RT 豁免仍未启用；
   - `hb_bpf_locking_state_systrace_c()` 为空实现，systrace 里没有 lock 事件。
   `set_ttwu_callback` 由 `oplus_bsp_waker_identify.ko` 提供，找不到时
   critical task monitor 的 waker/wakee 计数关闭。频率调速器、CameraScene、
   `/proc/hmbird_II`、DSQ/kfunc 主体不受影响。
4. **运行期仍未验证**：2026-12 真机日志显示 manager 能启动，但 libbpf 因
   vendor 模块 BTF 解析失败、看不到 hmbird_II 的 kfunc，三个 skeleton 都加载
   失败（见 [RUNTIME.md](RUNTIME.md)）。本轮改为把 hmbird_II 编进 vmlinux
   绕开模块 BTF，需重新刷入验证；在那之前不能宣称调度/调频已生效。
5. **DTBO**：必须注入 `config_type=HMBIRD_EXT`（见
   `tools/dtbo/README.md`），否则内置 `hmbird_common_init()` 直接返回
   `-1`，不会注册 kfunc。
6. **用户态**：`libhmbirdm.so`/APEX 的管理器与云控不在本目录范围内。
7. **WALT 进树后的行为差异**：WALT 不再由厂商 KO 提供，而是 vmlinux 里的
   6.12 代码；`walt_task_struct`/`walt_rq`/`walt_sched_stats`/
   `walt_sched_cluster` 的 6.6 字段前缀保持原偏移，6.12 新字段追加在末尾。
   真机 vendor_boot 里只有原厂 `oplus_bsp_sched_ext.ko` 依赖未导出的
   `register_scx_sched_gki_ops`（预期由内置 hmbird_II 取代），其余 consumer
   的符号都已导出，见
   [../walt612/README.md](../walt612/README.md)。真机 jank/提频行为要按
   [../walt612/WALT_VERIFY.md](../walt612/WALT_VERIFY.md) 复核，不要用
   pstore/panic.count 判崩溃。
