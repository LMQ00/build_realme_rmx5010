# 一加 15 hmbird_II 调度侧回移（6.6.118）

## 范围

一加 15（PLK110，6.12）的调度栈由三部分组成：

1. 内核模块 `oplus_bsp_sched_ext.ko`（`vendor/oplus/kernel/cpu/sched_ext/`）：
   `hmbird_II`、`hmbird_CameraScene`、`hmbird_kfunc`、`hmbird_dfx` 等；
2. 用户态 BPF 调度器 `libhmbirdm.so`（`vendor.oplus.hmbird.apex`）：
   `hmbird_II_ops`（select_cpu/enqueue/dispatch/tick/...）和
   `CameraScene_ops` 两个 `sched_ext_ops` 程序；
3. 6.12 内核里的 sched_ext/BPF ABI。

本目录回移第 1 部分中**不依赖 BPF ABI、且 6.6.118 in-tree hmbird 有能力承接**
的调度侧控制面：

- `hmbird_CameraScene`：相机 pipeline 延迟状态机，`/proc/sys/hmbird_Camera/`
  （`key_info`、`boost_threshold`、`boost_enable`）；
- `hmbird_II_critical_task_monitor`：按目标 tgid + 线程名/pid 监视关键任务，
  给最活跃的候选任务打 hmbird deadline `sched_prop`，
  `/proc/sys/hmbird_II/critical_task`；
- 频率调速器 `HMBIRD_CPUFREQ_HEAVY/TOP_TASK/CAMREA_BOOST` 三个提升分支的
  C 侧触发：`/proc/sys/hmbird_II/heavy_boost`。

## 为什么不是 BPF ABI

一加 15 的 `hmbird_II_ops` 不是 C 代码，而是编译进 `libhmbirdm.so` 的
BPF 对象；它依赖 6.12 sched_ext 的 `sched_ext_ops`、`rq->scx`、
`scx_bpf_*` kfuncs、`struct_ops` 链接和 CO-RE。6.6.118 的 in-tree hmbird
是 OPPO 自己的 sched_ext 分叉，但 BPF 前端已被 C 策略取代（没有
`sched_ext_ops`、`rq->scx`、`scx_dispatch_q`，也没有 `ext_sched_class`）。
要把这些补回来不是“应用一个补丁”，而是把 6.12 的 sched_ext 核心
（`kernel/sched/ext.c`，约 7000 行）、struct_ops link 和 kfunc/verifier
支持整体移植到 6.6，并且要让 6.12 用户态加载器和 BPF 对象能识别这套 ABI。
这超出了本目录的范围，详见根 README 的说明。

因此本回移把 6.12 里由 BPF 策略驱动的三个提频条件改由 6.6 已有的
C 事件驱动：

| 6.12（BPF） | 6.6 回移 |
|---|---|
| `hb_bpf_cpuperf_set(rq, perf, HEAVY_BOOST)`，由 BPF 在 critical task 入队时调用 | 集群内正在运行的 task 带 deadline `sched_prop`（critical task monitor 打的） |
| `hb_bpf_cpuperf_set(rq, perf, TOP_TASK_BOOST)`，BPF 在 top task 负载超阈值时调用 | 集群内正在运行 top-app 任务（`sched_task_group` 的 cgroup 名为 `top-app`/`ss-top`，与 hmbird 的 `cgrp_name_to_idx()` 一致） |
| `hb_bpf_cpuperf_set(rq, perf, CAMREA_BOOST)` + `hb_bpf_check_pipeline_delayed()` | `hmbird_camera_boost_wanted()`，即 CameraScene 的 pipeline 延迟状态 |

三个条件都受 `heavy_boost_param.type` 位掩码控制，默认 0（关闭），
行为与 6.12 一致：用户态写 `heavy_boost` 才生效。提升算法沿用
`hmbird_II_freqgov` 的 `bottom_perf` / `boost_weight`。

## 与 6.12 的差异（已刻意保留）

- critical task monitor 的 6.12 版本用 `oplus_bsp_waker_identify.ko` 的
  `set_ttwu_callback()` 统计唤醒次数；6.6.118 没有该模块，本回移改在
  `enqueue_task_hmbird()` 的 `ENQUEUE_WAKEUP` 分支调用
  `hmbird_critmon_note_wakeup()`，统计口径一致。
- 6.12 的 `sched_prop` 是 64 位组合（`prefer_cluster/prefer_cpu/uclamp/...`），
  6.6 hmbird 只消费 deadline 低 8 位（`SCHED_PROP_DEADLINE_MASK`）。
  `critical_task` 的写入格式仍是
  `type pid name sched_prop sched_prop_mask`，本回移取
  `sched_prop & SCHED_PROP_DEADLINE_MASK` 作为 deadline level；
  mask 不含 deadline 位时忽略该记录。
- `CameraScene` 只保留 C 侧实际参与调频的状态（`key_info`、
  `boost_threshold`、`boost_enable`）。`camera_sub_scene`、`kswapd0_boost`、
  `crit_bias`、`synergy`、`eas_bias`、`core_ctrl`、`crit_ordi_ratio`
  只被 6.12 BPF 策略读取，6.6 没有消费者，未回移。
- 6.12 的 HEAVY boost 有一次性的 `hmbird_gov_heavy_boost_flag` 清除逻辑
  （在 CameraScene dispatch 里置位、下一次窗口翻转清除）。6.6 在每个
  窗口翻转重新判定条件，条件消失即清除，没有保存“跨窗口一次性”语义。

## 应用

按顺序（前两步由 `patch/fengchi`、`patch/oneplus15` 提供）：

```bash
bash patch/fengchi/apply_ace6_hmbird.sh        /path/to/common
bash patch/oneplus15/apply_oneplus15_hmbird.sh /path/to/common
bash patch/oneplus15sched/apply_oneplus15_sched.sh /path/to/common
```

脚本幂等：重复执行输出“跳过”，不会重复插入 include/call。

## 验证

```bash
# 6.6.118 源码，clang 19
make ARCH=arm64 LLVM=1 O=out gki_defconfig
bash patch/fengchi/apply_ace6_hmbird.sh <src>
bash patch/oneplus15/apply_oneplus15_hmbird.sh <src>
bash patch/oneplus15sched/apply_oneplus15_sched.sh <src>
make ARCH=arm64 LLVM=1 O=out kernel/sched/
llvm-nm out/kernel/sched/build_policy.o | \
  grep -E 'hmbird_(camera_init|critmon_init|boost_apply)'
```

`kernel/sched/` 全部对象以 `-Werror` 编译通过，符号存在（本地已执行）。

CI 在 `ENABLE_SCX=true` 时额外检查 `System.map` 含
`hmbird_camera_init`、`hmbird_critmon_init`、`hmbird_boost_apply`。

## 运行时接口

```bash
# 打开相机 boost，并上报 pipeline 状态（stage pipeline）
echo 1 > /proc/sys/hmbird_Camera/boost_enable
echo 0 0 > /proc/sys/hmbird_Camera/key_info     # pipeline 0 进入慢路径
echo 1 0 > /proc/sys/hmbird_Camera/key_info     # pipeline 0 结束

# 打开三类提频，并设置提升参数
echo 14 400 140 > /proc/sys/hmbird_II/heavy_boost   # HEAVY|TOP_TASK|CAMERA
cat /proc/sys/hmbird_II/heavy_boost

# 设定目标应用主线程，再把两个线程名标为关键任务（deadline level 2）
echo "1 12345 # 1 -1 mali-g 2 ff" > /proc/sys/hmbird_II/critical_task
cat /proc/sys/hmbird_II/critical_task
```

## 未验证 / 风险

- 本机没有 RMX5010 实机，全部改动只做了编译与符号验证；调频和唤醒路径
  的运行时行为需要在真机上确认（`dmesg | grep hmbird_boost`、
  `/sys/devices/system/cpu/cpufreq/policyX/scaling_cur_freq`）。
- `hmbird_boost_apply()` 在窗口翻转时读取同集群其他 CPU 的 `rq->curr`，
  是无锁读；对提频启发式可以接受，但不是严格一致。
- `critical_task_monitor` 的候选排序依赖唤醒计数，8 秒窗口内没有唤醒的
  候选不会被打 `sched_prop`（与 6.12 相同）。
- `hmbird_camera_boost_wanted()` 的 `boost_enable` 默认 0；用户态不写
  sysctl 时三个 boost 分支都不会触发，等效于不改变现有调频。
- 6.12 的 BPF 策略、用户态 loader、`hb_bpf_*` kfuncs 以及
  `select_cpu/enqueue/dispatch/tick` 的决策本身没有回移。
