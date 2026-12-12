# 内核内 WALT（6.12 移植）取代厂商 `sched-walt.ko`

把 OnePlusOSS `android_kernel_oneplus_sm8850`
`oneplus/sm8850_b_16.0.0_oneplus_15`（sha
`d56830f69fa7cdda22716d65c8a7c89848938cf2`，6.12）的
`kernel/sched/walt/*` 按需并入本仓库的 6.6.118 源码树，编进 vmlinux
（`CONFIG_SCHED_WALT=y`），并把 vendor_boot 里的预编译 `sched-walt.ko`
**空心化**（insmod 成功、跳过厂商 init、摘掉导出；理由见下节）。这样
WALT 与 sched_ext 的共存逻辑由我们编译的代码控制，不再依赖厂商 KO 的
hook 补丁兜底。

## 为什么必须换掉厂商 KO

`tmp/verify-walt-r2/EVIDENCE.md` 记录的真机 panic：

```
kernel BUG at kernel/sched/walt/walt.c:381!
pc : fixup_cumulative_runnable_avg+0x1f0/0x204 [sched_walt]
Call trace:
 fixup_cumulative_runnable_avg ← update_history ← walt_update_task_ravg
 ← walt_irq_work ← irq_work_run
Kernel panic - not syncing: Oops - BUG: Fatal exception in interrupt
```

这条路径完全在 `sched_walt.ko` 内部：WALT 自己的 per-CPU `irq_work` 在窗口
rollover 时对 `rq->curr` 做 ravg 修正，不经过任何 `trace_android_rvh_*`，
所以改内核 `kernel/sched/core.c` 的 vendor hook 调用点（旧的
`walt_scx_guards.patch`）结构上盖不到。6.12 在同一条路径上有
`task_on_scx()` 过滤（`walt_update_task_ravg()`、
`__walt_irq_work_locked()`、`fixup_walt_sched_stats_common()`），6.6 厂商
KO 没有。要修只能把 WALT 源码拿进树自己编。

## 内容

```text
patch/walt612/
├── apply_walt612.sh          # 安装到 6.6.118 内核树（幂等）
├── linux_sched_walt.h        # → include/linux/sched/walt.h（6.12 + 6.6 兼容）
├── walt/                     # → kernel/sched/walt/（6.12 源码 + 6.6 适配）
├── vendor_walt_shim.patch    # kernel/module/main.c：厂商 sched_walt 空心化（insmod 成功、跳过 init、摘导出）
├── 6.6-compat.diff           # 与 6.12 原文件的逐文件差异（只供审计，不应用）
├── SHA256SUMS
└── README.md / WALT_VERIFY.md
```

`apply_walt612.sh <内核树>` 在 `apply_sched_ext.sh` 之后执行：

1. 校验 `SHA256SUMS`，要求树里已有 `kernel/sched/ext.c` 且
   `include/linux/sched/ext.h` 提供 `task_on_scx()`；
2. 安装 `walt/` → `kernel/sched/walt/`、`linux_sched_walt.h` →
   `include/linux/sched/walt.h`；
3. `kernel/sched/Makefile` 追加 `obj-$(CONFIG_SCHED_WALT) += walt/`，
   `init/Kconfig` 追加 `source "kernel/sched/walt/Kconfig"`；
4. 应用 `vendor_walt_shim.patch`（厂商 `sched_walt` 空心化）；
5. `gki_defconfig` 打开 `CONFIG_SCHED_WALT=y`、
   `CONFIG_OPLUS_FEATURE_SCHED_EXT=y`（6.12 WALT 的 `task_on_scx()` 过滤
   由这个配置开关控制，必须在 defconfig 里显式打开）。

## 并入了哪些文件

编译进 vmlinux 的（`walt/Makefile`）：

| 文件 | 作用 |
|---|---|
| `walt.c` | ravg 账本、窗口 rollover、irq_work、vendor hook 注册、walt 初始化 |
| `walt_cfs.c` / `walt_lb.c` / `walt_rt.c` / `walt_halt.c` / `walt_storage_lb.c` | CFS/RT 放置、负载均衡、CPU halt |
| `walt_rt.c`、`walt_config.c`、`walt_cycles.c`、`walt_tp.c` | RT、SoC 配置、cycle counter、tracepoint |
| `fixup.c` | `android_rvh_show_max_freq` 等频率修正 |
| `cpufreq_walt.c` | `walt` cpufreq governor（`walt_gov`）与 `waltgov_*` |
| `core_ctl.c` / `boost.c` / `sched_avg.c` / `smart_freq.c` / `input-boost.c` / `pipeline.c` / `mvp_locking.c` / `voter.c` / `debugfs.c` | OPLUS/QTI 侧策略与 sysfs |
| `trace.c` / `trace.h` / `perf_trace_counters.h` / `sysctl.c` | tracepoint 与 `/proc/sys/walt/*` |
| `walt_cpufreq_cycle_cntr_driver.c` / `walt_gclk_cycle_counter_driver.c` | `/soc/walt/cycle-cntr@…`（本机 compatible `qcom,epss`） |

未并入（6.12 目录里、但本树用不到的独立模块/调试件）：`midpoint.c`、
`preemptirq_long.c/h`、`walt_debug.c/h`、`modules.bzl`。
`sysctl_walt_stats.c` 保留，但只在 `CONFIG_SCHED_WALT_STATS=y` 时编译
（默认不打开，`sysctl_walt_stats.h` 提供空 stub）。

## `task_on_scx()` 过滤覆盖到哪

`walt.c` 里 6.12 原样的 21 处过滤全部保留（`#if
IS_ENABLED(CONFIG_OPLUS_FEATURE_SCHED_EXT)`），本任务特别要求的点：

| 位置 | 6.12 行为 | 与 panic 的关系 |
|---|---|---|
| `fixup_walt_sched_stats_common()`（walt.c:448） | `if (task_on_scx(p)) return;` | 不再把 ext 任务的需求差量写进 `walt_stats` |
| `walt_update_task_ravg()`（walt.c:2956） | 同上 | **panic 栈的第三层**：ext 任务不再进 ravg 账本 |
| `__walt_irq_work_locked()`（walt.c:4349） | `if (rq->curr && !task_on_scx(rq->curr))` 才 update | **panic 栈的第二层调用者**：irq_work rollover 不再修 ext 任务的账 |
| `update_history()` | 自身不过滤，由调用者保证 | 所有调用点都在 `walt_update_task_ravg()` 之后 |
| enqueue/dequeue/set_task_cpu/try_to_wake_up/new_task_stats/schedule | 逐点过滤 | 旧 guard 覆盖的 hook 层，现在在 WALT 源码内部 |
| `android_vh_scheduler_tick`（walt.c:5621） | ravg 子路径过滤 | 旧 guard 漏掉的点之一 |
| `android_rvh_account_irq`（walt.c:5134） | `task_on_scx(curr)` 早退 | 旧 guard 漏掉的点之二 |
| `android_vh_switching_to_scx`（walt.c:6002） | 任务切入 ext 时清 WALT 账本 | 6.12 新增，配合 sched_ext 的 switching_to 回调 |

`fixup_cumulative_runnable_avg()` 仍是 `update_history()` 的下一层，本身不加
过滤（与 6.12 一致）：它只接受调用者算好的 delta，只要
`walt_update_task_ravg()` / `fixup_walt_sched_stats_common()` 对 ext 任务
早退，它就不会再看到“已经不在该 rq 上的 ext 任务”，`task_rq(p) != rq`
的 `WALT_BUG` 不会触发。

## 与 6.6.118 的适配（都是机械差异，逐条见 `6.6-compat.diff`）

- `android_task_vendor_data(p)` → `(void *)p->android_vendor_data1`
  （6.6 用 `ANDROID_VENDOR_DATA_ARRAY(1, 64)`，512 字节，仍是 wts 的落点；
  `walt.c` 里加了 `BUILD_BUG_ON(sizeof(struct walt_task_struct) > 512)`）。
- `wts_to_ts()` 用 `offsetof(struct task_struct, android_vendor_data1)` 反推
  任务指针（6.12 的 `vendor_data_pad` 相对寻址不适用）。
- `task_is_runnable(p)` → `p->on_rq`；`se->sched_delayed` /
  `ENQUEUE_DELAYED`、`SCX_ENQ_LAST` 相关分支：6.6 没有 delayed dequeue，
  删除这些判断（`core/ext.c` 的 `SCX_ENQ_LAST` 回移保留）。
- `capacity_orig_of()` / `capacity_curr_of()` 与 6.6 `sched.h` 重名 →
  WALT 内部改名 `walt_capacity_*_of()`；实现回落到 6.6 core 的
  `cpu_rq(cpu)->cpu_capacity_orig`（6.12 的 `wrq->cpu_capacity_orig` 字段
  不存在于厂商 6.6 `walt_rq`，加进去会把后续字段整体顶掉 8 字节）。
- `arch_scale_hw_pressure()` → 6.6 的 `arch_scale_thermal_pressure()`；
  `css_tg()` → `container_of(css, struct task_group, css)`。
- 6.6 没有 `pick_task()` 的导出入口，`walt_halt.c` 改用本树已有的
  `pick_migrate_task()`（6.6.118 `kernel/sched/core.c` 已导出，OPLUS 为
  sched_ext 场景加的）。
- `set_next_entity()` 在 6.6 是全局导出，补 extern 声明。
- `socinfo_get_id_string()` 在 6.6 的 socinfo 驱动里不导出；
  `walt_config.c` 改用 DT compatible（`qcom,sun` / `qcom,sunp` …）。
- `platform_driver.remove` 在 6.6 返回 `int`；cycle counter 驱动改成返回 0。
- 6.6 的 `proc_handler` 是 `struct ctl_table *`（无 const）；sysctl/boost/
  smart_freq 的 handler 签名去掉 const。
- 6.6 的 `tracepoint __assign_str()` 需要两个参数；`freq_qos_request` 事件
  按 6.6 API 改写。
- `android_rvh_check_preempt_wakeup_fair` 在 6.6 叫
  `android_rvh_check_preempt_wakeup`，多一个 `next_buddy_marked` 参数；
  `android_rvh_replace_next_task_fair` 用 6.6 的
  `(rq, p, se, repick, simple, prev)` 签名（含 `set_next_entity()` 重选）。
- `uclamp_rq_util_with()`：6.6 的 `sched.h` 已有，删除 `cpufreq_walt.c`
  里的重复定义。

## built-in 早期初始化（卡第一屏的修复）

6.12 的 WALT 原本是 `sched-walt.ko`：`module_init()` 在 vendor_boot 的
`modules.load` 第 2 行执行，`walt_init()` 是 topology hook 排的 work。
编进 vmlinux 后 `module_init` 变成 device_initcall，initcall 顺序和平台设备
probe 时机都与模块加载不同。本目录对 built-in 路径做了以下修正（`=m` 的
模块路径仍走 6.12 原逻辑，用 `#ifdef MODULE` 分开）：

1. `cluster_head` 改成静态 `LIST_HEAD(cluster_head)`（6.12 只有
   `init_clusters()` 里才 `INIT_LIST_HEAD`）。BSS 里的 `list_head` 是零值，
   `for_each_sched_cluster()` 会把 `NULL - offsetof(list)` 当 cluster 解引用；
   built-in 时任何早于 `init_clusters()` 的遍历都是空指针。
2. `walt_cpufreq_cycle_cntr_driver_register()` /
   `walt_gclk_cycle_counter_driver_register()` 从 `walt_module_init()` 移到
   `walt_init()` 里、`walt_update_cluster_topology()` 之后：probe 用
   `for_each_sched_cluster()` 读 `cluster->id` 填 per-cluster 的
   `cpufreq_data`，在空拓扑上会装出全零回调；两个 probe 另加
   `if (!num_sched_clusters) return -EPROBE_DEFER;`，兜住设备早于 topology
   出现的顺序。
3. `walt_module_init()` 在 built-in 下改成 `late_initcall_sync`（6.6 的
   `module_init` 等价 device_initcall，对 built-in 太早）。但**仍然注册
   topology hook、仍然由 cpufreq policy 创建后 arch_topology 的那次
   `android_vh_update_topology_flags_workfn` 触发 `walt_init()`**，与模块
   路径共用一个入口：`walt_init()` 对取不到 policy 的 cluster 会
   `WALT_PANIC`，还会等 EM perf-domain（本机由 vendor_boot 的
   `qcom-cpufreq-hw.ko` 注册，`modules.load` 第 119 行），提前抢跑只会卡在
   `rebuild_sd_workfn` 的“等 em_pd”自旋里并拿到没有 policy 的 cluster。
   DT 的 `capacity-dmips-mhz` 会让 arch_topology 在 boot 早期就把
   `topology_update_done` 置位，所以 built-in 补排队前还要确认**所有 CPU
   的 cpufreq policy 都已注册**（`walt_cpufreq_policies_ready()`）；只有
   “topology work 已经跑过、policy 也已就绪（cpufreq 内置的情形）”才自己
   排队，否则等 hook。
   `walt_init()` 本身只能跑在 work 里——它 `might_sleep()`、
   `wait_for_completion_interruptible()`、`stop_machine()`；topology hook 是
   tracepoint，调用者已 `preempt_disable()`，只能 `schedule_work()`。
4. 厂商 KO 空心化不变，但加一个对照开关 `CONFIG_WALT_INIT_ONLY=y`
   （CI 输入 `walt_init_mode=init-only`，产物名
   `AK3_<ksuver>_realme_GT7pro_walt-init-only_BakaSU`）：WALT 仍编进
   vmlinux、仍保留全部导出符号与空心化，`walt_init()` 仍做早期初始化
   （cluster topology、per-cpu `walt_rq`、`/proc/sys/walt`、cycle counter、
   `walt_config()`），但**不注册任何调度 hook、不跑 `stop_machine()` 的
   task-load pass、不注册 walt governor**：`walt_disabled` 保持 true，WALT
   不接管调度。用来把“built-in WALT 早期初始化把内核带死”与“WALT 真正
   接管调度后挂死”分开。默认（`full`）不打开，apply 脚本会把 defconfig
   里的这一行删掉。
5. 导出面在两条路径下都成立：`walt_rq`、`waltgov_cb_data` 是
   `EXPORT_PER_CPU_SYMBOL_GPL`（vmlinux 导出，厂商 consumer 按
   `__per_cpu_offset[cpu] + 符号` 取址），`sched_ravg_window`、
   `walt_cl_update_util_ops`、`walt_trig_cpufreq_update` 是
   `EXPORT_SYMBOL_GPL`；`struct walt_rq` 的 152/160/168 偏移与 664 size
   由 `walt_module_init()` 的 BUILD_BUG_ON 锁住，CI 再查 System.map 的
   `__ksymtab_*`。

## 厂商 KO 的处置

### 让 insmod 成功，但让厂商副本“空心化”

vendor_boot 的 `lib/modules/modules.dep` 把 `ufs_qcom.ko`、`qcom_lpm.ko`、
`bwmon.ko`、`oplus_bsp_close_loop.ko`、`cpucp_fast.ko`、`msm_performance.ko`
等硬挂在 `sched-walt.ko` 上，`modules.load` 第 2 行就加载它；
`libmodprobe::InsmodWithDeps()` 在任一硬依赖 insmod 失败时直接返回失败，
`LoadListedModules(strict=true)` 会从那一项起中断整批加载。因此**直接拒绝
加载会让 `ufs_qcom` 等模块也加载失败，有挂不上 UFS/开不了机的风险**。
`vendor_walt_shim.patch` 在 `load_module()` 末尾
（`apply_relocations()`/`post_relocation()`/`complete_formation()` 之后、
`do_init_module()` 之前）匹配 module name `sched_walt`，做三件事：

1. `mod->init = NULL; mod->exit = NULL;` —— 厂商 init 不执行，但 `insmod`
   返回 0，libmodprobe 认为硬依赖已满足，继续加载 `ufs_qcom` 等；
   **位置必须在重定位之后**：厂商 KO 的 `.gnu.linkonce.this_module` 里
   init/exit 是 `R_AARCH64_ABS64` 重定位（指向 `init_module` /
   `cleanup_module`），`apply_relocations()` 会把它们写回最终模块内存，
   在 `early_mod_check()` 提前清会被覆盖；
2. `mod->num_syms = 0; mod->num_gpl_syms = 0;` —— 摘掉厂商导出表；
3. 打印 `sched_walt: vendor copy loaded without init; in-tree WALT owns hooks/governor`。

结果：厂商副本的代码被载入内存但**初始化函数从不执行**，不注册 vendor hook、
不注册 `walt` governor、不建 per-CPU `walt_rq`、不碰 `walt_task_struct`；
`register_scx_sched_gki_ops` 也因此不可见，原厂 `oplus_bsp_sched_ext.ko`
不会加载出第二套 hmbird。`lsmod` 里**会**看到 `sched_walt`（Used by 0），
这是预期，不是厂商 WALT 在跑；判据是 dmesg 的上面那条日志 + Used by 为 0。
`find_symbol()` 先查内核导出再查模块，所以 consumer 统一绑定到 vmlinux 的
WALT 符号。

- **对 vendor_boot 的影响**：不需要改 vendor_boot/ramdisk，也不需要重打
  `modules.load`/`modules.dep`；原厂 `insmod` 照常返回成功。
- **对 vmlinux 的影响**：`kernel/sched/walt/` 编进 vmlinux，导出
  `walt_rq`、`sched_ravg_window`、`waltgov_cb_data`、
  `walt_trig_cpufreq_update`、`walt_cl_update_util_ops`、`walt_pause_cpus`、
  `walt_set_cpus_taken`、`core_ctl_*` 等厂商依赖的符号；`walt` governor
  仍由同一个 vmlinux 注册，`scaling_governor=walt` 不会因为厂商副本被
  空心化而失效。为兼容 vendor_boot 里 `oplus_bsp_close_loop.ko`，把 6.6 的
  `walt_cl_update_util_ops()` / `walt_trig_cpufreq_update()` 无条件导出
  （6.12 把它们收进了 close-loop 配置）。

### 会受影响的厂商模块

用 `llvm-nm -u` 对**真机 RMX5010 OTA（RMX5010_17.0.1.200）的 vendor_boot**
里的 KO 逐个核对（本地临时解包，未入库；与一加 15 的 vendor_boot 模块集合
相同，厂商 WALT 的 30 个 export 里只有 `register_scx_sched_gki_ops` 不导出）：

| 厂商 KO | 依赖的 WALT 符号 | 处置 |
|---|---|---|
| `oplus_bsp_close_loop.ko` | `walt_cl_update_util_ops`、`walt_trig_cpufreq_update`、`walt_rq` | 已补齐导出 |
| `oplus_bsp_game_opt.ko` | `sched_ravg_window`、`waltgov_cb_data`、`walt_rq` | 已补齐导出 |
| `oplus_bsp_schedinfo.ko` | `walt_rq` | 已导出 |
| `bwmon.ko` | `should_boost_bus_dcvs` | 6.12 已导出 |
| `cpucp_fast.ko` | `sched_walt_oscillate` | 6.12 已导出 |
| `msm_performance.ko` | `core_ctl_notifier_register/unregister` | 已导出 |
| `qcom_lpm.ko` | `sched_lpm_disallowed_time` | 已导出 |
| `thermal_pause.ko` | `walt_pause_cpus`/`walt_resume_cpus` | 已导出 |
| `ufs_qcom.ko` | `sched_set_boost`、`walt_set/unset_enforce_high_irq_cpus` | 已导出 |
| `sched-penalty.ko` | 无（实机 KO 的 undefined 里没有 WALT 符号） | 不受影响 |
| `oplus_bsp_sched_ext.ko`（原厂 hmbird） | `register_scx_sched_gki_ops`、`waltgov_cb_data`、`walt_rq` | 本仓库用 `CONFIG_OPLUS_BSP_SCHED_EXT=y` 的内置 hmbird_II 取代；`register_scx_sched_gki_ops` **故意不导出**，保证原厂 KO 不会在 bind-mount 失效时加载出第二套 hmbird |

### `struct walt_rq` 的厂商 ABI

真机 OTA 的 `sched-walt.ko`（以及 `oplus_bsp_schedinfo.ko` /
`oplus_bsp_close_loop.ko` 的 `.BTF`）里 `struct walt_rq` 是 **41 个成员、
size 664**，`curr_runnable_sum` / `prev_runnable_sum` 之后依次是
`curr_runnable_sum_fixed`（bit 1216）、`prev_runnable_sum_fixed`（1280）、
`nt_curr_runnable_sum`（1344）。6.12 源码没有这两个 `*_fixed` 字段，
直接搬会让 1216 之后的字段整体前移 16 字节（`oplus_bsp_game_opt.ko` 的
`scxgov_update_freq` 读 `walt_rq+0xa0` 就是 `prev_runnable_sum_fixed`）。
本目录按厂商位置补回这两个字段，并：

- 用 `curr_sum_fixed_set()` / `prev_sum_fixed_set()` 在
  `update_cpu_busy_time()` 与 `rollover_cpu_window()` 的同一批调用点
  （与 public 6.6 分支的调用点一致）维护；任务带 related-thread-group 时
  `curr/prev_runnable_sum` 会重定向到 `wrq->grp_time`，`*_fixed` 始终记
  本 CPU 全部任务；
- 迁移路径（`migrate_busy_time_addition/subtraction`）与 public 6.6 分支
  一样不做 `*_fixed` 补偿，`game_opt` 的 util 在重迁移下可能有偏差，但
  不会越界；
- 在 `walt_module_init()` 里用 `BUILD_BUG_ON` 钉住 152/160/168 字节偏移
  与 `sizeof(struct walt_rq) == 664`，改布局会编译失败。

`struct walt_task_struct` / `struct walt_sched_stats` / `struct
walt_sched_cluster` 的 6.6 字段前缀和偏移保持不变，6.12 新增字段一律追加
在末尾（见 `walt/walt.h` 里的注释与 `6.6-compat.diff`），避免 vendor KO
里编译死的字段偏移错位。

## 编译与断言

CI 的 `enable_hmbird_ext=true` 路径在 `apply_sched_ext.sh` 之后执行本脚本，
构建后断言：

- `out/.config`：`CONFIG_SCHED_WALT=y`、`CONFIG_OPLUS_FEATURE_SCHED_EXT=y`；
- `out/System.map`：`walt_update_task_ravg`、`fixup_cumulative_runnable_avg`、
  `update_history`、`walt_module_init`、`sched_ravg_window`、
  `waltgov_cb_data`、`walt_trig_cpufreq_update`、`walt_cl_update_util_ops`；
- `kernel/sched/walt/walt.c`：`task_on_scx` 至少 20 处，且
  `walt_update_task_ravg`、`fixup_walt_sched_stats_common`、
  `android_vh_scheduler_tick`、`android_rvh_account_irq` 四个函数体内都有；
- `kernel/module/main.c`：有 `mod->init = NULL`、`mod->num_syms = 0` 与
  `vendor copy loaded without init` 三处标记，且不再有 `info->mod->init`（早期清空）；
- `out/System.map` 的导出表：`__ksymtab_walt_rq`、
  `__ksymtab_sched_ravg_window`、`__ksymtab_waltgov_cb_data`、
  `__ksymtab_walt_cl_update_util_ops`、`__ksymtab_walt_trig_cpufreq_update`；
- `kernel/sched/walt/walt.c`：`late_initcall_sync(walt_module_init);`、
  `LIST_HEAD(cluster_head);`、`if (IS_ENABLED(CONFIG_WALT_INIT_ONLY))`；
  `walt_module_init()` 里有 `register_trace_android_vh_update_topology_flags_workfn(`、
  built-in 分支的 `if (topology_update_done && walt_cpufreq_policies_ready())`、
  启动日志 `walt: init registered:`；`walt_init()` 里 cycle-counter 两个
  register 在 `walt_update_cluster_topology()` 之后且在
  `walt_init_cycle_counter()` 之前，并有 `walt: early init done:` /
  `walt: scheduler takeover done`；**没有** `walt_init(NULL)`（不许在
  hook/initcall 里同步调）；
- `kernel/sched/walt/walt_{cpufreq_cycle_cntr,gclk_cycle_counter}_driver.c`：
  probe 里有 `return -EPROBE_DEFER`；
- `out/.config`：默认构建不能出现 `CONFIG_WALT_INIT_ONLY=y`；
  `walt_init_mode=init-only` 的对照构建必须出现。

对照变体的构建方式（不刷机的可选实验）：

```bash
gh workflow run Build_rmx5010.yml --ref <branch> \
  -f device_name=realme_GT7pro -f enable_hmbird_ext=true \
  -f enable_bbg=false -f enable_scx=false -f enable_release=false \
  -f walt_init_mode=init-only
```

产物名是 `AK3_<ksuver>_realme_GT7pro_walt-init-only_BakaSU`（默认 full 不带
后缀）。它保留空心化与全部 WALT 导出，也做早期初始化，但不接管调度：
预期 `/proc/sys/walt` **存在**，`dmesg | grep 'walt:'` 只有
`walt: init registered: ... init_only=1` 与 `walt: early init done: ...
init_only=1`，**没有** `walt: scheduler takeover done`；
`scaling_available_governors` 里没有 `walt`（vendor KO 也不注册 governor），
`sched_walt` 的 `Used by` 仍为 0。

两个包的上机判定：

| full | init-only | 结论 |
|---|---|---|
| 过第一屏 | 过第一屏 | 早期初始化与接管调度都不是首屏卡死原因（回到 consumer/空心化侧复查） |
| 卡第一屏 | 过第一屏 | 早期初始化正常，问题在 WALT 接管调度（hook/stop_machine/governor） |
| 卡第一屏 | 卡第一屏 | 早期初始化（或空心化/consumer）就会把内核带死，按 `dmesg` 最后一条 `walt:` 日志定位 |

## 回退

最短回退是**恢复 boot 分区**（已验证：失败启动后 `fastboot flash boot
<备份>.img` 即恢复开机，dtbo 不用动）；也可以回刷上一版 AK3。本改动不碰
dtbo/vendor_boot/vendor_dlkm，只改 vmlinux 的 `kernel/sched/walt/`、
`include/linux/sched/walt.h`、`kernel/module/main.c` 和 defconfig。厂商
`sched-walt.ko` 在旧内核上照常加载。
