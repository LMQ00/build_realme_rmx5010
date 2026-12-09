# RMX5010（realme GT7 Pro）刷写清单

本清单由 `tools/flash/build_flash_kit.py` 生成。文件只在电脑上组装，命令由你
在手机上执行；仓库不刷机。

## 0. 这套组合是什么

| 组成 | 文件 | 作用 |
|---|---|---|
| DTBO | `dtbo_hmbird_ext.img` | 注入 `version_type=HMBIRD_OGKI` 与 `config_type=HMBIRD_EXT` |
| 内核 | `AK3_35307_realme_GT7pro_BakaSU.zip` | sched_ext 内核；**hmbird_II（kfunc/调速器/sysctl）已编进 vmlinux**，不再有独立 KO |
| 风驰用户态 | `hmbird_userspace_ksu-6.6.118.zip` | manager + `libhmbird_v1/v2.so`，boot_completed 起 manager；不写分区 |
| 内存压缩（可选） | `lz4kds-ksu-6.6.118.zip` | LZ4KDS KernelSU 模块，early-init 接管 zram；不写分区 |

校验和：

```text
dtbo       9364ec93e092d8b684e8995dd70e0d8f9c055b5f99c21ad697e317d6c6ea22a1  dtbo_hmbird_ext.img
AK3        c7a19ac6fb67f932a21e087b5aac290175fa7c69b15dd52308e01332f09488e4  AK3_35307_realme_GT7pro_BakaSU.zip
userspace 150342158b4ab62e435c0a3f14d14de2e3da4d9466212a2812069fa9ce755f7f  hmbird_userspace_ksu-6.6.118.zip
f236e7f56865d799912058711a0fe101b1deae914c5a56ac62425240b53bf128  lz4kds-ksu-6.6.118.zip
```

`dtbo_hmbird_ext.img` 的 DTBO total_size=7349316，文件 24.0 MiB（整分区）；
`0x703000` 的 AVB0 尾部保留，AVBf.original_image_size 与 dtbo hash
descriptor 的 image_size/摘要已更新（签名不重签，设备必须已关闭 AVB 验证）。
目标 entry：

- dtbo entry 1：`version_type=HMBIRD_OGKI`，`config_type=HMBIRD_EXT`
- dtbo entry 4：`version_type=HMBIRD_OGKI`，`config_type=HMBIRD_EXT`

## 1. 刷前准备

1. bootloader 已解锁，AVB 验证已关闭（改 dtbo 会破坏原厂签名）。
2. 备份 boot / init_boot / dtbo / vendor_boot / vendor_dlkm：

```bash
adb shell 'su -c "mkdir -p /sdcard/rmx5010-backup"'
for p in boot init_boot dtbo vendor_boot vendor_dlkm; do
  adb shell "su -c \"dd if=/dev/block/by-name/${p}\$(getprop ro.boot.slot_suffix) of=/sdcard/rmx5010-backup/${p}.img\""
  adb pull "/sdcard/rmx5010-backup/${p}.img" "./rmx5010-backup-${p}.img"
done
```

3. 先确认当前槽位：`fastboot getvar current-slot`。

## 2. 刷写顺序

| 顺序 | 刷什么 | 落点 | 方式 |
|---|---|---|---|
| 1 | `dtbo_hmbird_ext.img` | `dtbo`（A/B） | `fastboot flash dtbo dtbo_hmbird_ext.img` |
| 2 | `AK3_35307_realme_GT7pro_BakaSU.zip` | `boot` / `init_boot` | BakaSU/KernelSU 管理器刷 AK3 zip |
| 3 | `hmbird_userspace_ksu-6.6.118.zip` | 不写分区 | 管理器安装用户态模块 |
| 4 | `lz4kds-ksu-6.6.118.zip` | 不写分区 | 管理器安装（可选） |

### 第 1 步：DTBO

```bash
fastboot flash dtbo dtbo_hmbird_ext.img
fastboot reboot bootloader
```

### 第 2 步：内核（含内置 hmbird_II）

把 `AK3_35307_realme_GT7pro_BakaSU.zip` 推到手机，在 BakaSU/KernelSU 管理器里“安装 → 从本地安装”，重启。
它只写 boot/init_boot；hmbird_II 已编进内核，**不需要再装 hmbird_II 模块**。
内核没起来不要继续装用户态模块。

### 第 3 步：风驰用户态（manager + libhmbird_v1/v2）

```bash
adb push hmbird_userspace_ksu-6.6.118.zip /sdcard/
```

在 BakaSU/KernelSU 管理器里安装，重启。它把 `oplusHmbirdBpfManager` 与
`libhmbird_v1.so`/`libhmbird_v2.so` 放到 `/data/adb/modules/hmbird_userspace/`，
由模块自己的 initrc 在 `sys.boot_completed=1` 启动 manager。

```bash
adb shell 'su -c "cat /data/adb/modules/hmbird_userspace/run.log"'
adb shell 'su -c "cat /proc/sys/hmbird/common/hmbird_manager_register"'
# 期望不是 none，形如 oplusHmbirdBpfM <pid>（comm 只有 15 字节）
adb shell 'su -c "cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor"'
# 期望 hmbird
```


## 3. 回滚

1. 管理器卸载 `hmbird_userspace`（和可选的 LZ4KDS）模块，重启。
2. 回刷备份：

```bash
fastboot flash dtbo ./rmx5010-backup-dtbo.img
fastboot flash boot ./rmx5010-backup-boot.img
fastboot flash init_boot ./rmx5010-backup-init_boot.img
fastboot flash vendor_boot ./rmx5010-backup-vendor_boot.img
fastboot flash vendor_dlkm ./rmx5010-backup-vendor_dlkm.img
fastboot reboot
```

## 4. 开机验证

```bash
adb shell cat /proc/device-tree/soc/oplus,hmbird/version_type/type   # HMBIRD_OGKI
adb shell cat /proc/device-tree/soc/oplus,hmbird/config_type/type    # HMBIRD_EXT
adb shell uname -r
adb shell su -c 'ls /proc/sys/hmbird_II; cat /proc/sys/hmbird_II/busy_pct; cat /proc/sys/hmbird_II/scx_enabled'
adb shell su -c 'cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor'  # hmbird
adb shell su -c 'cat /proc/sys/hmbird/common/hmbird_manager_register'           # 非 none
adb shell su -c 'cat /data/adb/modules/hmbird_userspace/run.log'
adb shell su -c 'dmesg | grep -Ei "hmbird|sched_ext|scx" | tail -50'
```

- `/proc/sys/hmbird_II` 与 `busy_pct` 存在 = 内置 hmbird_II 已初始化；
- `scaling_governor=hmbird`、`manager_register` 非 none = manager 已注册并切了 governor；
- run.log 出现 `not found in kernel or module BTFs` 说明 kfunc 又没暴露，先查
  `CONFIG_OPLUS_BSP_SCHED_EXT=y` 与 `System.map`。
- 相机场景：进相机 4K60/连拍，看 `/proc/oplus_hmbird/scene_stat` 与
  `/sys/devices/system/cpu/cpufreq/policy*/hmbird/soft_freq_*`。

## 5. 已知边界

- 内置 hmbird_II 用 late_initcall；如果开机早期 dmesg 出现
  `hmbird: sched_ext[init] ... failed`，先查 dtbo `config_type` 与 sched_ext 符号。
- `hb_bpf_boost_soft_min_freq`、`hb_bpf_kick_cpu_if_idle` 仍是安全空实现，
  topapp boost 表恒空；v2 的相机软最低频/top-app boost/LPM/idle kick 不会生效。
- 原厂 vendor_boot 的 KO 靠 `CONFIG_MODULE_FORCE_LOAD` 以 taint 方式加载，
  不是 ABI 兼容；保留 boot/dtbo 回退方案。
