# build_realme_rmx5010

真我 GT7 Pro（RMX5010 / SM8750 / 6.6.118）专用内核构建仓库。

以 [LMQ00/build_oneplus_sm8750](https://github.com/LMQ00/build_oneplus_sm8750) 的 realme_GT7pro + LZ4KDS 实现为基线，加入 **Ace 6 版完美风驰 SCX**，并用 **DTBO 注入 HMBIRD_OGKI** 让内核识别风驰版本。

## 先读：三条硬约束

1. **本仓库只产出文件，不执行刷机。** CI 只编译和上传 artifact；本地工具只写普通文件，不碰分区。
2. **DTBO 改动会使 AVB 失效。** 原 dtbo 在 0x703000 有 AVB0 footer；本仓库不伪造、不重签。后续刷入必须已解锁并关闭验证，且先备份原 dtbo。
3. **没刷 DTBO 时风驰不会启用。** 本仓库刻意不打 `hmbird_version.h` 的 `FORCE_OGKI` 回落补丁；版本识别只认 `/soc/oplus,hmbird/version_type`。

## 特性

- LZ4K / LZ4KD in-tree 压缩 + HybridSwap zram 驱动 + KSU 侧载模块 + RMX5010 原厂 CRC 预检
- Ace 6 完美风驰 SCX（Numbersf/SCHED_PATCH `fengchi_oneplus_ace_6.patch`）
- 二代风驰内核侧：6.12 sched_ext 回移到 6.6.118，hmbird_II
  （kfunc/调速器/sysctl）**编进 vmlinux**，并补 `bpf_iter_bits*`/`bpf_cpumask_weight`
  供一加 15 的 BPF 调度器使用，见 `patch/sched_ext/`
- DTBO 注入 `oplus,hmbird/version_type = HMBIRD_OGKI` 与
  `oplus,hmbird/config_type = HMBIRD_EXT`（仅 0x6018 的两个 overlay）
- 可选 BakaSU、SUSFS、BBG、ADIOS、Re-Kernel、Droidspaces；输出 AnyKernel3 与 LZ4KDS 模块
- 可选实验性 memcomp 内存压缩回移（`enable_memcomp=true`，内核内建、只读 sysfs；
  与 ZRAM/ZSWAP 及 LZ4KDS 侧载 zram 模块互斥），见 `patch/memcomp/`
- 源码固定到 `2a4726b11594dd57d0779d2685fad5c81e5ed553`，避免分支漂移破坏移植锚点

## 目录

```text
.github/workflows/Build_rmx5010.yml   # 单机型构建工作流
patch/lz4kds/                          # LZ4KDS 实现（intree/driver/module/abi/scripts）
patch/fengchi/                         # Ace 6 风驰补丁、提取文件、apply 脚本
patch/sched_ext/                       # 6.12 sched_ext 回移 + 内置 hmbird_II
patch/memcomp/                         # memcomp RFC v1 回移到 6.6.118（含 apply 脚本/补丁/校验和）
patch/watchdog/                        # RMX5010 gh-watchdog s2idle 内置守卫（保持 wakeup_enable=1）
patch/Fix_Screen_Flickering.patch      # 6.6.118 屏幕闪烁修复
patch/adios_ioscheduler_6.6.patch      # 可选 ADIOS
tools/dtbo/patch_hmbird_dtbo.py        # DTBO 注入工具（本地）
tools/flash/build_flash_kit.py          # 组装 dtbo + AK3 + 模块，生成 FLASH.md
tools/hmbird/verify_hmbird.sh          # 真机只读体检：hmbird 到底有没有在跑
```

## 构建

1. Fork / clone 本仓库。
2. Actions → `Build_rmx5010` → Run workflow。
3. 首次建议 `enable_release=false`，只拿 artifact；确认无误后再开 release。

| 输入 | 默认 | 说明 |
|---|---|---|
| `enable_release` | false | 是否创建 Release |
| `custom_kernel_suffix` | 空 | 内核后缀，留空用设备官方值 |
| `custom_kernel_time` | 空 | 构建时间字符串，留空用设备官方值 |
| `enable_susfs` | true | SUSFS |
| `enable_droidspaces` | false | Droidspaces 容器 |
| `enable_ReKernel` | false | Re-Kernel |
| `enable_Adios` | true | ADIOS IO 调度器 |
| `enable_bbg` | true | BBG 基带守护 |
| `enable_memcomp` | false | 实验性 memcomp 回移；强制 `CONFIG_MEMCOMP=y`、ZRAM/ZSWAP=n，跳过 LZ4KDS 模块 |

产物：`AK3_<ksuver>_realme_GT7pro_BakaSU` 与 `LZ4KDS_module_realme_GT7pro`；
打开 `enable_memcomp` 时 AK3 产物名带 `_memcomp`，且不再产出 LZ4KDS 模块。

## LZ4KDS（照搬参考实现）

1. `apply_intree.sh` 把 `crypto/lz4k*.c`、`lib/lz4k*`、头文件整份拷入内核树，锚点式改 Kconfig/Makefile/zram，并在 `gki_defconfig` 内置 `CONFIG_CRYPTO_LZ4K/LZ4KD=y`。
2. 构建后用 `abi/check_abi.py` 对 `device_crc_reference.tsv` 的 304 条 RMX5010 原厂 CRC 逐条比对。
3. `build_driver.sh` 编译 HybridSwap/LZ4KDS zram 驱动，`fix_export_crc.py` 回填 5 个导出符号 CRC，`package_ksu_module.sh` 打 KSU 模块。

## 完美风驰 SCX（Ace 6）

为什么不直接 `patch -p1`：该补丁假定基线是 vanilla sched_ext、没有 `kernel/sched/hmbird/`；RMX5010 的 6.6.118 源码已经内置 hmbird，直接打会大量冲突。

`patch/fengchi/apply_ace6_hmbird.sh` 的做法：

- 用补丁里 14 个 new-file 的 post-image 整份替换现有 hmbird；每个文件有 SHA256SUMS 校验。
- `core.c` 删除旧的 `hmbird_fork(p)` 调用（Ace 6 版把逻辑并入 `hmbird_post_fork()`）。
- `tick-sched.c` 只在缺入口时补 shadow tick / nohz handler（本基线已有，则跳过）。
- `hmbird.c` 给 `select_task_rq_hmbird()` 加 `LZ4KDS_HMBIRD_SELECT_GUARD`：结果不在 `task_cpu_possible_mask(p) ∩ cpu_active_mask` 时收敛。
- 不自带 `FORCE_OGKI`，版本由 DTBO 提供。

## 二代风驰（6.12 sched_ext）

> **当前可开机基线是 D**（`walt_init_mode=no-exports`）：in-tree WALT 代码编进
> vmlinux 但不导出、不初始化，厂商 `sched-walt.ko` **原样 stock、不空心化**。
> 下面描述的“让厂商 KO 空心化、由 in-tree WALT 接管”是诊断路径；实测
> full/init-only/skip-cycle-wait/compile-only/segmented 与 E（no-exports-hollow）
> 都卡第一屏，已封存，不作为刷机候选。D 的刷写与验收见 `FLASH.md` 和
> `tools/flash/acceptance/VERIFY_D.md`。

`patch/sched_ext/apply_sched_ext.sh` 把 6.12 的 sched_ext 核心回移到
6.6.118，并把 `drivers/oplus/sched_ext`（hmbird_II）编进 vmlinux
（`CONFIG_OPLUS_BSP_SCHED_EXT=y`，不再产出独立 KO）。
CI 里用 `enable_hmbird_ext=true` 走这条路径（同时跳过 Ace 6）。

为了让这条路径能开机、并能加载一加 15 的 BPF 调度器，脚本额外做了这些事：

- `patch/walt612/apply_walt612.sh` 把 6.12 的 `kernel/sched/walt` 按需并入
  6.6.118 并编进 vmlinux（`CONFIG_SCHED_WALT=y`），保留 6.12 的
  `task_on_scx()` 过滤；厂商预编译 `sched-walt.ko` 由
  `kernel/module/main.c` 空心化（insmod 成功、跳过 init、摘掉导出，避免
  vendor_boot 的 `modules.dep` 硬依赖断链）。旧的 hook guard
  （`walt_scx_guards.patch`）盖不到 KO 内部 `walt_irq_work → ravg` 的路径，
  已被删除。同时 `core/ext.c` 的 `put_prev_task_scx()` 补回 6.12 的
  `SCX_ENQ_LAST` 分支。详见 `patch/walt612/README.md`；
- `sched_ext_layout.patch` 把 `task_struct.scx` / `struct rq.scx` 放到结构体
  末尾，原厂 vendor KO 读到的既有字段偏移不变；
- `bpf_core_kfuncs.patch` 给 6.6.118 补 `bpf_iter_bits_{new,next,destroy}` 和
  `bpf_cpumask_weight`；一加 15 的 `libhmbird_v1/v2.so` 与 `libhmbirdm.so`
  内嵌的 BPF 调度器都要这四个 kfunc。模块侧已补 16.0 v2 多用的 8 个
  `hb_bpf_*`，用户态构建器默认打 `libhmbird_v2.so`（见
  `patch/sched_ext/RUNTIME.md`）；
- `vendor_ko_force_load.patch` + `CONFIG_MODULE_FORCE_LOAD=y` 让原厂
  vendor_boot 里按 stock 树构建、`module_layout`/CRC 不一致的 KO
  （ufs/iommu/clk/pinctrl 等首阶段模块）以 taint 方式继续加载，而不是
  `-ENOEXEC` 直接拒绝；**这是有意的 ABI 取舍，不是“ABI 兼容”**；
- `game_opt_hooks.patch` + CI `vendor_gameopt_crc.tsv` CRC 对齐补上原厂
  `oplus_bsp_game_opt.ko` 需要的 `android_vh_scx_select_cpu_dfl` /
  `android_vh_check_preempt_curr_scx` 两个 tracepoint（含调用点）；用户态
  KernelSU 模块在 post-fs-data/run.sh 显式 insmod 原厂 game_opt.ko，恢复
  `/proc/game_opt/cpu_max_freq`、`cpu_min_freq` 等节点；
- 关闭 `CONFIG_HMBIRD_SCHED`，避免 in-tree hmbird 的 `hmbird`/`scx`
  governor 和 `/proc/sys/hmbird_II` 与 hmbird_II 抢注册；
- 内置 RMX5010 gh-watchdog s2idle 守卫（`patch/watchdog/`）：保持原厂
  `wakeup_enable=1` 不变、不写 sysfs；s2idle 设备挂起/恢复窗口内临时置位
  厂商驱动自己的 hibernation 标志（wdog_dd `+0x408`），让
  `qcom_wdt_pet_suspend()` 走已有的 `disable_wdt` 分支真正停用 vWDOG、
  `qcom_wdt_pet_resume()` 在恢复时重新 enable/reset 并重启喂狗，避免长
  s2idle 期间 timer 冻结无法喂狗导致 ~20s bark → panic；首次挂起/恢复
  dmesg 打印 `gh-watchdog s2idle guard: ... armed/disarmed`。
- 云控项目号伪装不在内核里做（不修改 `oplusboot.prjname`）；一加15 云控
  由外置 LSPosed 模块在 `com.oplus.cosa` 进程内上报 24831，本次内核保持
  `oplusboot.prjname=24600`，配合 stock gameopt 驱动 hmbird 游戏场景。

`hmbird_II` 现在用 `CONFIG_OPLUS_BSP_SCHED_EXT=y` **编进 vmlinux**
（`late_initcall`），不再打独立 KO/KernelSU 模块。原因是 realme 的 vendor
模块 BTF 与本内核 BTF 不匹配，libbpf 加载模块 BTF 时会中途失败，用户态
manager 解析不到 `hb_bpf_*`；编进内核后 kfunc 直接在内核 BTF 里。细节、
基线对比和风险见 `patch/sched_ext/README.md`。

## memcomp（实验性内存压缩，可选）

`patch/memcomp/apply_memcomp.sh` 把
[nakixii/memcomp](https://github.com/nakixii/memcomp) RFC v1（原系列基于
Linux 6.12.23）回移到 6.6.118，并调整 `gki_defconfig`：

- 内核内建 `CONFIG_MEMCOMP=y`（不是模块）；硬性要求 `CONFIG_SWAP=y`、
  `CONFIG_ZRAM=n`、`CONFIG_ZSWAP=n`，select `ZSMALLOC`/`CRYPTO_ACOMP`/`XXHASH`。
- 默认 compressor 为 `zstd`，启动参数 `memcomp.compressor=<name>` 可覆盖；
  等待注册最多 10s，失败回退 zstd，再失败禁用。
- 运行时只有只读 sysfs `/sys/kernel/mm/memcomp/stat` 与 `/compressor`，
  没有运行时开关、云控或用户态控制面；`CONFIG_MEMCOMP_DEBUG_STATS` 默认关闭。
- 与 zram/zswap 互斥：CI 打开 `enable_memcomp=true` 时会关闭 ZRAM/ZSWAP，
  并跳过 LZ4KDS 侧载 zram 模块构建（产物名带 `_memcomp`）。
- 回移细节、6.6 适配、未移植的 6.12 前置提交与验证边界见
  [patch/memcomp/README.md](patch/memcomp/README.md)。

## DTBO：HMBIRD_OGKI

```bash
python3 tools/dtbo/patch_hmbird_dtbo.py \
  --input  /storage/emulated/0/Download/111/dtbo.img \
  --output /storage/emulated/0/Download/111/dtbo_hmbird.img \
  --project-id 0x6018 \
  --type HMBIRD_OGKI \
  --config-type HMBIRD_EXT \
  --pad-to 25165824
```

- 只改 `oplus,project-id = 0x6018` 的 entry（本机为 entry 1 与 4）。
- 每个目标 entry 追加 `fragment@154`：`target = <0xffffffff>`（由
  `__fixups__/soc` 指回 `&soc`），同时写入
  `oplus,hmbird/version_type/type = HMBIRD_OGKI` 与
  `oplus,hmbird/config_type/type = HMBIRD_EXT`；`--config-type ""` 可只写前者。
- 其余 entry 逐字节不变；原 `dtbo.img` 不动；重复运行幂等。
- 给真机刷写的 dtbo 必须是整分区镜像：文件 25,165,824 字节，且原镜像
  `total_size` 之后 `0x703000` 的 AVB0 尾部保持原内容/原偏移。加
  `--pad-to 25165824`（或 build_flash_kit 默认的 `--pad-to auto`）会自动
  保留尾部；只输出 7,349,316 字节的精确镜像会丢 AVB0，可能不开机。
  dtc 1.7.0（Ubuntu 24.04 默认）的字符串转义 round-trip 有损，工具会拒绝
  运行，请用 dtc >= 1.7.1。

### 已验证

- `dtc` 可解析；entry 1/4 各含 1 个 `HMBIRD_OGKI` 与 1 个
  `HMBIRD_EXT`；`__fixups__/soc` 含 `/fragment@154:target:0`。
- 用 `vendor_boot.img` 里的 Sun 基 DTB + `fdtoverlay` 叠加单 fragment 后，`/soc/oplus,hmbird/version_type` 存在。
- 2026-12-09 用 dtc 1.7.2 从原厂 `dtbo.img` 重新生成整分区镜像：
  `dtbo_hmbird_ext.img` sha256
  `9364ec93e092d8b684e8995dd70e0d8f9c055b5f99c21ad697e317d6c6ea22a1`，
  25,165,824 字节；entry 1/4 各含 `HMBIRD_OGKI`+`HMBIRD_EXT`，非目标
  entry 逐字节不变。`0x703000` 的 AVB0/vbmeta 结构保留在同一偏移，但
  `AVBf.original_image_size` 与 dtbo hash descriptor 的 image_size/摘要已
  更新到新 `total_size`（7,349,316）；vbmeta 签名不重签（设备必须已关闭
  AVB 验证），所以 vbmeta 内这部分字节与 stock 不同、不是逐字节相同。
  对照：`dtbo_hmbird_full_fit.img` 是已验证可开机样本（只含
  `HMBIRD_OGKI`、无 `HMBIRD_EXT`）。

## 可刷组合与手动刷入（用户自行操作，本仓库不执行）

用 `tools/flash/build_flash_kit.py` 把原厂 `dtbo.img`、sched_ext AK3、
hmbird_II 与 hmbird 用户态 KernelSU 模块组装成一个目录，并生成逐分区的
`FLASH.md`：

```bash
python3 tools/flash/build_flash_kit.py \
  --stock-dtbo  /path/dtbo.img \
  --ak3         /path/AK3_<ksuver>_realme_GT7pro_BakaSU.zip \
  --hmbird-userspace /path/hmbird_userspace_ksu-6.6.118.zip \
  --lz4-ksu     /path/lz4kds-ksu-6.6.118.zip \
  --out         ./out/flash-kit
```

顺序固定为：备份 → `fastboot flash dtbo`（整分区 25,165,824 字节，保留
AVB0 尾部并更新 AVB 尺寸/摘要）→ BakaSU 管理器刷 AK3 → 重启并确认内核 →
安装 LZ4KDS（可选）与 hmbird 用户态模块（manager + v1/v2 插件）→ 重启验证。
hmbird_II 已在内核里，不再单独装模块。`hmbird_userspace_ksu` 由
`tools/hmbird/build_userspace_module.py` 从一加 15 16.0 的 manager 与
`libhmbird_v1.so`/`libhmbird_v2.so` 打出。
开机后必须能看到：

```bash
cat /proc/device-tree/soc/oplus,hmbird/version_type/type   # HMBIRD_OGKI
cat /proc/device-tree/soc/oplus,hmbird/config_type/type    # HMBIRD_EXT
ls /proc/sys/hmbird_II
cat /proc/sys/hmbird_II/busy_pct
cat /sys/devices/system/cpu/cpufreq/policy0/scaling_available_governors  # 含 hmbird
```

**这组检查只证明内核侧控制面在位，不证明调速器在调频。** 2026-12-09 在
RMX5010 上实测：模块和 `/proc/sys/hmbird_II` 都在，但 `scaling_governor=walt`、
用户态 manager/BPF 调度器没起来，`hmbird` 实际没有参与调频。原因、调用链、
场景表和继续移植的步骤见 [patch/sched_ext/RUNTIME.md](patch/sched_ext/RUNTIME.md)；
只读判定用：

```bash
adb shell su -c 'sh -s' < tools/hmbird/verify_hmbird.sh
```

完整命令、回滚与每条验证的期望输出见 [FLASH.md](FLASH.md)（生成版在
`out/flash-kit/FLASH.md`，会带产物哈希）；工具本身的说明见
`tools/flash/README.md`。

## 与参考仓库的差异

- 只保留 realme_GT7pro / RMX5010，源码固定 SHA。
- 用 Ace 6 hmbird 整文件替换，而非 `SCHED_FILE=none` 跳过。
- 不复制 `hmbird_patch.c`（它会把 OGKI 改成 GKI）。
- 不复制 `apply_hmbird.sh` 的 `FORCE_OGKI` 回落；DTBO 是唯一版本声明。

## 致谢与许可

- LZ4KDS 实现、ABI 表、工作流骨架：LMQ00/build_oneplus_sm8750（GPL-3.0）
- 风驰 SCX 补丁：Numbersf/SCHED_PATCH
- 6.6.118 源码：cctv18 / OnePlusOSS
- memcomp RFC v1：nakixii（GPL-2.0）
- 脚本与文档：GPL-3.0；内核代码：GPL-2.0
