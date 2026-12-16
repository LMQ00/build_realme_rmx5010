# 归档说明：RMX5010 hmbird D + memcomp 整包

包名：`{{KIT_NAME}}`　生成：{{BUILT_AT}}

本文记录包身份、内核来源、文件哈希与故意未包含的内容。刷写步骤看 `FLASH.md`；
上机只读判据看 `VERIFY.md`。

## 1. 包身份

- 内核基线：**D**（`walt_init_mode=no-exports`：in-tree WALT 编进 vmlinux 但
  不导出、不注册 initcall；厂商 `sched-walt.ko` 原样 stock；`hmbird_II` 内置）。
- 新增：**memcomp RFC v1 回移到 6.6.118**（`CONFIG_MEMCOMP=y`，内核内建，
  默认 compressor `zstd`，只读 sysfs `/sys/kernel/mm/memcomp/{stat,compressor}`，
  启动参数 `memcomp.compressor=` 可覆盖，无运行时开关/云控）。
- 用户态：17.0 manager stub + `libhmbirdm.so`。
- **不包含 feeder / 王者荣耀本地场景守护**（不带 `hmbird_feeder` 模块，不安装
  `service.sh`/`feeder.sh guard`，不自动 attach 场景）。
- **不包含 LZ4KDS/zram 模块**：memcomp 要求 `CONFIG_ZRAM=n`、`CONFIG_ZSWAP=n`。

### AK3 身份标记

CI 在 AK3 内写入两个标记，本包构建器逐项校验：

`hmbird_builtin.txt`（D 身份）：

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

`memcomp_builtin.txt`（memcomp 身份）：

```text
memcomp_builtin=CONFIG_MEMCOMP=y
memcomp_compressor=zstd
zram=n
zswap=n
```

任何一项不是上面的值（例如 `walt_init_mode=full`、`walt_vendor_ko=hollow`、
`CONFIG_MEMCOMP` 缺失、`zram=m`、`zswap=y`）都会被构建器拒绝。

### 内核来源

| 项 | 值 |
|---|---|
| AK3 文件 | `{{AK3}}` |
| AK3 sha256 | `{{AK3_SHA256}}` |
| AK3 大小 | `{{AK3_BYTES}}` |
| CI run | [{{CI_RUN}}](https://github.com/LMQ00/build_realme_rmx5010/actions/runs/{{CI_RUN}}) |
| 分支 / commit | `{{CI_BRANCH}}` / `{{CI_COMMIT}}` |
| 构建参数 | `enable_memcomp=true`、`enable_hmbird_ext=true`、`enable_scx=false`、`enable_bbg=false`、`walt_init_mode=no-exports` |
| 厂商 WALT | `walt_vendor_ko=stock`（D 基线） |
| memcomp 配置 | `CONFIG_MEMCOMP=y`、`CONFIG_MEMCOMP_DEFAULT_COMPRESSOR="zstd"`、`CONFIG_SWAP=y`、`# CONFIG_ZRAM is not set`、`# CONFIG_ZSWAP is not set` |

CI 该 run 的 `Check memcomp integration` 会断言 out/.config 与 System.map 中的
memcomp/swap 符号、只读 sysfs 属性和 merge 集成点；`Apply memcomp backport` 使用
仓库 `patch/memcomp/apply_memcomp.sh` 与 `SHA256SUMS` 自证。

### dtbo 来源

| 项 | 值 |
|---|---|
| 文件 | `{{DTBO}}` |
| sha256 | `{{DTBO_SHA256}}` |
| 大小 / DTBO total_size | `{{DTBO_BYTES}}` / `{{DTBO_TOTAL}}` |
| 原厂 dtbo sha256 | `{{STOCK_DTBO_SHA256}}` |
| 注入 | entry 1/4：`oplus,hmbird/version_type=HMBIRD_OGKI`、`config_type=HMBIRD_EXT` |

dtbo 由 `tools/dtbo/patch_hmbird_dtbo.py` 从原厂整分区镜像重新注入，构建器再次
校验输出 sha256 必须等于 D 基线 `9364ec93e092d8b684e8995dd70e0d8f9c055b5f99c21ad697e317d6c6ea22a1`
与整分区大小 25,165,824 B。签名不重签，刷机前提是已解锁且关闭 AVB 验证。

### 模块与工具

| 文件 | 身份/来源 |
|---|---|
| `{{USERSPACE}}` | 17.0 用户态（stub 路径 `/data/adb/hm/libhmbirdm.so`；sha256 `{{USERSPACE_SHA256}}`） |
| `verify_hmbird.sh` | 只读体检脚本（sha256 `{{VERIFY_SH_SHA256}}`） |

## 2. 包内清单与自证

{{INVENTORY}}

`sha256sums.txt` 覆盖除自身外全部文件；构建器写完立即执行
`sha256sum -c sha256sums.txt` 自证。任何 FAILED 都不要刷机。

## 3. 故意没做/未验证的部分

- **不包含 feeder/王者荣耀本地场景守护**：本包不安装 `hmbird_feeder`，也不会
  自动 attach 场景；设备上若已有旧 feeder，请自行在管理器中禁用/卸载。
- **不包含 LZ4KDS zram 模块**：memcomp 与 zram/zswap 互斥；设备上若已有旧
  `lz4kds` 模块，请禁用/卸载，不要装回本包。
- **没有运行时开关/云控/用户态控制面**：memcomp 只有内核启动参数
  `memcomp.compressor=` 与只读 sysfs；不要期待 enable/disable 节点。
- **没有真机性能数据**：上游 RFC 的对比数据只来自 KVM guest，无手机数据；本包
  未做真机实测，仅完成构建与静态/编译验证。
- **未验证路径**：hibernation、memory hot-remove、DAMON、khugepaged 未完整
  验证；6.6 回移中 6.12 的若干前置提交（contpte/young 批量化、mTHP 零页重映射
  修复、underused mTHP fault-time 入队）未移植，mTHP 零页回收行为与 6.12 系列
  有差异。memcomp KUnit 测试在 6.6 配置下编译通过但未在真机/虚拟机执行。
- **未执行任何刷机**：本目录只由普通文件组成；构建器不调用 fastboot、不写设备。
