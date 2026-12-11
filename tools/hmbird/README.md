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
调度器都在位，1 表示至少一环缺失。

“内核代际”读 run.log 里最后一次 `start hmbird manager` 之后的内容：出现
`Cannot find member cgroup_init in kernel BTF` / `-95` 就说明设备跑的还是修
cgroup_init 之前的旧 AK3；`not found in kernel or module BTFs` 则说明还是旧 =m
内核。`uname -r` 在不同构建之间不变，不能拿它判断是否刷了新的 AK3。

判定依据和真机实测记录见 `patch/sched_ext/RUNTIME.md`。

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
  `seclabel u:r:ksu:s0` 的服务（realme 策略没有 `oplusHmbirdBpfManager` 域，
  不能直接 start 原厂服务），并声明原厂同款 `HmbirdBpfManager` socket；
- 16.0 `run.sh` 用 `LD_LIBRARY_PATH` 指向模块 lib 目录后 exec manager；
  17.0 `run.sh` 先把 `libhmbirdm.so` 复制到 `/data/adb/hm/`，再 exec 改过路径的 stub；
- 16.0 `post-fs-data.sh` 钉 `persist.sys.oplus.hmbird.force_version(_num)`；
  17.0 `post-fs-data.sh` 钉 `sys.oplus.hmbird.manager.enable=1` 与
  `sys.oplus.hmbird.manager.start.time.count=1`（17.0 manager 启动 4 次后会
  自锁到重启）；
- `customize.sh` 检查 dtbo `HMBIRD_EXT`、`ext_sched_class`、
  `bpf_iter_bits_new`/`bpf_cpumask_weight`，以及对应版本的 `hb_bpf_*`；
  17.0 还检查 `uclamp_ctrl`/`camera_sub_scene`/`kswapd0_boost`/`params_backup`
  四个新节点。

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
