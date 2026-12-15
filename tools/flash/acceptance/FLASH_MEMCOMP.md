# RMX5010（realme GT7 Pro）hmbird D + memcomp 刷机包：刷写与最短上机路径

包名：`{{KIT_NAME}}`　生成：{{BUILT_AT}}

本包以 **D（`walt_init_mode=no-exports`）** 为可用基线：in-tree WALT 代码编进
vmlinux，但**不导出同名符号、不注册 initcall**；厂商 `sched-walt.ko` **原样 stock、
不空心化**；`hmbird_II`（kfunc/调速器/sysctl）已编进 vmlinux；用户态带一加 15
**17.0 manager + libhmbirdm.so**。

本包内核额外集成 **memcomp RFC v1 回移到 6.6.118**：内核内建
`CONFIG_MEMCOMP=y`（不是模块），默认 compressor 为 `zstd`，启动参数
`memcomp.compressor=<name>` 可覆盖；运行时只有只读 sysfs
`/sys/kernel/mm/memcomp/stat` 与 `/sys/kernel/mm/memcomp/compressor`，没有运行时
开关、云控或用户态控制面。memcomp **硬性要求 `CONFIG_SWAP=y`、`CONFIG_ZRAM=n`、
`CONFIG_ZSWAP=n`**，因此本包**不包含也不应刷 LZ4KDS zram 模块**。

**本包不包含 feeder 模块，也不带王者荣耀本地场景守护**：没有 `hmbird_feeder`
zip，不会安装 `service.sh`/`feeder.sh guard`，也不会自动 attach 场景。如果你之前
在设备上安装过 `hmbird_feeder`（任意版本），请自行在 KernelSU/BakaSU 管理器中
禁用或卸载；本包不会替你安装或改动它。

内核来自 CI run [`{{CI_RUN}}`](https://github.com/LMQ00/build_realme_rmx5010/actions/runs/{{CI_RUN}})
（分支 `{{CI_BRANCH}}`，commit `{{CI_COMMIT}}`），构建参数为
`enable_memcomp=true`、`enable_hmbird_ext=true`、`enable_scx=false`、
`enable_bbg=false`、`walt_init_mode=no-exports`。AK3 内同时带
`hmbird_builtin.txt`（D 身份）与 `memcomp_builtin.txt`（memcomp 身份）。

> **不要刷 LZ4KDS/zram 模块。** 本包已剔除 `lz4kds-ksu-*.zip`；若设备上以前装过
> `lz4kds` KernelSU 模块，请先在管理器中禁用/卸载；不要在刷本包后再安装它。
> 也不要把 E（`_walt-no-exports-hollow`）、full/init-only/compile-only/segmented
> 等历史变体与本包混刷；它们不是本包基线。
>
> **不要试图在运行时关闭 memcomp。** 没有 `/sys/kernel/mm/memcomp/enable` 之类
> 节点，也没有云控；要回退只能回刷内核 boot/init_boot（以及需要时的 dtbo）。

## 0. 本包与 D 守护包的差异

| 项目 | 上一版 D 守护包 | 本包 |
|---|---|---|
| 内核 | D（`walt_init_mode=no-exports`） | **D + memcomp**：`CONFIG_MEMCOMP=y`、`zstd`、只读 sysfs；**ZRAM/ZSWAP=n** |
| feeder / 王者荣耀本地守护 | 带王者荣耀本地自动守护的 feeder | **不包含**；不自动 attach |
| dtbo | `{{DTBO_SHA256}}` | 不变（同 D 基线，从原厂重新注入并断言同 sha256） |
| 17.0 userspace | `{{USERSPACE_SHA256}}` | 不变 |
| LZ4KDS zram 模块 | 可选入包 | **不包含；不要把旧包里的 lz4kds 模块刷回来** |

首次从原厂或旧包升级时按第 2 节备份、第 3 节顺序全量刷；只需升级内核时至少要
刷 AK3 并重启（只换 userspace 不够）。

## 1. 包内文件与校验

{{INVENTORY}}

先自证，再谈刷机：

```bash
cd {{KIT_NAME}}
sha256sum -c sha256sums.txt
# 期望所有行都是 OK；任何 FAILED 都不要继续
```

核心哈希：

```text
dtbo        {{DTBO_SHA256}}  {{DTBO}}
AK3         {{AK3_SHA256}}  {{AK3}}
userspace   {{USERSPACE_SHA256}}  {{USERSPACE}}
```

`{{DTBO}}` 是 25,165,824 B 整分区镜像，`total_size={{DTBO_TOTAL}}`；`0x703000`
起的 AVB0 尾部保留，AVBf.original_image_size 与 dtbo hash descriptor 的
image_size/摘要已更新。签名不重签，所以设备必须已解锁并关闭 AVB 验证。

## 2. 刷前备份（只读/本地操作，必须先做）

至少备份当前 `boot`、`init_boot`、`dtbo`、`vendor_boot`、`vendor_dlkm`（或使用你
之前保留的对应分区镜像）。进入 bootloader 后确认槽位：

```bash
fastboot getvar current-slot
```

设备当前运行系统时，也可用 root 对分区做只读 dd 备份（写到你自己指定的路径）；
不要覆盖别人的备份文件。任何分区写入都由你本人执行，本仓库工具不会调用
`fastboot`、不会挂载或写入设备。

## 3. 刷写顺序（必须按顺序）

1. **dtbo**（fastboot）：

   ```bash
   fastboot flash dtbo {{DTBO}}
   ```

   dtbo 注入 `oplus,hmbird/version_type=HMBIRD_OGKI` 与
   `config_type=HMBIRD_EXT`；没有该 dtbo，风驰版本识别不会生效。刷完可
   `fastboot reboot bootloader` 再继续，或直接进系统。

2. **AK3 内核**：把 `{{AK3}}` 传到手机，在 KernelSU/BakaSU 管理器中
   “安装 → 从本地安装”，重启。AK3 会刷 boot/init_boot；重启后等 60–90 s 让系统
   完成首启（首次换内核可多等一会儿）。如果出现管理器提示的 `update` 模块目录，
   重启完成后再确认模块已切到活动目录。

3. **17.0 userspace**：在管理器中安装 `{{USERSPACE}}`，重启。它提供一加 15
   17.0 的 `oplusHmbirdBpfManager` stub 与 `libhmbirdm.so`；没有它 hmbird 不会
   真正进入场景。**不要安装 16.0 模块来混用**；如需回退 16.0，按旧说明整套换。
   本包**不安装 feeder**；如果你之前安装过 `hmbird_feeder`，请自行在管理器中
   禁用/卸载（或按你自己的计划保留）。

4. **确认没有 LZ4KDS/zram 模块**：检查 KernelSU 模块列表里没有 `lz4kds`，并确认
   `/data/adb/modules/lz4kds` 不存在或已禁用；**不要**安装其他包里的
   `lz4kds-ksu-*.zip`。厂商自带的其他模块保持原样，不要为了 memcomp 去刷
   额外的 zram 驱动。

5. **首次开机只读确认**（详细清单见 `VERIFY.md`）：

   ```bash
   adb shell 'su -c "cat /sys/kernel/mm/memcomp/compressor; cat /sys/kernel/mm/memcomp/stat"'
   adb shell 'su -c "ls -l /sys/kernel/mm/memcomp"'
   adb shell 'su -c "lsmod | grep -E \"zram|lz4kds\" || true"'
   adb shell 'su -c "ps -A | grep oplusHmbirdBpfManager"'
   ```

   期望：compressor 为 `zstd`；`stat` 是三个十进制数（logical/compressed/pool
   字节数，空闲全 0 正常）；sysfs 目录只有只读节点；没有 `zram`/`lz4kds` 模块
   被本包加载；17.0 manager 进程存在。

## 4. memcomp 注意事项

- `STAT` 三个字段是逻辑页字节数、压缩后字节数和池占用字节数（以驱动实际输出
  为准）；它们表示“已经发生压缩/换出后”的累计状态，空闲时全 0 是正常的，不要
  为了看到非 0 就反复制造 OOM。
- 默认压缩算法是 `zstd`。`memcomp.compressor=<name>` 是**内核启动参数**，不是
  运行时 sysfs 开关；改它需要改 boot 参数/内核 cmdline 并重启。若指定算法不可
  用，内核最多等 10 s 注册，失败回退 `zstd`，再失败则 memcomp 禁用（看 dmesg
  中的 memcomp 日志）。本包未提供运行时切换压缩机的接口。
- memcomp 与 zram/zswap 互斥：本内核 `CONFIG_ZRAM=n`、`CONFIG_ZSWAP=n`，不要
  安装 LZ4KDS 侧载 zram 模块，也不要试图把 `zram0` 当 swap 用。检查已有 swap
  配置后按只读方式确认没有本包带入的 zram。
- 本包不带 feeder/王者荣耀本地守护，不会自动进入 `hmbird_game` 场景；不要预期
  `scx_enabled` 会自动变 1。需要验证场景处理时使用你自己的投喂/触发方式，
  不要从旧包把最新 feeder 模块混进来。
- 这是实验性 RFC 回移：上游报告没有手机实测数据；hibernation、memory
  hot-remove、DAMON、khugepaged 未完整验证。不要在需要休眠/热插拔的验收场景
  之外把它当作稳定替代品。
- 本包裹的 6.6.118 回移中，6.12 的若干前置提交（contpte/young 批量优化、
  6.12 mTHP 零页重映射修复、fault-time underused mTHP 入队）未移植；功能上
  memcomp 核心路径不依赖它们，但 mTHP 零页回收行为与 6.12 系列不同。

## 5. 回退

1. 进入 bootloader，回刷备份的原厂/上一版 `boot` 与 `init_boot`（以及需要时的
   `dtbo`）：

   ```bash
   fastboot flash boot     ./备份的boot.img
   fastboot flash init_boot ./备份的init_boot.img
   fastboot flash dtbo     ./备份的dtbo.img
   ```

   只回刷 boot/init_boot 即可去掉 memcomp 内核；如果之前刷过 HMBIRD_EXT dtbo，
   改回原厂 dtbo 后风驰相关版本识别会回到原状（按你原来的刷机方案处理）。
2. 在 KernelSU/BakaSU 管理器中禁用/卸载 `hmbird_userspace`（以及任何旧的
   `lz4kds` 或你自行安装的 feeder）后重启，避免旧模块在新内核上继续运行。
3. 若刷错成历史 E/full 变体且卡第一屏，按原来的“卡第一屏恢复”流程回刷备份
   boot/init_boot；memcomp 不改变这一恢复路径（它只在内核内运行）。

## 6. 失败时不要连续重试

遇到卡第一屏、持续重启或内核 panic：先记录当前 boot_id/uptime、`dmesg`/pstore
证据再回退；不要反复连续刷同一包。具体只读命令和失败映射见 `VERIFY.md`。
