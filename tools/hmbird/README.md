# tools/hmbird：风驰运行期判定与用户态模块

## verify_hmbird.sh

只读体检脚本，用来回答“hmbird 现在有没有真正生效”。它只执行 `getprop`、
`cat`、`ls`、`grep`、`dmesg`、`ps`，不写 sysctl、不加载模块、不启动/停止服务、
不重启。

不需要先 push 到手机，直接通过 stdin 以 root 执行：

```bash
adb shell su -c 'sh -s' < tools/hmbird/verify_hmbird.sh
```

也可以在手机上的 root shell 里执行（先 `adb push` 到 `/data/local/tmp` 再由
用户自己决定，本工具不替用户推送）。

输出按链路分组：内核 → DTBO → 内置 hmbird_II → 内核代际 → 调速器 → 用户态调度器 →
sched_ext/场景 → 结论。每项 `[PASS]/[FAIL]/[WARN]`，退出码 0 表示内核侧与用户态
调度器都在位，1 表示至少一环缺失。17.0 模块还会检查 4 个新节点、7 个新 kfunc
与 stub 的 `/data/adb/hm` 路径；governor 不是 hmbird 时
`policyN/hmbird/soft_freq_min_ua` 未实例化，只报 WARN 不判失败。脚本内所有会
读 stdin 的子命令（如 `content query`）都显式 `< /dev/null`，避免通过
`adb shell su -c 'sh -s'` 喂脚本时吃掉剩余脚本。

“内核代际”读 run.log 里最后一次 `start hmbird manager` 之后的内容：出现
`Cannot find member cgroup_init in kernel BTF` / `-95` 就说明设备跑的还是修
cgroup_init 之前的旧 AK3；`not found in kernel or module BTFs` 则说明还是旧 =m
内核。`uname -r` 在不同构建之间不变，不能拿它判断是否刷了新的 AK3。

判定依据和真机实测记录见 `patch/sched_ext/RUNTIME.md`。

### governor 权限（2026-12-12）

真机上 manager 的 `setGovernor` 在 `policy0/scaling_governor` 报
`Permission denied`（manager 以 `u:r:ksu:s0` root 运行）。模块模板现在带两处
修复：

- `run.sh` 启动 manager 前把 `policy*/scaling_governor` `chmod 0666`；
- 模块根目录 `sepolicy.rule`：
  `allow ksu sysfs_devices_system_cpu:file { open read write getattr setattr };`
  （只放开 cpufreq sysfs，不放宽整个 sysfs；这类访问在 Android 策略里常是
  `dontaudit`，所以 logcat 里看不到 avc）。

`sepolicy.rule` 由 KernelSU/BakaSU 在 post-fs-data 阶段合并，manager 在
`sys.boot_completed=1` 才启动，时序上够。若仍 `Permission denied`，先确认
设备上装的是新版 `hmbird_userspace` 模块并重启，不要手改 sysfs 权限。

## build_userspace_module.py

把一加 15 固件里的 hmbird 用户态插件打成 KernelSU 模块。支持两代：

| 版本 | 需要的文件 | 模块里的插件 | 选择方式 |
|---|---|---|---|
| 16.0 | `system_ext/bin/oplusHmbirdBpfManager`、`libhmbird_v1.so`、`libhmbird_v2.so` | `lib/libhmbird_v1.so` + `lib/libhmbird_v2.so` | `persist.sys.oplus.hmbird.force_version_num` |
| 17.0 | 17.0 的 `system_ext/bin/oplusHmbirdBpfManager`（14KB stub）、`vendor.oplus.hmbird.apex/lib64/libhmbirdm.so` | `lib/libhmbirdm.so` | 无版本切换，固定 APEX 插件 |

取文件（需要 payload 解包工具 + erofs-utils）：

```bash
unzip -p /path/PLK110_16.0.10.502.zip payload.bin > payload.bin
payload-dumper-go -p system_ext -o ota payload.bin       # 或任意 payload dumper
fsck.erofs --extract=ota/se ota/system_ext.img
```

16.0：

```bash
python3 tools/hmbird/build_userspace_module.py \
  --manager ota/se/bin/oplusHmbirdBpfManager \
  --lib-v1  ota/se/lib64/libhmbird_v1.so \
  --lib-v2  ota/se/lib64/libhmbird_v2.so \
  --out     out/hmbird-userspace-16
```

17.0：

```bash
python3 tools/hmbird/build_userspace_module.py \
  --manager17    ota17/se/bin/oplusHmbirdBpfManager \
  --lib-hmbirdm  ota17/apex_hm/libhmbirdm.so \
  --out          out/hmbird-userspace-17
```

### 17.0 的路径问题

17.0 stub 里写死两条路径：

```text
/apex/vendor.oplus.hmbird/lib64/libhmbirdm.so
/system_ext/lib64/libhmbirdm.so
```

realme 两个都没有，且 `/system_ext` 是只读 EROFS，模块无法往里面放
`libhmbirdm.so`。打包器把第二条字符串**等长**改成
`/data/adb/hm/libhmbirdm.so`（只改 .rodata 字符串，不动代码/依赖），
`post-fs-data.sh`/`run.sh` 启动前把插件复制到该路径。APEX 路径保持原样，
设备上不存在时会自动回退。

模块做的事：

- 16.0：`bin/oplusHmbirdBpfManager` + `lib/libhmbird_v1.so` + `lib/libhmbird_v2.so`；
  17.0：`bin/oplusHmbirdBpfManager`（路径已改）+ `lib/libhmbirdm.so`；
- `initrc/hmbird_userspace.rc` 在 `sys.boot_completed=1` 起一个
  `seclabel u:r:ksu:s0` 的 `oneshot` 服务（realme 策略没有
  `oplusHmbirdBpfManager` 域，不能直接 start 原厂服务），并声明原厂同款
  `HmbirdBpfManager` socket；`oneshot` 保证 manager 失败时只退出一次，
  不会被 init 每 5s 拉起刷日志；
- 16.0 `run.sh` 用 `LD_LIBRARY_PATH` 指向模块 lib 目录后 exec manager；
  17.0 `run.sh` 先把 `libhmbirdm.so` 复制到 `/data/adb/hm/`，再 exec 改过路径的 stub；
- 16.0 `post-fs-data.sh` 钉 `persist.sys.oplus.hmbird.force_version(_num)`；
  17.0 `post-fs-data.sh` 钉 `sys.oplus.hmbird.manager.enable=1` 与
  `sys.oplus.hmbird.manager.start.time.count=1`（17.0 manager 启动 4 次后会
  自锁到重启）；`run.sh` 在 run.log >4MB 时滚到 `run.log.1`；
- `customize.sh` 检查 dtbo `HMBIRD_EXT`、`ext_sched_class`、
  `bpf_iter_bits_new`/`bpf_cpumask_weight`，以及对应版本的 `hb_bpf_*`；
  17.0 还检查 `uclamp_ctrl`/`camera_sub_scene`/`kswapd0_boost`/`params_backup`
  四个新节点。

### 17.0 multimedia BPF 的 6.6 verifier 补丁

17.0 的 `initializeSceneHandlers()` 要求三个 handler 全部 initialize 成功，
multimedia 的 `multimedia_tick` 在 6.6 上会报 `R3 unbounded memory access`
（-13），manager 因此退出。原因是 clang 把 `min(index, 999)` 编成“先 spill
无界 r1 → 分支 → 再 spill 999”，6.6 verifier 把第一个栈槽记成 STACK_MISC。
打包器会把 libhmbirdm.so 内嵌 BPF 的 4 处同款 clamp 改成“分支之后再 spill”
（指令数/语义/BTF.ext 行号不变），匹配不到就拒绝打包。**换 OTA 的
libhmbirdm.so 必须重新核对这 4 个 32B 序列**，不能用旧补丁硬套。

**回退**：16.0 与 17.0 用同一个模块 id `hmbird_userspace`，在 KernelSU 管理器里
直接安装另一个版本的 zip 覆盖即可；卸载模块会停服务并清 `/data/adb/hm/libhmbirdm.so`。
两个 zip 建议都留在 kit 目录里。**未在真机验证**：17.0 manager 在
`u:r:ksu:s0` 下能否加载 BPF、仓库补的 7 个 kfunc/6 个 tracepoint 是否足够，
都要刷入后看 `/data/adb/modules/hmbird_userspace/run.log` 与 `dmesg`。

## 测试

```bash
python3 -m unittest discover -s tools/hmbird -p 'test_*.py'
sh -n tools/hmbird/verify_hmbird.sh
```
