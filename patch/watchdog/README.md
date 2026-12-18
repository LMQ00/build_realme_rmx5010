# gh-watchdog s2idle 内置守卫（RMX5010 / 6.6.118）

目标：在**保持厂商默认 `wakeup_enable=1`**、不写 sysfs 的前提下，避免熄屏
s2idle 超过约 20 秒时 QCOM Apps Watchdog bark → `qcom_wdt_bark_handler` →
`Kernel panic - not syncing: Handle a watchdog bite!` 重启。

## 依据（厂商预编译 KO 反汇编）

来源：RMX5010 vendor_boot 解包的 `qcom_wdt_core.ko` 与 `gh_virt_wdt.ko`
（本地证据 `tmp/verify-walt3-boot/vendor_ramdisk/root/lib/modules/`）。

1. `qcom_wdt_register()`（`qcom_wdt_core.ko`）把 `wakeup_enable`（wdog_dd
   offset `0x26`）初始化为 `1`，pet 周期 `0x18=9360ms`、bark `0x1c=20000ms`、
   bite `0x20=23000ms`。
2. `gh_virt_wdt.ko` 的 `gh_wdt_dev_pm_ops` 将 `suspend_late`/`freeze_late`
   指向 `qcom_wdt_pet_suspend`、`resume_early`/`restore_early` 指向
   `qcom_wdt_pet_resume`（`.rodata+0x840` 的 `+0x40/+0x50/+0x48/+0x68`）。
3. `qcom_wdt_pet_suspend()` 删除 pet timer 并置 `freeze_in_progress=1`，之后
   只有满足 **`wakeup_enable == 0` 或 hibernation 标志（offset `0x408`）** 才
   调 `ops->disable_wdt`（`ops+0x20` = `gh_disable_wdt`，SMC `0x86000005`
   mode 2）；`wakeup_enable == 1` 时只 reset 一次就保留 vWDOG armed，且
   suspend 期间不再有 pet → 单次连续 s2idle 超过 ~20s 必 bark。
4. `qcom_wdt_pet_resume()` 在 `wakeup_enable == 1` 时只需
   `add_timer` 重启 pet timer（9360ms）、清 `freeze_in_progress` 并 reset
   vWDOG；没有 mutex/设备电源状态依赖。pet timer 回调唤醒厂商 kthread（未
   `set_freezable`，带 `PF_NOFREEZE`），kthread 每个周期 reset vWDOG 并
   `mod_timer` 续拍，s2idle 期间 timer IRQ 唤醒 CPU 后即可继续喂狗。

## 实现

`qcom_wdt_s2idle_guard.patch` 只改 `kernel/power/suspend.c`：

- 在 `suspend_enter()` 的 `PM_SUSPEND_TO_IDLE` 分支，`s2idle_loop()` 之前
  查找 platform bus 上驱动名为 `gh-watchdog` 的设备（不存在则 no-op），
  在设备锁内调用其 `dev_pm_ops->resume_early()`（即
  `qcom_wdt_pet_resume`）重新武装 pet timer/kthread；
- `s2idle_loop()` 返回后调用同一设备的 `suspend_late()`
  （`qcom_wdt_pet_suspend`）把驱动放回“已挂起”状态，随后正常的
  `dpm_resume_early()` 会再次调用 `resume_early` 正常恢复；
- 不改 `wakeup_enable` 的值/默认值，不写 sysfs，不改变唤醒能力；只对
  `enable_hmbird_ext=true` 且 `realme_GT7pro` 的 CI 构建应用。

效果：默认 `wakeup_enable=1` 下 s2idle 期间每约 9.36s 被厂商自己的 kthread
喂狗一次；单次 s2idle 再长也不会触发 20s bark。代价是 s2idle 期间每 9.36s
有一次 timer 唤醒（保持 vWDOG 开启的固有成本）。

## 应用 / 测试

```bash
bash patch/watchdog/apply_watchdog_guard.sh <6.6.118-kernel-tree>
(cd patch/watchdog && sha256sum -c SHA256SUMS)
python3 -m unittest discover -s tools/hmbird -p 'test_watchdog_guard.py' -v
```

真机核对：`/sys/devices/platform/hypervisor/hypervisor:qcom,gh-watchdog/wakeup_enable`
刷后及续航期间必须仍为 `1`；dmesg 不应出现 `QCOM Apps Watchdog bark`。
