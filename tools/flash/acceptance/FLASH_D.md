# RMX5010（realme GT7 Pro）hmbird D 验收包：刷写与最短上机路径

包名：`{{KIT_NAME}}`　生成：{{BUILT_AT}}

本包以 **D（`walt_init_mode=no-exports`）** 为可用基线：in-tree WALT 代码编进
vmlinux，但**不导出同名符号、不注册 initcall**；厂商 `sched-walt.ko` **原样 stock、
不空心化**；`hmbird_II`（kfunc/调速器/sysctl）已编进 vmlinux；用户态带一加 15
**17.0 manager + libhmbirdm.so**；另带一个**手动**场景投喂工具（feeder）。

本包的 D 内核在 D+ 回滚修复（`9a74842`，attach 后 detach 不再把 fair 的
`cfs_tasks` 挂坏）基础上，整合 scx 普通任务派发修复与 hmbird_II 17.0 sysctl
节点补件（`5a83247`，补齐到 29 个直接节点 + 1 个嵌套节点），最终整合内核由
CI run `{{CI_RUN}}`（commit `{{CI_COMMIT}}`）产出：真机复测确认
`hb_bpf_kick_cpu_if_idle()` 只在 top-app boost 路径调用，真正根因是 6.6
`put_prev_task_balance()` 在 prev 为 idle 时 balance 循环为空、且
`scx_switched_all()` 后未跳过 fair，导致 `balance_scx()` 不被调用；修复为把
低于 ext 的 prev 钳到 `&ext_sched_class` 起点并在 balance 循环跳过 fair
（idle-kick 的 `SCX_KICK_IDLE` 实现保留），解决 `scx_enabled=1` 窗口内普通
`SCHED_OTHER` 任务（adb shell、logcat、feeder 的 `HmHeartbeat`、manager 的
`HeartbeatFeeder`）得不到调度的问题；同时补上 `topapp_boost`、
`lpm_disallow_window`、`prefer_pri`/`prefer_preempt2pri`/`prefer_cpu2pri`、
`boost_uclamp`、`taskset_affinity` 与
`hmbird_feature_ctl_params/preempt_protect_threshold` 及其 WALT LPM hook。
AK3 仍是 D 变体，`hmbird_builtin.txt` 不变。feeder 同步改为
**先启动 `HmHeartbeat`（type=9 心跳）再发 type=1**，并修复
`pid_is_heartbeat` 在进程退出瞬间读 `/proc/<pid>/cmdline` 用
`tr | grep -q` 卡死 attach 的问题。判据见 `VERIFY.md` 阶段 E（E1–E9）与 G
（G1–G5）。

> **E（`_walt-no-exports-hollow`）不要刷。** E 在 D 的基础上把厂商
> `sched-walt.ko` 的 init 清空；WALT 永不初始化，consumer 早期访问零状态，实测
> 卡第一屏。full / init-only / skip-cycle-wait / compile-only / segmented 也都卡。
> 本包不再出这些变体。

## 0. 与上一版 D+ 包的差异

上一版是 `rmx5010-hmbird-kit-d-scxrollback`（D+ 回滚修复，内核 CI run
`49268580764` / `9a74842`）。本包的变化：

| 项目 | 上一版 D+ | 本包 |
|---|---|---|
| 内核 AK3 | 只有回滚 `list_add double add` 修复 | 在 D+ 基础上整合 6.6 ext balance 范围修复（保留 idle-kick）与 17.0 sysctl 节点补件（最终整合内核 CI run `{{CI_RUN}}` / `{{CI_COMMIT}}`），修复 `scx_enabled=1` 窗口内普通 `SCHED_OTHER` 任务不运行，并补齐 17.0 调优节点 |
| hmbird_II 节点 | 22 个直接节点 | 29 个直接节点 + 1 个嵌套节点 `hmbird_feature_ctl_params/preempt_protect_threshold`（新增 `topapp_boost`、`lpm_disallow_window`、`prefer_pri`、`prefer_preempt2pri`、`prefer_cpu2pri`、`boost_uclamp`、`taskset_affinity`） |
| feeder | `0.2-r0`，先同步发 `type=1` 再启动心跳 | `0.3-r1`，先启动 `HmHeartbeat`（type=9）再发 `type=1`；`type=1` 失败会停掉已起的心跳；`pid_is_heartbeat` 修复进程退出瞬间读 cmdline 卡死 |
| dtbo | `9364ec93…` | 不变（从原厂重新注入并断言同一 sha256） |
| 17.0 userspace | `a3dcd69…` | 不变 |
| lz4kds | `ba41f9f…` | 不变 |

**升级刷法**：设备上已有旧 D+ 包时，必须重新安装本包 AK3 并重启（只换 feeder
不够，旧内核会在 scx 窗口内饿死普通任务）；再安装本包 feeder（KernelSU 若出现
`update` 标记，新版可能只在 `/data/adb/modules_update/hmbird_feeder`，重启后才
切到活动目录）。dtbo/userspace/lz4kds 哈希未变，可按第 3 节全量顺序重刷，也可
跳过未变项；首次从原厂或其他包升级时按第 3 节顺序全量刷。

## 1. 包内文件与校验

| 文件 | 作用 |
|---|---|
| `{{DTBO}}` | 整分区 dtbo，entry 1/4 注入 `version_type=HMBIRD_OGKI`、`config_type=HMBIRD_EXT` |
| `{{AK3}}` | D 内核（AnyKernel3）；刷 boot/init_boot，hmbird_II 已内置 |
| `{{USERSPACE}}` | 17.0 用户态 manager + `libhmbirdm.so`（KernelSU 模块） |
| `{{FEEDER}}` | 场景投喂工具（KernelSU 模块，手动执行，不自动运行） |
| `{{LZ4}}` | LZ4KDS 内存压缩模块（**可选**） |
| `FLASH.md` | 本文件 |
| `ARCHIVE.md` | 包身份、来源、哈希、勘误、归档说明 |
| `VERIFY.md` | 只读 + 最小写入核对清单与失败映射 |
| `verify_hmbird.sh` | 通用只读体检脚本 |
| `sha256sums.txt` | 覆盖本目录除自身外全部文件的自证哈希 |

先自证，再谈刷机：

```bash
cd {{KIT_NAME}}
sha256sum -c sha256sums.txt
# 期望所有行都是 OK；任何 FAILED 都不要继续
```

核心哈希：

```text
dtbo        {{DTBO_SHA256}}  {{DTBO}}
AK3         {{AK3_SHA256}}  {{AK3}}
userspace   {{USERSPACE_SHA256}}  {{USERSPACE}}
feeder      {{FEEDER_SHA256}}  {{FEEDER}}
lz4         {{LZ4_SHA256}}  {{LZ4}}（可选）
```

`{{DTBO}}` 是 25,165,824 B 整分区镜像，`total_size={{DTBO_TOTAL}}`；`0x703000`
起的 AVB0 尾部保留，AVBf.original_image_size 与 dtbo hash descriptor 的
image_size/摘要已更新。签名不重签，所以设备必须已解锁并关闭 AVB 验证。

## 2. 现在卡在 E：先回到能进系统的状态

E 死在内核 early init，**不能靠 adb 救**。按下面做，目标不是“修 E”，而是恢复
boot 后改刷 D。

1. 长按电源 10–15 s 强制重启；重启瞬间按住音量下（部分机型是音量下+电源），
   进入 bootloader/fastboot。`fastboot devices` 能看到序列号即可。
2. 回刷原厂 boot / init_boot（E 只改了这两处；用你自己的备份，或项目里的原厂
   镜像）：

   ```bash
   fastboot getvar current-slot
   fastboot flash boot     ./rmx5010-backup-boot.img
   fastboot flash init_boot ./rmx5010-backup-init_boot.img
   ```

   项目内同款原厂镜像（本机仓库 `tmp/gt7p镜像文件/` 下的 `boot.img` /
   `init_boot.img`，sha256 供核对）：

   ```text
   7875134e3560c677fb8e939a9d88b5df2883e9faf50fa6c8224993ad725c6c0b  boot.img
   9f309fad35c9c2c8fe8bbcf22320fe72333eb785bbf15d8391971f40321b8bbc  init_boot.img
   ```

3. `fastboot reboot`。这一次只要求回到 Android；确认能进桌面、有 root（KernelSU/
   BakaSU 管理器可用）。**进不了系统就不要继续刷 D**，先解决恢复镜像/槽位。
4. 回到系统后，再按第 3 节刷 D。不要试图在 fastboot 里直接刷 E 的 AK3：它的
   `TG频道@qdykernel.7z` 是加密负载，不能当普通 boot.img 解。

如果你在 E 之前就有可用的 D 内核备份，也可以直接 `fastboot flash boot <D boot>`
再进系统；但本包推荐“原厂 boot 先恢复 → 管理器刷 D AK3”，避免槽位/分区假设。

## 3. 刷 D 包（顺序固定）

| 顺序 | 刷什么 | 落点 | 方式 |
|---|---|---|---|
| 1 | `{{DTBO}}` | `dtbo`（A/B） | `fastboot flash dtbo` |
| 2 | `{{AK3}}` | `boot` / `init_boot` | KernelSU/BakaSU 管理器刷 AK3 |
| 3 | `{{USERSPACE}}` | 不写分区 | 管理器安装 KernelSU 模块 |
| 4 | `{{FEEDER}}` | 不写分区 | 管理器安装 KernelSU 模块（验证工具） |
| 5 | `{{LZ4}}` | 不写分区 | 管理器安装（可选） |

### 3.1 DTBO

```bash
fastboot flash dtbo {{DTBO}}
fastboot reboot
```

刷完直接进系统（AK3 要在系统里的 KernelSU/BakaSU 管理器安装）。若你的 dtbo
已经是 `9364ec93…`（之前 D/E 包刷过），重复刷同一镜像没有副作用。

### 3.2 D 内核

把 `{{AK3}}` 推到手机：

```bash
adb push {{AK3}} /sdcard/Download/
```

在 BakaSU/KernelSU 管理器里“安装 → 从本地安装”选它，重启。它只写
boot/init_boot；hmbird_II 已编进内核，**不需要再装 hmbird_II 模块**。
本包 AK3 自带 scx 普通任务派发修复（balance 范围 + idle-kick）；从旧 D+ 包
升级时必须重新安装本包 AK3 并重启，只换 feeder 无法解决旧内核在 scx 窗口内
饿死普通任务的问题。

重启后先只看第一屏：60–90 s 内应出现开机动画并进桌面，`adb devices` 能看到
设备。**内核没起来就停在这里**，按第 5 节回退，不要装用户态模块。

### 3.3 17.0 用户态 manager

```bash
adb push {{USERSPACE}} /sdcard/Download/
```

管理器安装，重启。模块把 manager 与 `libhmbirdm.so` 放到
`/data/adb/modules/hmbird_userspace/`，由模块自己的 initrc 在
`sys.boot_completed=1` 启动 manager；插件路径在打包期已等长改到
`/data/adb/hm/libhmbirdm.so`，不改 system/vendor 分区。

### 3.4 feeder（验证工具，手动）

```bash
adb push {{FEEDER}} /sdcard/Download/
```

管理器安装。它**没有** post-fs-data/service 脚本，不会开机自动 attach；装完可以
不重启（最稳是重启一次）。确认文件在：

```bash
adb shell 'su -c "ls /data/adb/modules/hmbird_feeder"'
```

### 3.5 LZ4KDS（可选）

只在你需要 LZ4KDS zram 时安装 `{{LZ4}}`，与 hmbird 验收无关；不装不影响本清单。

## 4. 最短上机验收路径

完整逐项清单见包内 `VERIFY.md`；这里是“现在就能照着跑”的最短路径。

### 4.1 先看内核与 D 身份（只读，约 1 分钟）

```bash
adb shell 'su -c "cat /proc/device-tree/soc/oplus,hmbird/version_type/type; \
  cat /proc/device-tree/soc/oplus,hmbird/config_type/type"'
# HMBIRD_OGKI / HMBIRD_EXT

adb shell 'su -c "grep -E \"^(sched_walt|ufs_qcom|qcom_lpm) \" /proc/modules"'
# 三行都要在；sched_walt 的 Used by 必须非 0（D 实测 12；holder 10 个）

adb shell 'su -c "ls /proc/sys/walt | wc -l; \
  cat /proc/sys/walt/sched_ravg_window_hmbird; cat /proc/sys/walt/sched_ravg_window_nr_ticks"'
# 约 83（80 knob + 3 目录；以设备为准），0，4
# 注意：/proc/sys/walt/sched_ravg_window 在 D 上不存在（原厂也没有），不要拿它判失败

adb shell 'su -c "cat /sys/devices/system/cpu/cpufreq/policy0/scaling_available_governors; \
  cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor"'
# available 含 walt 与 hmbird；当前 governor 通常是 walt
```

### 4.2 内置 hmbird_II（只读）

```bash
adb shell 'su -c "ls /proc/sys/hmbird_II; cat /proc/sys/hmbird_II/scx_enabled; \
  cat /proc/sys/hmbird/common/hmbird_manager_register"'
```

期望：`/proc/sys/hmbird_II` 有 29 个直接节点 + 1 个嵌套节点
`hmbird_feature_ctl_params/preempt_protect_threshold`，含新增的 `topapp_boost`、
`lpm_disallow_window`、`prefer_pri`、`prefer_preempt2pri`、`prefer_cpu2pri`、
`boost_uclamp`、`taskset_affinity`；**空闲时 `scx_enabled=0` 是正常的**；
manager 未起时 `hmbird_manager_register=none`。这一步只证明内核内置 hmbird_II
初始化成功，不证明 manager/场景。

### 4.3 manager 起来（只读）

```bash
adb shell 'su -c "cat /proc/sys/hmbird/common/hmbird_manager_register; \
  cat /proc/oplus_hmbird/manager_pid; \
  cat /proc/oplus_hmbird/manager_hb_stat; \
  head -n 30 /proc/oplus_hmbird/manager_info; \
  cat /proc/oplus_hmbird/scene_stat"'
```

期望：

- `hmbird_manager_register` 形如 `oplusHmbirdBpfM <pid>`（comm 只有 15 字节）；
- `manager_pid` 与该 pid 一致，进程在 `ps -A` 里；
- `manager_hb_stat` 有 `state: idle`、`manager_pid`、`timeout_sec`、`start_count` 等；`manager_info` 是场景表，空闲时只有表头；
- `scene_stat` 里 `hmbird_II` 的 `open_ret=1 load_ret=1 attach_ret=0`；
- **空闲时 `scx_enabled` 仍可能是 0**：manager 已把 skeleton 加载，但 struct_ops
  要等场景 attach 才启用。不要在这个时刻判失败。

### 4.4 用 feeder 让 hmbird 进入场景（最小写入）

```bash
adb shell 'su -c "sh /data/adb/modules/hmbird_feeder/feeder.sh status"'
adb shell 'su -c "sh /data/adb/modules/hmbird_feeder/feeder.sh attach 60"'
```

`attach` = **先**在后台启动 `HmHeartbeat`，每 1 s 发
`notifyInfoSync(type=9 HMBIRD_SCENE_HEARTBEAT)` 续 manager 的 5 s 场景看门狗
（租约 60 s），**再**发一次 `notifyInfoSync(type=1, scene_game.xml)`，观察 6 s
通过后才返回。看到下面这些才算 attach 成功：

- 客户端输出 `SERVICE=... found=true`、`TRANSACT_OK=true`、`STATUS=0`；
- `attach` 输出 `[PASS] attach 已保持 6s 以上`（6 s 覆盖 5 s 看门狗窗口）；
- `scene_stat` 的 `hmbird_II attach_ret` 从 0 变 **1**，`bpf_status` 在 attach 窗口内
  不是 `4 (detach)`（成功 attach 时是 `3 (attach)`）；
- `/proc/sys/hmbird_II/scx_enabled` 变 **1**；
- `policy0`（以及 policy4/6/7）的 `scaling_governor` 变 **hmbird**；
- `feeder.sh status` 的“客户端心跳”块 `count_ok` 增长、`last_ok` ≤2 s；
- 注意 `persist.sys.oplus.hmbird.bpf.scene.attached` 是框架属性：feeder 直连
  manager binder 时它可能保持 `none`，不要单独拿它判 attach 成功；`exit` 后应为
  `none`；
- `manager_info` 的**场景表**出现一行记录；logcat 有
  `HMBIRD_II_ENTER (Type:1)`、`attach: 1, scene: 0`、
  `setGovernor: Complete`（tag 见 `HmbirdBpf`）。

#### 4.4.1 本轮 scx 普通任务派发/idle-kick 修复专项判据（`scx_enabled=1` 窗口内并发看）

在 `attach 60` 的租约窗口内（`scx_enabled=1` 且 `governor=hmbird`），另开终端
并发确认普通任务没有被饿死：

```bash
# 终端 A：attach 60 返回 [PASS] 后后台心跳继续续租
adb shell 'su -c "sh /data/adb/modules/hmbird_feeder/feeder.sh attach 60"'

# 终端 B：scx_enabled=1 期间普通 shell 应持续输出，不能约 5 s 只出 1 次
adb shell 'su -c "while [ \"\$(cat /proc/sys/hmbird_II/scx_enabled)\" = 1 ]; do date +%s.%N; sleep 0.5; done"'

# 日志应每秒持续有条目，不能整段归零
adb logcat -v time -d | tail -n 40

# 客户端心跳与内核心跳都应递增；2.5 s 后 dmesg 不能新增 TIMEOUT
adb shell 'su -c "cat /data/adb/hmbird_feeder/heartbeat.state; \
  cat /proc/oplus_hmbird/manager_hb_stat; \
  dmesg | grep -c \"heartbeat - oplusHmbirdBpfManager TIMEOUT\""'
```

判据：

- 普通 shell 的 `date` 约每 0.5 s 输出一次、logcat 每秒持续有日志，窗口内没有
  整段空档（旧内核的 `SCHED_OTHER` 饥饿现象消失）；
- feeder 的 `count_ok` 持续递增、`last_ok` ≤2 s；
- `manager_hb_stat` 的 `feed_count` 持续递增；
- attach 后 2.5 s 内 dmesg 不再新增
  `[hmbird_dfx]: heartbeat - oplusHmbirdBpfManager TIMEOUT`；
- `attach 60` 保持到 60 s 租约结束（或手动 `exit`），不再约 5.01 s 自动 detach。

`attach 60` 的后台心跳租约 60 s，到期停发后 manager 约 5 s 后自动 detach；
要长时间观察用 `attach 600`，并在租约内完成 `load` / `watch` / `exit`。若仍
约 5 s 自动 detach，先按 `VERIFY.md` 阶段 E 的表区分客户端心跳与内核心跳，
并确认设备刷的是本包 AK3（`{{AK3_SHA256}}`）与新版 feeder（`{{FEEDER_SHA256}}`）：
旧内核实测会在 scx 窗口内饿死普通任务，只有 manager 的 `SCHED_FIFO` 线程能跑完
5 s 场景看门狗。

### 4.5 确认“真的接管调频”，而不只是切了 governor

```bash
# attach 仍生效时，起 4 个 dd 负载并采样频率（脚本会收掉进程，不写盘）
adb shell 'su -c "sh /data/adb/modules/hmbird_feeder/feeder.sh load 3"'
```

判据：

- `policy0/hmbird/` sysfs 已实例化（governor 真正 start 过），
  `soft_freq_min`/`soft_freq_cur` 可读；
- 有负载时 `scaling_cur_freq` 明显高于空闲值，且随负载回落；不是一直压在最低频；
- 若 governor=hmbird 但频率恒低，说明 BPF 没把 perf 请求送到
  `hmbirdgov_update_freq()`，按 `VERIFY.md` 的失败映射表查，不要手改 governor。

### 4.6 稳定性和退出

```bash
# 先 attach 600（或 attach 60 并在租约内完成），attach 通过后再观察：
adb shell 'su -c "sh /data/adb/modules/hmbird_feeder/feeder.sh watch 600"'
# 10 分钟 boot_id/uptime 不重置、无 panic 才算这一轮通过

adb shell 'su -c "sh /data/adb/modules/hmbird_feeder/feeder.sh exit"'
# 停后台心跳、发 type=2；输出 bpf_status=4 (detach)、detach_ret=1、scene.attached=none 才算干净回退
# exit 前若已被 5 s 看门狗自动 detach，exit 会明确判 FAIL（不能算 exit 成功）
```

若 attach 后 panic/重启：先 `feeder.sh collect` 或按 `VERIFY.md` 取
`SYSTEM_LAST_KMSG.txt`、`boot_id`、`dmesg`，再回退，不要连续重试。

## 5. 回滚

1. 管理器卸载 `hmbird_userspace`、`hmbird_feeder`（和可选的 LZ4KDS）模块，重启。
2. 回刷备份：

   ```bash
   fastboot flash boot      ./rmx5010-backup-boot.img
   fastboot flash init_boot ./rmx5010-backup-init_boot.img
   fastboot flash dtbo      ./rmx5010-backup-dtbo.img
   fastboot reboot
   ```

   最短期回退是只恢复 boot（E 时代已验证两次）；但 D 包同时改了 dtbo，要彻底回到
   原厂就按上面三行全刷。

## 6. 已知边界

- **旧 D+ 的 5 s 自动 detach 是内核 SCHED_OTHER 饥饿，不是只靠 feeder 心跳**：
  D+ 真机验收发现 `scx_enabled=1` 窗口内普通 `SCHED_OTHER` 任务（adb shell、
  logcat、feeder 的 `HmHeartbeat`、manager 的 `HeartbeatFeeder`）整段不运行，
  只有 manager 的 `SCHED_FIFO 89` 线程运行并按时触发 5 s 场景看门狗；内核
  `manager_hb` 也因 feed 线程跑不到而 2.5 s 超时。复测确认
  `hb_bpf_kick_cpu_if_idle()` 只在 top-app boost 路径（`topapp_boost` 默认 0）
  调用，真正根因是 6.6 `put_prev_task_balance()` 在 prev 为 idle 时 balance
  循环为空、且 `scx_switched_all()` 后未跳过 fair，`balance_scx()` →
  `ops.dispatch()` 没执行。本包内核已补 `scx_enabled()` 保护的 ext 起点钳位与
  balance 循环跳过 fair（idle-kick 的 `SCX_KICK_IDLE` 实现保留），feeder 也已
  改为先起 `type=9 HMBIRD_SCENE_HEARTBEAT` 心跳再发 `type=1` 并修掉
  `pid_is_heartbeat` 卡死；仍约 5 s detach 时按 `VERIFY.md` 阶段 E 区分两条
  心跳并核对 AK3/feeder 哈希。
- **残留风险**：本次修的是 6.6 ext 类 balance 派发路径；若后续换 core 调度
  框架需要重新核对。若目标 CPU 被 RT 任务长期占用，普通任务仍要等 RT 让出
  CPU；不能用给心跳加 `chrt -f` 当产品方案。17.0 sysctl 节点已补齐并可写，但
  `hb_bpf_boost_soft_min_freq` 仍是空实现，`qos_min_boost_khz` 只存不用，
  setaffinity 的 `user_affinity_mask` mask_type 1 路径未搬（`taskset_affinity`
  只走 mask_type 2）；`topapp_boost` 默认表为空，需由 HAL/gameopt 写入后生效。
- 系统 `sys_hummingbird_scene_config.xml` 只有相机 `burstcapture`(90) 是
  `hmbird state=true`；4K60(50) 是 false；**游戏场景不在表里**，framework 也从不发
  `type=1`，所以必须用 feeder，不能靠开游戏/拍照十分钟。
- 相机 attach 需要相机 HAL 真的上报 `sceneId=burstcapture`；本 ROM 未观测到该
  事件。进相机没 attach 不是本包失败，按 `VERIFY.md` 的相机一节判断。
- 原厂 vendor_boot 的 KO 靠 `CONFIG_MODULE_FORCE_LOAD` 以 taint 方式加载，
  不是 ABI 兼容；保留 boot/dtbo 回退。
- 本包不包含 system/vendor/vbmeta；不改分区签名；设备必须已关闭 AVB 验证。
- 已知非致命 WARNING 未处理：`freq_qos_update_request`（`hmbird_qos_update_handler`）
  与 GPU `msm_kgsl` 的 `gen8_gmu_oob_set`；不涉及 `list_add double add`/BUG/panic。
