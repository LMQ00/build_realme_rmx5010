# RMX5010 刷写清单（sched_ext + hmbird_II）

本清单对应 `enable_hmbird_ext=true` 构建路径。工具会把它连同产物哈希一起
重新生成为 `FLASH.md`：

```bash
python3 tools/flash/build_flash_kit.py \
  --stock-dtbo  /path/dtbo.img \
  --ak3         /path/AK3_<ksuver>_realme_GT7pro_BakaSU.zip \
  --hmbird-ksu  /path/hmbird_II_ksu-6.6.118.zip \
  --hmbird-userspace /path/hmbird_userspace_ksu-6.6.118.zip \
  --lz4-ksu     /path/lz4kds-ksu-6.6.118.zip \
  --out         ./out/flash-kit
```

要求 `dtc >= 1.7.1`；本仓库不执行刷机，下面的命令由用户自己执行。

## 0. 组合与落点

| 顺序 | 文件 | 写到哪个分区 | 关键要求 |
|---|---|---|---|
| 1 | `dtbo_hmbird_ext.img` | `dtbo`（A/B：`dtbo_a` / `dtbo_b`） | 必须注入 `version_type=HMBIRD_OGKI` + `config_type=HMBIRD_EXT`；整分区 25,165,824 字节、保留 `0x703000` AVB0 并更新 AVB 尺寸/摘要 |
| 2 | `AK3_<ksuver>_realme_GT7pro_BakaSU.zip` | `boot` / `init_boot`（AK3 自己判断） | 必须含 `ext_sched_class`、`CONFIG_MODULE_FORCE_LOAD=y`、关闭 `CONFIG_HMBIRD_SCHED` |
| 3 | `lz4kds-ksu-6.6.118.zip` | 不写分区（KernelSU 模块，early-init） | 可选；基线同款 zram 接管 |
| 4 | `hmbird_II_ksu-6.6.118.zip` | 不写分区（KernelSU 模块，early-init） | 必须在内核启动后安装；模块会检查 dtbo 的 `config_type` |
| 5 | `hmbird_userspace_ksu-6.6.118.zip` | 不写分区（KernelSU 模块） | manager + `libhmbird_v1.so`/`libhmbird_v2.so`；装完 manager 才会注册 BPF 调度器 |

GitHub artifact 外面还有一层 zip：`LZ4KDS_module_realme_GT7pro.zip` 里是
`lz4kds-ksu-6.6.118.zip`，`hmbird_II_ksu_realme_GT7pro.zip` 里是
`hmbird_II_ksu-6.6.118.zip`。KernelSU 管理器要装内层模块 zip。

## 1. 刷前准备

- bootloader 已解锁，AVB 验证已关闭（改 dtbo 会让原 AVB footer 失效）。
- 至少保留 `boot` / `init_boot` / `dtbo` / `vendor_boot` / `vendor_dlkm` 的
  原厂镜像。

```bash
adb shell 'su -c "mkdir -p /sdcard/rmx5010-backup"'
for p in boot init_boot dtbo vendor_boot vendor_dlkm; do
  adb shell "su -c \"dd if=/dev/block/by-name/${p}\$(getprop ro.boot.slot_suffix) of=/sdcard/rmx5010-backup/${p}.img\""
  adb pull "/sdcard/rmx5010-backup/${p}.img" "./rmx5010-backup-${p}.img"
done
fastboot getvar current-slot
```

## 2. 刷写顺序

### 第 1 步：DTBO

```bash
fastboot flash dtbo dtbo_hmbird_ext.img
fastboot reboot bootloader
```

`fastboot flash dtbo` 写当前槽；也可以显式
`fastboot flash dtbo_a dtbo_hmbird_ext.img`（或 `dtbo_b`）。

### 第 2 步：内核

```bash
adb push AK3_<ksuver>_realme_GT7pro_BakaSU.zip /sdcard/
```

在 BakaSU/KernelSU 管理器里“安装 → 从本地安装”选这个 zip，或使用支持
AnyKernel3 的 recovery 刷入。它只写 boot/init_boot，不碰 dtbo 和
vendor_dlkm。重启；**内核没起来不要继续装模块**。

### 第 3 步：LZ4KDS（可选）

把内层 `lz4kds-ksu-6.6.118.zip` 推到手机，在 KernelSU 管理器安装，重启。
它和 hmbird_II 都走 early-init，但一个接管 zram、一个加载 sched_ext 模块，
互不依赖。

### 第 4 步：hmbird_II

```bash
adb push hmbird_II_ksu-6.6.118.zip /sdcard/
```

在 KernelSU 管理器安装，重启。安装脚本会检查：

- `/proc/device-tree/soc/oplus,hmbird/config_type/type` 必须是
  `HMBIRD_EXT`，否则直接 abort；
- `/proc/kallsyms` 里必须有 `ext_sched_class`，否则 abort。

模块把 KO 复制到 `/metadata/<ksu>/hmbird_ii/`，由 early-init 在 vendor init
加载原厂同名 KO 之前 `insmod`，并把自带 KO bind mount 到
`/lib/modules/oplus_bsp_sched_ext.ko` 和
`/vendor_dlkm/lib/modules/oplus_bsp_sched_ext.ko`，避免被原厂模块抢占。

### 第 5 步：hmbird 用户态（manager + v1/v2 插件）

```bash
adb push hmbird_userspace_ksu-6.6.118.zip /sdcard/
```

在 KernelSU 管理器安装，重启。模块把 `oplusHmbirdBpfManager`、
`libhmbird_v1.so`、`libhmbird_v2.so` 放在
`/data/adb/modules/hmbird_userspace/`，用 `LD_LIBRARY_PATH` 启动 manager，
并由模块 initrc 在 `sys.boot_completed=1` 拉起；不改 /system_ext。

验证：

```bash
adb shell 'su -c "cat /proc/sys/hmbird/common/hmbird_manager_register"'
# 期望不是 none，形如 oplusHmbirdBpfM <pid>
adb shell 'su -c "cat /data/adb/modules/hmbird_userspace/run.log"'
adb shell 'su -c "cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor"'
```

## 3. 开机验证

```bash
# 1) dtbo 节点
adb shell cat /proc/device-tree/soc/oplus,hmbird/version_type/type   # HMBIRD_OGKI
adb shell cat /proc/device-tree/soc/oplus,hmbird/config_type/type    # HMBIRD_EXT

# 2) 内核版本与强制加载
adb shell uname -r
adb shell cat /proc/sys/kernel/tainted
# 非 0 是预期：原厂 KO 的 CRC 与 sched_ext 内核不一致，被强制加载打上 taint
adb shell dmesg | grep -E "disagrees about version|kernel tainted" | tail

# 3) 首阶段 KO 已加载（否则 /data 挂不上）
adb shell lsmod | grep -E "ufs|iommu|pinctrl|clk" | head

# 4) hmbird_II 已加载
adb shell lsmod | grep oplus_bsp_sched_ext
adb shell ls /proc/sys/hmbird_II
adb shell cat /data/adb/modules/hmbird_ii/early.log
# 期望最后一行：ok: oplus_bsp_sched_ext loaded
adb shell dmesg | grep -Ei "hmbird|sched_ext" | tail -50
# 不能出现：hmbird: sched_ext[init] no config dts.

# 5) 调速器已由 hmbird_II 注册（注册 ≠ 在工作）
adb shell cat /sys/devices/system/cpu/cpufreq/policy0/scaling_available_governors  # 含 hmbird
adb shell cat /sys/devices/system/cpu/cpufreq/policy0/scaling_governor            # 由用户态 manager 切换
adb shell cat /proc/sys/hmbird_II/hmbird_debug
# 注意：realme 原厂只有 manager 壳，缺 libhmbirdm.so/APEX，且 manager rc 只在
# ro.kernel.version=6.12/6.18 启动；6.6 上 scaling_governor 通常仍是 walt。
# 判定与原因见 patch/sched_ext/RUNTIME.md：
#   adb shell su -c 'sh -s' < tools/hmbird/verify_hmbird.sh

# 6) 风驰控制面
adb shell ls /proc/sys/hmbird_II
adb shell cat /proc/sys/hmbird_II/frame_per_sec
adb shell dmesg | grep -Ei "hmbird_II|scx" | tail -50

# 7) LZ4KDS（如果刷了）
adb shell cat /sys/block/zram0/comp_algorithm
adb shell cat /data/adb/modules/lz4kds/early.log
```

# 8) hmbird 用户态 manager 已注册（如果刷了第 5 步）
adb shell 'su -c "cat /proc/sys/hmbird/common/hmbird_manager_register"'
# 期望不是 none，形如 oplusHmbirdBpfM <pid>
adb shell 'su -c "cat /data/adb/modules/hmbird_userspace/run.log"'
adb shell 'su -c "cat /proc/sys/hmbird_II/scx_enabled"'

## 4. 回滚

1. 管理器卸载 `hmbird_ii`（和可选的 `lz4kds`），重启。
2. 回刷备份：

```bash
fastboot flash dtbo ./rmx5010-backup-dtbo.img
fastboot flash boot ./rmx5010-backup-boot.img
fastboot flash init_boot ./rmx5010-backup-init_boot.img
fastboot flash vendor_boot ./rmx5010-backup-vendor_boot.img
fastboot flash vendor_dlkm ./rmx5010-backup-vendor_dlkm.img
fastboot reboot
```

只回刷内核时，Ace 6 内核仍能读 `version_type`，但不会加载 hmbird_II
（没有 `sched_ext`），属于安全回退。

## 5. 基线说明与边界

用户提供的真机可开机基线（`AK3_35262_realme_GT7pro_BakaSU.zip`、
`dtbo_hmbird_full_fit.img`、`LZ4KDS_module_realme_GT7pro.zip`）分析结论：

- 基线内核版本串 `6.6.118-android15-8-g9bc34d5b0c79-abogki537459655-4k`，
  其 LZ4KDS KO 的 `__versions` 里 `module_layout=0x4e276f37`、
  `wake_up_process=0xa9b03a93`、`set_cpus_allowed_ptr=0x1f57234f`、
  `sched_show_task=0x9d154c19`，与设备原厂 KO 一致；这是**不开 sched_ext**
  的 Ace 6 内核，不是本清单的 ABI。
- 基线 dtbo 只在 0x6018 的两个 entry 注入 `version_type=HMBIRD_OGKI`，
  没有 `config_type`，不能直接用于 hmbird_II；本清单的 dtbo 两个节点都写。
- 基线 LZ4KDS 是外层 artifact 套内层 `lz4kds-ksu-6.6.118.zip` 的 KernelSU
  模块，early-init bind mount 接管 zram，不改分区。
- 本清单的 sched_ext 内核会改变 `module_layout` 等 CRC（CI 实测
  `0xabd4257a`），靠 `vendor_ko_force_load.patch` +
  `CONFIG_MODULE_FORCE_LOAD=y` 让原厂首阶段 KO 以 taint 方式继续加载。
  这是有意的取舍，不是 ABI 兼容；CI 的 ABI precheck 仍是告警。
- 本清单不改 vendor_boot/vendor_dlkm 分区；原厂同名
  `oplus_bsp_sched_ext.ko` 仍在 vendor_boot ramdisk 里，由 hmbird_II 模块
  early-init 抢先加载/bind mount 替换。
- 设备升级 OTA 后必须用新 ROM 的 `dtbo.img` 重新跑工具，不要复用旧 dtbo。
