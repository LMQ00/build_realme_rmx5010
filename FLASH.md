# RMX5010 刷写清单

当前可开机基线是 **D**：`walt_init_mode=no-exports`，in-tree WALT 代码编进
vmlinux 但**不导出同名符号、不注册 initcall**，厂商 `sched-walt.ko` **原样
stock、不空心化**，`hmbird_II` 内置，用户态用一加 15 17.0 manager。需要可验收
整包（dtbo + D 内核 + 17.0 用户态 + feeder + 文档 + sha256 自证）时用：

```bash
python3 tools/flash/build_accept_kit.py \
  --stock-dtbo /path/dtbo.img \
  --ak3 /path/AK3_..._walt-no-exports_BakaSU.zip \
  --hmbird-userspace /path/hmbird_userspace_ksu-6.6.118-17.zip \
  --lz4-ksu /path/lz4kds-ksu-6.6.118.zip \
  --feeder-module /path/hmbird_feeder_ksu-6.6.118.zip \
  --dtc /path/dtc \
  --out out/rmx5010-hmbird-kit-d-accept
```

`build_flash_kit.py` 仍是通用组装器，但它不校验 D 身份；只做通用包时用：

```bash
python3 tools/flash/build_flash_kit.py \
  --stock-dtbo  /path/dtbo.img \
  --ak3         /path/AK3_<ksuver>_realme_GT7pro_BakaSU.zip \
  --hmbird-userspace /path/hmbird_userspace_ksu-6.6.118-17.zip \
  --lz4-ksu     /path/lz4kds-ksu-6.6.118.zip \
  --out         ./out/rmx5010-hmbird-kit
```

要求：

- D AK3 必须带 `hmbird_builtin.txt`，且 `walt_init_mode=no-exports`、
  `walt_vendor_ko=stock`；`build_accept_kit.py` 会逐项拒绝 E/full/init-only 等。
- `dtbo.img` 用设备当前 ROM 的原厂镜像；输出整分区 25,165,824 字节，保留
  `0x703000` 的 AVB0 尾部、更新 AVB 尺寸/摘要。D 基线 dtbo 的 sha256 是
  `9364ec93e092d8b684e8995dd70e0d8f9c055b5f99c21ad697e317d6c6ea22a1`。
- hmbird_II 已编进内核，清单里不再有独立 hmbird_II 模块；只需用户态
  `hmbird_userspace_ksu-*.zip`。17.0 模块用 `-17.zip`。
- 生成的 `FLASH.md` 会带本次产物的 sha256 与逐分区步骤；以生成版为准。

## WALT：D 保留厂商 KO，in-tree 只编不接管

**不要把本节的 D 判据和旧 full/in-tree 包的判据混用。** D 的实测状态是：

```bash
adb shell 'su -c "grep ^sched_walt /proc/modules"'     # 在，Used by 非 0（D 实测 12；holder 10 个）
adb shell 'su -c "ls /proc/sys/walt | wc -l"'            # 约 83（80 knob + 3 目录）
adb shell 'su -c "cat /proc/sys/walt/sched_ravg_window_hmbird; cat /proc/sys/walt/sched_ravg_window_nr_ticks"'  # 0 / 4
adb shell 'su -c "dmesg | grep -E \"vendor copy loaded without init|walt: init registered\""'  # 都应为空
adb shell 'su -c "cat /sys/devices/system/cpu/cpufreq/policy0/scaling_available_governors"'   # 含 walt 与 hmbird
```

- D 的 `/proc/sys/walt` 里**没有** `sched_ravg_window`（原厂也没有）；旧
  `build_flash_kit.py`/旧 D 包 FLASH 里的 20000000 判据是错的，不要再用。
- 如果 `sched_walt` 不在、或 `Used by=0`、或 dmesg 出现
  `vendor copy loaded without init`，说明刷到的不是 D（E 空心化 / full 接管 /
  旧包），不要继续 attach。
- E（`_walt-no-exports-hollow`）把厂商 KO 的 init 清空后 WALT 永不初始化，
  consumer 早期访问零状态，卡第一屏；full/init-only/skip-cycle-wait/
  compile-only/segmented 也都卡。这些只作为诊断变体，不作为刷机候选。
- attach 后的稳定/崩溃判据：看
  `/data/persist_log/backup/SYSTEM_LAST_KMSG.txt`，**不要**用 pstore 损坏副本和
  `persist...panic.count`；场景投喂与失败映射见 D 验收包里的 `VERIFY.md`。
- 判别变体 D/E/F（`_walt-no-exports`/`_walt-no-exports-hollow`/
  `_walt-crc-align`）的预期不同：D 的厂商 KO 完全 stock（`Used by` 非 0、没有
  `vendor copy loaded without init`），E 则没有任何 WALT 导出提供者
  （`/proc/sys/walt` 不存在）。每个包的 `FLASH.md` 会按包内
  `hmbird_builtin.txt` 自动改写 §4.1 判据；上机顺序、判定表与下一步见
  `patch/walt612/WALT_VERIFY.md` §0.4。

## 场景：系统不发 type=1，用 feeder

系统 `sys_hummingbird_scene_config.xml` 里只有相机 `burstcapture`(90) 是
`hmbird state=true`，4K60(50) 是 false；游戏场景不在表里，framework 也从不发
`type=1`。**云控路径**：`enable_hmbird_ext=true` 的新内核把启动命令行
`oplusboot.prjname` 伪装为 `24831`（一加15），让 COSA 按一加15 下发游戏
云控配置，stock gameopt 才会自己发 `hmbird_game` 的 type=1/9/2；用
`getprop ro.boot.prjname` 确认是 24831，并先停掉本地 feeder 守护，避免
双路投喂；依据/判据/风险见 `patch/sched_ext/CLOUD_CONTROL.md`。
需要手动验证或云控未下发时，用
`tools/hmbird/feeder/` 打出的 `hmbird_feeder` KernelSU 模块：

```bash
python3 tools/hmbird/build_feeder_module.py \
  --javac javac \
  --d8 "$ANDROID_HOME/build-tools/36.0.0/d8" \
  --android-jar "$ANDROID_HOME/platforms/android-36/android.jar" \
  --out tmp/feeder

# 手机装模块后
su -c 'sh /data/adb/modules/hmbird_feeder/feeder.sh status'
su -c 'sh /data/adb/modules/hmbird_feeder/feeder.sh attach 60'
# attach 先启动后台 type=9 HMBIRD_SCENE_HEARTBEAT 心跳再发 type=1，6 s 观察窗通过才返回
su -c 'sh /data/adb/modules/hmbird_feeder/feeder.sh load 3'
su -c 'sh /data/adb/modules/hmbird_feeder/feeder.sh exit'
```

成功判据：`attach` 输出 `[PASS]`；`scene_stat` 的 `hmbird_II attach_ret=1`、
`scx_enabled=1`、governor 切到 `hmbird`，`status` 的客户端心跳 `count_ok` 持续
增长、`last_ok` ≤2 s；attach 窗口内普通 shell/logcat 不被饿死、
`manager_hb_stat` 的 `feed_count` 递增且 2.5 s 无 `TIMEOUT`、60 s 不自动 detach；
`exit` 输出 `bpf_status=4 (detach)`、`detach_ret=1`、`scene.attached=none`、
`scx_enabled=0`、governor 回 `walt`。仍 5 s 自动 detach 时按 `VERIFY_D.md`
区分客户端心跳与内核心跳 `manager_hb_stat` 的 `feed_count`/`timeout_count`，
并确认 AK3 是带 idle-kick 修复的新内核；不要误判成内核回滚。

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
