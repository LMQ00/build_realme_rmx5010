# WALT × sched_ext 真机只读验证清单（内核内 WALT 版）

适用内核：带 `patch/walt612` 的 `enable_hmbird_ext=true` 构建（内核内 WALT，
厂商 `sched-walt.ko` 被空心化：insmod 成功、厂商 init 跳过、导出摘掉）。
本仓库**不刷机、不重启、不写分区**；
刷入与重启由用户确认后执行。下面所有命令都是只读（`cat`/`dmesg`/`ps`/
`lsmod`/`getprop`），不写 sysctl、不切 governor、不加载/卸载模块。

## 0. 先记住判据（本轮已修正）

| 判据 | 能不能用 | 说明 |
|---|---|---|
| `/sys/fs/pstore/console-ramoops-0` | **不能当崩溃判据** | 本机这份是字节级损坏副本（`fuzzy_scan.py` 对 `Kernel panic` 的最高相似度只有 0.33）；只能看“有没有新记录” |
| `ro.boot.bootreason` | **不能单独用** | 本机 kernel panic 后仍记 `reboot`（12-12 这轮），12-11 才记 `kernel_panic,bug` |
| `persist.sys.oplus.hmbird.bpf.*.panic.count` | **不能当崩溃判据** | 这条 BUG 路径不自增（三轮都是 0） |
| `/data/persist_log/backup/SYSTEM_LAST_KMSG.txt` | **主判据** | 每次重启被覆盖，崩溃后第一时间取；262 KB 左右，mtime 是崩溃时间 |
| `persist.sys.boot.reason.history` | 辅助判据 | 与 `uptime`/`boot_id` 一起确认“重启过”，不负责证明是 panic |

崩溃后先取（USB 通道，`adb -s <serial>`）：

```bash
adb shell 'su -c "cat /data/persist_log/backup/SYSTEM_LAST_KMSG.txt"' > SYSTEM_LAST_KMSG.txt
adb shell 'su -c "getprop persist.sys.boot.reason.history; getprop ro.boot.bootreason"' > bootreason.txt
adb shell 'su -c "cat /proc/sys/kernel/random/boot_id; cat /proc/uptime; date"' > boot.txt
grep -nE 'kernel BUG at kernel/sched/walt|WALT-BUG|Oops|Kernel panic' SYSTEM_LAST_KMSG.txt
```

命中 `kernel BUG at kernel/sched/walt/walt.c:` + `fixup_cumulative_runnable_avg
[sched_walt]` 才说明还是**厂商 KO**在跑（本版不应该出现，出现说明刷进去的
不是这版内核，或 `CONFIG_SCHED_WALT` 没生效）。命中 `kernel BUG at
kernel/sched/walt/walt.c:` 但栈里没有 `[sched_walt]`（没有模块名后缀）才是
内核内 WALT 的 BUG，此时按第 6 节留证。

## 0.1 首启判据（第一屏）：刷完这次内核先量这四个

本轮（`out/rmx5010-hmbird-kit-walt3`，`walt_init_mode=full`）的目标只是
“能过第一屏、adb 能起”。刷后 60–90 s 内按顺序确认，全部只读：

| # | 判据 | 命令 | 期望 |
|---|---|---|---|
| 1 | 第一屏是否过 | 看屏幕 / `adb devices -l` | 60–90 s 内出现 `354cbb84 device`；屏幕不再停在一屏 |
| 2 | UFS/LPM 是否加载（空心化没断依赖链） | `adb shell 'su -c "grep -E \"^(ufs_qcom|qcom_lpm) \" /proc/modules"'` | 两行都在；缺一行说明 `sched_walt` 空心化把 libmodprobe 硬依赖断了 |
| 3 | WALT 早期初始化走到哪一步 | `adb shell 'su -c "dmesg | grep -E \"walt: (init registered|early init done|scheduler takeover done)\"'` | full 包三条都在：`init registered: ... init_only=0` → `early init done: clusters=<N> ... init_only=0` → `scheduler takeover done` |
| 4 | WALT 已初始化并接管 | `adb shell 'su -c "ls /proc/sys/walt; cat /proc/sys/walt/sched_ravg_window; cat /sys/devices/system/cpu/cpufreq/policy0/scaling_available_governors"'` | `/proc/sys/walt` 在、窗口 20000000、available governors 里有 `walt` |

`CONFIG_WALT_INIT_ONLY=y` 的对照包（`AK3_<ksuver>_realme_GT7pro_
walt-init-only_BakaSU`）预期 1、2 过，第 3 项**只有前两条**（`init_only=1`，
没有 `scheduler takeover done`），第 4 项 `/proc/sys/walt` 存在但
`scaling_available_governors` 里**没有** `walt`：它只做早期初始化、不接管
调度，不是可用版本。

两个包的判定：

| full | init-only | 结论 |
|---|---|---|
| 过第一屏 | 过第一屏 | 早期初始化与接管调度都不致首屏卡死，回 consumer/空心化侧复查 |
| 卡第一屏 | 过第一屏 | 早期初始化正常，问题在 WALT 接管调度（hook / stop_machine / governor） |
| 卡第一屏 | 卡第一屏 | 早期初始化（或空心化/consumer）就会把内核带死；按最后一条 `walt:` 日志定位 |

对照包的构建（不刷机）：workflow_dispatch 传 `walt_init_mode=init-only`，
产物名 `AK3_<ksuver>_realme_GT7pro_walt-init-only_BakaSU`。

**最短回退**（已验证两次）：恢复 boot 分区即可开机，dtbo/vendor_boot 不用动。

```bash
adb reboot bootloader
fastboot flash boot ./rmx5010-backup-boot.img
fastboot reboot
```

60–90 s 没有 adb、屏幕 2 min 无变化、`ufs_qcom`/`qcom_lpm` 缺一，就按上面
回退，不要再等；失败启动通常不留可读的 pstore/LAST_KMSG（见第 0 节）。

## 1. 刷入后先确认“换的是内核内 WALT”

```bash
adb shell 'su -c "uname -a; cat /proc/version"'
adb shell 'su -c "lsmod | grep -E \"sched_walt|sched-penalty\""'
adb shell 'su -c "cat /sys/module/sched_walt/initstate; ls /sys/module/sched_walt"'
adb shell 'su -c "cat /proc/sys/walt/sched_ravg_window; ls /proc/sys/walt | head"'
adb shell 'su -c "cat /sys/devices/system/cpu/cpufreq/policy0/scaling_available_governors"'
adb shell 'su -c "dmesg | grep -E \"vendor copy loaded without init|sched_walt:\" | tail -20"'
```

期望：

- `lsmod` **会**列出 `sched_walt`，但 `Used by` 是 **0**（空心副本，没有模块
  绑定它的符号）；`/sys/module/sched_walt/initstate` 是 `live`；
- `dmesg` 有
  `sched_walt: vendor copy loaded without init; in-tree WALT owns hooks/governor`；
- `/proc/sys/walt/` 存在（内核内 WALT 注册的 sysctl）；
- `scaling_available_governors` 仍含 `walt`（vmlinux 里的 `walt` governor），
  `scaling_governor` 仍是 `walt`；
- 如果 `sched_walt` 的 `Used by` 非 0，或者 dmesg 里没有那条日志，说明厂商
  WALT 在真跑（刷错包/内核没带 shim），不要继续 attach；
- `sched_penalty` 正常加载（真机 KO 不依赖 WALT 符号）；原厂
  `oplus_bsp_sched_ext.ko` 会因 `register_scx_sched_gki_ops` 未导出而失败，
  这是预期（内置 hmbird_II 取代它），见 `patch/walt612/README.md` 的厂商模块表。

## 2. hmbird_II 与 manager 的基线

```bash
adb shell 'su -c "cat /proc/sys/hmbird_II/scx_enabled; cat /proc/sys/hmbird_II/feature"'
adb shell 'su -c "cat /proc/oplus_hmbird/scene_stat"'
adb shell 'su -c "cat /proc/sys/hmbird/common/hmbird_manager_register"'
adb shell 'su -c "ps -A -Z | grep -E \"oplusHmbird|hmbird\""'
adb shell 'su -c "cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor; cat /sys/devices/system/cpu/cpufreq/policy6/scaling_governor"'
```

空载时 `scx_enabled=0`、`attach_ret=0`、`scaling_governor=walt` 是正常；
只有场景 attach 成功后才会变成 `scx_enabled=1` / `hmbird`。

## 3. 触发场景（这一步由用户执行，需授权）

用现有的 17.0 manager 投喂 scene（例如 `hmbird_game`，type=1）。**只喂一次**，
失败不要反复重试。投喂后按下面的窗口观察：

| 时间点 | 采什么 | 判定 |
|---|---|---|
| 0–5 s | `scene_stat`、`scx_enabled`、`scaling_governor`、`dmesg` 末尾 | attach 是否成立、governor 是否切到 `hmbird` |
| 30 s | 同上的 `dmesg`/`uptime` | 是否还在跑 |
| 60 s | 同上 | 越过旧 KO 的 4–5 s 崩溃点 |
| 5 min | 同上 + `logcat -b all -d` 末尾 | 是否出现静默/重启 |
| 10 min | 同上 + `SYSTEM_LAST_KMSG` mtime | 10 分钟稳定才算这一轮通过 |

命令：

```bash
adb shell 'su -c "cat /proc/oplus_hmbird/scene_stat; cat /proc/sys/hmbird_II/scx_enabled; cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor; cat /sys/devices/system/cpu/cpufreq/policy6/scaling_governor"'
adb shell 'su -c "dmesg | grep -iE \"WALT-BUG|sched_ext|hmbird|BUG:|panic|sched_walt\" | tail -200"' > attach-dmesg.txt
adb shell 'su -c "cat /proc/uptime; cat /proc/sys/kernel/random/boot_id"'
```

通过条件（全部满足）：

1. `scene_stat` 的 `attach_ret=1`、`bpf_status` 进入 attach 状态；
2. `scx_enabled=1`；
3. `policy0`/`policy6` 的 `scaling_governor=hmbird`（若仍 `walt`，见第 4 节）；
4. `attach-dmesg.txt` 里没有 `WALT-BUG`/`Oops`/`Kernel panic`/`kernel BUG`；
5. 10 分钟内 `boot_id`、`uptime` 单调不重置，`SYSTEM_LAST_KMSG` mtime 不变。

## 4. governor 没切到 hmbird 时

先只读确认失败点：

```bash
adb shell 'su -c "cat /sys/devices/system/cpu/cpufreq/policy0/scaling_available_governors"'
adb shell 'su -c "cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor"'
adb shell 'su -c "ls -lZ /sys/devices/system/cpu/cpufreq/policy0/scaling_governor"'
adb shell 'logcat -b all -d | grep -E "HmbirdBpf (Gov|Utils)" | tail -20'
```

本版已带的修复：

- 用户态 manager 模块的 `run.sh` 在启动 manager 前把
  `policy*/scaling_governor` `chmod 0666`（DAC）；
- 同一个模块带 `sepolicy.rule`：
  `allow ksu sysfs_devices_system_cpu:file { open read write getattr setattr };`
  （SELinux，manager 的 `u:r:ksu:s0`）。

如果 logcat 仍报 `Failed to open node: .../scaling_governor, error: Permission
denied`，说明这套权限规则没装上（模块没更新/未重启，或设备策略类型不同），
按 `tools/hmbird/README.md` 重新安装用户态模块后重启，不要手改 sysfs 权限。

## 5. 常见误判

- 只看 `ro.boot.bootreason`：本机 panic 也记 `reboot`，会漏判；
- 只看 pstore：这份 `console-ramoops-0` 损坏，会误判“没崩”；
- 只看 `panic.count`：这条路径不自增，会误判“没崩”；
- 把 `attach_ret=0`（空载）当成“WALT 修复失败”：空载本来就不会 attach；
- 把 `/sys/module/sched_walt` 不存在当成“内核缺 WALT”：本版 WALT 在
  vmlinux 里，看 `/proc/sys/walt` 和 `scaling_available_governors`。

## 6. 如果这条路径仍然崩

先按要求取 `SYSTEM_LAST_KMSG.txt` + `bootreason history` + `attach-dmesg.txt`
（不要用 pstore 副本、不要用 panic.count），然后按栈分流：

1. **栈里还有 `[sched_walt]`**：厂商 WALT 的代码在跑（不是空心副本）。
   查 `lsmod` 里 `sched_walt` 的 `Used by`、dmesg 的
   `vendor copy loaded without init` 是否出现、`CONFIG_SCHED_WALT` 是否进了
   `out/.config`；这属于刷错包/配置没生效，不是 WALT 源码问题。
2. **栈在 `kernel/sched/walt/*` 且无模块名**：内核内 WALT 的 BUG。
   `WALT_BUG` 会打印 `CPU%d: ... task ...` 与栈；先看是不是 `task_rq(p) != rq`
   或 `cra_scaled < 0`。下一步是带着 `6.6-compat.diff` 比对该函数在
   6.12/6.6 的差异，优先检查 `walt_update_task_ravg()` /
   `__walt_irq_work_locked()` 的过滤是否被 `CONFIG_OPLUS_FEATURE_SCHED_EXT`
   编译进去（`grep CONFIG_OPLUS_FEATURE_SCHED_EXT out/.config`）。
3. **栈在 sched_ext/BPF（`put_prev_task_scx`、`dispatch_enqueue`、
   `scx_*`）**：不再是 WALT 账本问题，转 `patch/sched_ext/RUNTIME.md` 的
   hmbird_II/verifier 排查，不要继续改 WALT。
4. **没有崩溃但 governor 不切、`scx_enabled` 不置 1**：按第 4 节处理权限，
   或用 `tools/hmbird/verify_hmbird.sh` 跑只读全链路判定。

## 7. 回退

重刷上一版 AK3（`out/rmx5010-hmbird-kit-17` 里的 AK3），dtbo/vendor_boot/
vendor_dlkm 不用动；厂商 `sched-walt.ko` 在旧内核上照常加载。
