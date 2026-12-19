# tools/hmbird：风驰运行期判定与用户态模块

## verify_hmbird.sh

只读体检脚本，用来回答“hmbird 现在有没有真正生效”。它只执行 `getprop`、
`cat`、`ls`、`grep`、`dmesg`、`ps`，不写 sysctl、不加载模块、不启动/停止服务、
不重启。

不需要先 push 到手机，直接通过 stdin 以 root 执行：

```bash
adb shell su -c 'sh -s' < tools/hmbird/verify_hmbird.sh
```

也可以在手机上的 root shell 里执行（先 `adb push` 到 `/data/local/tmp` 再由
用户自己决定，本工具不替用户推送）。

输出按链路分组：内核 → DTBO → 内置 hmbird_II → game_opt（两个 tracepoint、
`/sys/module/oplus_bsp_game_opt`、`/proc/game_opt` 与
`cpu_max_freq`/`cpu_min_freq`）→ 内核代际 → 调速器 → 用户态调度器 →
sched_ext/场景 → 结论。每项 `[PASS]/[FAIL]/[WARN]`，退出码 0 表示内核侧与用户态
调度器都在位，1 表示至少一环缺失。17.0 模块还会检查 4 个新节点、7 个新 kfunc
与 stub 的 `/data/adb/hm` 路径；governor 不是 hmbird 时
`policyN/hmbird/soft_freq_min_ua` 未实例化，只报 WARN 不判失败。脚本内所有会
读 stdin 的子命令（如 `content query`）都显式 `< /dev/null`，避免通过
`adb shell su -c 'sh -s'` 喂脚本时吃掉剩余脚本。

“内核代际”读 run.log 里最后一次 `start hmbird manager` 之后的内容：出现
`Cannot find member cgroup_init in kernel BTF` / `-95` 就说明设备跑的还是修
cgroup_init 之前的旧 AK3；`not found in kernel or module BTFs` 则说明还是旧 =m
内核。`uname -r` 在不同构建之间不变，不能拿它判断是否刷了新的 AK3。

判定依据和真机实测记录见 `patch/sched_ext/RUNTIME.md`。

2026-12-19 起 `verify_hmbird.sh` 还只读检查 `/proc/game_opt/es4g/es4ga_ctrl`
（game_opt OGKI init 过门）、`/proc/kallsyms` 的旧 hmbird ABI 兼容桥符号、
`/proc/sys/hmbird_II/heavy_boost` 的 type bit2/bit4，以及
`scaling_available_governors` 不出现旧 `scx`（防止 game_opt 的 cpufreq_scx
governor 与 hmbird_II 冲突）。`check_kcfi.py` 是 CI 用的 vmlinux KCFI 校验
（`hmbird_II_legacy_*.scx_enable/boost_*` 的 4 字节 type hash）。

### governor 权限（2026-12-12）

真机上 manager 的 `setGovernor` 在 `policy0/scaling_governor` 报
`Permission denied`（manager 以 `u:r:ksu:s0` root 运行）。模块模板现在带两处
修复：

- `run.sh` 启动 manager 前把 `policy*/scaling_governor` `chmod 0666`；
- 模块根目录 `sepolicy.rule`：
  `allow ksu sysfs_devices_system_cpu:file { open read write getattr setattr };`
  （只放开 cpufreq sysfs，不放宽整个 sysfs；这类访问在 Android 策略里常是
  `dontaudit`，所以 logcat 里看不到 avc）。

`sepolicy.rule` 由 KernelSU/BakaSU 在 post-fs-data 阶段合并，manager 在
`sys.boot_completed=1` 才启动，时序上够。若仍 `Permission denied`，先确认
设备上装的是新版 `hmbird_userspace` 模块并重启，不要手改 sysfs 权限。

## build_userspace_module.py

把一加 15 固件里的 hmbird 用户态插件打成 KernelSU 模块。支持两代：

| 版本 | 需要的文件 | 模块里的插件 | 选择方式 |
|---|---|---|---|
| 16.0 | `system_ext/bin/oplusHmbirdBpfManager`、`libhmbird_v1.so`、`libhmbird_v2.so` | `lib/libhmbird_v1.so` + `lib/libhmbird_v2.so` | `persist.sys.oplus.hmbird.force_version_num` |
| 17.0 | 17.0 的 `system_ext/bin/oplusHmbirdBpfManager`（14KB stub）、`vendor.oplus.hmbird.apex/lib64/libhmbirdm.so` | `lib/libhmbirdm.so` | 无版本切换，固定 APEX 插件 |

取文件（需要 payload 解包工具 + erofs-utils）：

```bash
unzip -p /path/PLK110_16.0.10.502.zip payload.bin > payload.bin
payload-dumper-go -p system_ext -o ota payload.bin       # 或任意 payload dumper
fsck.erofs --extract=ota/se ota/system_ext.img
```

16.0：

```bash
python3 tools/hmbird/build_userspace_module.py \
  --manager ota/se/bin/oplusHmbirdBpfManager \
  --lib-v1  ota/se/lib64/libhmbird_v1.so \
  --lib-v2  ota/se/lib64/libhmbird_v2.so \
  --out     out/hmbird-userspace-16
```

17.0：

```bash
python3 tools/hmbird/build_userspace_module.py \
  --manager17    ota17/se/bin/oplusHmbirdBpfManager \
  --lib-hmbirdm  ota17/apex_hm/libhmbirdm.so \
  --out          out/hmbird-userspace-17
```

### 17.0 的路径问题

17.0 stub 里写死两条路径：

```text
/apex/vendor.oplus.hmbird/lib64/libhmbirdm.so
/system_ext/lib64/libhmbirdm.so
```

realme 两个都没有，且 `/system_ext` 是只读 EROFS，模块无法往里面放
`libhmbirdm.so`。打包器把第二条字符串**等长**改成
`/data/adb/hm/libhmbirdm.so`（只改 .rodata 字符串，不动代码/依赖），
`post-fs-data.sh`/`run.sh` 启动前把插件复制到该路径。APEX 路径保持原样，
设备上不存在时会自动回退。

模块做的事：

- 16.0：`bin/oplusHmbirdBpfManager` + `lib/libhmbird_v1.so` + `lib/libhmbird_v2.so`；
  17.0：`bin/oplusHmbirdBpfManager`（路径已改）+ `lib/libhmbirdm.so`；
- `initrc/hmbird_userspace.rc` 在 `sys.boot_completed=1` 起一个
  `seclabel u:r:ksu:s0` 的 `oneshot` 服务（realme 策略没有
  `oplusHmbirdBpfManager` 域，不能直接 start 原厂服务），并声明原厂同款
  `HmbirdBpfManager` socket；`oneshot` 保证 manager 失败时只退出一次，
  不会被 init 每 5s 拉起刷日志；
- 16.0 `run.sh` 用 `LD_LIBRARY_PATH` 指向模块 lib 目录后 exec manager；
  17.0 `run.sh` 先把 `libhmbirdm.so` 复制到 `/data/adb/hm/`，再 exec 改过路径的 stub；
- 16.0 `post-fs-data.sh` 钉 `persist.sys.oplus.hmbird.force_version(_num)`；
  17.0 `post-fs-data.sh` 钉 `sys.oplus.hmbird.manager.enable=1` 与
  `sys.oplus.hmbird.manager.start.time.count=1`（17.0 manager 启动 4 次后会
  自锁到重启）；`run.sh` 在 run.log >4MB 时滚到 `run.log.1`；
- `customize.sh` 检查 dtbo `HMBIRD_EXT`、`ext_sched_class`、
  `bpf_iter_bits_new`/`bpf_cpumask_weight`、两个 game_opt tracepoint
  （`__tracepoint_android_vh_scx_select_cpu_dfl`/
  `__tracepoint_android_vh_check_preempt_curr_scx`），以及对应版本的
  `hb_bpf_*`；17.0 还检查 `uclamp_ctrl`/`camera_sub_scene`/`kswapd0_boost`/
  `params_backup` 四个新节点。
- `post-fs-data.sh` 和 `run.sh` 绕过 modprobe，显式 insmod 原厂
  `/vendor_dlkm/lib/modules/oplus_bsp_game_opt.ko`（兼容
  `/vendor/lib/modules/...`），恢复 `/proc/game_opt` 与
  `cpu_max_freq`/`cpu_min_freq`；不加载与内置 hmbird_II 冲突的厂商
  `oplus_bsp_sched_ext.ko`。`post-fs-data.sh` 写
  `/data/adb/modules/hmbird_userspace/game_opt.log`，`initrc` 服务增加
  `SYS_MODULE` 能力供 `run.sh` 重试。
- `sepolicy.rule` 保留 3240e2d 的修复：KernelSU 无冒号语法
  `allow ksu sysfs_devices_system_cpu dir/file ...`，以及
  `allow hal_gameopt_oplus_aidl default_android_service service_manager find;`、
  `allow hal_gameopt_oplus_aidl ksu binder { call transfer };`、
  `allow ksu hal_gameopt_oplus_aidl binder { call transfer };`。

### 17.0 multimedia BPF 的 6.6 verifier 补丁

17.0 的 `initializeSceneHandlers()` 要求三个 handler 全部 initialize 成功，
multimedia 的 `multimedia_tick` 在 6.6 上会报 `R3 unbounded memory access`
（-13），manager 因此退出。原因是 clang 把 `min(index, 999)` 编成“先 spill
无界 r1 → 分支 → 再 spill 999”，6.6 verifier 把第一个栈槽记成 STACK_MISC。
打包器会把 libhmbirdm.so 内嵌 BPF 的 4 处同款 clamp 改成“分支之后再 spill”
（指令数/语义/BTF.ext 行号不变），匹配不到就拒绝打包。**换 OTA 的
libhmbirdm.so 必须重新核对这 4 个 32B 序列**，不能用旧补丁硬套。

**回退**：16.0 与 17.0 用同一个模块 id `hmbird_userspace`，在 KernelSU 管理器里
直接安装另一个版本的 zip 覆盖即可；卸载模块会停服务并清 `/data/adb/hm/libhmbirdm.so`。
两个 zip 建议都留在 kit 目录里。**未在真机验证**：17.0 manager 在
`u:r:ksu:s0` 下能否加载 BPF、仓库补的 7 个 kfunc/6 个 tracepoint 是否足够，
都要刷入后看 `/data/adb/modules/hmbird_userspace/run.log` 与 `dmesg`。

## feeder：手动让 hmbird 进入场景并续住心跳

本 ROM 的 framework 从不向 manager 发 `type=1`（`HMBIRD_II_ENTER`），系统场景表
里也没有游戏场景；相机只有 `burstcapture`(90) 是 `hmbird state=true`，且本 ROM
未观测到相机 HAL 上报该 sceneId。所以验收不能靠“开游戏/拍照十分钟”，要用
feeder 直接发 binder 事务。

源码在 `tools/hmbird/feeder/`（`HmClient.java`/`HmHeartbeat.java`/`HmOsense.java`/
`scene_game.xml`/`feeder.sh`），打包成 KernelSU 模块：

```bash
python3 tools/hmbird/build_feeder_module.py \
  --javac javac \
  --d8 "$ANDROID_HOME/build-tools/36.0.0/d8" \
  --android-jar "$ANDROID_HOME/platforms/android-36/android.jar" \
  --out tmp/feeder
```

模块 id 是 `hmbird_feeder`，**不注册 post-fs-data/service**，不会开机自动 attach。
安装后在 root shell 里：

```bash
su -c 'sh /data/adb/modules/hmbird_feeder/feeder.sh status'
su -c 'sh /data/adb/modules/hmbird_feeder/feeder.sh attach 60'
su -c 'sh /data/adb/modules/hmbird_feeder/feeder.sh load 3'
su -c 'sh /data/adb/modules/hmbird_feeder/feeder.sh exit'
su -c 'sh /data/adb/modules/hmbird_feeder/feeder.sh collect'
```

- `feed` = 只发一次 `notifyInfoSync(code=3, type=1, scene_game.xml)`；不续心跳，
  约 5 s 后 manager 会自动 detach（仅用于诊断/单次事务测试）。
- `attach [秒]` = 先拉起后台 `HmHeartbeat`（`setsid`/`nohup` 脱离 shell），
  每 1 s 发 `notifyInfoSync(type=9 HMBIRD_SCENE_HEARTBEAT, "")`，再发一次
  `type=1`；租约默认 60 s（至少 10 s）。先起心跳是为了避免 `HmClient` 的
  `type=1` 返回时序把心跳拖到 5 s 看门狗之后。`attach` 在后台观察 6 s（覆盖 manager 的 5 s 场景
  看门狗）；只有持续 `attach_ret=1`、`scx_enabled=1`、`governor=hmbird`、
  `bpf_status` 未回 `4 (detach)` 且客户端心跳成功才打印 `[PASS]` 返回，否则
  `[FAIL]` 返回非 0。`persist.sys.oplus.hmbird.bpf.scene.attached` 是框架属性，
  feeder 直连 binder 时可能一直 `none`，不单独作为 attach 判据。
- `status` = 除原有节点外，按包内口径打印 `bpf_status` / `attach_ret` /
  `detach_ret` / `scene.attached`，以及客户端心跳 `count_ok`、距上次成功心跳
  `last_ok`、`last_status`、后台 pid/租约剩余，并打印 `kernel_hb`
  （`manager_hb_stat` 的 `feed_count`/`timeout_count`/`timeout_sec`）。
- `exit` = 先停后台心跳，再发 `type=2`，按 `bpf_status=4 (detach)`、
  `detach_ret=1`、`scene.attached=none`、`scx_enabled=0`、governor 恢复判干净
  回退；**如果 exit 前场景已被 5 s 看门狗自动 detach，会明确判 FAIL**，不把自动
  detach 当成功。`attach 60` 租约到期后心跳自动停发，manager 约 5 s 后自动
  detach，所以要在租约内 `exit`（长观察用 `attach 600`）。
- `collect` 把 status/dmesg/logcat/run.log/心跳状态与日志/LAST_KMSG 收到
  `/sdcard/Download/hmbird-verify-*`；
- `osense` 只用于复现 framework 的 osense 事件，不是 attach 的必要步骤。

### 为什么需要客户端心跳（17.0 libhmbirdm 反汇编结论）

`attach` 后约 5.01 s 自动 detach 是**用户态 manager 的场景看门狗**，不是内核
回滚：`HmbirdSceneProcessor::processSceneEnter` 打印
`hmbirdClientHeartBeatStart: start watchdog`，向 `HmbirdMsgServer` 排一条 5 s 后
的 id=10 消息；`processNotifyInfo` 的 **type=9 `HMBIRD_SCENE_HEARTBEAT`** 分支
（`hmbirdClientHeartBeatFeeder: kick watchdog`）先检查 `UTILS::isHmbirdActive(5,2)`
（`policy0/hmbird` 存在且 `/proc/sys/hmbird_II/scx_enabled=1`），再 `removeMsg` +
重排 5 s 的 id=10。不续期时 id=10 走 `HMBIRD_SCENE_HEARTBEAT_TIMEOUT` →
`hmbirdExceptionExitWithLock(0)` → `processSceneExit`。

`setCallback` 只是注册 `IHmbirdCallback`，不负责续期；`HeartbeatFeeder` 线程是
另一条线：它向 `/proc/oplus_hmbird/manager_hb_feed` 写 `feed`，对应内核心跳
`manager_hb_stat` 的 `feed_count`/`timeout_count`（`timeout_sec` 约 2.5 s）。
仍 5 s detach 时先看 `status` 的客户端心跳 `count_ok`/`last_ok`/`last_status`：
`count_ok` 不涨或 `last_status` 非 0（常见 `status=-8 svc=-10`）是续期失败；
`count_ok` 正常但 2.5 s 左右 `[hmbird_dfx]: heartbeat - ... TIMEOUT` 且
`feed_count=0` 才是内核心跳线。详见验收包 `VERIFY.md`。

事务号/接口 token 来自 17.0 `libhmbirdm.so` 的 `notifyInfoSync`
（`code=3`，先 `writeInterfaceToken` 再 `int32 type` + `string16 xml`），
2026-12-11 已在真机上验证过 `HMBIRD_II_ENTER`/`attach: 1` 的路径。
attach 可能触发 WALT × sched_ext 的崩溃；先按验收包的 `VERIFY.md` 留证，
不要连续重试。

## 测试

```bash
python3 -m unittest discover -s tools/hmbird -p 'test_*.py'
sh -n tools/hmbird/verify_hmbird.sh
sh -n tools/hmbird/feeder/feeder.sh
```
