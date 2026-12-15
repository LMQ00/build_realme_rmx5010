# hmbird 接入云控：全局伪装一加15 项目号

日期：2026-12-15
适用范围：RMX5010（真我 GT7 Pro，项目号 24600，ColorOS 17.0.1.200，6.6.118）

## 依据

酷安作者「蓝梦涵星233」的二代风驰内核帖
（`https://www.coolapk.com/feed/74765317`，2026-11-01）给出的方法是：
用户态/HAL 移植一加15 的 BPF manager，并把设备**全局伪装为一加15**
（内核上报的 `oplusboot.prjname=24831`），使 `cosa.apk` 按一加15
下发云控策略。作者同时注明移植机型为 OnePlus 15（24831）、适配机型为
Realme GT7 Pro（24600）。

本仓库现状与该方法对照：

| 前提 | 本仓库现状 |
|---|---|
| 内核侧二代风驰 hmbird_II | 已内置 vmlinux（`patch/sched_ext`） |
| 一加15 17.0 BPF manager | `tools/hmbird/build_userspace_module.py` 的 17.0 模块 |
| 17.0 gameopt 会写的 hmbird_II 节点 | 已补到 29 个（含 topapp_boost/prefer_*/taskset_affinity 等） |
| DTBO 版本门 | 已注入 `HMBIRD_OGKI` + `HMBIRD_EXT` |
| 内核上报项目号 | **缺失**：RMX5010 启动命令行是 `oplusboot.prjname=24600`，`ro.boot.prjname=24600`，云控因此不会按一加15 给它下发游戏 hmbird 配置 |

本机只读抓取的证据：`ro.boot.prjname=24600`、sgame 的
`GameCloudConfig` 只有 `feature_flag/gpa_config/fpsStabilizer/thermal_frame`，
gameopt 未进入 v3 的 `hmbird_game` 分支、没发 `notify hmbird game scene enter`
（见 `tools/hmbird/README.md` 与 `RUNTIME.md` 5.7/5.8 的历史取证）。

## 实现

`patch/sched_ext/oplusboot_prjname_spoof.patch` 修改 `init/main.c`：在
`setup_arch()` / `setup_boot_config()` 之后、`setup_command_line()` 之前，
把 `boot_command_line`（以及不同的 `command_line`）里的
`oplusboot.prjname=<5位数字>` 改写为 `oplusboot.prjname=24831`。

时序是必须的：`setup_command_line()` 会把命令行复制到
`saved_command_line`（`/proc/cmdline`、init 读取生成 `ro.boot.prjname`）和
`static_command_line`（内核参数解析）；之后 `saved_command_line` 位于
`__ro_after_init`。改完之后：

- `/proc/cmdline` 显示 `oplusboot.prjname=24831`；
- Android init 让 `ro.boot.prjname=24831`；
- `oplusboot.ko` 的 `prjname` 模块参数/导出的 `prj_name` 为 24831。

补丁由 `patch/sched_ext/apply_sched_ext.sh` 在 `enable_hmbird_ext=true` 路径
安装（幂等标记：`init/main.c` 中出现 `oplusboot_prjname_spoof`），并计入
`SHA256SUMS`；CI 在 `Check sched_ext symbols` 步骤做源码断言。

## 预期链路

```text
内核 cmdline/prjname=24831
  -> ro.boot.prjname=24831
  -> COSA 按一加15 下发设备/游戏云配置
  -> GameManagerServiceExt.updateCosaConfig()/GameCloudConfigHolder
  -> stock gameopt-service 进入 v3 hmbird_game 分支
  -> IOplusHmbirdService.notifyInfoSync(type=1 hmbird_game XML)
  -> 17.0 manager attach hmbird_II + governor=hmbird
  -> gameopt 周期 type=9 心跳、退出 type=2
```

注意：这是“让云控按一加15 打开 hmbird 游戏场景”的改动，不改变
RMX5010 的 `ro.product.model` / `ro.build.fingerprint` / DT `project-id`；
COSA 是否只看 `ro.boot.prjname` 决定下发，离线无法证明，需真机验证。
云控下发仍是未知 schema/服务端策略；本仓库不发任何云请求。

## 真机验证（只读；先停本地 feeder 守护，避免双重投喂）

```bash
# 0. 本地守护若在跑先停掉，否则 type=1/9/2 会与云控路径叠加
su -c 'sh /data/adb/modules/hmbird_feeder/feeder.sh guard-stop'

# 1. 确认内核伪装生效
adb shell getprop ro.boot.prjname                 # 期望 24831
adb shell 'cat /proc/cmdline' | tr ' ' '\n' | grep '^oplusboot.prjname='
# 期望 oplusboot.prjname=24831；oplusboot.ko 加载后还可看
# /sys/module/oplusboot/parameters/prjname

# 2. 重启后等 COSA 拉取配置，再进王者荣耀，只读观察
adb logcat -d | grep -E 'update cosa config|GameCloudConfig|hmbird game scene|hmbird sched II|attach_ret|HMBIRD_II_ENTER'
adb shell 'cat /proc/oplus_hmbird/scene_stat'
adb shell 'cat /proc/sys/hmbird_II/scx_enabled'
adb shell 'cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor'
```

成功判据：logcat 出现 gameopt 的 `notify hmbird game scene enter` /
`hmbird sched II enable`，manager 记录 `HMBIRD_II_ENTER`，`scene_stat` 的
`hmbird_II attach_ret=1`，`/proc/sys/hmbird_II/scx_enabled=1`，
governor 切到 `hmbird`；退出游戏后自动 `type=2` 回退到 `walt`。

如果 `ro.boot.prjname=24831` 已生效但游戏仍没有 `type=1`，则说明
COSA/服务端还按别的标识（如 model/fingerprint/地区）过滤，或云控尚未同步到
该账号；需要进一步抓 `update cosa config` 里的实际 `feature_flag`/游戏配置，
不能只凭内核项目号判定已接入云控。

## 风险与回滚

- 全局伪装影响所有读 `ro.boot.prjname` 的云控/系统组件（相机、游戏、性能
  策略等），不只 hmbird；这是作者方法本身的取舍。
- 云控策略/服务端可能更新或按 OTA 版本过滤；本机仍保留本地 feeder 守护作为
  回退，需要云控与本地二选一时先停一个。
- 回滚：去掉 `apply_sched_ext.sh` 的该补丁步骤重新构建（或刷回无该补丁的
  AK3），`ro.boot.prjname` 恢复 24600；不涉及分区写入。
