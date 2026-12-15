# 只读验收清单：RMX5010 hmbird D + memcomp 包

包名：`{{KIT_NAME}}`　生成：{{BUILT_AT}}

本包**不包含 feeder/王者荣耀本地场景守护**，也没有自动 attach。下面除安装/重启
等必要操作外均为只读检查；不要写设备节点或修改系统参数。

```bash
cd {{KIT_NAME}}
sha256sum -c sha256sums.txt
```

## 阶段 A：包与首次启动

| 编号 | 命令（adb shell，必要时 su -c） | 期望 |
|---|---|---|
| A1 | `getprop ro.product.model` | `RMX5010` |
| A2 | `uname -r` | 含 `6.6.118` 与内核后缀；与本包 CI 内核一致 |
| A3 | `cat /proc/sys/kernel/random/boot_id`，等 60 s 再读一次 | 不变；`uptime` 连续增长，无重启 |
| A4 | `dmesg \| grep -iE "BUG:\|panic\|Oops\|list_add double add"` | 空（或有旧启动残留时先确认时间戳不是本次） |

## 阶段 B：D 身份与风驰版本

| 编号 | 命令 | 期望 |
|---|---|---|
| B1 | `lsmod \| grep sched_walt` | 厂商 `sched_walt` 模块仍在（D 基线；不是 E） |
| B2 | `ls /proc/sys/hmbird_II` | 存在 29 个直接节点；`hmbird_feature_ctl_params/preempt_protect_threshold` 嵌套项存在 |
| B3 | `cat /proc/sys/hmbird_II/scx_enabled` | 空闲为 `0`（本包不带 feeder，不自动 attach；不要把这个当作失败） |
| B4 | `cat /proc/device-tree/oplus,hmbird/config_type` 或现有 dtbo 检查命令 | `HMBIRD_EXT`（与 D 包相同刷法） |

## 阶段 C：memcomp 内核（本包新增）

| 编号 | 命令 | 期望 |
|---|---|---|
| C1 | `ls -l /sys/kernel/mm/memcomp` | 目录存在；默认只有 `compressor`、`stat` 两个只读节点（调试构建才会额外有 events 等，本包默认无） |
| C2 | `cat /sys/kernel/mm/memcomp/compressor` | `zstd`（若启动参数覆盖则为指定算法） |
| C3 | `cat /sys/kernel/mm/memcomp/stat` | 三个十进制数；空闲可为 `0 0 0`；开启压缩后值应非负且单调变化 |
| C4 | `cat /proc/cmdline \| tr ' ' '\n' \| grep '^memcomp.compressor='` | 未传参数时无输出（使用默认 zstd）；传了才显示覆盖值 |
| C5 | `lsmod \| grep -E 'zram\|lz4kds'` | 不应加载本包/旧包带入的 `zram`/`lz4kds` 驱动；`ls /sys/block/zram*` 不应出现由本包创建的 zram |
| C6 | `ls /data/adb/modules/lz4kds 2>/dev/null` | 不存在（若存在请先在管理器中禁用/卸载，再重启复查） |
| C7 | `lsmod` 中 `sched_walt` 仍在，`uname -r` 仍含 6.6.118 | memcomp 没有替换 D 基线；同时确认 `/sys/kernel/mm/memcomp` 存在 |
| C8 | `dmesg \| grep -i memcomp` | 可看到 memcomp 初始化/compressor 日志；不应有 memcomp 相关 BUG/WARN/Oops |
| C9 | `ls /data/adb/modules/hmbird_feeder 2>/dev/null` | 本包不安装 feeder；若设备上有旧 feeder，请在管理器中禁用/卸载后复查 |

补充说明：memcomp **没有**运行时 enable/disable 节点；不要尝试 `echo` 写
`/sys/kernel/mm/memcomp/*`（只读）。`stat` 反映压缩后的累计/当前计数，静止在
`0 0 0` 不是失败；需要观察变化时在正常应用压力下再读一次，并确认没有
`zram`/`lz4kds` 模块同时参与。

## 阶段 D：17.0 用户态 manager

| 编号 | 命令 | 期望 |
|---|---|---|
| D1 | `ps -A \| grep oplusHmbirdBpfManager` / `cat /proc/sys/hmbird_II/manager_pid` | 进程存在，pid 一致 |
| D2 | `cat /proc/sys/hmbird_II/manager_hb_stat` | 有 `state`、`manager_pid`、`timeout_sec`、`start_count` 等 |
| D3 | `cat /proc/sys/hmbird_II/scene_stat` | 空闲时 `open_ret=1 load_ret=1 attach_ret=0`（或等价字段）；本包不带 feeder，`attach_ret` 保持 0 是正常常态 |
| D4 | `ls /data/adb/modules/hmbird_userspace/lib/libhmbirdm.so` | 17.0 模块在位；不是 16.0 双库 |

## 阶段 E：稳定性与回退

| 编号 | 检查 | 期望 |
|---|---|---|
| E1 | 连续使用 5–10 分钟，期间反复读 `boot_id`、`uptime` | 不重启；`boot_id` 不变 |
| E2 | `dmesg \| grep -iE "BUG:\|Oops\|panic\|list_add double add\|memcomp"` | 无新 BUG/panic/list_add；memcomp 无异常 WARN |
| E3 | `cat /sys/kernel/mm/memcomp/stat` | 仍可读、格式不变；无权限错误 |
| E4 | `cat /proc/sys/hmbird_II/scene_stat` | manager 仍在，无反复异常 |
| E5 | 回退测试：回刷备份 boot/init_boot（及 dtbo）并重启 | 系统恢复旧内核；`/sys/kernel/mm/memcomp` 消失；再按包说明重新升级可按原顺序复现 |

## 失败映射表

| 看到什么 | 最可能原因 | 处理 |
|---|---|---|
| 卡第一屏/无法进系统 | AK3 不是 D 基线，或 boot 被错误包覆盖 | 确认 AK3 是 D+memcomp；进 bootloader 回刷备份 boot/init_boot，先恢复再重刷 |
| 能开机但 `/sys/kernel/mm/memcomp` 不存在 | 刷的不是带 memcomp 的 AK3（或 AK3 被旧包覆盖） | 检查 AK3 内 `memcomp_builtin.txt` = CONFIG_MEMCOMP=y；确认管理器安装的是本包 AK3 并重启 |
| `compressor` 不是 zstd | 启动参数 `memcomp.compressor=` 覆盖，或指定算法不可用回退 | 检查 `/proc/cmdline`；看 dmesg memcomp 日志；无覆盖时确认 zstd 已编入 |
| 出现 `zram`/`lz4kds` | 设备残留旧 LZ4KDS 模块/其他模块 | 管理器中禁用/卸载 `lz4kds`，重启；不要装旧 zram 模块 |
| `hmbird_II` 节点缺失 | 不是 D+memcomp 包或装错内核 | 核对 AK3 身份与 CI；重新按顺序刷 AK3/重启 |
| `scx_enabled=0`、`attach_ret=0` | 本包不带 feeder/不自动 attach | 正常；本包不负责自动场景投喂，不要混入旧 feeder 包 |
| 出现 `hmbird_feeder` 进程/守护 | 设备保留了旧 feeder 模块 | 在管理器中禁用/卸载 `hmbird_feeder` 后重启；本包不包含它 |
| 休眠/内存热插拔/khugepaged 相关异常 | memcomp RFC 本身未完整验证这些路径 | 记录现场并回退内核；不要把这些场景当验收通过 |

只读体检脚本：

```bash
adb shell 'su -c "sh -s"' < verify_hmbird.sh
```
