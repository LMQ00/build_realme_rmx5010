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
| 卡第一屏 | 卡第一屏 | 早期初始化（或空心化/consumer）就会把内核带死；按最后一条 `walt:` 日志定位，下一步按 §0.3 刷 A/B/C |

对照包的构建（不刷机）：workflow_dispatch 传 `walt_init_mode=init-only`，
产物名 `AK3_<ksuver>_realme_GT7pro_walt-init-only_BakaSU`。A/B/C 的构建、
上机顺序与判据见 §0.3。

**最短回退**（已验证两次）：恢复 boot 分区即可开机，dtbo/vendor_boot 不用动。

```bash
adb reboot bootloader
fastboot flash boot ./rmx5010-backup-boot.img
fastboot reboot
```

60–90 s 没有 adb、屏幕 2 min 无变化、`ufs_qcom`/`qcom_lpm` 缺一，就按上面
回退，不要再等；失败启动通常不留可读的 pstore/LAST_KMSG（见第 0 节）。

## 0.2 观测包（E2：panic capture）的取证顺序

E2 包（`enable_panic_capture=true`，产物名带 `_panic-capture`，
`hmbird_builtin.txt` 里有 `panic_capture=y`）打开
`CONFIG_PANIC_ON_OOPS=y`、`CONFIG_PANIC_TIMEOUT=10`、
`CONFIG_BOOTPARAM_SOFTLOCKUP_PANIC=y`、`CONFIG_BOOTPARAM_HUNG_TASK_PANIC=y`：
oops / softlockup / hung task 都会转成 panic，panic 后 10 s 自动重启。

1. 失败时不要等太久：`panic_timeout=10` 会自己重启；若屏幕 2 min 没变化，
   长按电源键重启。**先取证再回刷**。
2. 恢复后第一件事（**主判据**）：取 `SYSTEM_LAST_KMSG.txt`、bootreason 与
   pstore 列表。SYSTEM_LAST_KMSG 每次重启覆盖，必须最先取：

   ```bash
   adb shell 'su -c "cat /data/persist_log/backup/SYSTEM_LAST_KMSG.txt"' > SYSTEM_LAST_KMSG-e2.txt
   adb shell 'su -c "getprop persist.sys.boot.reason.history; getprop ro.boot.bootreason; cat /proc/sys/kernel/random/boot_id; cat /proc/uptime"' > bootreason-e2.txt
   adb shell 'su -c "ls -la /sys/fs/pstore/"' > pstore-list-e2.txt
   grep -nE 'Kernel panic|kernel BUG at kernel/sched/walt|WALT-BUG|walt: (init registered|early init done|scheduler takeover done)' SYSTEM_LAST_KMSG-e2.txt
   ```

3. pstore 只作**辅助**：本机 `console-ramoops-0` 是字节级损坏副本（见 §0），
   不要拿它解析栈；它的用途只是“有没有新记录”（mtime/大小变化），以及确认
   `/sys/fs/pstore/` 里有没有出现 `dmesg-ramoops-*`。本机 DT 的
   `qcom,ramoops` 没有 `record-size`（`pmsg-size=0x200000` +
   `console-size=0x40000` 正好占满 0x240000），`dmesg-ramoops-*` 不会出现，
   这是预期；要它必须改 dtbo（给 ramoops 加 `record-size` 并缩
   `pmsg-size`/扩 region），会改已验证 dtbo 哈希，另立任务。
4. 判读：
   - `SYSTEM_LAST_KMSG-e2.txt` 的 mtime 在本次重启时刻、内容含本 E2 内核的
     构建时间与 `Kernel panic - not syncing: Fatal exception` /
     `kernel BUG at kernel/sched/walt/...` → 拿到栈，按栈定位；
   - 只有上一次启动的旧内容（内核版本/时间不符）→ 这次没 panic：可能是 IRQ
     关闭的 hard lockup（本内核没开 `CONFIG_HARDLOCKUP_DETECTOR`，没有 NMI
     watchdog），或 panic 早于 vendor `qcom_dynamic_ramoops.ko` 注册；按
     第 7 节回刷 boot，保留 SYSTEM_LAST_KMSG 与 pstore 列表；
   - 栈里最后一条 `walt:` 日志决定卡在 `init registered`（hook 还没触发）/
     `early init done`（早期初始化之后）还是 `scheduler takeover done`
     （已接管调度），与 full/init-only 交叉对照。
5. E2 只负责“让失败留证据”，不改变是否可以开机；回刷条件与第 0.1 节相同。

## 0.3 早期初始化判别变体（A / B / C）：上机顺序、判据与回刷

前提：`full` 与 `init-only` 都卡第一屏（无 panic、USB 整机掉线、死在挂载
`/data` 与 adbd 之前），所以死点在两者共享的早期路径（或“把 WALT 编进
vmlinux 本身”）。三个变体都走 `enable_hmbird_ext=true` + workflow_dispatch，
产物名带后缀，组包脚本按 `hmbird_builtin.txt` 的 `walt_init_mode` 生成对应
首启判据；刷机前按 §1 备份，判据窗口 60–90 s。

| 变体 | `walt_init_mode` | 产物后缀 | 与 full 的差异 |
|---|---|---|---|
| A | `skip-cycle-wait` | `_walt-skip-cycle-wait` | 只跳过 cycle-counter 段（两个 driver 不注册、不等完成量），其余同 full |
| B | `compile-only` | `_walt-compile-only` | 编进 vmlinux、导出照旧，但不注册 initcall，WALT 一行都不跑 |
| C | `segmented` | `_walt-segmented` | 五段开关骨架，默认全开 = full；可选 `walt_seg_disable` |

**推荐上机顺序（按信息量/代价）**

1. **A（`skip-cycle-wait`）**：一次刷机直接验证“`walt_get_cycle_counts_cb_completion`
   永远不来”的假设；如果它能起，既定位了死点，也得到一个可用的无硬件
   cycle-counter 配置。
2. **B（`compile-only`）**：一次刷机回答“光把代码/符号/布局放进 vmlinux
   （consumer 改绑 vmlinux、符号 CRC 变化）会不会致命”。A 起 + B 起 = 等待
   是死点；A 卡 + B 起 = 共享早期初始化的其它段；B 卡 = 链接/布局/consumer 侧。
3. **C（`segmented`）**：默认全开时与 full 同判，本身不提供新信息；只在 A/B
   都卡时作为后续逐段二分的工具（从后往前关：`sysctl-debugfs` →
   `cycle-counter` → `config` → `update-topology` → `init-clusters`）。

**刷前备份（每个变体刷之前都要有，已有可跳过）**

```bash
adb shell 'su -c "mkdir -p /sdcard/rmx5010-backup"'
for p in boot init_boot dtbo vendor_boot vendor_dlkm; do
  adb shell "su -c \"dd if=/dev/block/by-name/${p}\$(getprop ro.boot.slot_suffix) of=/sdcard/rmx5010-backup/${p}.img\""
  adb pull "/sdcard/rmx5010-backup/${p}.img" "./rmx5010-backup-${p}.img"
done
```

**刷后 60–90 s 判据**

| 变体 | dmesg / 节点期望 | 能过第一屏说明 | 还是卡第一屏说明 |
|---|---|---|---|
| A | `walt: init registered` → `walt: early init done` → `walt: cycle-counter segment skipped (CONFIG_WALT_SEG_CYCLE_COUNTER=n)` → `walt: scheduler takeover done`；`/proc/sys/walt` 在、governors 含 `walt` | cycle-counter 的阻塞等待是死点：两个 probe 里任何提前返回（`-ENODEV`/`-EINVAL`，或 `-EPROBE_DEFER` 后不再重试）都不会 `complete()`；下一步给等待加超时并在 probe 失败时 `complete()`，此变体可临时使用（无硬件 cycle counter，`task_exec_scale` 走 `cpu_cur_freq` 回退） | 不是这个等待；刷 B |
| B | `dmesg \| grep walt:` 为空、`/proc/sys/walt` 不存在、governors 不含 `walt` | 只编进来不致命；结合 A：A 起 = 等待是死点，A 卡 = 早期初始化其它段 | 链接/布局/consumer 绑定就致命；按 LAST_KMSG 定位，停止在 WALT 初始化里猜 |
| C | 默认全开时同 full 三条日志 | 与 full 同判 | 用 `walt_seg_disable` 逐段关掉重刷 |

**回刷 boot（失败后最短恢复，已验证）**

```bash
adb reboot bootloader
fastboot flash boot ./rmx5010-backup-boot.img
fastboot reboot
```

dtbo / vendor_boot / init_boot / vendor_dlkm 不用动（本组变体只改 vmlinux）。
失败启动通常不留可读 pstore/SYSTEM_LAST_KMSG（见 §0）；若用 E2 观测包
（`enable_panic_capture=true` + 任一变体），先按 §0.2 取 `SYSTEM_LAST_KMSG`
再回刷。

## 0.4 导出/模块链判别变体（D / E / F）：上机顺序、判据与下一步

前提：full、init-only、skip-cycle-wait、compile-only、segmented 五个包全部卡
第一屏。连“只编进 vmlinux、不注册 initcall、WALT 一行都不跑”的 compile-only
也卡，说明死点不在 WALT 的初始化逻辑，而在“vmlinux 里存在这套代码及其导出”
这一层：consumer 模块在 `find_symbol()` 里先命中 vmlinux 的 `__ksymtab`，按
厂商 CRC 校验被拒收，或绑定到未初始化的 vmlinux 副本。D/E/F 直接验证这个
假设，不再在 init 路径里二分。

| 变体 | `walt_init_mode` | 产物后缀 | in-tree 导出 | 厂商 sched-walt.ko |
|---|---|---|---|---|
| D | `no-exports` | `_walt-no-exports` | 全部不导出（默认 29 个同名） | 原样（不空心化，仍 init/仍导出） |
| E | `no-exports-hollow` | `_walt-no-exports-hollow` | 全部不导出（默认 29 个同名） | 空心化（init/导出被清） |
| F | `crc-align` | `_walt-crc-align` | 保留，29 个同名导出 CRC 对齐厂商 | 空心化 |

D/E 都是 `CONFIG_WALT_COMPILE_ONLY=y` + `CONFIG_WALT_NO_EXPORTS=y`：代码仍在
vmlinux，但 `walt_init()` 永不运行、厂商同名导出一个都不存在（默认 29 个；
`game_lpm_disable_cpu` 只在 `CONFIG_OPLUS_FEATURE_GEAS` 下编译）。F 是
完整初始化 + 导出保留 + CI 链接后改写 `__kcrctab`（数据在
`patch/walt612/vendor_walt_crc.tsv`）。本地按 F 构建实测：29 个同名导出里只有
`walt_rq` 与 `sched_get_nr_running_avg` 两个 CRC 与厂商 KO 不同，其余 27 个
本来就一致；F 的主要观察对象就是这两个符号的 consumer。

**推荐上机顺序：D → E →（D 能起才做）F**

1. **D**：vmlinux 有代码无导出、厂商模块完全 stock。这是“等价原厂”的组合。
   - **能过第一屏** → 只把 in-tree WALT 代码编进来不致命；凶手是那套同名
     导出（consumer 按厂商 CRC 被拒收，或绑到未初始化副本）。接着刷 E。
   - **还是卡第一屏** → 不是导出集；嫌疑转向“整棵树对厂商 KO 的 CRC 拒收”
     或 in-tree 代码/布局本身。先只读确认 `dmesg | grep -E
     "sched_walt|disagrees about version"`、`/proc/modules` 里
     `sched_walt`/`ufs_qcom`/`qcom_lpm` 是否在；下一个实验是“`CONFIG_SCHED_WALT`
     关掉、厂商 KO stock”的基线包，先证明这棵树本身能起（不在本任务范围）。
2. **E**：同 D 不导出，但厂商 KO 空心化，系统里没有任何 WALT 导出提供者。
   - **能过第一屏** → consumer 在首屏前不需要 WALT 导出；D 能起也不能用
     “consumer 必须绑厂商模块”解释，下一步做 F。
   - **还是卡第一屏** → 空心化后 consumer 找不到 WALT 导出（或 `modules.dep`
     依赖链断）是致命的；D 能起只是因为厂商模块原导出/init 还在。下一步不要
     继续空心化：保留厂商模块导出、只跳过 init，或先把 CRC 对齐（F）再空心化。
3. **F**（仅 D 能起时）：in-tree 接管 + 导出保留 + CRC 对齐 + 厂商 KO 空心化。
   - **能过第一屏** → CRC 对齐足够让 consumer 接受 vmlinux 导出，可以同时保留
     in-tree 实现与消费者加载；把 F 作为主线，逐个确认 consumer 绑定。
   - **还是卡第一屏** → 对齐没覆盖真正的拒收点（`module_layout`/其它符号/
     非 CRC 检查），或仍有初始化问题；看 dmesg 的
     `disagrees about version of symbol` 再决定扩大 CRC 表或 force-load。

**刷后 60–90 s 判据**

| 变体 | 第 2 项 UFS/LPM | 第 3 项 dmesg | 第 4 项 WALT 状态 |
|---|---|---|---|
| D | 两行都在（厂商 KO stock） | 没有 in-tree `walt:` 日志；没有 `vendor copy loaded without init` | `/proc/sys/walt` 在（厂商模块）、governors 含 `walt`、`sched_walt` 的 `Used by` 非 0 |
| E | 两行都在（若 consumer 缺符号则可能缺） | 没有 in-tree `walt:`；若厂商模块加载，有 `vendor copy loaded without init` | `/proc/sys/walt` 不存在、governors 不含 `walt`、`Used by=0` |
| F | 两行都在 | 三条 in-tree 日志都在（`init_only=0`） | `/proc/sys/walt` 在、窗口 20000000、governors 含 `walt` |

失败回刷与 §0.3 相同：只恢复 boot 分区；dtbo/vendor_boot 不用动。判据窗口
60–90 s，没有 adb、屏幕 2 min 无变化就回刷，不要在失败启动后继续等日志。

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
