# 归档说明：RMX5010 hmbird D 验收包

包名：`{{KIT_NAME}}`　生成：{{BUILT_AT}}

本文回答“这个包到底是什么、每个文件从哪来、怎么自证、哪些东西故意没做”。
刷写步骤看 `FLASH.md`；上机判据看 `VERIFY.md`。

## 1. 包身份：为什么这是 D

D = in-tree WALT 代码编进 vmlinux，但**不导出同名符号、不注册 initcall**；
厂商 `sched-walt.ko` **原样 stock、不空心化**；`hmbird_II` 内置；用户态用
一加 15 17.0 manager + `libhmbirdm.so`。

AK3 内的 `hmbird_builtin.txt` 是本包的身份标记，CI 在链接后断言通过才写入：

```text
hmbird_builtin=CONFIG_OPLUS_BSP_SCHED_EXT=y
walt_init_mode=no-exports
walt_init_only=n
walt_compile_only=y
walt_no_exports=y
walt_crc_align=n
walt_vendor_ko=stock
walt_cycle_counter=enabled
walt_seg_disable=none
panic_capture=n
```

本包的构建器会逐项比对；任何一项是 `full` / `init-only` / `skip-cycle-wait` /
`compile-only` / `segmented` / `no-exports-hollow`（E）/ `crc-align`（F），或者
`walt_vendor_ko=hollow`，都会拒绝组包。

### 内核来源（已核对到 CI 日志）

| 项 | 值 |
|---|---|
| AK3 文件 | `{{AK3}}` |
| AK3 sha256 | `{{AK3_SHA256}}` |
| CI run | [{{CI_RUN}}](https://github.com/LMQ00/build_realme_rmx5010/actions/runs/{{CI_RUN}}) |
| 分支 / commit | `{{CI_BRANCH}}` / `{{CI_COMMIT}}` |
| 自证步骤 | `🧪 Check sched_ext symbols`：变体 D/E 的 WALT 导出断言（默认 29 个同名 + GEAS 条件符号不在 `__ksymtab`、代码仍在 vmlinux）+ fair `cfs_tasks` 双插闸门（wrapper 判据 + done 的 `on_rq` 守卫）+ scx 普通任务派发闸门（`put_prev_task_balance()` 必须把低于 ext 的 prev 钳到 `&ext_sched_class` 起点并在 `scx_switched_all()` 时跳过 fair；idle kick 闸门要求 `scx_kick_cpu_if_idle` 调 `scx_bpf_kick_cpu(cpu, SCX_KICK_IDLE)`、`hb_bpf_kick_cpu_if_idle` 必须调它）+ 17.0 节点/符号断言（`hmbird_II_sysctl.c` 的 7 个新直接节点、`hmbird_feature_ctl_params` 嵌套目录、新 kfunc 符号与 LPM hook tracepoint/WALT 消费点） |
| 厂商 WALT | `walt_vendor_ko=stock`（D 专用断言；E 才会是 hollow） |

该 run 的 artifact 解开后，`anykernel.sh`、`hmbird_builtin.txt`、
`tools/ak3-core.sh`、`TG频道@qdykernel.7z` 与本包 AK3 内对应文件的 sha256
逐字节一致；AK3 外层 zip 是下载目录重打包产物，所以外层 zip 哈希不等于
artifact 目录的打包哈希，但内核负载相同。

**本包内核来自最终整合 CI run `{{CI_RUN}}`（commit `{{CI_COMMIT}}`）**：在 D+
回滚修复（`9a74842`）基础上，继续整合 scx 普通任务派发修复（6.6
`put_prev_task_balance()` balance 范围漏 ext，保留 idle-kick `de86450`）与
hmbird_II 17.0 sysctl 节点补件（分支 `sl-hmbird-ii-17-nodes-f0fda4f0ff7e` /
commit `5a83247`）：

- 回滚修复：`kernel/sched/fair.c` 在 `scx_enabled()` 时跳过厂商 next-task
  替换钩子，fair 的 MRU `list_move` 只在 `se->on_rq` 时做，避免 attach 后
  detach 的 `list_add double add`；
- scx 普通任务派发修复：真机复测确认 `hb_bpf_kick_cpu_if_idle()` 只在
  `hmbird_II_enqueue` 的 top-app boost 路径调用（`topapp_boost` 默认 0，普通
  任务不经过它），真正根因是 6.6 `put_prev_task_balance()` 在 prev 为 idle 时
  balance 循环为空、`balance_scx()` 不被调用，且 `scx_switched_all()` 后未跳过
  fair 会被 `balance_fair()` 截断；修复为把低于 ext 的 prev 钳到
  `&ext_sched_class` 起点并在 balance 循环跳过 fair，同时保留
  `scx_kick_cpu_if_idle()` → `scx_bpf_kick_cpu(cpu, SCX_KICK_IDLE)` 的
  idle-kick 实现。解决 `scx_enabled=1` 窗口内普通 `SCHED_OTHER` 任务卡在
  远端 per-cluster DSQ 不运行（logcat/adb shell/feeder 心跳/manager
  `HeartbeatFeeder` 停跑，只有 `SCHED_FIFO 89` 线程触发 5 s 场景看门狗）；
- 17.0 节点补件：`/proc/sys/hmbird_II` 从 22 个直接节点补到 29 个直接节点
  + 1 个嵌套节点 `hmbird_feature_ctl_params/preempt_protect_threshold`，含
  `topapp_boost`、`lpm_disallow_window`、`prefer_pri`/`prefer_preempt2pri`/
  `prefer_cpu2pri`、`boost_uclamp`、`taskset_affinity`，并补 WALT
  `sched_lpm_disallowed_time()` 的 `android_vh_scx_sched_lpm_disallowed_time`
  hook 与 `hb_bpf_get_allow_mask`/`hb_bpf_get_hmbird_feature_param` 真实实现。

两条源码分支在同一棵树上解决冲突后重新起 CI（本 run）：`hmbird_kfunc.c`
保留 idle-kick 同时并入 17.0 kfunc/allow_mask/topapp/LPM 实现，
`walt/sched_avg.c` 保留 D 的 `WALT_EXPORT_SYMBOL_GPL` 同时加入 LPM hook，
工作流同时保留回滚、ext balance/idle-kick、节点/LPM 三类静态闸门，`SHA256SUMS` 重新生成。
除这些改动外，内核仍是 D 基线（`walt_init_mode=no-exports`、厂商
`sched-walt.ko` 原样 stock）；AK3 的 `hmbird_builtin.txt` 与上表逐项一致。
根因、反汇编对位（回滚：`enqueue_task_fair+0x380` →
`account_entity_enqueue()` fair.c:3688；普通任务派发：6.6 core balance 范围 +
`hmbird_II_enqueue` 的 `hb_bpf_kick_cpu_if_idle` 调用点在 top-app boost 路径；
节点补件见 `RUNTIME.md` 5.11）与残留风险分别见
仓库 `patch/sched_ext/ROLLBACK_DOUBLE_ADD.md`、
`patch/sched_ext/SCX_DISPATCH_STARVE.md`、`patch/sched_ext/RUNTIME.md`。
本任务取该 run 的 AK3 artifact 重打外层 zip。

### dtbo 来源

| 项 | 值 |
|---|---|
| 文件 | `{{DTBO}}` |
| sha256 | `{{DTBO_SHA256}}` |
| 大小 / DTBO total_size | {{DTBO_BYTES}} / {{DTBO_TOTAL}} |
| 原厂 dtbo sha256 | `{{STOCK_DTBO_SHA256}}` |
| 注入 | entry 1、entry 4：`version_type=HMBIRD_OGKI`、`config_type=HMBIRD_EXT` |
| 工具 / dtc | `tools/dtbo/patch_hmbird_dtbo.py`，dtc 1.7.1 |
| AVB | 保留 `0x703000` 起的 AVB0 尾部；更新 AVBf.original_image_size 与 dtbo hash descriptor 的 image_size/摘要；签名不重签 |

从原厂 dtbo 重新注入得到的文件与 D 基线包内 `dtbo_hmbird_ext.img` 逐字节相同
（`9364ec93…`），不是“另一个 7.35 MB 精确镜像”。设备必须已关闭 AVB 验证。

### 用户态与可选模块

| 项 | 值 |
|---|---|
| 17.0 manager 模块 | `{{USERSPACE}}`，sha256 `{{USERSPACE_SHA256}}` |
| 内容 | `bin/oplusHmbirdBpfManager`（stub，插件路径已等长改为 `/data/adb/hm/libhmbirdm.so`）+ `lib/libhmbirdm.so` + initrc/post-fs-data/run.sh/sepolicy.rule |
| 启动方式 | 模块 initrc 在 `sys.boot_completed=1` 启动；`post-fs-data.sh` 钉 `sys.oplus.hmbird.manager.enable=1` 与 `start.time.count=1` |
| LZ4KDS（可选） | `{{LZ4}}`，sha256 `{{LZ4_SHA256}}`；只影响 zram，不是 hmbird 验收前提 |
| feeder | `{{FEEDER}}`，sha256 `{{FEEDER_SHA256}}`；本仓库 `tools/hmbird/feeder/` 现场 javac+d8 编出的 dex（`HmClient` / `HmHeartbeat` / `HmOsense`）+ 场景 XML + 脚本；`0.3-r1`：`attach` **先**拉起后台 `type=9 HMBIRD_SCENE_HEARTBEAT` 心跳（`HmHeartbeat`）**再**发 `type=1`，续 manager 的 5 s 场景看门狗；`pid_is_heartbeat` 不再用 `tr | grep -q` 读 dying proc cmdline（先查 `/proc/<pid>/stat` 状态并给 cmdline 读取加超时）；**不注册开机脚本** |

### feeder 客户端场景心跳与 attach 顺序修复

D+ 真机复测（`tmp/hmbird-d-scxrollback-verify/`）发现：D+ 回滚修复有效，但每次
`attach` 后 manager 在约 5.01 s 自动 detach，无法持续接管调频。第 3 次 attach
内核心跳 `manager_hb_stat` 已有 `feed_count=3`、dmesg 无 `TIMEOUT`，仍在 5.013 s
detach；说明 5 s 来自**用户态 manager 的场景看门狗**，不是内核回滚。
后续验收（`tmp/hmbird-feeder-heartbeat-verify/SUMMARY.md`）进一步定位到内核侧
根因：`scx_enabled=1` 窗口内普通 `SCHED_OTHER` 任务整段得不到调度（`hb_bpf_kick_cpu_if_idle`
空实现），只有 manager 的 `SCHED_FIFO 89` 线程运行并触发 5 s 看门狗，内核
`manager_hb` 也因 `HeartbeatFeeder` 停跑而 2.5 s 超时；同时旧 feeder
`do_attach` 先同步 `do_feed`（type=1 约 6 s 才返回）再启动 `HmHeartbeat`，
心跳必然晚于看门狗。本包内核已补 idle kick（见上节），feeder 也改成先起心跳
再发 type=1。

17.0 `libhmbirdm.so` 反汇编核对出的协议：

- `HmbirdSceneProcessor::processSceneEnter` 在进入场景后打印
  `hmbirdClientHeartBeatStart: start watchdog`，经 `HmbirdMsgServer::sendMsgDelayed`
  排一条 **5,000,000,000 ns（5 s）后的消息 id=10**；
- `notifyInfoSync(type=9 HMBIRD_SCENE_HEARTBEAT)` 进入 `processNotifyInfo` 分支：
  `hmbirdClientHeartBeatFeeder: kick watchdog` → 先查 `UTILS::isHmbirdActive(5,2)`
  （`policy0/hmbird` 目录存在且 `/proc/sys/hmbird_II/scx_enabled == "1"`），通过后
  `removeMsg` + 重新 `sendMsgDelayed(id=10, 5 s)`；不通过返回服务错误 `-10`
  （`Hmbird has exited, return error`）；
- 5 s 内没有 `type=9` 时，id=10 回调进 `processNotifyInfo` 的
  `HMBIRD_SCENE_HEARTBEAT_TIMEOUT` 分支 → `hmbirdExceptionExitWithLock(0)` →
  `processSceneExit` → manager 自动 detach（`state` 从 1 回 3，scx disabled）；
- `setCallback` 只是注册 `IHmbirdCallback`，不负责续期；`HeartbeatFeeder` 线程是
  **另一条线**：它每周期向 `/proc/oplus_hmbird/manager_hb_feed` 写 `feed`，对应
  内核心跳 `manager_hb_stat` 的 `feed_count` / `timeout_count`（`timeout_sec`
  约 2.5 s），不是 5 s 场景看门狗。

本次修复（`tools/hmbird/feeder/`）：

- 新增 `HmHeartbeat.java`：同一 `app_process` 内每 1 s 发一次
  `notifyInfoSync(code=3, type=9, data="")`，写
  `/data/adb/hmbird_feeder/heartbeat.state`（`count_ok` / `last_ok_epoch` /
  `last_status` / `fail_count` / `lease deadline`）；`HmClient` 支持 `-` 空 payload；
- `feeder.sh attach [秒]`：先后台拉起 `HmHeartbeat`（`setsid/nohup` 脱离 shell）
  并等 pid 就绪，再发 `type=1`；`type=1` 失败会停掉已启动的心跳并返回非 0。
  随后观察 6 s 覆盖 5 s 看门狗窗口，通过才打印 `[PASS]` 并返回；期间掉
  attach 或心跳停了判 `[FAIL]`，不把 5 s 自动 detach 报成成功；
- `feeder.sh status`：打印 `bpf_status` / `attach_ret` / `detach_ret` /
  `scene.attached` 和客户端心跳 `count_ok` / 距上次成功心跳 `last_ok`，以及
  `kernel_hb`（`manager_hb_stat` 的 `feed_count` / `timeout_count`）用于区分两条线；
- `feeder.sh exit`：先停后台心跳再发 type=2，按包内口径核对
  `bpf_status=4 (detach)`、`detach_ret=1`、`scene.attached=none`、`scx_enabled=0`、
  governor 恢复；若 exit 前场景已被 5 s 看门狗自动 detach，明确判 FAIL。

**与上一版 D+ 包的差异**：上一版 `rmx5010-hmbird-kit-d-scxrollback` 使用
CI run `49268580764` / `9a74842` 的 AK3 和 `0.2-r0` feeder。本包换用最终整合
CI run `{{CI_RUN}}` / `{{CI_COMMIT}}` 的 AK3（新增 ext balance 范围修复与 17.0
29+1 节点补件），并重打 `0.3-r1` feeder（先起 type=9 心跳再发 type=1，且
`pid_is_heartbeat` 不再用 `tr | grep -q` 读 dying proc cmdline）；
dtbo（`9364ec93…`）、17.0 userspace（`a3dcd69…`）与 lz4kds（`ba41f9f…`）
逐字节不变，重新自证哈希。本任务整合源码后重新起 CI 出最终内核，并取该 run
的 AK3 artifact 重打外层 zip 与整包。

## 2. 文件清单

{{INVENTORY}}

文档（`FLASH.md` / `ARCHIVE.md` / `VERIFY.md`）的哈希在 `sha256sums.txt` 里；
`sha256sums.txt` 自身不参与自证。上表是组包时的核心文件快照。

## 3. 自证

```bash
cd {{KIT_NAME}}
sha256sum -c sha256sums.txt
```

组包工具在写完 `sha256sums.txt` 后会立即执行同一条命令，失败则不产出包。

独立复核（不依赖本包文档）：

```bash
# D 身份
unzip -p {{AK3}} hmbird_builtin.txt
# 必须包含 walt_init_mode=no-exports 与 walt_vendor_ko=stock

# dtbo 身份
sha256sum {{DTBO}}
# 必须是 {{DTBO_SHA256}}
```

## 4. 本包故意没有做什么

- **没有重建**已交付的 `walt3`、`walt3-init-only`、`walt3-panic`、
  `walt3-init-only-panic`、`walt3-skip-cycle-wait`、`walt3-compile-only`、
  `walt3-segmented` 以及旧的 `out/rmx5010-hmbird-kit-walt3-no-exports`、
  `out/rmx5010-hmbird-kit-d-scxrollback` 目录。旧 D+ 目录只作为输入基线
  （17.0 用户态 / LZ4KDS），本身未改动；本包重新生成了 AK3 外层 zip、新
  feeder、dtbo 和文档。
- **没有**把 E（`_walt-no-exports-hollow`）或 full/init-only 变体放进包；它们
  卡第一屏，不作为验收候选。
- **没有**改 system/vendor/vbmeta/dtbo 签名；`lz4kds` 不在默认安装步骤里，
  只有手动安装才生效。
- **没有**在包里放系统镜像或用户数据备份；恢复原厂 boot/init_boot 需要你自己的
  备份或项目内原厂镜像。
- **没有**让 feeder 开机自动运行：它没有 post-fs-data/service，必须手动执行
  `feeder.sh attach`；后台 `HmHeartbeat` 只在 attach 租约内运行，`exit` 会停掉。
- **没有**在本地裸编内核：最终整合内核由 CI run `{{CI_RUN}}` 构建；本任务只
  整合两条源码分支、解决冲突后起 CI，取该 run 的 AK3 artifact 重打外层 zip，
  并重打 feeder 与更新验收文档。没有刷机/重启/合并分支；dtbo/17.0
  userspace/lz4kds 哈希不变。

## 5. 勘误与已知风险

1. **旧 D 基线包的 FLASH 有一处错误判据**：旧
   `out/rmx5010-hmbird-kit-walt3-no-exports/FLASH.md` 写
   “`/proc/sys/walt/sched_ravg_window` = 20000000”。D 真机实测该节点不存在
   （原厂 stock 也没有），实际可用的是 `sched_ravg_window_hmbird=0` 与
   `sched_ravg_window_nr_ticks=4`。本包的 `FLASH.md`/`VERIFY.md` 已改用后者；旧目录未改动。
2. **D+ 的 5 s 自动 detach：直接触发是用户态看门狗，根因是内核普通任务饥饿**：
   D+ 回滚修复后 attach 会成功启 scx/切 governor，约 5.01 s 后 manager 因
   `type=9` 客户端场景心跳未续期而自动 detach（不是内核 panic/回滚）。真机
   验收进一步确认：`scx_enabled=1` 窗口内普通 `SCHED_OTHER` 任务整段不运行，
   `HmHeartbeat` 与 manager 的 `HeartbeatFeeder` 都跑不到，`hb_bpf_kick_cpu_if_idle`
   空实现是根因；旧 feeder 又先发 type=1 再起心跳，心跳必然晚于看门狗。本包
   内核已补 idle kick，feeder 已改为先起心跳再发 type=1。仍 5 s detach 时按
   `VERIFY.md` 阶段 E（E9 与两条心跳表）核对 AK3/feeder 哈希，不要误判。
3. **17.0 节点补件的边界与残留风险**：29+1 节点与真实 kfunc/LPM hook 已补齐，
   但 `hb_bpf_boost_soft_min_freq` 仍空实现、`qos_min_boost_khz` 只存不用、
   setaffinity 的 `user_affinity_mask` mask_type 1 路径未搬（`taskset_affinity`
   只走 mask_type 2）；`topapp_boost` 默认表为空，需 HAL/gameopt 写入后生效；
   LPM hook 返回 10 ms shallowest c-state 是保守值。idle kick 只唤醒目标 idle
   CPU，若目标 CPU 被 RT 任务长期占用，`SCX_KICK_IDLE` 不抢占 RT，普通任务仍要
   等 RT 让出 CPU；不能用 `chrt -f` 给心跳提权当产品方案。`freq_qos_update_request`
   与 `msm_kgsl` `gen8_gmu_oob_set` 的非致命 WARNING 未处理。真机节点写入与 BPF
   行为仍需按 `VERIFY.md` 阶段 C/E 验收。
4. **E 的死因**：把厂商 `sched-walt.ko` 的 init 清空后，WALT 永不初始化，
   consumer 早期访问零状态，卡第一屏。不是导出冲突、也不是 in-tree 初始化逻辑。
   所以本包保留厂商 KO stock，不空心化。
5. **相机/游戏场景边界**：系统场景表只有相机 `burstcapture`(90) 是
   `hmbird state=true`，4K60(50) 是 false；游戏场景不在表里，framework 也从不发
   `type=1`。feeder 是唯一可控入口；进游戏/拍照十分钟不能替代 feeder。
6. **17.0 manager 的插件/节点依赖**：skeleton 仍受 BTF/kfunc/verifier 影响；
   `run.log` 里出现 `cgroup_init`/`-95`/`not found in kernel or module BTFs`/
   `unbounded memory access` 是内核代际或 verifier 问题，不是本包漏装用户态。

## 6. 归档与回滚

- 整个 `{{KIT_NAME}}` 目录按原样保存；不要单独改名或重压其中一个文件，否则
  `sha256sums.txt` 的相对路径失效。
- 包的“身份”是三件事：AK3 内 `hmbird_builtin.txt`、dtbo sha256、17.0 用户态
  模块哈希。三者任一变了就不是本包。
- 回滚顺序见 `FLASH.md` 第 5 节；最短回退是恢复 boot/init_boot，dtbo 要彻底回原厂
  再刷 `rmx5010-backup-dtbo.img`。
- 取证材料（`SYSTEM_LAST_KMSG.txt`、`dmesg`、`run.log`、`logcat`）不要覆盖；
  feeder 的 `collect` 会写到 `/sdcard/Download/hmbird-verify-<时间>/`，拉回电脑后
  归档。

## 7. 复现命令

```bash
# 1) 编 feeder（本机需要 JDK、Android SDK build-tools 的 d8 与 android.jar）
python3 tools/hmbird/build_feeder_module.py \
  --javac javac \
  --d8 "$ANDROID_HOME/build-tools/36.0.0/d8" \
  --android-jar "$ANDROID_HOME/platforms/android-36/android.jar" \
  --out tmp/feeder

# 2) 组 D 验收包（dtc >= 1.7.1）
python3 tools/flash/build_accept_kit.py \
  --stock-dtbo tmp/gt7p镜像文件/dtbo.img \
  --ak3 <D 基线>/{{AK3}} \
  --hmbird-userspace <17.0 模块>/{{USERSPACE}} \
  --lz4-ksu <LZ4KDS>/{{LZ4}} \
  --feeder-module tmp/feeder/{{FEEDER}} \
  --dtc tmp/walt-verify/dtc-src/dtc \
  --out out/{{KIT_NAME}}
```

组包器会拒绝非 D 标记、非 17.0 用户态、非 `9364ec93…` dtbo、缺 dex/场景 XML 的
feeder；写完 `sha256sums.txt` 后立即 `sha256sum -c` 自证。
