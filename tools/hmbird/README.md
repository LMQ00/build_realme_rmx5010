# tools/hmbird：风驰运行期判定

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

把一加 15 **16.0** 固件里的 hmbird 用户态插件打成 KernelSU 模块，用来补上
realme 原厂缺失的 `libhmbirdm.so`/插件。16.0 没有 APEX，插件在
`system_ext/lib64/libhmbird_v1.so`（以及 `libhmbird_v2.so`）；17.0 才改成
`vendor.oplus.hmbird.apex` 里的 `libhmbirdm.so`。

取文件（需要 payload 解包工具 + erofs-utils）：

```bash
unzip -p /path/PLK110_16.0.10.502.zip payload.bin > payload.bin
payload-dumper-go -p system_ext -o ota payload.bin       # 或任意 payload dumper
fsck.erofs --extract=ota/se ota/system_ext.img
```

打包：

```bash
python3 tools/hmbird/build_userspace_module.py \
  --manager ota/se/bin/oplusHmbirdBpfManager \
  --lib-v1  ota/se/lib64/libhmbird_v1.so \
  --lib-v2  ota/se/lib64/libhmbird_v2.so \
  --out     out/hmbird-userspace
```

manager 的 DT_NEEDED 同时要 `libhmbird_v1.so` 和 `libhmbird_v2.so`，所以两个
库都必须传、都会打进模块；`--version`（默认 2）只决定 `force_version_num`
选哪个插件。v2 需要内置 hmbird_II 的 8 个 `hb_bpf_*`，`customize.sh` 会逐个检查
它们是否在 `/proc/kallsyms` 里。

模块做的事：

- `bin/oplusHmbirdBpfManager` + `lib/libhmbird_v1.so` + `lib/libhmbird_v2.so`
  放模块目录，不写分区；
- `initrc/hmbird_userspace.rc` 在 `sys.boot_completed=1` 起一个
  `seclabel u:r:ksu:s0` 的服务（realme 策略没有 `oplusHmbirdBpfManager` 域，
  不能直接 start 原厂服务），并声明原厂同款 `HmbirdBpfManager` socket；
- `run.sh` 用 `LD_LIBRARY_PATH` 指向模块 lib 目录后 exec manager；
- `post-fs-data.sh` 钉 `persist.sys.oplus.hmbird.force_version(_num)`；
- `customize.sh` 检查 dtbo `HMBIRD_EXT`、`ext_sched_class`、
  `bpf_iter_bits_new`/`bpf_cpumask_weight`，以及 v2 的 8 个
  `hb_bpf_*`（缺了说明内核还是旧版，hmbird_II 没编进来）。

**未在真机验证**：服务能不能在 `u:r:ksu:s0` 下 exec `/data` 里的 manager、
libbpf 加载 struct_ops 是否被策略拦截，都要刷入后看
`/data/adb/modules/hmbird_userspace/run.log` 与 `dmesg`。失败时先删模块重启，
不要把它当“已验证可用”。

## 测试

```bash
python3 -m unittest discover -s tools/hmbird -p 'test_*.py'
sh -n tools/hmbird/verify_hmbird.sh
```
