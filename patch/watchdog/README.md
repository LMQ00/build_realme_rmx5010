# gh-watchdog s2idle 内置守卫（RMX5010 / 6.6.118）

目标：在**保持厂商默认 `wakeup_enable=1`**、不写 sysfs 的前提下，避免熄屏
s2idle 超过约 20 秒时 QCOM Apps Watchdog bark → `qcom_wdt_bark_handler` →
`Kernel panic - not syncing: Handle a watchdog bite!` 重启。

## 第一版守卫失败原因（真机证据）

第一版（commit a408325）在 `suspend_enter()` 的 `s2idle_loop()` 前后直接调用
厂商 `resume_early`/`suspend_late` 以重新武装 pet timer。真机刷测（16:08:29
触发 600s 休眠，16:11:42 崩溃，异常计数 total_49→50）仍在同款位置 bark：
`PM suspend entry(s2idle)` → `[PMICWD]suspend_late/noirq enter` →
`gh-watchdog: QCOM Apps Watchdog bark! Now=200.464075 / last pet=200.463973 /
cpu alive mask 3f / Suspend in progress` → `qcom_wdt_bark_handler+0x10c
[qcom_wdt_core]` → panic。

根因：**s2idle 期间 timekeeping/tick 冻结，hrtimer/timer 不会正常运行**（崩溃
日志里内核 sched_clock 时间戳冻结，Now 与 last pet 相差仅 102µs，实际已过约
20s）。厂商 pet 机制是 `pet_timer`(9360ms) → `qcom_wdt_kthread` 喂狗；即使
`qcom_wdt_pet_resume` 重装了 pet timer，timer 在连续 s2idle 中不触发，kthread
也拿不到喂狗机会，所以 vWDOG 仍 armed 且无 pet。要可靠修复，必须在 s2idle
期间真正停用 vWDOG，而不是依赖 suspend 中喂狗。

## 第二版实现（使用厂商休眠分支，wakeup_enable 保持 1）

依据（厂商预编译 KO 反汇编；`qcom_wdt_core.ko` / `gh_virt_wdt.ko`）：

1. `qcom_wdt_register()`：`wdog_dd` 指针通过 `dev_set_drvdata(&pdev->dev, wd)`
   保存（`str x19,[x21,#0xa8]`，其中 `x21+0x10=&pdev->dev`，即 `struct device`
   offset `0x98` 的 `driver_data`；`wakeup_enable_show/store` 也正是
   `ldr x20,[x0,#0x98]`）。所以内核侧 `dev_get_drvdata(dev)` 能取得 `wdog_dd`。
   `wakeup_enable` 在 `wdog_dd+0x26` 初始化为 1，pet=9360ms、bark=20000ms。
2. `qcom_wdt_hibernation_notifier()`：PM notifier 状态 `1`
   (`PM_HIBERNATION_PREPARE`) 写 `wdog_dd+0x408 = 1`；状态 `2`
   (`PM_POST_HIBERNATION`) 写 0。该字节被 `qcom_wdt_pet_suspend()` /
   `qcom_wdt_pet_resume()` 读取。
3. `qcom_wdt_pet_suspend()`：先 reset 一次、删除 pet timer 并置
   `freeze_in_progress`；随后检查 `wakeup_enable(0x26)`，非 0 时再检查
   `hibernation(0x408)`：**只有 `wakeup_enable == 0` 或 `hibernation != 0`**
   才进入 disable 分支，调用 `ops+0x20` = `gh_disable_wdt`（SMC `0x86000005`
   mode 2）并把 `enabled(0xd0)=0`。`wakeup_enable == 1` 且 hibernation=0 时
   只 reset，保留 vWDOG armed。
4. `qcom_wdt_pet_resume()`：`wakeup_enable=1 && hibernation=1` 时走与
   `wakeup_enable=0` 相同的再使能分支：调用 `ops+0x18` = `gh_enable_wdt`
   （SMC mode 3）→ `reset_wdt` → `enabled=1`，并重装 pet timer/清
   `freeze_in_progress`。即硬件在 suspend 停用、resume 恢复。
5. `gh_virt_wdt.ko` 的 `gh_wdt_dev_pm_ops`（`.rodata+0x840`）把
   `suspend_late`/`freeze_late` 指向 `qcom_wdt_pet_suspend`（+0x40/+0x50），
   `resume_early`/`restore_early` 指向 `qcom_wdt_pet_resume`（+0x48/+0x68）。

`qcom_wdt_s2idle_guard.patch` 只改 `kernel/power/suspend.c`：

- 在 `suspend_devices_and_enter()` 里，`state == PM_SUSPEND_TO_IDLE` 时于
  `dpm_suspend_start(PMSG_SUSPEND)` 之前查找 platform bus 上驱动名为
  `gh-watchdog` 的设备，`dev_get_drvdata()` 取 `wdog_dd`，把
  `wdog_dd+0x408` 写 1（只写这一字节，**不碰 `wakeup_enable`**）；
- 正常 PM 流程随后调 `qcom_wdt_pet_suspend()`，因 hibernation=1 走
  `disable_wdt` 真正停用 vWDOG，整个 s2idle 期间不再依赖 timer/kthread；
- `dpm_resume_end(PMSG_RESUME)` 恢复设备时 `qcom_wdt_pet_resume()` 因
  hibernation=1 重新 enable vWDOG、reset 并重启 pet timer/kthread；
- 在函数 `Close:`（resume 完成后）把 `wdog_dd+0x408` 恢复 0；无论 suspend
  成功、失败还是 early wake，`wdt_guard_armed` 都会在 Close 恢复；
- 找不到设备/drvdata 时 no-op，只告警一次；不改变唤醒源/唤醒能力，不写
  sysfs，`wakeup_enable` 始终保持原厂默认 `1`。只对
  `enable_hmbird_ext=true` 且 `realme_GT7pro` 的 CI 构建应用。

运行时标记（`pr_info_once`，不刷屏；每个启动首次挂起/恢复各一条）：

```text
gh-watchdog s2idle guard: hypervisor:qcom,gh-watchdog armed (hibernation 0->1, wakeup_enable=1 kept)
gh-watchdog s2idle guard: hypervisor:qcom,gh-watchdog disarmed (hibernation 1->0, wakeup_enable=1 kept)
```

异常路径打印 `device not found` / `has no drvdata` 一次。真机核对：

```bash
adb shell 'su -c "cat /sys/devices/platform/hypervisor/hypervisor:qcom,gh-watchdog/wakeup_enable"'  # 必须始终为 1
adb shell 'su -c "dmesg | grep \"gh-watchdog s2idle guard\""'  # 应有 armed/disarmed 各一条
adb shell 'su -c "dmesg | grep -c \"QCOM Apps Watchdog bark\""'  # 0
```

效果：与已验证有效的 `wakeup_enable=0` 路径（suspend 停用 vWDOG、resume
重新 enable）等价，但 sysfs/默认 `wakeup_enable` 保持 1，且不需要 suspend
期间周期唤醒喂狗。

## 应用 / 测试

```bash
bash patch/watchdog/apply_watchdog_guard.sh <6.6.118-kernel-tree>
(cd patch/watchdog && sha256sum -c SHA256SUMS)
python3 -m unittest discover -s tools/hmbird -p 'test_watchdog_guard.py' -v
```

真机复测建议（保持默认 wakeup_enable=1，不要写 sysfs）：触发较短的单次
连续 s2idle（>20s）即可覆盖 bark 窗口，例如
`adb shell cmd power wakeup 30000 && adb shell cmd power sleep` 后拔掉 USB
电池供电，确认 `PM: suspend entry (s2idle)` 后至少连续 25–30s 无唤醒退出；
随后复连读取 `boot_id`、`dmesg | grep 'gh-watchdog s2idle guard'`、
`wakeup_enable` 与 `suspend_stats`，再跑 5–10 次短循环或过夜。
