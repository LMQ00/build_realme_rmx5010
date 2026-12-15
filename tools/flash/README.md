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

AK3 里的 `hmbird_builtin.txt` 还决定 `FLASH.md` 的 WALT 首启判据：
`walt_init_mode=full|init-only|skip-cycle-wait|compile-only|segmented|no-exports|no-exports-hollow|crc-align`
（老包没有这一行按 `full`），以及 `walt_compile_only`、`walt_no_exports`、
`walt_vendor_ko`、`walt_crc_align`、`walt_cycle_counter`、`walt_seg_disable`
辅助标记。工具据此改写 §4.1 的期望值并插入该变体的“能起/还是卡/下一步”判据；
A/B/C 见 `patch/walt612/WALT_VERIFY.md` §0.3，D/E/F 见 §0.4。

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

## D 验收整包（`build_accept_kit.py`）

`build_flash_kit.py` 只负责通用组装；当前可开机基线是 **D**
（`walt_init_mode=no-exports`：in-tree WALT 编进 vmlinux 但不导出、不初始化，
厂商 `sched-walt.ko` 原样 stock）。需要发布可验收整包时用：

```bash
python3 tools/hmbird/build_feeder_module.py \
  --javac javac \
  --d8 "$ANDROID_HOME/build-tools/36.0.0/d8" \
  --android-jar "$ANDROID_HOME/platforms/android-36/android.jar" \
  --out tmp/feeder

python3 tools/flash/build_accept_kit.py \
  --stock-dtbo /path/dtbo.img \
  --ak3 /path/AK3_..._walt-no-exports_BakaSU.zip \
  --hmbird-userspace /path/hmbird_userspace_ksu-6.6.118-17.zip \
  --lz4-ksu /path/lz4kds-ksu-6.6.118.zip \
  --feeder-module tmp/feeder/hmbird_feeder_ksu-6.6.118.zip \
  --dtc /path/dtc \
  --out out/rmx5010-hmbird-kit-d-accept
```

它比通用组装多做的事：

- 逐项校验 AK3 的 `hmbird_builtin.txt` 必须是 D（`walt_init_mode=no-exports`、
  `walt_no_exports=y`、`walt_compile_only=y`、`walt_vendor_ko=stock` 等）；
  E（`no-exports-hollow`）/full/init-only 等一律拒绝；
- 从原厂 dtbo 重新注入并断言输出 sha256 =
  `9364ec93e092d8b684e8995dd70e0d8f9c055b5f99c21ad697e317d6c6ea22a1`；
- 只接受 17.0 用户态模块（stub 路径已改 `/data/adb/hm/libhmbirdm.so`）；
- 校验 feeder 模块包含客户端场景心跳（`feeder.sh` 的 `HmHeartbeat` /
  `HMBIRD_SCENE_HEARTBEAT`，dex 里有 `HmHeartbeat` 类），防止把只发一次 type=1
  的旧包混进验收整包；当前新版 feeder 的 `attach` 先起 `HmHeartbeat` 再发
  `type=1`；
- 额外放入 `ARCHIVE.md`、`VERIFY.md`（验收清单/失败映射）、
  `verify_hmbird.sh` 和 feeder 模块，并生成覆盖全部文件的 `sha256sums.txt`，
  写完立即 `sha256sum -c` 自证。

模板在 `tools/flash/acceptance/`。旧 D 包的 FLASH 里
`/proc/sys/walt/sched_ravg_window=20000000` 是错误判据（D 真机无此节点），
新模板已改用 `sched_ravg_window_hmbird=0` / `sched_ravg_window_nr_ticks=4`。

### D + memcomp 整包（`build_accept_kit.py --memcomp`）

memcomp 与 zram/zswap 互斥，且当前需求明确**不包含 feeder/王者荣耀本地守护
模块**；用 `--memcomp` 出包：

```bash
python3 tools/flash/build_accept_kit.py \
  --memcomp \
  --stock-dtbo /path/dtbo.img \
  --ak3 /path/AK3_..._walt-no-exports_memcomp_BakaSU.zip \
  --hmbird-userspace /path/hmbird_userspace_ksu-6.6.118-17.zip \
  --ci-run <CI run id> --ci-branch <branch> --ci-commit <commit> \
  --dtc /path/dtc \
  --out out/rmx5010-hmbird-kit-d-memcomp
```

`--memcomp` 额外规则：
- AK3 必须同时是 D（`hmbird_builtin.txt`：`walt_init_mode=no-exports`、
  `walt_vendor_ko=stock` 等）且带 `memcomp_builtin.txt`（`CONFIG_MEMCOMP=y`、
  `zstd`、`zram=n`、`zswap=n`）；
- 禁止传 `--lz4-ksu` / `--feeder-module`，产物里不允许出现 lz4kds 或
  hmbird_feeder；`--force` 会清空旧输出目录，避免残留旧模块；
- 模板为 `FLASH_MEMCOMP.md` / `ARCHIVE_MEMCOMP.md` / `VERIFY_MEMCOMP.md`，
  写明 memcomp 只读 sysfs、`memcomp.compressor=` 启动参数、无运行时开关、不带
  feeder/自动 attach 以及刷写顺序/回退。

## 刷写顺序（完整说明见生成的 FLASH.md）

1. 备份 boot / init_boot / dtbo / vendor_boot / vendor_dlkm。
2. `fastboot flash dtbo dtbo_hmbird_ext.img`。
3. 用 BakaSU/KernelSU 管理器刷 AK3 内核包，重启。
4. 开机确认内核与 DT 节点，再安装 LZ4KDS（可选）和 hmbird 用户态模块，重启。
   17.0 与 16.0 用户态模块同一个 id，装另一个 zip 即完成版本切换/回退。
5. 用 `FLASH.md` 第 5 节的命令确认 `config_type=HMBIRD_EXT`、
  `/proc/sys/hmbird_II` 存在（内置 hmbird_II）。空闲时 governor 可以是
  `walt`，要等场景 attach 后才看 `hmbird`。
6. 确认刷的是 D（不是 E/full）：`lsmod` 里 `sched_walt` 在且 `Used by` 非 0、
   `/proc/sys/walt` 存在、dmesg **没有** `vendor copy loaded without init`、
   也**没有** in-tree 的 `walt: init registered` 日志。full/in-tree 包才是
   `Used by=0` + `vendor copy loaded without init`；E 空心化则会 `Used by=0` 且
   丢失 WALT 初始化。attach 后的稳定/崩溃判据见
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
