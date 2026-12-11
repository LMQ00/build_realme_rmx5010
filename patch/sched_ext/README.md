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
├── walt_scx_guards.patch           # 复刻 6.12 WALT 的 task_on_scx() 早退（厂商 KO 用）
├── WALT_VERIFY.md                  # WALT × sched_ext 只读取证/回退清单
├── core/                           # 新增的 6.12 文件
│   ├── ext.c                       # 6.12 kernel/sched/ext.c
│   ├── kernel_sched_ext.h          # 6.12 kernel/sched/ext.h
│   ├── include_linux_sched_ext.h   # 6.12 include/linux/sched/ext.h
│   ├── include_linux_sched_ext_ops.h  # sched_ext_ops（6.6 struct_ops 静态注册需要）
│   └── include_trace_events_sched_ext.h
├── module/                         # hmbird_II 源码（编进 drivers/oplus/sched_ext）
├── RUNTIME.md                      # 运行期调用链 / 场景 / 真机生效判定与差距
└── SHA256SUMS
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
7.2 用 `walt_scx_guards.patch` 在 vendor hook 调用点复刻 6.12 WALT 的
   `task_on_scx()` 早退（9 处 `WALT_SCX_GUARD`），见下文“与 6.6 预编译
   WALT 的集成”；
8. 把 `module/` 拷到 `drivers/oplus/sched_ext/`，并在 `gki_defconfig` 打开
   `CONFIG_SCHED_CLASS_EXT=y`、`CONFIG_OPLUS_BSP_SCHED_EXT=y`（编进
   vmlinux，`late_initcall`）、`CONFIG_MODULE_FORCE_LOAD=y`，关闭
   `CONFIG_HMBIRD_SCHED`（hmbird_II 自己注册 `hmbird` governor，in-tree
   再注册会 `-EEXIST`）。

第二次运行时靠 `sched_cancel_fork` / `pre_forked __maybe_unused` /
结构体末尾位置 / `RMX5010 sched_ext path` / `WALT_SCX_GUARD` 注释判断
已应用，不会重复打补丁。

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
- 6.6 没有 `oplus sched_assist` 模块的符号：`hb_bpf_task_inlock`/
  `hb_bpf_is_ux`/`hb_bpf_get_ux_state` 返回安全默认值，
  `hb_tracing_mark_write()` 用 `trace_printk` 兜底；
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

## 与 6.6 预编译 WALT 的集成（walt_scx_guards.patch）

### 本机 WALT 是谁

RMX5010 上的 `scaling_governor=walt` 和 panic 栈里的 `[sched_walt]` 是**同一个
厂商预编译模块** `sched-walt.ko`（vendor_boot ramdisk 的
`lib/modules/sched-walt.ko`，module name `sched_walt`）。它包含
`kernel/sched/walt/` 的 WALT 调度器与 `cpufreq_walt.c` 的 `walt` governor；
本仓库的 6.6.118 源码树（cctv18 `android_kernel_common_oneplus_sm8750`）里
没有 `kernel/sched/walt/`，所以 panic 栈里的 WALT 不能靠改本树源码修。它靠
`register_trace_android_rvh_*()` 挂进调度热路径，并由
`CONFIG_MODULE_FORCE_LOAD=y` 强制加载（CRC 不匹配，taint 是预期）。

参考源（6.12/一加15）：`OnePlusOSS/android_kernel_oneplus_sm8850`
`oneplus/sm8850_b_16.0.0_oneplus_15`，sha
`d56830f69fa7cdda22716d65c8a7c89848938cf2`。6.6.118 的同代参考是
`OnePlusOSS/android_kernel_oneplus_sm8750`
`oneplus/sm8750_b_16.0.0_oneplus_13`（`kernel/sched/ext.c` 的
`put_prev_task_scx()` 已按 6.6 的 put-before-pick 顺序适配）。

### 6.12 WALT 的 task_on_scx() 早退与移植口径

6.12 的 `kernel/sched/walt/walt.c` 在 21 处用
`#if IS_ENABLED(CONFIG_OPLUS_FEATURE_SCHED_EXT) if (task_on_scx(p)) return;`
（或 `if (!task_on_scx(p))`）把 ext 任务从 WALT 的账本里排除，覆盖
enqueue/dequeue、schedule、tick、try_to_wake_up、set_task_cpu、
new_task_stats、account_irq、WALT related-thread-group 等路径。6.12 的
sched_assist 也在 enqueue 路径用 `CONFIG_HMBIRD_SCHED_BPF` +
`task_on_scx()` 早退。

本机的 `sched-walt.ko` 是 6.6 预编译产物，没有这些检查（模块 undefined
symbol 里没有 `ext_sched_class`/`scx_enabled`/任何 scx 符号）。不能改二进制，
也不能整目录搬运 6.12 的 `kernel/sched/walt/`：6.12 目录有 37 个文件，强依赖
本树没有的 sched_assist/frame_boost/task_overload/pipeline 源码，搬进来会
把整个 OPLUS vendor sched 栈拖进内核。因此 `walt_scx_guards.patch` 在
**vendor hook 调用点**实现同一语义（`WALT_SCX_GUARD`，9 处）：

| 调用点 | 6.12 WALT 对应行为 | 本机为什么必须跳过 |
|---|---|---|
| `android_rvh_enqueue_task` | `android_rvh_enqueue_task()` 开头 `task_on_scx(p)` 早退 | 本机唯一消费者是 sched-walt；否则 ext 任务进 `prev_on_rq`/CFS 账本 |
| `android_rvh_after_enqueue_task` | 6.12 sched_assist 在 `enqueue_ux_thread()` 里 `task_on_scx()` 早退 | 本机 sched_assist 的 `test_task_is_fair()` 只看 prio，会把 ext 任务当 fair 插进 ux rbtree |
| `android_rvh_dequeue_task` | 同上，dequeue 开头早退 | panic #1 的直接触发点；见下 |
| `android_rvh_after_dequeue_task` | 6.12 sched_assist 在 dequeue 清理 ux 树；本机 schedtune 靠 after_enqueue/after_dequeue 成对 ±1 | 与 `after_enqueue_task` 对称跳过；fair→ext 的清理发生在 class 切换前的 fair dequeue，不会漏 |
| `android_rvh_schedule` | 只有 prev/next 都在 ext 才整体早退，否则逐任务跳过 | 6.6 hook 没有逐回调过滤，任一侧 ext 就跳过整个事件 |
| `android_rvh_set_task_cpu` | `android_rvh_set_task_cpu()` 早退 | WALT 的 busy-time 迁移账本 |
| `android_rvh_try_to_wake_up` | `android_rvh_try_to_wake_up()` 早退 | WALT related-thread-group 账本 |
| `android_rvh_new_task_stats` | `android_rvh_new_task_stats()` 早退 | fork 后 WALT 统计 |
| `android_rvh_tick_entry` | 只对 `rq->curr` 跳过 `walt_update_task_ravg()` | 本机 tick_entry 的唯一消费者是 sched-walt |

`android_vh_scheduler_tick` 不跳过：它同时被 memlat/close_loop/sched_assist/
schedinfo 使用，无法只跳过 WALT；6.12 WALT 在该 handler 里也只跳过 ravg
子路径。`android_rvh_account_irq` 的早退暂未加（`cputime.c` 不在
`sched.h` 的包含上下文里，直接 include 会破坏 `sched_clock_cpu()`/
`acct_account_cputime()` 的声明），列入后续。

### 三条 panic 栈的静态走查

1. **`android_rvh_dequeue_task+0x50c/0x524 [sched_walt]`**
   （`walt_sched_newidle_balance → walt_newidle_balance →
   walt_lb_pull_tasks → deactivate_task → dequeue_task →
   __traceiter_android_rvh_dequeue_task → android_rvh_dequeue_task`）。
   `android_rvh_dequeue_task` 是 WALT 注册的 callback（6.6 源码
   `walt.c:5439`）。反汇编本机 `sched-walt.ko` 可见 `+0x50c` 是
   `walt_dump(); in_sched_bug = 1; brk #0x800`，即 `WALT_BUG` 的
   `WALT_PANIC` 路径，不是随机野指针：WALT 的 `prev_on_rq` 账本把 ext 任务
   的 dequeue 记成 `prev_on_rq == 2`（double dequeue），触发 BUG。
   `walt_lb_pull_tasks` 在 newidle balance 里 `deactivate_task()` 一个
   已经被 ext class 换过账的任务时就会命中。打上 guard 后 ext 任务的
   enqueue/dequeue 不再进入 WALT callback，`prev_on_rq` 只记 fair 任务，
   不会再出现 double dequeue；fair 任务的 LB pull 仍走原来的账本。
2. **`update_blocked_averages+0x604/0x67c` ←
   `pm_qos_update_request` ← `hmbird_qos_update_handler`（CPU0），
   同时 CPU5 在 `__list_add_valid_or_report`。**
   `update_blocked_averages()` 遍历 CFS 的 `leaf_cfs_rq_list`/阻塞负载。
   WALT 的 `walt_fair_task(p)` 只看 `p->prio >= MAX_RT_PRIO` 且非 idle，
   所以 ext 任务也被当成 fair；`android_rvh_enqueue_task`/`dequeue_task`
   回调会对 ext 任务调 `walt_cfs_enqueue_task()`/`walt_cfs_dequeue_task()`
   （MVP list、exec time、CFS 账本），把 ext 任务塞进/拔出 CFS 侧的状态。
   一旦 hmbird_II attach 后 ext task 大量换类，CFS blocked load 链表被
   WALT 以错误的 `cfs_rq` 上下文修改，`update_blocked_averages()` 就命中
   链表损坏。guard 让这两个 callback 对 ext 任务不再执行，WALT 不再改
   ext 任务的 CFS 账本；CFS 链表只由 fair class 自己的 enqueue/dequeue
   维护。
3. **`__list_add_valid_or_report+0x88/0xdc` ← `put_prev_task_scx+0x160` ←
   `__schedule`。**
   6.12 的 `put_prev_task_scx(rq, p, next)` 在 `next` 的 class 低于 ext 时用
   `SCX_ENQ_LAST`，让 BPF `ops.enqueue()` 把“最后一个任务”放到 local DSQ；
   本回移此前砍成 `(rq, p)` 且无条件 `do_enqueue_task(..., 0, -1)`，
   `SCX_ENQ_LAST` 定义了却没有使用点，BPF 侧可能把已经在 local DSQ 上的
   prev 再投递一次，`dispatch_enqueue()` 的 `list_add` 命中已链接节点。
   现在 `core/ext.c` 按 6.12 / OPLUS 6.6.118 回移的写法，在 local DSQ
   为空时传 `SCX_ENQ_LAST`（6.6 没有 next，这是 `next` 低于 ext 的等价
   判据），非空时保持普通 enqueue；`dispatch_enqueue()` 的
   `WARN_ON_ONCE(p->scx.dsq || !list_empty(&p->scx.dsq_list.node))`
   前置条件不再被打破。

### 没有采纳的路线

- 不伪装 `oplusboot.prjname`/整机身份：会连带换掉相机/充电/热/OTA 云控，
  而且本机用手动 scene 投喂已验证可行。
- 不移植一加15 的用户态 HAL：`libhmbirdm.so` 已是 17.0 同源
  （sha256 `4e2c63bd…`），HAL 不解决节点/verifier 问题。
- 不为凑 `/proc/hmbird_sched` 重开 `CONFIG_HMBIRD_SCHED`：会和 hmbird_II
  抢 `hmbird` governor 与 `/proc/sys/hmbird_II`。
- 不重建/整目录搬运 WALT：见上，预编译 KO 的完整源码（含 sched_assist/
  frame_boost/pipeline 依赖）不在本树，重建会改 OPLUS vendor 调度栈的
  ABI，超出“只做 walt 重写必需改动”的范围。

### 回退

`walt_scx_guards.patch` 与 `core/ext.c` 的 `SCX_ENQ_LAST` 改动都不改
`task_struct`/`struct rq` 布局，也不新增/删除导出符号；回退只需重新刷入
上一版 AK3（`out/rmx5010-hmbird-kit-17` 的 AK3，或 16.0 的上一版内核），
dtbo/vendor_boot 不用动。若只想关掉 WALT 集成而保留新内核，可把
`walt_scx_guards.patch` 从 `apply_sched_ext.sh` 摘掉重编；不推荐，因为
panic 会回来。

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
3. **sched_assist 功能降级（行为差距）**：6.6 源码里没有 6.12 的
   `oplus_task_struct`/sched_assist 实现，所以模块里三个 kfunc 固定返回
   安全值：
   - `hb_bpf_task_inlock()` → `false`：BPF 调度器无法识别锁保护中的任务，
     “持锁任务优先/不迁移”一类策略不会生效；
   - `hb_bpf_is_ux()` → `false`、`hb_bpf_get_ux_state()` → `0`：
     UX/top-app 感知失效，依赖这些信号的提频/放置分支走默认路径；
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
7. **WALT guard 的行为差异**：`after_enqueue_task`/`after_dequeue_task`/
   `try_to_wake_up` 被整体跳过时，close_loop/schedtune/frame_boost 这些
   6.12 里仍会处理 ext 任务的模块在本机也看不到 ext 任务；schedtune 的
   每 CPU 计数靠这对 hook 成对 ±1，所以两边必须一起跳过，否则会单边
   压低 boost 计数。`schedule` 在任一侧是 ext 时整事件跳过，fair 那一侧的
   WALT ravg 会少记一次；`android_vh_scheduler_tick` 没有过滤，WALT 的
   tick 路径仍会看到 ext `rq->curr`。这些是 hook 层无法按回调粒度过滤
   造成的，静态上不再触碰 CFS list/`prev_on_rq`，但真机上 jank/提频行为
   需要按 `WALT_VERIFY.md` 的只读取证清单复核。
