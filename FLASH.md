# RMX5010 刷写清单

本文件是 `tools/flash/build_flash_kit.py` 生成产物的示例/占位；仓库不再保存带
固定 AK3 哈希的清单，避免把旧内核包误当成当前构建。实际刷机时用 CI 的
`enable_hmbird_ext=true` AK3、原厂 `dtbo.img` 和用户态模块重新生成：

```bash
python3 tools/flash/build_flash_kit.py \
  --stock-dtbo  /path/dtbo.img \
  --ak3         /path/AK3_<ksuver>_realme_GT7pro_BakaSU.zip \
  --hmbird-userspace /path/hmbird_userspace_ksu-6.6.118-17.zip \
  --lz4-ksu     /path/lz4kds-ksu-6.6.118.zip \
  --out         ./out/rmx5010-hmbird-kit
```

要求：

- AK3 必须由本分支 `enable_hmbird_ext=true` 构建，且包内含
  `hmbird_builtin.txt`（`hmbird_builtin=CONFIG_OPLUS_BSP_SCHED_EXT=y`）；
  工具会拒绝旧的 `=m` AK3。
- `dtbo.img` 用设备当前 ROM 的原厂镜像；工具输出整分区 25,165,824 字节并保留
  `0x703000` 的 AVB0 尾部、更新 AVB 尺寸/摘要。
- hmbird_II 已编进内核，清单里不再有独立 hmbird_II 模块；只需用户态
  `hmbird_userspace_ksu-*.zip`。17.0 模块用 `-17.zip`，16.0 模块保持原文件名。
- 生成的 `FLASH.md` 会带本次产物的 sha256 与逐分区步骤；以生成版为准。

## WALT：内核内实现，厂商 KO 不再加载

`enable_hmbird_ext=true` 的 AK3 里 WALT 已换成 6.12 源码进树
（`CONFIG_SCHED_WALT=y`，见 `patch/walt612/README.md`）。开机后应满足：

```bash
adb shell 'su -c "lsmod | grep sched_walt"'            # 有，但 Used by 必须是 0
adb shell 'su -c "cat /sys/module/sched_walt/initstate"' # live
adb shell 'su -c "ls /proc/sys/walt"'                    # 存在
adb shell 'su -c "cat /sys/devices/system/cpu/cpufreq/policy0/scaling_available_governors"'  # 含 walt
adb shell 'su -c "dmesg | grep \"vendor copy loaded without init\""'
```

vendor_boot 的 `modules.dep` 把 `ufs_qcom` 等硬挂在 `sched-walt.ko` 上，所以
本版让它的 insmod 成功、只跳过 init 并摘掉导出（`Used by=0`），
**不要**因为 `lsmod` 里有 `sched_walt` 就判成旧内核；判据是 dmesg 那条
`vendor copy loaded without init` 和 `Used by=0`。若 `Used by` 非 0 或没有
那条日志，说明刷的不是这版内核（或 `CONFIG_SCHED_WALT` 没生效），不要继续
attach。attach 后的稳定/崩溃判据、观察窗口与下一步见
`patch/walt612/WALT_VERIFY.md`：崩溃看
`/data/persist_log/backup/SYSTEM_LAST_KMSG.txt`，**不要**用 pstore 的损坏
副本和 `persist...panic.count`。

## 17.0 manager 与 16.0 回退

这一版把用户态从一加15 **16.0** 的 `libhmbird_v1/v2.so` 切到 **17.0** 的
`libhmbirdm.so`。原因是 16.0 插件在 RMX5010 上收到场景会确定性 SIGSEGV
（`HmbirdSceneProcessor::processSceneEnter+352`），而 17.0 插件与 17.0
HAL/XML 同代。内核侧相应补了 17.0 需要的节点、kfunc 和 tracepoint，
见 `patch/sched_ext/RUNTIME.md` 的 5.10。

构建两个版本的模块（需要先从对应 OTA 解出文件）：

```bash
# 17.0（推荐）
python3 tools/hmbird/build_userspace_module.py \
  --manager17    /path/plk110-17.0/se/bin/oplusHmbirdBpfManager \
  --lib-hmbirdm  /path/plk110-17.0/apex_hm/libhmbirdm.so \
  --out          out/hmbird-userspace-17

# 16.0（回退用，保留旧 zip 即可）
python3 tools/hmbird/build_userspace_module.py \
  --manager /path/plk110-16.0/se/bin/oplusHmbirdBpfManager \
  --lib-v1  /path/plk110-16.0/se/lib64/libhmbird_v1.so \
  --lib-v2  /path/plk110-16.0/se/lib64/libhmbird_v2.so \
  --out     out/hmbird-userspace-16
```

两个模块的 id 都是 `hmbird_userspace`；在 KernelSU 管理器里安装另一个 zip
即完成切换（会覆盖模块目录）。从 17.0 回 16.0 时，16.0 的
`post-fs-data.sh` 会重新钉 `force_version(_num)`；从 16.0 升 17.0 时，17.0 会把
它们清成 false/0，17.0 不读这两个属性。

17.0 stub 只认 `/apex/vendor.oplus.hmbird/lib64/libhmbirdm.so` 与
`/system_ext/lib64/libhmbirdm.so`，realme 的 `/system_ext` 只读且没有该库；
模块打包时把第二条路径等长改成 `/data/adb/hm/libhmbirdm.so`，
`run.sh` 启动前复制插件到那里。这是模块本地副本，不改 vendor 分区。

### 本轮修复（2026-12-11 真机刷入后）

- `hmbird_dispatch_enqueue_locked` / `hmbird_task_can_run_on_rq` 的 tracepoint
  原型按 17.0 内嵌源码改成 `(struct scx_dispatch_q *, struct task_struct *)`
  与 `(struct task_struct *, struct rq *)`；`hb_sched_switch` 收敛成
  `(u32, task *, task *)`。上一版猜成 `(task, task)`，verifier 报
  `hb_bpf_dsq_first_task args#0 expected ... scx_dispatch_q but R1 has ... task_struct`。
- 模块服务改为 `oneshot`，manager 失败只安静退出一次；run.log >4MB 自动滚到
  `run.log.1`，不再每 5s 刷 2MB。
- 17.0 multimedia 的 `curr_table[new_index]` 在 6.6 verifier 报 unbounded
  （-13）；打包器把内嵌 BPF 4 处 clamp 改成“分支之后再 spill”，让
  multimedia skeleton 也能过。换 OTA 的 libhmbirdm.so 需重新核对这 4 个
  32B 序列（打包器会 fail-loud）。
- verify_hmbird.sh：`content query` 显式 `< /dev/null`，避免 stdin 执行被
  截断；governor=hmbird 时补 `policyN/hmbird/soft_freq_min_ua` 检查。

验证时先看 `/data/adb/modules/hmbird_userspace/run.log` 最后一次 start：

- `0.2-r0` / `17.0 libhmbirdm.so` 开头 = 装的是 17.0 模块；
- `failed to find kernel BTF type ID of 'hmbird_uclamp_ctrl_update'` 等 =
  内核缺 17.0 tracepoint；
- `not found in kernel or module BTFs` / `unknown kfunc` = 缺 17.0 kfunc；
- `load_ret=1`（`/proc/oplus_hmbird/scene_stat`）与 `scx_enabled=1` 才是
  BPF 调度器加载/挂载成功；只看到 manager 注册不算生效。
