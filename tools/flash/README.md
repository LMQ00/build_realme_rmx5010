# tools/flash：组装可刷组合并生成刷写清单

`build_flash_kit.py` 把内核包、dtbo 和 KernelSU 模块组装成一个目录，并生成
`FLASH.md`：

| 输入 | 来源 | 说明 |
|---|---|---|
| `--stock-dtbo` | 设备当前/OTA 的 `dtbo.img` | 用 `tools/dtbo/patch_hmbird_dtbo.py` 注入 `HMBIRD_OGKI` + `HMBIRD_EXT` |
| `--ak3` | CI `AK3_<ksuver>_realme_GT7pro_BakaSU` artifact 里的 AK3 zip | `enable_hmbird_ext=true` 构建的内核 |
| `--hmbird-userspace` | `tools/hmbird/build_userspace_module.py` 打出的 `hmbird_userspace_ksu-6.6.118[-17].zip` | manager + 插件库；16.0 是 libhmbird_v1/v2，17.0 是 libhmbirdm，不装它 hmbird 不会真正生效 |
| `--lz4-ksu`（可选） | `LZ4KDS_module_realme_GT7pro` artifact 里的 `lz4kds-ksu-6.6.118.zip` | 基线同款 LZ4KDS 模块 |

注意 GitHub artifact 外面还有一层 zip：`LZ4KDS_module_realme_GT7pro.zip`
里面才是 `lz4kds-ksu-6.6.118.zip`；本工具要的是内层模块 zip。
hmbird_II 已编进 vmlinux，不再有独立模块 zip。

## 用法

```bash
python3 tools/flash/build_flash_kit.py \
  --stock-dtbo  /path/to/dtbo.img \
  --ak3         /path/to/AK3_<ksuver>_realme_GT7pro_BakaSU.zip \
  --hmbird-userspace /path/to/hmbird_userspace_ksu-6.6.118.zip \
  --lz4-ksu     /path/to/lz4kds-ksu-6.6.118.zip \
  --out         ./out/flash-kit
```

要求 `dtc >= 1.7.1`（Ubuntu 24.04 自带的 1.7.0 会把字符串转义改坏，工具会
直接拒绝）。注入默认用 `--pad-to auto` 补零到原 `dtbo.img` 大小，并保留原镜像
`total_size` 之后 `0x703000` 的 AVB0 尾部；少了这段尾部刷进去可能不开机，
详见 `tools/dtbo/README.md`。

产物：

```text
out/flash-kit/
├── dtbo_hmbird_ext.img
├── AK3_<ksuver>_realme_GT7pro_BakaSU.zip
├── hmbird_userspace_ksu-6.6.118-17.zip  # 17.0 模块（或 16.0 的 ...-6.6.118.zip）
├── lz4kds-ksu-6.6.118.zip          # 传了 --lz4-ksu 才有
├── FLASH.md                        # 逐分区、逐步骤的刷写清单与验证命令
└── sha256sums.txt
```

工具只写普通文件：不调用 `fastboot`、不挂载/写入任何分区。

## 刷写顺序（完整说明见生成的 FLASH.md）

1. 备份 boot / init_boot / dtbo / vendor_boot / vendor_dlkm。
2. `fastboot flash dtbo dtbo_hmbird_ext.img`。
3. 用 BakaSU/KernelSU 管理器刷 AK3 内核包，重启。
4. 开机确认内核与 DT 节点，再安装 LZ4KDS（可选）和 hmbird 用户态模块，重启。
   17.0 与 16.0 用户态模块同一个 id，装另一个 zip 即完成版本切换/回退。
5. 用 `FLASH.md` 第 5 节的命令确认 `config_type=HMBIRD_EXT`、
  `/proc/sys/hmbird_II` 存在（内置 hmbird_II）、
   `scaling_governor=hmbird`。
6. 确认 WALT 是内核内实现（不是厂商 KO）：`lsmod` 里 `sched_walt` 的
   `Used by` 必须是 0、`/proc/sys/walt` 存在、dmesg 有
   `sched_walt: vendor copy loaded without init`。vendor_boot 的
   `modules.dep` 把 `ufs_qcom` 等硬挂在它上面，所以本版不拒绝 insmod，
   而是跳过 init/摘掉导出。attach 后的稳定/崩溃判据见
   `patch/walt612/WALT_VERIFY.md`（用 `SYSTEM_LAST_KMSG.txt`，不要用 pstore
   副本或 panic.count）。

## 已验证基线

用户提供的真机可开机组合（`tmp/` 下保留原文件名）：

- `AK3_35262_realme_GT7pro_BakaSU.zip`：内核版本串
  `6.6.118-android15-8-g9bc34d5b0c79-abogki537459655-4k`，
  `module_layout=0x4e276f37`，与设备原厂 KO 一致；这是**不开 sched_ext**
  的普通内核。
- `dtbo_hmbird_full_fit.img`：只在 0x6018 的 entry 注入
  `version_type=HMBIRD_OGKI`，没有 `config_type`。
- `LZ4KDS_module_realme_GT7pro.zip`：外层 artifact，内层是
  `lz4kds-ksu-6.6.118.zip`（`module.prop` id=`lz4kds`，v2.2-r0；
  `payload/oplus_bsp_hybridswap_zram.ko` + `ko_params`，early.sh 在 early-init
  bind mount 接管 zram），不改分区。

本工具的 sched_ext 内核会改 `module_layout`，所以必须配套
`vendor_ko_force_load.patch` + `CONFIG_MODULE_FORCE_LOAD=y`；生成清单里会
把这一点和开机 taint 的预期写清楚。

## 测试

```bash
python3 -m unittest discover -s tools/flash -p 'test_*.py'
```

测试用假 AK3 / 假 KernelSU 模块，不依赖 dtc、真机或内核源码；CI 的 lint 步骤
会跑同一套。
