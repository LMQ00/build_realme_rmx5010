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


## 第二轮：17:00 后新真机结果与 D core 拆分变体

新真机结果（12-17 17:00 后）：用户已刷 **no-cloud-spoof 内核**（boot_a
`f4d1fdda…`，cmdline `oplusboot.prjname=24600`）并刷回 **原厂 stock dtbo**
（dtbo_a=`19967135…`，DT 无 `oplus,hmbird` 节点、`/proc/sys/hmbird_II`
不存在、hmbird_userspace/lz4kds ABSENT），熄屏测试后仍自动重启
（16:49:58 / 16:59:47 / 17:00:55 同款
`QCOM Apps Watchdog bark → qcom_wdt_bark_handler → Handle a watchdog bite!`，
异常计数到 `total_46_dump_45_pmic_1`）。因此：
- 云控 `oplusboot.prjname` 伪装：排除；
- `HMBIRD_EXT` dtbo / hmbird_II 初始化：排除；
- hmbird_userspace / lz4kds / feeder：排除；
- 剩余主因只能在 **D 内核补丁集本身**：`vendor_ko_force_load` + 694 模块
  CRC/ABI 失配（1573 条 disagrees，含 qcom_wdt_core/gh_virt_wdt/
  oplus_bsp_dfr_pmic_watchdog）、in-tree WALT compile-only/no-exports、
  sched_ext core（含无 `scx_enabled()` 守卫的常驻 PM/热插拔 hook）与
  hmbird_II 编入/配置。

第二轮以「D 无云控 + stock dtbo」为基线，新增 `reboot_isolation` 取值：

| 变体 | 单变量 | 说明 |
|---|---|---|
| `align-vendor-crc` | 去掉 vendor_ko_force_load，改为链接后对齐全部厂商/系统模块 CRC | 恢复 stock `version.c`（`bad_version: return 0;`），关闭 `CONFIG_MODULE_FORCE_LOAD`；CI 用 `patch/reboot_iso/vendor_ko_crc.tsv`（从原厂 vendor_boot 519 + vendor_dlkm 467 + system_dlkm 96 个 KO、共 1082 模块的 `__versions` 汇总出 6217 个符号，CRC 冲突 0）改写 vmlinux `__kcrctab`（含 `module_layout`），按 `align_export_crc.py --allow-missing` 跳过由模块自行提供的符号，并重建 Image。模块全部照常加载但无 F taint、不走 force-load。 |
| `force-load-stage1-only` | 收窄 vendor_ko_force_load 白名单 | `bad_version` 只对 `stage1_modules.txt` 里 149 个 vendor_boot `modules.load` stage-1 模块调用 `try_to_force_load()`，其余模块 CRC 失配时拒绝加载；用于 align-vendor-crc 无法开机时的 fallback（预计显示/触控/USB/蓝牙等 vendor_dlkm/system 模块拒载）。 |
| `sched-ext-only` | 只保留 sched_ext core + hmbird_II，不应用 in-tree WALT | workflow 跳过 `apply_walt612.sh`：无 `kernel/sched/walt`、无 `CONFIG_SCHED_WALT`/`OPLUS_FEATURE_SCHED_EXT`；保留 `CONFIG_SCHED_CLASS_EXT=y`、`CONFIG_OPLUS_BSP_SCHED_EXT=y`、force-load，hmbird_II 因 stock dtbo 不初始化。 |
| `walt-only` | 只保留 in-tree WALT compile-only/no-exports，不应用 sched_ext/hmbird_II | workflow 跳过 `apply_sched_ext.sh`；只跑 `apply_walt612.sh`（`WALT_ALLOW_NO_EXT=1`，不打开 `CONFIG_OPLUS_FEATURE_SCHED_EXT`），并补上 WALT `sched_lpm_disallowed_time()` 所需的 `android_vh_scx_sched_lpm_disallowed_time` tracepoint 声明/导出与 `vendor_ko_force_load.patch`；保留 base `CONFIG_HMBIRD_SCHED=y`。 |
| `guard-scx-hooks`（no-cloud 版） | sched_ext 常驻 PM/热插拔 hook 加 `scx_enabled()` 守卫 | 复用第一轮 `apply_iso.py guard-scx-hooks` 源码改动，但 `enable_cloud_spoof=false` + stock dtbo，此时 hmbird_II 未初始化，只隔离 sched_ext core 常驻 hook。 |

第二轮产物包统一带 **原厂 stock dtbo**（`dtbo_stock.img`，sha256
`19967135361d4bf89eb0ca1d9bb0c0ef11a7f2a3bcb0e198a297f52efd0a2e1a`），
不带 userspace/lz4kds/feeder；测试条件保持无云控（cmdline 24600）、无
HMBIRD_EXT/DT 节点、/proc/sys/hmbird_II 不存在、三模块 ABSENT、关 memcomp。
测试窗口：触发用 `cmd power wakeup 120000` + `cmd power sleep`，**观察 ≥10 分钟
且至少 5–10 次 sleep/wake 循环**（此前 3–4 分钟内即可复现 bark），最好再熄屏
电池供电过夜确认；每次确认 `suspend_stats/success` 递增、无新 minidump/异常
计数增加。建议顺序：
1. `align-vendor-crc`（先隔离 force-load/CRC 路径；若仍崩则 force-load 排除，
   主因在 D core；若无法开机，用 fallback `force-load-stage1-only`）
2. `sched-ext-only`（只留 sched_ext core + hmbird_II）
3. `walt-only`（只留 in-tree WALT）
4. `guard-scx-hooks`（no-cloud 版；验证 sched_ext 常驻 PM/热插拔 hook）
5. `force-load-stage1-only`（仅 align-vendor-crc 无法开机时尝试）
每个包只刷本包 AK3；dtbo 已是 stock 可跳过。不要自动刷机。

## 第三轮：真正同条件 no-D 对照内核

12-18 真机结果（project:72）：`align-vendor-crc`、`sched-ext-only`、
`walt-only` 三个单变量变体都在熄屏 s2idle 后同款 bark → panic
（`total_46→49`）；三者共同剩下的 D 改动包括共享的
`lpm_disallow_hook` tracepoint 声明/导出（`apply_sched_ext.sh` 与 `walt-only`
路径都加了它）、当前 D 分支/workflow/基础补丁。为确认是否只需这些共有改动
就会触发，本轮按与历史稳定基线 `79dbd825…`（无 D 补丁，15h38m/722 suspend
无崩）相同的 no-D 条件、但在**当前 D 分支与当前 workflow/基础补丁**上重新
构建一个严格对照：
- 用 `enable_hmbird_ext=false`（`reboot_isolation=none`、`enable_cloud_spoof=false`、
  `enable_scx=false`、`enable_memcomp=false`、`walt_init_mode=full`）起 CI；
  workflow 不运行 `patch/sched_ext/apply_sched_ext.sh`，也不运行
  `patch/walt612/apply_walt612.sh`，没有 `vendor_ko_force_load.patch`、
  `lpm_disallow_hook.patch`、`CONFIG_MODULE_FORCE_LOAD`、`CONFIG_SCHED_WALT`、
  `CONFIG_SCHED_CLASS_EXT`、`CONFIG_OPLUS_BSP_SCHED_EXT`/`hmbird_II`；保持
  `CONFIG_HMBIRD_SCHED=y` 与 KSU/SUSFS/Adios/LZ4KDS 等基础补丁。
- 出包工具：`tools/flash/build_reboot_nod_kit.py`（拒绝带 `hmbird_builtin.txt`/
  `memcomp_builtin.txt` 的非 no-D AK3；校验 stock dtbo `19967135…` 与无
  `oplus,hmbird` 节点；README 写生效核对、刷写、与历史稳定基线/D 内核异同、
  ≥10 分钟/5–10 循环/过夜判定）。
- 判定：若该包仍同款 bark，则不是 D 补丁独有；若无 bark，则 D 补丁块是必要
  条件，下一步针对三变体共有改动（尤其 `lpm_disallow_hook`）定位。
- 最新线索：同一 `walt-only` 崩溃内核上，把
  `/sys/devices/platform/hypervisor/hypervisor:qcom,gh-watchdog/wakeup_enable`
  由 1 运行时改为 0 后，约 6 分钟内 17 次 s2idle 成功、无 bark/panic、`boot_id`
  未变；默认值 1 时同内核数分钟内即 bark。刷入 no-D 对照内核首次启动后该值应
  恢复默认（预计 1；原厂默认值待另一任务核实）。测试说明要求只读记录该值、
  不要修改，若 no-D 在默认值下不 bark，则进一步支持问题与 D 侧改动有关。
