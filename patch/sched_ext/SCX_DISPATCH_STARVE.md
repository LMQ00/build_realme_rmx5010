# scx 开启窗口普通 SCHED_OTHER 任务不派发：`hb_bpf_kick_cpu_if_idle` 空实现

2026-12-15，RMX5010（`354cbb84`）上 D+ 回滚修复内核（`9a74842`，D 基线
`walt_init_mode=no-exports` + 17.0 `libhmbirdm.so` manager + 带 type=9 场景
心跳的 feeder）：`type=1` attach 成功、`scx_enabled=1`、`governor=hmbird`，
但整个 attach 窗口内普通 `SCHED_OTHER` 用户态任务得不到调度，manager 的 5s
场景看门狗触发的自动 detach 每次都精确落在 5.013~5.015s。上机取证见
`tmp/hmbird-feeder-heartbeat-verify/SUMMARY.md`（任务 `c6cb804ee4c6e953`）。

## 现象与判读

- `logcat` 整段停产：例如 attach `10:03:46.431 → 10:03:51.459` 期间每秒
  条数为 `226:9, 227:4, 228:0, 229:0, 230:0, 231:1188`（detach 后暴增）。
- 普通后台 `while true; do date; sleep 0.5; done` 在 5s 窗口内只输出 1 次，
  时间戳直接跳 5s。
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

## 根因

17.0 `libhmbirdm.so` 内嵌的主调度器 BPF 对象（`hmbird_II_ops`）在
`hmbird_II_enqueue` 里把任务通过 `scx_bpf_dispatch()` 放进 **目标 CPU 的
per-CPU DSQ**；当 DSQ 入队后队列数 <=1 且目标 CPU 不等于当前 CPU 时，它调用
`hb_bpf_kick_cpu_if_idle(cpu)` 去唤醒可能空闲的目标 CPU。该调用在 BPF 对象里
只有一处（`hb_bpf_kick_cpu_if_idle`，`hmbird_II_enqueue` 内 0x1d30），对象
里没有直接调用 `scx_bpf_kick_cpu`。

6.6 回移时这个 kfunc 被留成了空实现（原注释：`wake_up_if_idle` 会在 enqueue
持本地 rq 锁时取目标 rq 锁，存在 ABBA 风险，而 6.6 没导出
`smp_send_reschedule`）。后果是：

1. 普通任务被 BPF 调度器派发到某个 CPU 的 per-CPU DSQ 后，该 CPU 若处于 idle
   或不再进入调度（NOHZ 停 tick / 只有 RT 在跑），没有 kick 就不会走
   `balance_scx() -> ops.dispatch()`，DSQ 里的任务永远不被搬到 local DSQ；
2. `ext_sched_class` 位于 RT 类之下，所以 `SCHED_FIFO 89` 的 manager 线程照常
   运行，而所有普通 `SCHED_OTHER` 任务（adb shell、logd、HmHeartbeat、
   `HeartbeatFeeder`、部分 kworker）被卡在远端 per-CPU DSQ；
3. manager 的 `HeartbeatFeeder` 写不进去，内核 `manager_hb` 的 2.5s 定时超时
   自然触发；这是同一根因的下游表现，不是第二个独立 bug。

## 修法

保留 D+ 回滚修复基线（`fair_pick_replace_next_task()` 与
`pick_next_task_fair()` 的 `if (p->se.on_rq)` 守卫）不动，只补 idle kick：

- `kernel/sched/ext.c` 新增内部 helper `scx_kick_cpu_if_idle(cpu)`，直接复用
  sched_ext 已有的 `scx_bpf_kick_cpu(cpu, SCX_KICK_IDLE)`；
- `kernel/sched/ext.h` 声明它（`CONFIG_SCHED_CLASS_EXT=n` 时有空桩）；
- `drivers/oplus/sched_ext/hmbird_kfunc.c` 的
  `hb_bpf_kick_cpu_if_idle()` 改为校验 cpu 后调用
  `scx_kick_cpu_if_idle(cpu)`。

安全性：`scx_bpf_kick_cpu(..., SCX_KICK_IDLE)` 本身会把实际 kick 弹到本 CPU
的 `irq_work`，`kick_cpus_irq_workfn()` 在 enqueue 路径返回、本地 rq 锁释放
之后才用 `raw_spin_rq_lock_irqsave()` 取目标 rq 锁，确认 `can_skip_idle_kick()`
为假（目标 idle 或正在 balance）时调用 `resched_curr()`。因此：

- 不会在持有本地 rq 锁的 BPF enqueue 上下文中嵌套取目标 rq 锁（避开 ABBA）；
- 只在目标 CPU idle 时 kick，保持原 kfunc 的 `if_idle` 语义；
- `scx_rq_bypassing()` 时 sched_ext 自己会跳过 kick，不影响 enable/disable
  换类循环；
- 不 attach / scx 关闭时没有任何调用路径，日常行为不变。

## 验证路径

1. 静态检查（本仓库）：
   ```bash
   (cd patch/sched_ext && sha256sum -c SHA256SUMS)
   bash -n patch/sched_ext/apply_sched_ext.sh
   python3 -m unittest discover -s tools/dtbo -p 'test_*.py'
   python3 -m unittest discover -s tools/flash -p 'test_*.py'
   python3 -m unittest discover -s tools/hmbird -p 'test_*.py'
   ```
   CI 的 `Check sched_ext symbols` 新增静态闸门：`kernel/sched/ext.c` 的
   `scx_kick_cpu_if_idle()` 必须调用 `scx_bpf_kick_cpu(cpu, SCX_KICK_IDLE)`，
   `hmbird_kfunc.c` 的 `hb_bpf_kick_cpu_if_idle()` 必须调用
   `scx_kick_cpu_if_idle(cpu)`（不允许退回空实现）。
2. 出包：按 D 基线参数跑 `Build_rmx5010`（`enable_hmbird_ext=true`、
   `enable_bbg=false`、`walt_init_mode=no-exports`），确认构建与所有 sched_ext
   闸门通过，取 AK3 artifact，按仓库方式重新组 kit（换入新 AK3，其余 D 包
   组件不变）。
3. 上机（刷写/重启需用户授权，本任务只完成到 CI 出包）后验收：
   - 确认 D 身份（`/proc/device-tree/soc/oplus,hmbird/config_type/type` 为
     `HMBIRD_EXT`、`walt` 状态与 D 包一致）；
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

- 本次只修了 **idle CPU 的 kick**。如果目标 CPU 被 RT 任务长期占用，
  `SCX_KICK_IDLE` 不会抢占 RT（`can_skip_idle_kick()` 对非 idle CPU 直接跳过），
  普通任务仍要等 RT 让出 CPU；这是 RT 优先级语义，`chrt -f` 心跳不是产品方案。
- 17.0 BPF 调度器还有 `hb_bpf_get_allow_mask`/`hb_bpf_disallow_run_rq`/
  `hb_bpf_boost_soft_min_freq` 等 6.6 降级/部分实现；它们不在本次故障链路上，
  若后续出现别的场景行为差异，需要按同样方法反汇编 BPF 调用点继续补。
- 现有非致命问题未处理：`freq_qos_update_request` WARNING、GPU msm_kgsl
  WARNING，以及 D 基线 stock `sched_walt.ko`/`sched_assist.ko` 的 hook。
- 本任务只完成源码修复、静态检查与 CI 出包；真机刷入与 60s 验收需要用户
  授权，尚未执行。
- libhmbirdm.so 的 BPF 对象是 17.0 版本专属；换 OTA 后需重新核对 enqueue 路径
  是否仍只有这一处 idle kick 调用，或是否新增了需要实现的 kfunc。
