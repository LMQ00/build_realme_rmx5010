# 一加 15 hmbird_II 频率调速器（6.6.118 回移）

## 来源

一加 15（PLK110，ColorOS 17 / 6.12.69）把 hmbird 拆成两部分：

- 内核模块 `oplus_bsp_sched_ext.ko`：`vendor/oplus/kernel/cpu/sched_ext/`
- 用户态 BPF 调度器 `libhmbirdm.so`：`vendor.oplus.hmbird.apex`

内核模块源码取自 OnePlusOSS：

- 仓库：`OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8850`
- 分支：`oneplus/sm8850_b_16.0.0_oneplus_15`
- 目录：`vendor/oplus/kernel/cpu/sched_ext/`

全量包（`PLK110_17.0.1.201.zip`）用于核对模块版本、BPF 程序名和用户态
`scx`/`hmbird` 调速器选路；本目录只回移可由源码确定的频率调速器部分。

## 为什么不是整份模块

一加 15 的调度策略在用户态 BPF 程序里（`hmbird_II_ops` 的
`select_cpu/enqueue/dispatch/tick/...`），依赖 6.12 sched_ext 的
`sched_ext_ops`、`rq->scx`、`scx_bpf_*` kfuncs 和 BPF CO-RE 类型。
RMX5010 的 6.6.118 源码使用另一套 in-tree C hmbird
（`hmbird_sched_class`、`rq->android_oem_data1`、`hmbird_ops`），
没有这些 ABI，不能直接加载一加 15 的 BPF 对象。

本目录回移的是 **频率调速器**，也就是 OnePlus 15 模块中
`hmbird_II/hmbird_II_freqgov.c` 的算法：

- `target_loads` / `mul_tl` 目标负载曲线
- `soft_freq_max` / `soft_freq_min` / `soft_freq_cur`
- `apply_freq_immediately`
- fast switch / kthread 慢路径
- 每个 cluster 独立策略，`dvfs_possible_from_any_cpu`
- 以 hmbird WALT 的 `get_hmbird_cpu_util()` 作为 perf 输入，窗口翻转时
  逐 CPU 更新（替换原先只对 CPU0 触发一次的做法）

调度策略本身仍是本仓库上一版（Ace 6）的 in-tree C hmbird，本目录不改
`select_task_rq_hmbird()` / `enqueue_task_hmbird()` / `dispatch`。

## 接口

- governor 名：`hmbird`，并注册兼容别名 `scx`（原厂用户态写的是 `scx`）。
- 选路：
  - 写 `/proc/hmbird_sched/scx_enable 1` 后自动切到 `scx`，并自动打开
    `slim_walt_ctrl`（调速器的负载输入依赖 WALT 窗口）；
  - 写 `/proc/hmbird_sched/slim_freq_gov/scx_gov_ctrl 1` 切换，写 `0` 恢复原 governor。
- tunables：`/sys/devices/system/cpu/cpufreq/policyX/scx/`
  （若通过 `hmbird` 名挂载则为 `.../hmbird/`）：
  `target_loads`、`mul_tl`、`soft_freq_max`、`soft_freq_min`、
  `soft_freq_cur`、`apply_freq_immediately`。

## 应用

先应用 Ace 6 风驰（本目录依赖它安装的 `kernel/sched/hmbird/`）：

```bash
bash patch/fengchi/apply_ace6_hmbird.sh /path/to/common
bash patch/oneplus15/apply_oneplus15_hmbird.sh /path/to/common
```

脚本幂等，并做以下锚点检查：

- 内核版本必须是 6.6.118；
- `kernel/sched/hmbird/hmbird.c`、`build_policy.c` 必须存在；
- `build_policy.c` 编入 `hmbird/hmbird_freqgov.c`；
- `scx_enable` / `scx_gov_ctrl` 已接入调速器；
- WALT 窗口翻转已改为逐 CPU 触发 `cpufreq_update_util()`；
- `hmbird_rq` 的 `prev_runnable_sum_fixed` / `prev_window_size` 已初始化；
- 调速器启动时 `next_freq` 取 `policy->cur`，避免 `limits` 把 0 解析成最低频。

## 验证

本地已按 CI 的同版本源码（6.6.118）用 clang 19 编译过：

```bash
make ARCH=arm64 LLVM=1 O=out gki_defconfig
bash patch/fengchi/apply_ace6_hmbird.sh /path/to/common
bash patch/oneplus15/apply_oneplus15_hmbird.sh /path/to/common
make ARCH=arm64 LLVM=1 O=out kernel/sched/build_policy.o
make ARCH=arm64 LLVM=1 O=out kernel/sched/
```

`build_policy.o` 与 `kernel/sched/` 全部对象编译通过（含 `-Werror`），
`llvm-nm` 可见 `cpufreq_hmbird_gov`、`cpufreq_scx_gov`、
`hmbird_freqgov_init`。

1. CI：`Build_rmx5010` 先应用 Ace 6，再应用本目录；`ENABLE_SCX=true` 时
   构建后额外检查 `System.map` 含 `cpufreq_hmbird_gov` / `cpufreq_scx_gov` /
   `hmbird_freqgov_init`，关闭 SCX 时不检查这些符号。
2. 开机：
   ```bash
   cat /proc/hmbird_sched/slim_freq_gov/scx_gov_ctrl
   cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor
   cat /sys/devices/system/cpu/cpufreq/policy0/scx/target_loads
   ```
3. 切到游戏后观察 `/sys/devices/system/cpu/cpufreq/policyX/scaling_cur_freq`
   随窗口负载变化；`dmesg | grep hmbird_II_freqgov` 应出现
   `start cluster[...]` 日志。
4. DTBO 不变：仍由 `tools/dtbo/patch_hmbird_dtbo.py` 注入
   `HMBIRD_OGKI`，本调速器不依赖 `config_type`。

## 未回移

- `hmbird_II.bpf.c` 的 BPF 调度策略（DSQ 选址、top-app/camera 提升、
  `hb_bpf_*` kfuncs）
- `hmbird_CameraScene`、`hmbird_II_critical_task_monitor`、`hmbird_dfx`、
  `hmbird_minidump` 的 6.12 版本
- 一加 15 的 `cpufreq_hmbird_gov` 名字（本回移以 `hmbird` + `scx` 兼容名注册）

这些需要把 6.12 sched_ext/BPF ABI 回移到 6.6，属于下一阶段。
