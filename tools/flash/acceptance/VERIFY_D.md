# 验收核对清单：D 基线 hmbird（只读 + 最小写入）

适用包：`{{KIT_NAME}}`（D：`walt_init_mode=no-exports`，厂商 `sched-walt.ko` stock）

目标不是“文件都刷进去了”，而是按链路回答：

1. D 内核有没有起来，WALT 是不是厂商 stock 在跑？
2. 内置 `hmbird_II` 有没有初始化？
3. 17.0 manager 有没有注册、加载 BPF skeleton？
4. 手动投喂场景后，`hmbird_II` 有没有 attach、`scx_enabled` 有没有变 1？
5. attach 后 `hmbird` governor 有没有接管 policy0，频率是不是真的随负载动？
6. 失败时停在哪一环，下一刀切哪里？

## 0. 判定原则

- **`uname -r` 不能判代际**：不同 AK3 的版本串相同；看 AK3 的
  `hmbird_builtin.txt`、`run.log` 最后一次启动、`/proc/sys/hmbird_II` 节点集。
- **空闲时 `scx_enabled=0` 是正常的**：manager 起来只代表 skeleton 已加载，
  struct_ops 要场景 attach 才启用。不要把“manager 起来”误判成“scx_enabled=1”。
- **`scaling_governor=walt` 不是失败**：空载/无场景时本来可能是 walt；要看
  attach 后的 governor 和频率。
- **D 的 `/proc/sys/walt` 没有 `sched_ravg_window`**：原厂 stock 也没有；不要拿
  20000000 判 D。看 `sched_ravg_window_hmbird=0`、`sched_ravg_window_nr_ticks=4`。
- **相机不是最短路径**：系统场景表只有 `burstcapture`(90) 是 hmbird state=true，
  且本 ROM 未观测到相机 HAL 上报该 sceneId；游戏场景不在表里、framework 从不发
  `type=1`。最短路径是 feeder。

## 1. 会写什么（最小写入清单）

| 动作 | 写到哪 | 是否可逆 |
|---|---|---|
| 安装 `hmbird_userspace` / `hmbird_feeder` KSU 模块 | `/data/adb/modules/`、`/data/adb/hm/` | 管理器卸载 |
| 刷 AK3 / dtbo | boot、init_boot、dtbo 分区 | 回刷备份 |
| `feeder.sh feed/attach` | 向 manager 发一次 binder 事务；manager 改场景状态、切 governor | `feeder.sh exit` 或重启 |
| `feeder.sh collect`（可选） | `/sdcard/Download/hmbird-verify-*` | 手动删除 |
| 负载测试（可选） | 只起 `dd` 进程，不写盘 | 结束进程 |

除此之外**不需要**写 sysctl、不需要手改 `scaling_governor`、不需要加载/卸载
内核模块、不需要改 system/vendor 分区。

## 2. 阶段 A：首屏与内核（刷完 AK3 的 60–90 s）

```bash
adb devices -l
adb shell 'su -c "uname -r; cat /proc/sys/kernel/random/boot_id; cat /proc/uptime"'
```

- 60–90 s 内出现设备、屏幕进桌面 → 过。
- 屏幕 2 min 不动、无 adb → 内核/首屏问题，按 `FLASH.md` 第 5 节恢复 boot，
  **不要继续装用户态**。
- 记录 `boot_id`/`uptime`，后面判 attach 后是否重启。

## 3. 阶段 B：确认是 D，且 WALT 由厂商 KO 提供

| # | 判据 | 命令（只读） | 期望 |
|---|---|---|---|
| B1 | DT 节点 | `adb shell 'su -c "cat /proc/device-tree/soc/oplus,hmbird/version_type/type; cat /proc/device-tree/soc/oplus,hmbird/config_type/type"'` | `HMBIRD_OGKI` / `HMBIRD_EXT` |
| B2 | 厂商 WALT 在跑 | `adb shell 'su -c "grep -E \"^(sched_walt|ufs_qcom|qcom_lpm) \" /proc/modules"'` | 三行都在；`sched_walt` 的 `Used by` **非 0**（D 实测 12；holder 10 个；不同模块组合会变） |
| B3 | 没有被空心化 | `adb shell 'su -c "dmesg | grep -E \"vendor copy loaded without init|walt: (init registered|early init done|scheduler takeover done)\""'` | **没有** `vendor copy loaded without init`；也**没有** in-tree 的 `walt:` 三条日志（厂商模块自己的日志不算） |
| B4 | `/proc/sys/walt` | `adb shell 'su -c "ls /proc/sys/walt | wc -l; cat /proc/sys/walt/sched_ravg_window_hmbird; cat /proc/sys/walt/sched_ravg_window_nr_ticks"'` | 80 knob + 3 目录（`wc -l` 约 83，以设备为准）；`0`；`4`；`sched_ravg_window` 读不到是正常的 |
| B5 | governor 集合 | `adb shell 'su -c "cat /sys/devices/system/cpu/cpufreq/policy0/scaling_available_governors; cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor"'` | available 含 `walt` 与 `hmbird`（D 无 `scx`）；当前通常是 `walt` |

**B2 失败**（`sched_walt` 不在或 `Used by=0`）说明刷到的不是 D：可能是 E
（hollow）、full（in-tree 接管）或旧包。停，重刷本包 AK3，不要继续。

## 4. 阶段 C：内置 hmbird_II

```bash
adb shell 'su -c "ls /proc/sys/hmbird_II; ls /proc/sys/hmbird_Camera; \
  cat /proc/sys/hmbird_II/scx_enabled; \
  cat /proc/sys/hmbird/common/hmbird_manager_register"'
```

期望：

- `/proc/sys/hmbird_II` 有 29 个直接节点（含 `busy_pct`、`uclamp_ctrl`、`feature`
  等）与 1 个嵌套节点
  `/proc/sys/hmbird_II/hmbird_feature_ctl_params/preempt_protect_threshold`；
  新增节点逐个确认：
  ```bash
  adb shell 'su -c "for n in topapp_boost lpm_disallow_window prefer_pri \
    prefer_preempt2pri prefer_cpu2pri boost_uclamp taskset_affinity; do \
    test -e /proc/sys/hmbird_II/\$n && echo \"\$n ok\" || echo \"\$n MISSING\"; done; \
    ls -l /proc/sys/hmbird_II/hmbird_feature_ctl_params/preempt_protect_threshold"'
  ```
- `/proc/sys/hmbird_Camera` 存在（含 `camera_sub_scene`、`kswapd0_boost`）；
- 空闲时 `scx_enabled=0`、`hmbird_manager_register=none` 是正常的；
- `grep -qw hmbird_prepare_and_check /proc/kallsyms` 命中（内置实现）。

失败：没有 `/proc/sys/hmbird_II` → 先查 DT `config_type`（B1）与内核
`CONFIG_OPLUS_BSP_SCHED_EXT=y`；这是内核/DT 环，不是用户态。

## 5. 阶段 D：17.0 manager 起来

安装 `{{USERSPACE}}` 并重启后：

```bash
adb shell 'su -c "cat /proc/sys/hmbird/common/hmbird_manager_register; \
  cat /proc/oplus_hmbird/manager_pid; \
  cat /proc/oplus_hmbird/manager_hb_stat; \
  head -n 30 /proc/oplus_hmbird/manager_info; \
  cat /proc/oplus_hmbird/scene_stat; \
  tail -n 80 /data/adb/modules/hmbird_userspace/run.log"'
```

| # | 判据 | 期望 |
|---|---|---|
| D1 | 注册项 | 形如 `oplusHmbirdBpfM <pid>`，不是 `none`（comm 只有 15 字节） |
| D2 | pid 一致 | `manager_pid` 与注册项末尾 pid 相同；`ps -A \| grep oplusHmbird` 有进程 |
| D3 | manager_hb_stat | 有 `state: idle`、`manager_pid`、`timeout_sec`、`start_count` 等行；`manager_info` 空闲时只有表头 |
| D4 | skeleton | `scene_stat` 里 `hmbird_II` 行 `open_ret=1`、`load_ret=1`、`attach_ret=0`；CameraScene/multimedia 可各自不同 |
| D5 | 无内核代际错误 | run.log 最后一次 `start hmbird manager` 之后没有 `Cannot find member cgroup_init in kernel BTF`、`-95`、`not found in kernel or module BTFs`、`unbounded memory access` |
| D6 | scx | **空闲时 `scx_enabled` 可以是 0**；有场景 attach 后才要求 1 |

失败映射：

- D1/D2 失败但进程在：看 run.log 是否卡在 BPF 加载、权限、插件路径；
- D4 `load_ret=-22/-13/-6`：内核 BTF/kfunc/verifier，不是 SELinux；按 run.log 的
  prog 名与错误码查；
- D5 命中 `cgroup_init`/`-95`：刷到的不是带 cgroup 字段的 AK3，换本包 D AK3；
- 没有 `hmbird_userspace` 目录：模块没装或 KernelSU 没启用。

## 6. 阶段 E：feeder 投喂，确认 attach

```bash
# 先看 manager 与节点
adb shell 'su -c "sh /data/adb/modules/hmbird_feeder/feeder.sh status"'

# 先启动后台 type=9 场景心跳，再发 type=1（租约 60 s；6 s 观察窗通过后返回）
adb shell 'su -c "sh /data/adb/modules/hmbird_feeder/feeder.sh attach 60"'
```

只喂一次；失败不要连续重试。客户端输出应包含 `feed` 的：

```text
SERVICE=vendor.oplus.hardware.hummingbird.IOplusHmbirdService/default found=true
TRANSACT_OK=true
STATUS=0
RET=0
```

并包含 `attach` 的 6 s 观察窗结果（`[PASS] attach 已保持 6s 以上`、后台心跳
pid、`count_ok`、`attach_ret=1`、`bpf_status` 不再是 `4 (detach)`、`scx_enabled=1`、
`governor0=hmbird`）。`persist.sys.oplus.hmbird.bpf.scene.attached` 是框架属性，
feeder 直连 manager binder 时它可能一直是 `none`；attach 成功不靠单独看这个属性，
但 `exit` 后它应为 `none`。
`attach` 返回后后台心跳继续按租约发 `notifyInfoSync(type=9)`；如果 6 s 内被
manager 自动 detach，`attach` 会明确 `[FAIL]` 并返回非 0，不会把 5 s 自动 detach
报成成功。

> **为什么需要客户端心跳**：17.0 `libhmbirdm.so` 的 `processSceneEnter` 会排一条
> 5 s 后的 `HmbirdMsgServer` 消息（内部 id=10）；只有
> `notifyInfoSync(type=9 HMBIRD_SCENE_HEARTBEAT)` 会经
> `hmbirdClientHeartBeatFeeder` 重排这条消息（先检查 `policy0/hmbird` 存在且
> `/proc/sys/hmbird_II/scx_enabled=1`）。不续期时 5 s 后 `type=10` 触发
> `hmbirdExceptionExitWithLock` → `processSceneExit`，manager 自动 detach。
> 这是用户态 manager 的场景看门狗，不是内核回滚。`setCallback` 只是注册
> `IHmbirdCallback`，不负责续期；`HeartbeatFeeder` 线程是另一条线：它每周期向
> `/proc/oplus_hmbird/manager_hb_feed` 写 `feed`，对应内核心跳
> `manager_hb_stat` 的 `feed_count` / `timeout_count`（`timeout_sec` 约 2.5 s）。

同时：

| # | 判据 | 命令/看哪 | 期望 |
|---|---|---|---|
| E1 | attach | `awk '$1=="hmbird_II"{print $(NF-2)}' /proc/oplus_hmbird/scene_stat` | `1`（bpf_status 占两列，attach_ret 是倒数第 3 列） |
| E2 | sched_ext 启用 | `cat /proc/sys/hmbird_II/scx_enabled` | `1` |
| E3 | governor | `cat .../policy0/scaling_governor`（policy4/6/7 同看） | `hmbird` |
| E4 | manager 场景记录 | `head -n 30 /proc/oplus_hmbird/manager_info` | 出现场景行（时间/ scene / action / package） |
| E5 | logcat | `logcat -b all -d \| grep -E "HMBIRD_II_ENTER\|attach: 1\|setGovernor"` | `HMBIRD_II_ENTER (Type:1)`、`attach: 1, scene: 0`、`setGovernor: Complete` |
| E6 | 没崩 | `boot_id`/`uptime` 不重置；dmesg 无 `BUG:`/`panic` | 连续 60 s 成立 |
| E7 | 回滚路径没崩 | `dmesg \| grep -i "list_add double add"`；`boot_id`/`uptime` | 空；不重置 |
| E8 | 客户端场景心跳续期 | `sh .../feeder.sh status` 的“客户端心跳”块 | `count_ok` 持续增长、`last_ok` ≤2 s、`last_status=status=0`；超过 5 s 仍 `attach_ret=1`、`scx_enabled=1`、`governor=hmbird`、`bpf_status` 未回 `4 (detach)` |
| E9 | attach 窗口内普通任务可调度（6.6 ext balance 范围 + idle-kick 修复） | 窗口内并发跑普通 shell `while true; do date; sleep 0.5; done`、`logcat -b all -d`、`cat /proc/oplus_hmbird/manager_hb_stat`、`dmesg \| grep TIMEOUT` | 普通 shell 约每 0.5 s 输出、logcat 每秒持续有条目（无整段空档）；`manager_hb_stat` 的 `feed_count` 递增；attach 后 2.5 s 内 dmesg 无新增 `heartbeat - oplusHmbirdBpfManager TIMEOUT`；`attach 60` 全程不自动 detach（不再约 5.01 s detach） |

> 注意：E1/E2 是“BPF 调度器 attach 成功”的硬判据；E3 是“manager 把 governor
> 切过去”的硬判据；E8 是“5 s 场景看门狗被续上”的硬判据；E9 是“scx 窗口内
> 普通 `SCHED_OTHER` 任务能被 `balance_scx()` 派发、不再饿死”的硬判据（本包
> 内核 balance 范围修复 + idle-kick 修复的核心回归点）。全部成立才进入阶段 F。

> **如果仍在约 5 s 自动 detach，先分清两条心跳**（不要直接当内核问题）；
> 在旧 D+ 内核上，实测根因是 `scx_enabled=1` 窗口内普通任务被饿死，只有
> manager 的 `SCHED_FIFO 89` 线程能跑完 5 s 看门狗；本包内核已补 6.6 ext
> balance 范围与 idle-kick，若仍复现，先核对设备刷的 AK3 与 feeder 哈希/版本
> （见 `ARCHIVE.md`）。
>
> | 看哪里 | 含义 | 怎么判读 |
> |---|---|---|
> | `feeder.sh status` 的 `客户端心跳`：`count_ok` / `last_ok` / `last_status` | feeder→manager 的 `type=9 HMBIRD_SCENE_HEARTBEAT` | `count_ok` 不增长、`last_ok` 变旧或 `last_status` 非 0（常见 `status=-8 svc=-10` = manager 认为 hmbird 已退出：`scx_enabled!=1` 或 `policy0/hmbird` 不在）→ 5 s 看门狗未续上，manager 5 s 后自动 detach；先看 E1–E3 和后台心跳进程 |
> | `manager_info` 的 attach/detach 时间差 | manager 用户态场景生命周期 | 恰 5.01 s 的 attach→detach、dmesg 无 BUG/panic → 场景看门狗；若同时 E9 不通过（logcat 空档、`feed_count=0`、2.5 s TIMEOUT），是旧内核 `SCHED_OTHER` 饥饿，不是用户态协议 |
> | `/proc/oplus_hmbird/manager_hb_stat` 的 `feed_count` / `timeout_count` / `timeout_sec` | 内核心跳 `manager_hb`（manager 的 `HeartbeatFeeder` 线程喂 `/proc/oplus_hmbird/manager_hb_feed`，kernel 2.5 s 超时） | 若为 0/0 且无 dmesg `[hmbird_dfx]: heartbeat - ... TIMEOUT`，内核心跳正常；若 `feed_count=0`、`timeout_count` 增长、dmesg 2.5 s 左右 `TIMEOUT`，是另一条线（manager 线程没喂内核）；在 `scx_enabled=1` 窗口内同时出现普通任务停跑则是 ext balance/idle-kick 派发路径缺失，换本包 AK3 |
> | dmesg `[hmbird_dfx]: heartbeat - ... TIMEOUT` | 内核心跳超时通知 gpa 退出 | 与客户端 `count_ok` 无关；不要拿它替代 E8；本包修复后窗口内 `feed_count` 应递增且不再新增 TIMEOUT |

## 7. 阶段 F：确认 hmbird 真的接管调频

```bash
# attach 返回后（后台心跳仍在续期）起 4 个 dd 负载并采样（脚本收掉进程，不写盘）
adb shell 'su -c "sh /data/adb/modules/hmbird_feeder/feeder.sh load 3"'
```

`attach 60` 的租约到期后后台心跳会停发，manager 约 5 s 后自动 detach；要长时间
观察稳定就 `attach 600`，并在租约内完成 `load` / `watch` / `exit`。

判据：

- `policy0/hmbird/` sysfs 已实例化（`soft_freq_min`、`soft_freq_cur`、
  `soft_freq_max` 等可读）；如果 governor=hmbird 但这目录不存在，说明 governor
  没有真正 start。
- 负载下 `scaling_cur_freq` 明显高于空载（具体 MHz 随场景/温度变化，不做固定值
  断言）；停止负载后回落。
- `soft_freq_min` 若是场景配置值，应能被 manager 写入（run.sh 已 chmod 0666 +
  sepolicy.rule 放开 cpufreq sysfs）。
- 频率恒低 + governor=hmbird：不是“hmbird 生效”，是 BPF 的 perf 请求没到
  `hmbirdgov_update_freq()`；按第 9 节 F 行排查。

## 8. 阶段 G：稳定性与退出（回滚必须干净）

```bash
# 先 attach 600（或 attach 60 但在租约内完成），attach 返回后再观测：
adb shell 'su -c "sh /data/adb/modules/hmbird_feeder/feeder.sh watch 600"'
# 10 分钟 boot_id/uptime 不重置、dmesg 无 BUG/panic、频率有响应 → 本轮稳定

adb shell 'su -c "sh /data/adb/modules/hmbird_feeder/feeder.sh exit"'
# 停后台心跳、发 type=2，退出场景并恢复 attach 前的 governor（通常 walt）
```

`exit` 输出会按包内口径打印 `bpf_status` / `detach_ret` / `scene.attached` /
`attach_ret` / `scx_enabled` / `governor0/6` / 心跳计数，并给出 `[PASS] exit 回退干净`
或 `[FAIL] exit 未通过干净回退判据`。**如果 exit 前场景已经自动 detach（例如心跳租约
到期或看门狗没续上），`exit` 会说明“exit 前场景已不在 attach”并判 FAIL，不会把
5 s 自动 detach 当成 exit 的成功。**

`exit`（detach）是本轮 D 双插修复的关键回归点，逐项看：

| # | 判据 | 命令/看哪 | 期望 |
|---|---|---|---|
| G0 | 是 exit 触发的退出 | `exit` 输出的 `exit 前` 行 / `scene.attached` | exit 前仍在 attach；否则 FAIL（是自动 detach） |
| G1 | 场景退出（包内口径） | `sh .../feeder.sh status` 或 `cat /proc/oplus_hmbird/scene_stat`；`getprop persist.sys.oplus.hmbird.bpf.scene.attached` | `hmbird_II` 行 `bpf_status=4 (detach)`、`detach_ret=1`、`scene.attached=none`；`attach_ret` 是最后一次 attach 返回值，成功后保持 `1`（不是 0） |
| G2 | sched_ext 退出 | `cat /proc/sys/hmbird_II/scx_enabled` | `0` |
| G3 | governor 恢复 | `cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor`（及 policy6） | 回到 attach 前的 `walt`（或本机原值） |
| G4 | 没崩 | `boot_id`/`uptime` 连续；`dmesg \| grep -iE "list_add double add\|BUG:\|panic"` | 空；不重启 |
| G5 | 二次 attach | 再执行一次 `feeder.sh attach 60`，等 `[PASS]` 后重复 E1/E2/E8，再 `exit` | 仍 `attach_ret=1`、`scx_enabled=1`、心跳续期、`detach_ret=1`，且不再出现 `list_add` |

如果 G4/G5 出现 `list_add double add`，说明这次修复没盖住该路径：按第 9 节
“attach 后 panic/重启”留 `new/prev/next` 三地址与栈，不要连续重试。

attach 后 panic/重启：

```bash
adb shell 'su -c "sh /data/adb/modules/hmbird_feeder/feeder.sh collect"'
adb pull /sdcard/Download/hmbird-verify-<时间> ./hmbird-verify
```

主判据用 `/data/persist_log/backup/SYSTEM_LAST_KMSG.txt`（每次重启会覆盖）；
`/sys/fs/pstore/console-ramoops-0` 在本机是损坏副本，只能看“有没有新记录”；
`persist...panic.count` 对这条路径不自增，不能当判据。先留证再回退，不要连续
重试 attach。

## 9. 失败映射表（看到什么 → 哪一环没通）

| 现象 | 断在哪一环 | 下一刀 |
|---|---|---|
| 60–90 s 无 adb、屏幕卡第一屏 | 内核/D 首屏或 dtbo | 恢复 boot/init_boot；确认刷的是 D 不是 E；不要装用户态 |
| 能开机但 `config_type != HMBIRD_EXT` | dtbo | 重刷本包 `dtbo_hmbird_ext.img`；确认 AVB 已关 |
| 无 `/proc/sys/hmbird_II` | 内置 hmbird_II / DT 开关 | 查 B1、`hmbird_prepare_and_check` kallsyms、AK3 是否 `CONFIG_OPLUS_BSP_SCHED_EXT=y` |
| `sched_walt` 不在 / `Used by=0` | 不是 D（被 hollow 或 in-tree 接管） | 查 AK3 的 `hmbird_builtin.txt`；重刷 D AK3 |
| 有 `/proc/sys/walt` 但无 hmbird governor | 内核 governor 未注册 | 查 `scaling_available_governors`；这是 AK3 问题，不是用户态 |
| manager 进程不在 | 用户态模块 / KSU / initrc / 属性 | 查 `/data/adb/modules/hmbird_userspace`、run.log、`sys.oplus.hmbird.manager.enable`、KSU 是否启用 |
| `manager_register=none` 但进程在 | manager 注册/BPF 加载失败 | 看 run.log 最后一次 start 的 libbpf 错误 |
| run.log：`cgroup_init` / `-95` | 内核 BTF 代际 | 刷本包 D AK3；不是 SELinux |
| run.log：`not found in kernel or module BTFs` | kfunc/BTF 没暴露 | 确认内置 hmbird_II 与 17.0 kfunc 都在 kallsyms |
| run.log：`unbounded memory access` / `-13` / `-22` | 6.6 verifier 与 v2/17 BPF 的差异 | 换带对应 verifier 修复的 AK3；不是 manager 配置 |
| `scene_stat` load_ret=1、attach_ret=0，feeder `found=false` | manager 没注册或不是 17.0 插件 | 先解决 D1/D2；检查 stub 与 `libhmbirdm.so` 路径 |
| feeder `STATUS != 0` / `TRANSACT_EX` | binder 事务/接口 token/版本不匹配 | 确认服务名带 `/default`、用的是本包 17.0 manager；看 logcat |
| `attach_ret=1` 但 `scx_enabled=0` | hmbird_II BPF init / struct_ops 没启用 | 看 dmesg/logcat 的 `sched_ext`、`hmbird_II`、`scx_enabled` 错误 |
| `scx_enabled=1` 但 governor 不是 hmbird | setGovernor 权限/SELinux/无有效 policy | `logcat -b all -d \| grep -E "HmbirdBpf Gov\|Permission denied"`；确认模块 sepolicy.rule 与 run.sh 权限已装 |
| governor=hmbird 但频率恒低 | BPF 没把 perf 请求送到 hmbird governor | 查 attach/scene load、`hb_bpf_cpuperf_set` 路径；不要手改 governor |
| attach 后约 5 s 自动 detach，`status` 的 `count_ok` 不涨 / `last_status=status=-8 svc=-10` | 客户端场景心跳（type=9）没续上 manager 的 5 s 看门狗：`isHmbirdActive` 判 false（`policy0/hmbird` 或 `scx_enabled=1` 不成立）、后台 HmHeartbeat 没起，或旧内核在 `scx_enabled=1` 窗口内饿死普通任务（含 HmHeartbeat） | 看 attach 的 6 s 观察窗输出、`status` 的客户端心跳与 `kernel_hb`、`heartbeat.log`；先解决 E1–E3；若同时 E9 不通过（logcat 空档/普通 shell 卡住/2.5 s TIMEOUT），确认刷的是本包带 ext balance/idle-kick 修复的 AK3 与先起心跳的 0.3-r1 feeder；不要误判成内核回滚 |
| attach 后约 5 s 自动 detach，但 `count_ok` 持续增长、`last_ok` ≤2 s | 心跳已送到，manager 仍退出场景 | 看 `manager_info` attach/detach 时间与 `getprop persist.sys.oplus.hmbird.bpf.scene.attached`，确认没有别的 binder 发 type=2/10 或场景切换；`collect` 后用 dmesg/manager_info 定位，不要误判成内核回滚 |
| 约 2.5 s 出现 `[hmbird_dfx]: heartbeat - ... TIMEOUT` 且 `manager_hb_stat` 的 `feed_count=0`、`timeout_count` 增长 | 内核心跳 `manager_hb` 超时（manager 的 `HeartbeatFeeder` 线程没喂 `/proc/oplus_hmbird/manager_hb_feed`），通常是 `scx_enabled=1` 窗口内普通任务被饿死（ext balance/idle-kick 派发路径缺失） | 与客户端 5 s 场景心跳是两条线；先确认 AK3 是 CI run `{{CI_RUN}}`（commit `{{CI_COMMIT}}`）并核对 E9；不是本包内核时换刷本包 AK3，不要拿它替代 `count_ok` 判读 |
| `exit` 报“exit 前场景已不在 attach” | 心跳租约到期或 5 s 看门狗已经自动 detach，不是 exit 触发 | 这次不能算干净 exit；重新 `attach 60/600` 并在租约内 `exit`，或调整租约时长 |
| attach 后 panic/重启（`list_add double add`） | sched_ext 回滚 × fair `cfs_tasks` | 本包已修 fair 的厂商 next-task 替换与 MRU `list_move`；仍出现就取 `SYSTEM_LAST_KMSG` 的 `new/prev/next` 和 `enqueue_task_fair+offset`，对照仓库 `patch/sched_ext/ROLLBACK_DOUBLE_ADD.md` 第 6 节；不要连续重试 |
| 相机 burst 没 attach | 相机 HAL 没上报 scene 90 | 看 `persist.sys.oplus.hmbird.bpf.scene.attached`、manager log；这是相机侧映射，不是本包失败 |

## 10. 相机与游戏：为什么最短路径是 feeder

### 相机

- 系统 XML 里只有 `burstcapture`(90) 是 `hmbird state=true`；`video_4k60`(50)
  是 `state=false`，录像再久也不会 attach。
- 本 ROM 未观测到相机 HAL 上报 `sceneId=burstcapture`；拍照十分钟没有意义。
- 判据（开相机并触发一次拍照/连拍后立刻看）：

  ```bash
  adb shell 'su -c "cat /proc/oplus_hmbird/scene_stat; \
    getprop persist.sys.oplus.hmbird.bpf.scene.attached; \
    cat /proc/sys/hmbird_Camera/camera_sub_scene"'
  ```

  期望：`CameraScene` 行 `load_ret=1`，触发成功时 `attach_ret=1`；
  `scene.attached` 出现 `CameraScene`；`/proc/sys/hmbird_Camera/*` 有写入。
  若一直 `none`/`attach_ret=0`，不是本包漏装，是相机侧没发事件。

### 游戏

- 系统 `sys_hummingbird_scene_config.xml` 没有游戏场景；
  `sys_game_manager_config.json` 也没有 hmbird 字段；
- framework 的 `HmbirdSceneRecogManager` 只发 0/3/4/5/6/9/12，**从不发 type=1**；
- gameopt-service 的 hmbird 控制面依赖本机不存在的 `/proc/hmbird_sched/*`；
- 所以 feeder 直接发 `notifyInfoSync(type=1, hmbird_game)` 是唯一可控、不改系统
  分区的入口。`HmOsense` 只用于复现 osense 事件（可选），不是 attach 的必要步骤。

## 11. 一键只读体检（辅助，不替代上面逐项）

```bash
adb shell 'su -c "sh -s"' < verify_hmbird.sh
```

脚本只做读取；空闲时它会因为 `scx_enabled=0`/governor 不是 hmbird 给出
“未确认生效”的结论，这是正常的——它把“已挂载、未触发”和“部署失败”分开写。
attach 成功后再跑一次，四项（governor、manager、scx、load）都过才是全绿。

## 12. 结果记录模板

```text
包：{{KIT_NAME}}（AK3 {{AK3_SHA256}}，dtbo {{DTBO_SHA256}}）
设备/ROM：
阶段 A：boot_id=            uptime=            首屏=过/不过
阶段 B：sched_walt Used by=   /proc/sys/walt=      sched_ravg_window_hmbird=  sched_ravg_window_nr_ticks=
阶段 C：hmbird_II 项数=       scx_enabled=         manager_register=
阶段 D：manager_pid=          load_ret=            run.log 错误=
阶段 E：TRANSACT/STATUS=      attach_ret=          scx_enabled=        governor0=     客户端心跳 count_ok/last_ok=     普通 shell/logcat 连续=   manager_hb feed_count/TIMEOUT=   60 s 不自动 detach=
阶段 F：空载 freq0/freq6=     负载 freq0/freq6=      soft_freq_cur=
阶段 G：10 min boot_id 变化=   dmesg BUG/panic=   exit 前 attached=   exit 后 bpf_status=/detach_ret=/scene.attached=  scx_enabled=  governor=   二次 attach=     结论=通过/失败
失败映射行：第 9 节第 ___ 行；证据文件：
```
