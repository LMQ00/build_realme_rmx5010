# memcomp 6.6.118 回移

来源：[nakixii/memcomp](https://github.com/nakixii/memcomp) RFC v1
（Linux 6.12.23 主系列 16 个补丁，tree
`06b510f011f66cb14e8a5dd4d00d72a3a1a0a7a5`，GPL-2.0；ACK 分支另有两个
ANDROID 补丁）。本目录保存回移到 RMX5010 6.6.118
（`2a4726b11594dd57d0779d2685fad5c81e5ed553`）后的集成。

## 文件

- `apply_memcomp.sh`：把新增源文件拷入内核树、应用 `memcomp_6.6.patch`、
  调整 `gki_defconfig`（ZRAM/ZSWAP=n、SWAP=y、MEMCOMP=y、默认 zstd）。
- `src/`：新增文件整份拷贝，包含 `mm/memcomp.c`、`mm/memcomp/`（含
  KUnit tests）、`include/linux/memcomp.h`、`mm/memcomp_rmap.h`、文档、
  `tools/testing/selftests/mm/memcomp.c`，以及为 KUnit 测试补的
  `lib/kunit/user_alloc.c`（6.12 的 `kunit_vm_mmap()` 回移）。
- `memcomp_6.6.patch`：已有内核文件的集成改动（swap 编码、vmscan、
  rmap、shmem、userfaultfd、migrate、page_io、mincore、memcontrol 等）。
- `SHA256SUMS`：上述新增文件与补丁的哈希；CI lint 与 apply 脚本都会校验。

## 配置与接口

- 内核内建 `bool CONFIG_MEMCOMP`，依赖 `MMU && 64BIT && CRYPTO && SWAP &&
  ZRAM=n && !ZSWAP`，select `ZSMALLOC` / `CRYPTO_ACOMP` / `XXHASH`。
- 默认 compressor `zstd`（`CONFIG_MEMCOMP_DEFAULT_COMPRESSOR`），启动参数
  `memcomp.compressor=<name>` 可覆盖；等待注册最多 10s，失败回退 zstd，
  再失败则禁用。
- 运行时只有只读 sysfs：`/sys/kernel/mm/memcomp/stat` 与
  `/sys/kernel/mm/memcomp/compressor`；无 enable/disable、无云控、
  无用户态控制面。`CONFIG_MEMCOMP_DEBUG_STATS` 才额外编译 `events` 等
  调试节点（默认关闭）。
- memcomp 与 zram/zswap 互斥。CI 打开 `enable_memcomp=true` 时会在
  `gki_defconfig` 中关闭 ZRAM/ZSWAP，并跳过 LZ4KDS 侧载 zram 模块的构建。

## 6.6.118 适配要点

- `swap_cache_index()` 在 6.6 不存在，按 6.6 swap cache 索引语义用
  `swp_offset()`；`__read_swap_cache_async()` 使用 6.6 的
  `(entry, gfp, vma, addr, &allocated)` 签名并返回 `struct page *`，传
  NULL vma 时 6.6 的 `get_vma_policy()` 会回落到任务 policy。
- `mm/page_io.c`：6.6 是 `swap_readpage(page, synchronous, plug)` 与
  `__swap_writepage(page, wbc)`；回移提供
  `swap_read_folio_memcomp(folio, plug)` 并复用公共读路径（无 6.12 的
  zeromap 读路径）。
- `mm/vmscan.c`：6.6 的 `free_folios` 是 `list_head`（不是
  `folio_batch`），延迟批处理按 6.6 的 `free_unref_page_list()` /
  `destroy_large_folio()` 路径归还 folio，并保留 6.6 Android 的
  `trace_android_vh_folio_trylock_clear()`；`pageout()` 仍是 3 参；
  `shrink_node()` 的 MGLRU 快路径用 `goto out_memcomp_writeback` 保证
  写回 scope 成对结束。
- `mm/shmem.c`：使用 6.6 的 `shmem_inode_acct_block()`、
  `shmem_alloc_folio(gfp, info, index)`；`shmem_add_to_page_cache()` 增加
  `precharged` 参数，避免 memcomp 已按源 memcg 计费后重复
  `mem_cgroup_charge()`；保留 6.6 Android vendor hook
  `trace_android_vh_shmem_mod_swapped`（来自 ACK 分支 commit
  `6e8d15c3e` 的 store/load 通知）；`shmem_free_swap()` 保持 6.6 的
  `0/-ENOENT` 返回约定；`shmem_partial_swap_usage()` 按 6.6 的页单位累加。
- `mm/migrate.c`：6.6 没有 6.12 的 `__migrate_folio()` 包装，memcomp 的
  folio owner 迁移/回滚挂在匿名和 shmem 共用的
  `migrate_folio_extra()` 上。
- `mm/huge_memory.c`：6.6 没有 `folio_clear_partially_mapped()`（只有
  `__folio_clear_partially_mapped()`，需持 `split_queue_lock`），
  `deferred_split_folio_remapped()` 使用后者；6.6 也没有 6.12 的
  `MTHP_STAT_NR_ANON_PARTIALLY_MAPPED`，未引入该新统计项。
- `mm/userfaultfd.c`：6.6 的 `move_pages_ptes()` / `move_swap_pte()` 形态
  与 6.12 不同；新增 `move_memcomp_pte()` 处理非驻留 token，驻留 token
  走 `memcomp_restore_resident()` 后重试 present 路径；按 6.6 逐页
  独占性检查修复（前置补丁 1）；`out` 释放 token guard。
- `mm/memcontrol.c`：`shrinker_alloc/register/free` 在 6.6 不存在，改为
  `kzalloc` + `register_shrinker`/`unregister_shrinker`；为
  `CONFIG_MEMCOMP_KUNIT_TEST` 把 6.6 静态的 `memcg_events()` 暴露为
  非 static（测试用）。
- `mm/memcomp_rmap.h`：`set_tlb_ubc_flush_pending()` 按 6.6 的
  `(mm, pteval, start, end)` 参数传入每个 PTE。
- `mm/swapfile.c`：6.6 的 `p->max` 在 `setup_swap_map_and_extents()` 内才赋值
  （6.12 更早）；`swap_memcomp_transport_alloc()` 必须移到该调用成功之后、
  `enable_swap_info()` 发布设备之前。否则按 `p->max=0` 分配到 0 大小对象，
  之后 `swap_range_free()`/写回按 offset 位操作会写越界，内存压力下崩死。
  `apply_memcomp.sh` 已加源码顺序自检。
- KUnit 测试回移：`kunit_vm_mmap()` 回移到 `lib/kunit/user_alloc.c`；
  `shmem_get_folio()` 改 4 参、`reclaim_pages()` 改 2 参、`swap_cache_index()`
  改 `swp_offset()`、删除 6.12 才有的 `memcontrol-v1.h` include。
  已验证 `CONFIG_MEMCOMP_DEBUG_STATS=y`、`CONFIG_MEMCOMP_KUNIT_TEST=y`、
  `CONFIG_KUNIT=y` 下 `mm/memcomp.o` 与 `lib/kunit/user_alloc.o` 可编译
  （未在真机/虚拟机运行 KUnit）。

## 未移植的 6.12 前置提交

主系列 8 个前置提交针对 6.12.23 的上下文，处置如下：

- `48a75452d`、`ef640e12f`、`462538e99`（arm64 contpte 与 mTHP young
  批量清理）：纯性能优化；6.6 走既有逐 PTE 路径，功能上不依赖。
- `2c3096a74`、`53d195f3d`、`eeb249232`（split 时把零页子页重映射到
  共享零页的 MTE/poison/soft-dirty 修复）：6.6 没有
  `try_to_map_unused_to_zeropage()` 这条 6.12 代码路径，不适用。
- `e728da875`（arm64 MTE 零页 PG_mte_tagged）：同上，只服务于
  `pages_identical()` 的 MTE 修复，不涉及 memcomp 路径。
- `5372e0b55`（在 fault 时把 underused anon mTHP 入 deferred split 队列、
  按 order 缩放 max_ptes_none）：6.6 没有对应的 mTHP fault-time 入队
  框架；memcomp 的核心压缩/换出/换入/swapoff 不依赖它，但 6.6 上 mTHP
  零页回收行为与 6.12 系列不同，属于后续可选优化。

## 验证边界

- Docker 全量构建（clang18，arm64，`gki_defconfig` + memcomp 配置调整）
  产出 `Image`；`out/.config` 确认 `CONFIG_MEMCOMP=y`、`CONFIG_ZRAM` 与
  `CONFIG_ZSWAP` 均 not set、`CONFIG_MEMCOMP_DEFAULT_COMPRESSOR="zstd"`；
  `System.map` 包含 memcomp/swap/memcg/rmap/huge_memory 符号。
- 未刷机、未在真机运行；RFC 本身上报的限制（hibernation、memory
  hot-remove、DAMON、khugepaged 未完整验证；手机无实测数据；与
  zram/zswap 互斥）仍适用于本回移。真机需要验证启动、默认 compressor/
  sysfs、匿名页/ shmem 压缩换入换出、swapoff、UFFDIO_MOVE 与压力下
  稳定性（详见根 README 与最终汇报）。
