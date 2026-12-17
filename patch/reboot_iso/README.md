# 看门狗重启定位：单变量隔离变体

本目录仅用于定位 RMX5010（D 内核 + `HMBIRD_EXT` dtbo）在熄屏 s2idle 阶段
触发 QCOM Apps Watchdog bark → panic 的根因，不改变默认构建行为。

`apply_iso.py` 在 `apply_sched_ext.sh` / `apply_walt612.sh` 之后执行；CI 新输入
`reboot_isolation` 选择变体，`enable_cloud_spoof` 控制是否保留崩溃内核中的
`oplusboot.prjname -> 24831` 伪装。每个变体相对 **D+云控崩溃基线** 只改一个变量。

## 已确认的现场与静态证据

- 12-17 15:12 复现（D+云控内核 `3d693089…`，commit `5932ad6`，`boot_a` 与
  `dtbo_a=9364ec93…`，`hmbird_userspace`/`lz4kds` ABSENT）的 minidump 控制台：
  - `PM: suspend entry (s2idle)` → `[PMICWD]suspend_prepare/suspend_late/suspend_noirq`
    → `suspend ns: 482141429429`；
  - `gh-watchdog ... QCOM Apps Watchdog bark! Now = 482.141455`，`last pet at
    482.138812`，`cpu alive mask from last pet 09`，`Suspend in progress`；
  - `CPU0 ... is idle`，`Watchdog work is pending at CPU(0)`；
  - 崩溃 CPU0 的栈：`handle_softirqs ← __do_softirq ← ... ← el1_irq ←
    cpuidle_enter_s2idle ← do_idle ← cpu_startup_entry ← secondary_start_kernel`；
  - `Kernel panic - not syncing: Handle a watchdog bite! - Falling back to kernel panic!`
    随后 qcom_wdt panic handler 打印 `vWdog-CTL: 1, vWdog-time since last pet: 201,
    vWdog-expired status: 1` 并触发 late bite。
- `qcom_wdt_core.ko` 反汇编：`qcom_wdt_pet_suspend` 作为 gh-watchdog 的
  `dev_pm_ops.suspend_late` 调用（`gh_wdt_dev_pm_ops` +0x40/+0x50 指向它），
  在 `suspend_late` 阶段调用 `gh_reset_wdt`（SMC `0x86000007`）一次，删除
  pet timer（wdog+0xe0）与另一个 timer（wdog+0x3d0），然后更新软件 `last_pet`
  （sched_clock）。`wakeup_enable=1` 时它按 `qcom_wdt_pet_suspend` 的分支跳过
  `gh_disable_wdt`，保持 watchdog 使能。`qcom_enhance_watchdog.ko` 的
  `Watchdog work is pending at CPU(0)` 来自 bark 时读 qcom_wdt kthread 任务状态。
  时序上还有更强的证据：`msm_show_epoch` 在 suspend_noirq 打印 `suspend ns:
  482141429429`，随后 25 µs 就打印 `QCOM Apps Watchdog bark! Now = 482.141455`，
  而 `last pet at 482.138812` 只早 2.6 ms；12-16 两次同因 crash 的 last pet 也只
  早 5.3 ms / 3.4 ms，且 CPU0 栈已经进入 `cpuidle_enter_s2idle`。所以它不是
  “20 s 没人喂狗”的普通超时；`qcom_wdt_pet_suspend` 在 suspend_late 刚调用完
  `gh_reset_wdt`（SMC `0x86000007`，失败会打印 `failed to reset vWDOG`，
  现场切片无此日志），`wakeup_enable=1` 分支又让 vWdog 在 suspend 中保持使能。
  另有注意点：panic 后 `qcom_wdt_panic_handler` 会再次 pet 并把 bark/bite 改成
  `panic_timeout*1000+10000` ms，随后 late-bite 打印的 `vWdog-time since last
  pet: 201` 是 panic 路径再次 pet 之后的计数（约 201 ms 量级），不能当作原
  bark 的超时计数。
- 崩溃内核的 D 特征同时包括：
  1. `vendor_ko_force_load.patch` + `CONFIG_MODULE_FORCE_LOAD=y`：694 个厂商 KO
     带 F taint 加载，启动有 1573 条 `disagrees about version of symbol`，其中
     包含 `qcom_wdt_core`、`gh_virt_wdt`、`qcom_enhance_watchdog`、
     `oplus_bsp_dfr_pmic_watchdog`；根因是 sched_ext 回移改变
     `task_struct`/`rq`/`sched_class` 等被 genksyms 展开的类型（`task_struct` 与
     `rq` 的 `scx` 已追加到末尾，但 `sched_class.switching_to` 插在中间）。
  2. `init/main.c` 把 `oplusboot.prjname` 改写为 24831（云控伪装）。
  3. 内置 `hmbird_II`：仅在 DT `config_type=HMBIRD_EXT` 时由 `late_initcall`
     初始化（`hmbird_prepare_and_check` → kfunc/sysctl/freqgov/freq_qos/ctm/dfx/
     minidump + `hmbird_II_init`）。其中 `hmbird_II_init` 注册的常驻 hook 包括
     `hmbird_shadow_tick_init()` 的 `android_vh_scheduler_tick`、`sched_switch`、
     `android_vh_tick_nohz_idle_stop_tick`，以及 `android_vh_dup_task_struct` 等；
     即使未 attach（`hmbird_enable=0`、`scx_enabled=0`），部分 handler 也会在每次
     fork/tick/进入 idle 时运行。
  4. `sched_ext` 核心常驻 hook：`scx_init()` 无条件注册 `scx_pm_notifier`，在
     `PM_SUSPEND_PREPARE` 调 `scx_ops_bypass(true)`（未判断 `scx_enabled()`，会
     修改所有 rq 的 `SCX_RQ_BYPASSING`）；`sched_cpu_activate/deactivate` 无
     `scx_enabled()` 守卫调用 `scx_rq_activate/deactivate` → `handle_hotplug()`
     （未启用时走 `scx_ops_exit`；因 `scx_exit_kind` 初值 `SCX_EXIT_DONE` 不会
     实际入队，但每轮热插拔仍更新 `scx_hotplug_seq` 与 rq 标志）。
  5. in-tree WALT 为 `CONFIG_WALT_COMPILE_ONLY=y` + `CONFIG_WALT_NO_EXPORTS=y`：
     `walt_module_init` 未注册 initcall，不注册 syscore ops（`walt_suspend`）/
     hook/cycle-counter driver；只有代码与未导出符号留在 vmlinux。
- 对照：无 D 特性、无 `HMBIRD_EXT` 的 CI 自编译内核（`79dbd825…`，taint 4608
  W+O，无 F）稳定 15h+、722 次 suspend 成功；但“D 内核 + 无 EXT dtbo”此前
  没有做过熄屏 s2idle 触发测试，因此不能只凭现状排除 D 核心特性本身。

## 变体（每个只改一个变量）

| 变体 | `reboot_isolation` | `enable_cloud_spoof` | dtbo | 单变量 |
|---|---|---|---|---|
| `baseline-d-cloud` | `none` | `true` | EXT (`9364ec93…`) | 对照（与崩溃内核等价） |
| `no-cloud-spoof` | `none` | `false` | EXT | 去云控项目号伪装（纯 D） |
| `no-ext-dtbo` | `none` | `true` | OGKI-only (`c433791b…`) | 只换无 `HMBIRD_EXT` 的 dtbo，`hmbird_II` 不初始化 |
| `no-hmbird-init` | `no-hmbird-init` | `true` | EXT | `hmbird_common_init()` 入口直接返回 |
| `no-shadow-tick` | `no-shadow-tick` | `true` | EXT | 只跳过 `hmbird_shadow_tick_init()` 的 3 个常驻 hook |
| `no-hmbird-hooks` | `no-hmbird-hooks` | `true` | EXT | 跳过 shadow-tick + hmbird_II 全部 `register_trace_*` |
| `guard-scx-hooks` | `guard-scx-hooks` | `true` | EXT | `scx_pm_handler`/`scx_rq_activate/deactivate` 加 `scx_enabled()` 守卫 |
| `ignore-crc-no-taint` | `ignore-crc-no-taint` | `true` | EXT | CRC mismatch 仍放行但直接返回 true，不调用 `try_to_force_load`（去 F taint） |

`no-ext-dtbo` 与 `baseline-d-cloud` 共用同一个 D+云控 AK3，仅 dtbo 不同。
所有测试条件：`hmbird_userspace`、`lz4kds`、`hmbird_feeder` 必须 ABSENT/禁用，
不要 attach/投喂；电池供电、熄屏触发 s2idle（`cmd power wakeup <ms>` +
`cmd power sleep` / `input keyevent 223`），记录 `boot_id`、`suspend_stats`、
新 minidump、`SYSTEM_LAST_KMSG`。不要自动刷机。

## 建议测试顺序

1. 先跑 `no-cloud-spoof`（第 1 步）：若不再崩，云控伪装是必要变量；若仍崩，排除它。
2. 跑 `no-ext-dtbo`（第 2 步；同一个 `baseline-d-cloud` AK3 + 旧 dtbo）：
   若不再崩，说明 `HMBIRD_EXT` → hmbird_II 初始化是必要变量；若仍崩，问题在
   D 核心特性（force-load/sched_ext/WALT）而非 hmbird_II 初始化。
3. 若需在保持 EXT dtbo 下复验初始化变量，跑 `no-hmbird-init`（第 3 步）。
4. 在确认 hmbird_II 初始化相关后，依次跑 `no-shadow-tick` → `no-hmbird-hooks`
   （第 4、5 步）定位到 shadow-tick/tick-nohz 常驻 hook 还是其它注册。
5. 并行/后续跑 `guard-scx-hooks`（第 6 步）验证 sched_ext PM/热插拔常驻 hook，
   `ignore-crc-no-taint`（第 7 步）验证 force-load F taint 路径。

每步一旦确认“不崩”，就固定该结论再进入下一步；每次只刷一个变量对应的 AK3
（及该变体所需的 dtbo），不要同时刷多个。
