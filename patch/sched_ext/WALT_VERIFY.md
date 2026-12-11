# WALT × sched_ext 只读取证清单

刷入本目录构建出的 AK3 后，按下面的顺序只读采集。**本仓库不执行刷机**；
需要写分区/重启时由用户自己确认后操作。命令全部只读（`cat`/`dmesg`/`ps`/
`grep`），不写 sysctl、不改 governor、不加载/卸载模块。

前置：手机已 root（KernelSU/BakaSU），`adb shell` 可进 `su -c`。

## 0. 刷入前后各一份基线

```bash
adb shell 'su -c "uname -a; cat /proc/version"' > before-uname.txt
adb shell 'su -c "cat /proc/modules | grep -E \"sched_walt|sched-penalty|oplus_bsp_sched\""' > before-modules.txt
adb shell 'su -c "dmesg | grep -iE \"walt|sched_ext|hmbird\" | tail -200"' > before-dmesg.txt
```

刷 AK3 后重启，再采一份 `after-*.txt`。回退时只重刷上一版 AK3 即可，dtbo/
vendor_boot 不用动。

## 1. 内核与 WALT 模块是否换成了新内核

```bash
adb shell 'su -c "uname -r; cat /proc/version"'
adb shell 'su -c "cat /proc/modules | grep sched_walt"'
adb shell 'su -c "ls /sys/module/sched_walt; cat /sys/module/sched_walt/taints 2>/dev/null"'
adb shell 'su -c "cat /proc/sys/kernel/tainted"'
```

期望：

- `uname -r` 是这次 CI 的构建串（`6.6.118-android15-8-g9bc34d5b0c79-abogki537459655-4k`
  或带自定义后缀）；
- `sched_walt` 仍在 `/proc/modules`（厂商预编译 KO 继续加载，taint 非 0 是预期）；
- 新增的 `walt_scx_guards` 没有独立符号，不能靠 kallsyms 判断；判断它是否
  生效看第 3 步的场景 attach 后不再出现 WALT-BUG/panic。

## 2. hmbird_II 是否挂载/启用

```bash
adb shell 'su -c "cat /proc/sys/hmbird_II/scx_enabled"'
adb shell 'su -c "cat /proc/sys/hmbird_II/feature"'
adb shell 'su -c "cat /proc/oplus_hmbird/scene_stat"'
adb shell 'su -c "cat /proc/sys/hmbird/common/hmbird_manager_register"'
adb shell 'su -c "ps -A | grep -E \"oplusHmbird|hmbird\""'
adb shell 'su -c "cat /proc/sys/walt/sched_ravg_window_hmbird 2>/dev/null; ls /proc/sys/walt | head"'
```

空载时 `scx_enabled=0`、`scaling_governor=walt` 是正常的；只有场景 attach
成功后才会变成 `scx_enabled=1` / `hmbird`。

## 3. 触发场景（这一步由用户执行，需先确认）

按现有 17.0 manager 的方式投喂 scene（例如 `hmbird_game` XML），然后立刻
采：

```bash
adb shell 'su -c "cat /proc/oplus_hmbird/scene_stat"'
adb shell 'su -c "cat /proc/sys/hmbird_II/scx_enabled"'
adb shell 'su -c "cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor; cat /sys/devices/system/cpu/cpufreq/policy6/scaling_governor"'
adb shell 'su -c "dmesg | grep -iE \"WALT-BUG|sched_ext|hmbird|BUG:|panic\" | tail -200"' > attach-dmesg.txt
adb shell 'su -c "cat /proc/sys/kernel/tainted"'
```

这是本修复的关键判定：

- 旧内核：attach 成功（`scene_stat` 里 `bpf_status=1/open_ret=1/load_ret=1/attach_ret=1`）
  后 1~10 秒内出现 `Kernel panic - not syncing: Oops - BUG`，栈里有
  `android_rvh_dequeue_task [sched_walt]` 或 `put_prev_task_scx`；
- 新内核：同样的 attach 成功，但 `dmesg` 里**没有** `WALT-BUG`/`Oops`/`panic`，
  `scx_enabled=1`，governor 切到 `hmbird`，系统继续运行至少 10 分钟。

失败时保留 `attach-dmesg.txt` 和 `/sys/fs/pstore/console-ramoops*`，不要
继续反复 attach。

## 4. 回退

- 上一版内核：重刷 `out/rmx5010-hmbird-kit-17/AK3_35307_realme_GT7pro_BakaSU.zip`
  （或任意上一版 AK3），重启；
- 16.0 内核：重刷 16.0 对应的 AK3，并卸掉 17.0 的 userspace 模块；
- dtbo/vendor_boot/vendor_dlkm 不需要动：本修复只改 vmlinux 的 sched_ext
  核心和 vendor hook 调用点，没有改 `task_struct`/`struct rq` 布局，也没有
  新增/删除导出符号。

## 5. 已知残余风险（不是“已验证”）

- `android_vh_scheduler_tick` 没有做 ext 过滤（它同时被 memlat/close_loop/
  sched_assist/schedinfo 使用），WALT 的 tick 路径仍会看到 ext `rq->curr`；
- `after_enqueue_task`/`after_dequeue_task`/`try_to_wake_up` 跳过时，
  close_loop/schedtune/frame_boost 也看不到 ext 任务；schedtune 的每 CPU
  计数靠 after_enqueue/after_dequeue 成对 ±1，两边必须一起跳过；
- `schedule` 在任一侧是 ext 时整事件不投给 vendor hook，fair 任务那一侧的
  WALT ravg 会少记一次；
- `android_rvh_account_irq` 的早退暂未加。

这些都不再触碰 CFS blocked-load 链表和 WALT 的 `prev_on_rq` 账本，但 jank/
提频行为需要真机对比；如果出现新的 `WALT-BUG`，先按第 3 步留证，不要当成
“修复没生效”反复刷机。

**仍复现时的下一步**：attach 后 10 分钟内如果仍看到
`android_rvh_dequeue_task [sched_walt]` / `put_prev_task_scx` panic，说明
单靠 hook 层 guard 不足以隔离该路径。下一步是重建/替换厂商
`sched-walt.ko`（用 6.6.118 的 WALT 源码 + 本 patch 的 `task_on_scx()`
守卫编出同名 KO，或先按 lead 的实验用 early-init 不加载厂商 KO 做因果
隔离），而不是继续往调用点加 guard。
