# scx 开启窗口普通 SCHED_OTHER 任务不派发：6.6 回移漏掉 ext 类的 balance

2026-12-15，RMX5010（`354cbb84`）上 D+ 回滚修复内核（`9a74842`，D 基线
`walt_init_mode=no-exports` + 17.0 `libhmbirdm.so` manager + 带 type=9 场景
心跳的 feeder）：`type=1` attach 成功、`scx_enabled=1`、`governor=hmbird`，
但整个 attach 窗口内普通 `SCHED_OTHER` 用户态任务得不到调度，manager 的 5s
场景看门狗触发的自动 detach 每次都精确落在 5.013~5.015s。上机取证见
`tmp/hmbird-feeder-heartbeat-verify/SUMMARY.md`（任务 `c6cb804ee4c6e953`），
idle-kick 修复（commit `de86450`）已进最终整合内核后真机复测仍复现，证据见
`tmp/scx-kick-accept/SUMMARY.md`（任务 `b5ed65bcf3f237c7`）。

## 现象与判读

- `logcat` 整段停产：例如 attach `10:03:46.431 → 10:03:51.459` 期间每秒
  条数为 `226:9, 227:4, 228:0, 229:0, 230:0, 231:1188`（detach 后暴增）。
- 普通后台 `while true; do date; sleep 0.5; done` 在 5s 窗口内只输出 1 次，
  时间戳直接跳 5s；最终整合包复测 gap 5.224s。
- manager 线程只有 `SCHED_FIFO 89` 的 binder/watchdog 线程在跑；
  `HeartbeatFeeder`（`/proc/oplus_hmbird/manager_hb_feed`，`SCHED_OTHER`）整窗口
  没运行，`manager_hb_stat feed_count` 不增。
- 内核 `[hmbird_dfx]` 在 scx enabled 后约 2.6~2.7s 报
  `heartbeat - oplusHmbirdBpfManager TIMEOUT, notifying gpa to exit`。
- `chrt -f 60` 启动 `HmHeartbeat` 可让 attach 保持 11s（type=9 心跳能续 5s
  看门狗），说明 5s 是用户态看门狗；但普通任务仍几乎不运行（logcat 窗内
  只有零星条目），说明问题不是心跳协议，而是 ext 类下的普通任务不派发。
- RT 任务不受影响：RT 类在 `ext_sched_class` 之上，manager 的 FIFO 89 线程
  不经过 sched_ext；所以只有它按时跑完 5s 触发 detach。

## 第一版假设（idle kick）为什么不够

17.0 `libhmbirdm.so` 内嵌的 `hmbird_II` BPF 对象里确实只有一处
`hb_bpf_kick_cpu_if_idle(cpu)` 调用（`hmbird_II_enqueue` 内 0x1d30）。
6.6 回移当时把它留成空实现，于是先做了 `scx_kick_cpu_if_idle()` →
`scx_bpf_kick_cpu(cpu, SCX_KICK_IDLE)`（`de86450`）。但把该 BPF 对象的
BTF.ext 行号与反汇编逐条对位后可以确认：

- 这个调用位于 `hmbird_II_enqueue` 内联的 **top-app boost** 路径
  （`hmbird_II.bpf.c:95-155`）：前面有 `if (!top_app_boost || p->cpus_ptr !=
  __cpu_active_mask) goto 普通派发`、`hb_bpf_get_allow_mask` 必须等于整机
  active mask、`is_top_app(p) && taskc->demand_scaled > topapp_boost_tbl[0].demand`
  等门槛；`/proc/sys/hmbird_II/topapp_boost` 默认为 0，普通任务与
  `HeartbeatFeeder`/adb shell 的 enqueue **根本不会走到这个调用点**。
- 普通任务走的是 `idx = HMBIRD_DSQ_FLAG_PER_CLUSTER | cluster_id | cflag`
  的 per-cluster 用户 DSQ，`scx_bpf_dispatch()` 只把它放进 DSQ；把它们搬到
  当前 CPU local DSQ 靠的是 `hmbird_II_dispatch`（`ops.dispatch()`）里的
  `scx_bpf_consume()`。
- 因此真机上 `scx_kick_cpu_if_idle` 符号存在、静态闸门也过，但正常负载下
  一次都不会被调用；idle-kick 补丁仍保留（top-app boost 打开时语义正确，
  且与 stock 6.12 一致），但它不是这次饥饿的根因。

## 真正根因：6.6 core 的 balance 调用范围漏了 ext 类

6.6.118 的调度类布局是 `fair → hmbird → ext → idle`，且 `struct sched_class`
仍用 6.6/OnePlus 的 “`put_prev_task_balance()` 先调各 class 的 `balance()`，
再 `class->pick_next_task()` 收尾” 模式（6.6 没有 6.12 的通用
`pick_task()` wrapper）：

1. `kernel/sched/core.c` 的 `put_prev_task_balance()` 在
   `CONFIG_HMBIRD_SCHED=n` 时走通用
   `for_class_range(class, prev->sched_class, &idle_sched_class)`。
   `for_class_range` 从 `prev->sched_class` 开始按地址向 idle 方向走：
   - 当 CPU 之前是 idle task（`prev->sched_class == idle_sched_class`，
     这是空闲核被唤醒时最常见的情况）时，起点就是 idle，循环 **一次都不
     执行**，`balance_scx()` 根本不会被调用；
   - `for_class_range` 里也没有 6.12 `for_balance_class_range()` 的
     `prev_class > &ext_sched_class ? &ext_sched_class : prev_class` 钳位，
     所以 `prev==idle` / `prev` 低于 ext 时 ext 永远轮不到 balance。
2. `ext_sched_class.pick_next_task = pick_next_task_scx()` 只调用
   `pick_task_scx()` 从 **本 CPU 的 local DSQ** 取任务，本身不调用
   `balance_scx()`；`balance_scx()` 没被 `put_prev_task_balance()` 调到，
   `ops.dispatch()`（`hmbird_II_dispatch` → `scx_bpf_consume`）就不会执行，
   per-cluster DSQ 里的普通任务永远搬不到 local DSQ。
3. `put_prev_task_balance()` 的 balance 循环在 `scx_switched_all()` 后没有
   跳过 `fair`：`balance_fair()` 看到 `rq->nr_running`（含 ext 任务）就返回
   1，循环随即 `break`，即使 prev 是 RT/fair 也不会走到后面的
   `balance_scx()`。

结果：一旦某 CPU 进入 idle（或从 RT/fair 切走），即使 `scx_enabled=1`、
governor=hmbird，下一次调度只跑 idle 类（或直接没有 ext 任务可 pick），
所有普通 `SCHED_OTHER` 任务（shell、logcat、HmHeartbeat、manager 的
`HeartbeatFeeder`）整段卡在远端 DSQ；RT 类直接由 `rt_sched_class` 从 rt rq
取任务，所以 manager 的 FIFO 89 看门狗照常运行并在 5s 触发自动 detach。
这也解释了之前 `chrt -f 60` 能续命但普通任务仍饿的现象。

## 修法

1. `kernel/sched/core.c` 的 `put_prev_task_balance()` 增加
   `CONFIG_SCHED_CLASS_EXT && !CONFIG_HMBIRD_SCHED` 分支：仅在
   `scx_enabled()` 且 prev 低于 ext（`prev->sched_class > &ext_sched_class`，
   即 idle）时从 `&ext_sched_class` 开始做 balance，与 6.12 的
   `for_balance_class_range()` 语义一致，保证每次调度（含从 idle 唤醒）都
   先跑 `balance_scx()` → `ops.dispatch()`；scx 未启用时不钳位，起点保持
   `prev->sched_class`（idle 时循环为空），不会调用尚未初始化
   `global_dsqs` 的 `balance_scx()`。
2. `kernel/sched/core.c` 的 `put_prev_task_balance()` balance 循环里补上
   `if (class == &fair_sched_class && scx_switched_all()) continue;`，
   与 6.12 一致：全量切到 ext 后跳过 fair 的 balance，避免 `balance_fair()`
   返回 1 把 `balance_scx()` 截断（`for_each_class` 的全局用法不变，避免
   影响 hotplug 的 rq_online/rq_offline 遍历）。
3. 保留 `scx_kick_cpu_if_idle()` / `hb_bpf_kick_cpu_if_idle()` 的
   `SCX_KICK_IDLE` 实现（top-app boost 路径的正确语义；不影响正常路径）。
4. 文档与 CI：`Check sched_ext symbols` 增加源码闸门，要求 core.c 的
   `put_prev_task_balance()` 在 `CONFIG_SCHED_CLASS_EXT` 下用
   `scx_enabled()` 保护 ext 起点钳位，且 balance 循环在
   `scx_switched_all()` 时跳过 fair；保留原 idle-kick 闸门。

安全性：`balance_scx()` 在 6.12 就是设计为可在从 idle 唤醒的
`prev == idle` 上调用（`prev_on_scx` 为 false、`scx_rq_bypassing()` 等检查
都在）；钳位本身带 `scx_enabled()` 条件，未启用 scx 时起点保持 idle，循环
为空，`next_active_class()` 也仍跳过 ext，不改变开机/detach 后日常路径与
`global_dsqs == NULL` 状态。

## 验证路径

1. 静态检查（本仓库）：
   ```bash
   (cd patch/sched_ext && sha256sum -c SHA256SUMS)
   bash -n patch/sched_ext/apply_sched_ext.sh
   python3 -m unittest discover -s tools/hmbird -p 'test_*.py'
   python3 -m unittest discover -s tools/flash -p 'test_*.py'
   ```
   在 6.6.118 源码树上依次应用 `sched_ext_core.patch` 与
   `sched_ext_hmbird_off.patch`（本地 dry-run 已验证新 hunk 可应用），CI
   `Check sched_ext symbols` 同时核对新增 balance/branch 闸门。
2. 出包：按 D 基线参数跑 `Build_rmx5010`（`enable_hmbird_ext=true`、
   `enable_bbg=false`、`walt_init_mode=no-exports`），取 AK3 artifact，按仓库
   方式重新组 kit（换入新 AK3，其余组件不变）。
3. 上机（刷写/重启需用户授权，本任务只完成到 CI 出包）后验收：
   - 确认新内核身份（`/proc/version`、`boot_a` sha256、kallsyms 含
     `scx_kick_cpu_if_idle`，dtbo/manager 与包一致）；
   - feeder `attach 60`，在窗口内**并发**采样：
     `scx_enabled=1` 且 `governor=hmbird` 期间，普通 shell 的 `date`/`sleep`
     循环正常输出、logcat 每秒持续有日志、客户端 `count_ok` 递增、
     `/proc/oplus_hmbird/manager_hb_stat` 的 `feed_count` 递增，且 attach 后
     2.5s 内 dmesg 不再出现 `heartbeat - oplusHmbirdBpfManager TIMEOUT`；
   - attach 应保持到 60s 租约结束或 feeder `exit`，不再 5s 自动 detach；
   - `exit` 后确认 `bpf_status=4 (detach)`、`detach_ret=1`、
     `scene.attached=none`、`scx_enabled=0`、governor 回 `walt`，dmesg 无新增
     `list_add double add`/BUG/Oops/panic。

## 残留风险

- 本次修的是 6.6 回移的 ext 类 balance 调度路径；如果后续把 6.6 core 的
  `put_prev_task_balance`/`pick_next_task` 换成 6.12 的 `pick_task` wrapper，
  需要重新核对本钳位与 balance 循环跳过 fair 的逻辑是否仍需保留。
- `SCX_KICK_IDLE` 仍保留用于 top-app boost 路径；目标 CPU 被 RT 占用时不会
  抢占 RT，这是 RT 优先级语义。
- 17.0 BPF 调度器还有 `hb_bpf_get_allow_mask`/`hb_bpf_disallow_run_rq`/
  `hb_bpf_boost_soft_min_freq` 等 6.6 降级/部分实现；它们不在本次故障链路上，
  若后续出现别的场景行为差异，需要按同样方法反汇编 BPF 调用点继续补。
- 现有非致命问题未处理：`freq_qos_update_request` WARNING、GPU msm_kgsl
  WARNING，以及 D 基线 stock `sched_walt.ko`/`sched_assist.ko` 的 hook。
- 本任务只完成源码修复、静态检查与 CI 出包；真机刷入与 60s 验收需要用户
  授权，尚未执行。
- libhmbirdm.so 的 BPF 对象是 17.0 版本专属；换 OTA 后需重新核对 enqueue 路径
  是否仍只有这一处 idle kick 调用，或是否新增了需要实现的 kfunc。
