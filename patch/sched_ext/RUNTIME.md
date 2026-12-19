# hmbird 运行期：谁在什么场景调用它，以及现在到底有没有生效

本文回答两个问题，并给出可复现的判定方法：

1. 已经刷进去的 `hmbird` 调速器现在有没有作用？
2. 什么场景会调用 hmbird？

结论先行（2026-12-10，RMX5010 真机只读采集）：

- **内核侧在位**：6.6.118 + `CONFIG_SCHED_CLASS_EXT=y`、`ext_sched_class`、`HMBIRD_EXT`
  dtbo、**内置** `hmbird_II`（`CONFIG_OPLUS_BSP_SCHED_EXT=y`）、`/proc/sys/hmbird_II`、
  `/proc/sys/hmbird_Camera` 都在，`hmbird` governor 已注册。
- **内置化修掉了上一轮的 kfunc/模块 BTF 阻断**：run.log 不再报
  `hb_bpf_* ... not found in kernel or module BTFs`，三个 skeleton 现在只剩
  `Cannot find member cgroup_init in kernel BTF` / `-95`。
- **剩余原因是内核代际，不是用户态**：当前 boot（09:14 启动）跑的是修
  `cgroup_init` 之前的 AK3；修 cgroup_init 的提交 09:17/09:34 才落，CI run
  48458884448（10:49 产出，AK3 sha256 `b05731…`）才带新内核。设备还没刷这版。
- **运行期仍未生效**：`scaling_governor=walt`、`hmbird_manager_register=none`、
  `scx_enabled=0`、`oplusHmbirdBpfManager` 不在、没有 BPF struct_ops；
  `hmbird_enable` 进不了 `HMBIRD_II_SCENE`，governor 也不参与调频。
- **旧 hmbird_II KSU 侧载模块已不在 `/data/adb/modules`**；`/vendor_dlkm/lib/modules` 的原厂
  `oplus_bsp_sched_ext.ko` 还在 `modules.load` 里，但没加载（无模块 BTF、无 `sections`），
  不影响内置实现。
> 只读验证命令：`adb shell su -c 'sh -s' < tools/hmbird/verify_hmbird.sh`
> （脚本只读，不写 sysctl、不加载模块、不启动服务；2026-12-10 起它会从 run.log
> 判定当前内核是否已带 `cgroup_init`）。

> 2026-12-10 更新：用户已刷入带 struct_ops cgroup 字段的新 AK3，真机重启后
> `run.log` 的 `Cannot find member cgroup_init` / -95 消失；manager 接下来卡在
> v2 的 tracepoint 与 6.6 verifier 子程序语义上，修复见 5.3。

## 0. 首启 bootloop 的根因（2026-12-09 真机反馈）

用户刷 `enable_hmbird_ext=true` 的 AK3 后无限重启、恢复原 boot 才开机。原因不是
dtbo/模块：本分支此前少了 `sl-fix-boot-failure` 的首启修复，内核在 `init`
之前就 panic：

1. `sched_init()` 在 `CONFIG_HMBIRD_SCHED=n` 下仍走
   `BUG_ON(&idle_sched_class != &fair_sched_class + 1 ...)`，ext 类插在
   fair/idle 之间导致类地址不连续；
2. 修掉后 `for_each_class()` 仍会遍历未启用的 `ext_sched_class`，`balance_scx()`
   解引用尚未分配的 `global_dsqs`。

本轮已把三处修复补回本分支（`sched_ext_core.patch` / `sched_ext_hmbird_off.patch`
/ `sched_ext_layout.patch`），并在 CI 加源码断言。**之前下载的 AK3 都会
bootloop，必须用补丁后的新构建重刷**。

## 1. 内核侧调用链

内置 hmbird_II init（`patch/sched_ext/module/main.c:33`，late_initcall）依次做：

```text
hmbird_prepare_and_check()      kallsyms 解析 stop/dl/rt/fair/ext_sched_class，缺一个就 -1
get_hmbird_config_type()        /soc/oplus,hmbird/config_type/type 必须是 HMBIRD_EXT
hmbird_kfunc_register()         注册 hb_bpf_* kfunc（BPF 调度器只能调这些）
hmbird_common_sysctl_init()     /proc/sys/hmbird/common/{hmbird_bpf_log_level,hmbird_manager_register}
hmbird_II_init()                cluster、/proc/sys/hmbird_II、hmbird freqgov、shadow tick、critical task、QoS
hmbird_CameraScene_init()       /proc/sys/hmbird_Camera
hmbird_dfx_init()               /proc/oplus_hmbird
```

其中和“生效”直接相关的只有三条：

1. **manager 注册**：用户态把 pid 写进 `/proc/sys/hmbird/common/hmbird_manager_register`
   （`hmbird_common_sysctl.c:66`），内核把 manager 提到 RT 优先级；读出来是
   `none` 就说明用户态调度器根本没起来。
2. **BPF struct_ops**：用户态 `libhmbirdm.so` 用 libbpf 把 `hmbird_II_ops`
   （`init/enqueue/dispatch/tick/running/stopping/quiescent/exit`）挂到 sched_ext。
   挂上后内核才回调 `android_vh_scx_enabled` / `android_vh_scx_ops_enable_state`。
3. **scene 开关**：BPF 调度器的 `init` 调 `hb_bpf_hmbird_II_init_deinit(true)`
   （`hmbird_kfunc.c:263`），把 `hmbird_enable` 设成 `HMBIRD_II_SCENE` 并置
   `SCX_RQ_BYPASS_HOOK`；此后 `android_vh_task_should_scx` 等 vendor hook 才会把任务
   切进 ext 类、改 cpus_mask、加 slice。**没有这三步，`/proc/sys/hmbird_II` 只是一个
   空控制面。**

调频也是同一条链：BPF 调度器在 window rollover / heavy boost / top-app / camera
boost 时调 `hb_bpf_cpuperf_set()` → 写 `rq->scx.cpuperf_target` 并以
`HMBIRD_CPUFREQ_*_FLAG`（1/2/4/5）调用 `cpufreq_update_util()` →
`hmbirdgov_update_freq()`（`hmbird_II_freqgov.c:586`）→ `hmbird_gov_update_cpufreq()`。
`hmbirdgov_update_freq()` 只处理这 5 个自定义 flag，**不处理 WALT/schedutil 的常规
flag**。所以没有 BPF 调度器时，即使把 `scaling_governor` 改成 `hmbird`，governor
也拿不到有效 perf（`next_raw_freq` 保持初值，被 clamp 到最低频），不是“能跑但效果
差点”，而是**会把频率压在低位**。这一点是代码推断，因本轮对手机只做只读操作，
未在真机上切 governor 验证。

## 2. 用户态调用链

```text
init:
  on boot                         setprop sys.oplus.hmbird.manager.enable 1
  on boot_completed && ro.kernel.version=6.12|6.18
                                  start oplusHmbirdBpfManager
oplusHmbirdBpfManager (system_ext/bin):
  找 linker namespace vendor_oplus_hmbird / /apex/vendor.oplus.hmbird/lib64/libhmbirdm.so
  回退 /system_ext/lib64/libhmbirdm.so
  dlsym hmbird_plugin_main → 跑插件
libhmbirdm.so:
  libbpf 读 /sys/kernel/btf/vmlinux + /proc/kallsyms
  加载内嵌的 3 个 BPF ELF（主调度器 hmbird_II_ops、CameraScene_ops、multimedia_ops）
  写 /proc/sys/hmbird/common/hmbird_manager_register 注册自己
  起 scene manager（CameraScene / multimedia / floatwindow / camera-background）
  场景参数写 /proc/sys/hmbird_II/{coefficient,perf_high_ratio,freq_policy,heavy_boost,...}
             /sys/devices/system/cpu/cpufreq/policyN/hmbird/{soft_freq_min,soft_freq_max,...}
system_server (oplus-services.jar):
  OplusHmbirdService / HIDL vendor.oplus.hardware.hummingbird
  HmBirdWinManager 监听 camera / 小窗 / 后台相机
  attach 时写 persist.sys.oplus.hmbird.bpf.scene.attached=CameraScene
  camera 场景 id 走 CameraSceneId，bundle 里带 hmbird state/fps/phr/freq_policy/coefficient
camera HAL (libcsextimpl.so):
  CamHmbird 写 /proc/sys/hmbird_Camera/cam_thread_set_params（线程级 tid/ops/scene/tag）
```

### 哪些场景会启用 hmbird

| 场景 | 是否启用 hmbird | 触发者 / 证据 |
|---|---|---|
| 开机常驻 | manager 启动后才有 | init rc：`sys.boot_completed=1` + 内核版本匹配（6.6 不匹配） |
| 相机连拍/无影抓拍 `id=90 burstcapture` | **是**：`hmbird state=true` | `/system_ext/etc/sys_hummingbird_scene_config.xml`：`fps=30 phr=50,100 freq_policy=1,0 busy_pct=100`；注释明确写“无影抓拍（照片模式连拍，HAL description=burstcapture）”，不是“迅驰闪拍” |
| 相机 4K60 录像 `id=50 video_4k60` | **否**：`hmbird state=false`，只下发 CPU/MTL/频率参数 | 同一 XML：`bpf=1` 但 `hmbird state=false fps=60 phr=1,80,100` |
| camera 线程级提频/隔离 | 取决于 manager 是否起 | Camera HAL `libcsextimpl.so` 的 `CamHmbird` 写 `/proc/sys/hmbird_Camera/cam_thread_set_params`；本仓库模块没有这个入口 |
| 小窗 / 后台相机 / 悬浮窗 | 取决于 manager 是否起 | system_server `HmBirdWinManager`（`FLAG_HMBIRD_WIN`、`HmbirdWinInfoManager`），`oplus-framework.jar` / `oplus-services.jar` |
| multimedia 子场景 | 取决于 manager 是否起 | `libhmbirdm.so` 的 `multimedia_*` struct_ops + `/proc/sys/hmbird_Camera/camera_sub_scene` |

注意：`hmbird state=false` 的场景按配置语义会清掉 `hmbird_enable`（见
`hb_bpf_hmbird_II_init_deinit(false)`），不能算“调用 hmbird”；4K60 只是用
`bpf=1` 走 CPU/MTL 参数。真正会把 hmbird 调度打开的是 `state=true` 的场景
（当前 XML 里只有 burstcapture）。

这些场景全部依赖 manager 先启动并加载 BPF 调度器；manager 不在时，
写场景配置、写 `/proc/sys/hmbird_Camera`、system_server attach 场景都不会让
`hmbird` 真正参与调度/调频。

## 3. 真机现状（2026-12-10 11:10，只读采集）

```text
uname -r                 6.6.118-android15-8-g9bc34d5b0c79-abogki537459655-4k
ro.kernel.version        6.6
uptime / boot            7039s，约 09:14 启动（CI 48458884448 的 AK3 10:49 才产出）
dtbo                     version_type=HMBIRD_OGKI  config_type=HMBIRD_EXT
hmbird_II                内置：无 /sys/kernel/btf/oplus_bsp_sched_ext、无 sections；
                         /sys/module/oplus_bsp_sched_ext 只有 uevent/version
vendor_dlkm              modules.load 含原厂 oplus_bsp_sched_ext.ko，但 /proc/modules 里没有（没加载）
/proc/sys/hmbird_II      存在（.../scx_enabled=0，hmbird_debug=0）
/proc/sys/hmbird_Camera  存在（8 项，仍无 cam_thread_set_params）
governor                 policy0/policy6 都是 walt；available 含 hmbird；policy0/hmbird 不存在
manager                  hmbird_manager_register=none；manager_pid 每次启动被写成新 pid，进程随即退出
用户态模块                hmbird_userspace 在跑，run.sh 每 5s 起一次 manager（1402 次启动，4206 条 cgroup_init 错误）
run.log                  三个 skeleton 都是 `Cannot find member cgroup_init in kernel BTF` / -95；
                         已无 `hb_bpf_* not found` 与模块 BTF -22
kit AK3                  sha256 b05731cc…（与 CI run 48458884448 的 artifact 字节一致），尚未刷入
```

`/proc/oplus_hmbird/scene_stat` 里三套 ops 都是 `load_ret=-6`，`hmbird_II` 未 attach；
`/proc/sys/hmbird_Camera/boost_enable=0`，相机场景没有 manager 驱动。
`tools/hmbird/verify_hmbird.sh` 的判定输出：`PASS=14 FAIL=5 WARN=5`，退出码 1，
新增“内核代际”一节会明确报“旧 AK3：BTF 缺 cgroup_init”。

结论：**这一轮不是再改内核，而是把已经带 cgroup_init 的 AK3 刷进去**。刷入后
run.log 里的 `cgroup_init`/`-95` 应消失；若还在，说明刷的不是本 kit 的 AK3，或
libbpf 又报了别的 struct_ops 成员缺失（按同样方法看 run.log）。

## 4. 16.0 与 17.0 用户态对比：16 是不是硬前提

手上现在有两份一加 15 固件，解出来的用户态组件完全不同：

| | 16.0.10.502（PLK110 / ColorOS 16） | 17.0.1.201（PLK110 / ColorOS 17） |
|---|---|---|
| 插件载体 | `system_ext/lib64/libhmbird_v1.so`、`libhmbird_v2.so` | `vendor.oplus.hmbird.apex` 里的 `libhmbirdm.so` |
| manager | 18.7 KB，自带 v1/v2 双版本选择 | 只认 APEX/`libhmbirdm.so` 路径 |
| 版本选择 | `ro.sys.oplus.hmbird_bpf.version` / `persist.sys.oplus.hmbird.force_version`，检测失败默认 V1 | APEX namespace，回退 `/system_ext/lib64/libhmbirdm.so` |
| BPF 调度器 | v1/v2 都有 `hmbird_II_ops`、`multimedia_ops`、`CameraScene_ops`；**v2 多 `hmbird_create_pcp_dsq`/`pcp_dsqc_id_to_idx`/`scan_timeout_dsqs`/`cpu_cluster_id`/`btf_hb_sched_switch`，v1 只有 `switch_systrace_c`** | 同样三套，另有 17 新增的 camera subscene/uclamp/feature_params 等 |
| 对仓库 16.0 模块的 `hb_bpf_*` 缺口 | **v1：0 个**；v2：8 个 | 15 个 |
| 对 6.6.118 的核心 kfunc 缺口 | `bpf_iter_bits_{new,next,destroy}` + `bpf_cpumask_weight` | 同左 |
| 新特性 | v2 多 per-CPU DSQ/超时扫描 + feature/busy_pct 调参 | 再多 camera subscene、uclamp_ctrl、feature_params、dispatch_enqueue_locked、task_can_run_on_rq 等 |
| 依赖库 | libbpf_full、libostatslog、libbase/cutils/c++ 等，realme 上都有 | `libqti-perfd-client_system.so` 在 realme 的 `/system_ext/lib64` 里也有（2026-12-09 真机实测），不是差异点 |

判断依据：

1. **16 不是内核硬要求，硬要求是 kfunc ABI 对齐。** 16.0 v1 用到的 34 个
   `hb_bpf_*` 与本仓库 16.0 模块的 `BTF_ID_FLAGS` 集合完全一致（差集为空），
   13 个 `scx_bpf_*` 也都在回移的 `ext.c` 里；所以 16.0 v1 是“不用改模块就能对齐”
   的版本，这才是上一轮建议 16 的真正原因，不是内核只支持 16。
2. **16.0 v1 和 v2 不是“只差调参”。** 三套 struct_ops 都在，但 v2 的
   `hmbird_II_ops`/`CameraScene_ops` 里多了 per-CPU DSQ
   （`hmbird_create_pcp_dsq`、`pcp_dsqc_id_to_idx`）、超时扫描
   （`scan_timeout_dsqs`）、`cpu_cluster_id`、`btf_hb_sched_switch`，v1 只有
   `switch_systrace_c`；v2 还多 `hmbird_feature_update`/`hmbird_busy_pct_update`
   两个 tracing 程序。**这些是调度器内部机制，不是纯调参。**
3. **会不会落后**：会。16.0 v1 落后 v2/17 的 per-CPU DSQ、超时扫描、
   feature/busy_pct 调参，以及 17 的 camera subscene / uclamp_ctrl /
   feature_params / dispatch_enqueue_locked / task_can_run_on_rq。用 16.0 v1
   只能算“能跑起来的基础版”；要追上至少用 16.0 v2（差 8 个 kfunc），要用最新
   就是 17.0（差 15 个 kfunc + 5 个 sysctl）。OnePlusOSS 公开的 sm8850 分支只有
   `sm8850_b_16.0.0_oneplus_15`，对应的正是 v1 这一代；16.0 v2 与 17 的模块源码
   都不公开，补 kfunc 只能从对应 stock KO（17 的是 6.12 二进制）反推语义。
4. **本轮选择：直接上 16.0 v2。** 已在本仓库模块里补上 v2 多用的 8 个
   `hb_bpf_*`（原型按 v2 BPF 对象 BTF 对齐，语义参考 17.0 stock KO 反汇编），
   并加了 `busy_pct`/`feature`/`scx_enabled`/`qos_min_boost_khz` 四个
   `/proc/sys/hmbird_II` 入口；用户态构建器默认打 `libhmbird_v2.so`。这样跳过
   v1 基线，直接对齐“带 per-CPU DSQ/超时扫描”的 v2。降级项见 5.1。

## 5. 继续移植的步骤（按依赖顺序）

1. **核心 kfunc 回移（已做）**：`patch/sched_ext/bpf_core_kfuncs.patch` 给
   6.6.118 补 `bpf_iter_bits_{new,next,destroy}`（`KF_ITER_NEW/NEXT/DESTROY`）
   和 `bpf_cpumask_weight`（`KF_RCU`），CI 在 `out/System.map` 里断言四个符号。
2. **v2 内置 kfunc（本轮已做）**：8 个 `hb_bpf_*` 已进
   `patch/sched_ext/module/hmbird_kfunc.c`，随 `CONFIG_OPLUS_BSP_SCHED_EXT=y`
   编进 vmlinux；CI 用 `System.map` 断言符号。
3. **整分区 dtbo**：给真机的 dtbo 必须是 25,165,824 字节，保留 `0x703000`
   的 AVB0 尾部，并把 AVBf.original_image_size 与 dtbo hash descriptor 的
   image_size/摘要更新到新 total_size（`--pad-to auto` 已处理）；只用
   7.35 MB 的 total_size 镜像会丢尾部，可能不开机。签名不重签，设备必须
   已关闭 AVB 验证。
4. **用户态 16.0 v2**：从 16.0.10.502 的 `system_ext` 取
   `bin/oplusHmbirdBpfManager` 与 `lib64/libhmbird_v1.so`、`libhmbird_v2.so`，
   用 KernelSU 模块在开机后启动 manager。**manager 的 DT_NEEDED 同时要 v1/v2，
   两个库都必须装**；`--version 2` 只决定 force_version。realme 侧还有：
   - realme 的 `oplusHmbirdBpfManager.rc` 只在 `ro.kernel.version=6.12/6.18`
     启动，6.6 不会触发；需要模块自己的 initrc 在 `sys.boot_completed=1`
     起一个服务。
   - realme 的 SELinux 策略里有 `opluscvt_socket`，但**没有
     `oplusHmbirdBpfManager` 域**（`grep` plat/system_ext/vendor sepolicy 都是 0）
     所以不能直接 `start oplusHmbirdBpfManager`；要用 `seclabel u:r:ksu:s0`
     的自定义服务，或补策略。
   - v1/v2 两个库都不在 realme 分区里；用 wrapper 服务设
     `LD_LIBRARY_PATH=<模块目录>/lib`，manager 从模块目录执行，避免给只读
     `/system_ext` 加文件的 bind mount 问题。
   - 原厂 rc 的 `setprop sys.oplus.hmbird.manager.enable 1` 和 CameraScene
     时给 policy0/6 `soft_freq_min` 的 chmod 要在模块里补上，否则插件可能
     不启用或写 sysfs 被拒。
   这一层已经落成 `tools/hmbird/build_userspace_module.py`（从 16.0 的
   `system_ext` 取 manager + v1 插件打成 KernelSU 模块），但按本轮约束只做了
   静态检查，服务能否在 `u:r:ksu:s0` 下启动、libbpf 能否过策略，仍需真机刷入
   验证。
5. **验收**：`/proc/sys/hmbird/common/hmbird_manager_register` 不再是 `none`
   （内核打印的是 `comm`，只有 15 字节，实际形如 `oplusHmbirdBpfM <pid>`，
   不要 grep 完整进程名）；`scaling_governor=hmbird`；
   `/proc/oplus_hmbird/manager_info` 有记录；进相机 burstcapture（90，非 4K60）
   或游戏场景看 `/proc/oplus_hmbird/scene_stat` 与 `policyN/hmbird/soft_freq_*`。
6. **再升级**：17.0（15 个 kfunc + 5 个 sysctl + APEX 依赖），在 v2 真机跑通后再说。

### 5.1 v2 kfunc 的实现与降级项

| kfunc | 本轮实现 | 说明 |
|---|---|---|
| `hb_bpf_cfg_busy_pct_get` | 读全局 `hb_busy_pct`（默认 100） | 新 sysctl `/proc/sys/hmbird_II/busy_pct` |
| `hb_bpf_cfg_hmbird_feat_get` | 读全局 `hb_hmbird_feat`（默认 0） | 新 sysctl `/proc/sys/hmbird_II/feature` |
| `hb_bpf_task_prio_type` | 按 sched_class + `p->prio < MAX_RT_PRIO` + ux/vip 返回 0/1/2/3/4/7/8 | ux/vip 仍是 6.6 的安全桩，5/6/9/10 不会出现 |
| `hb_bpf_get_topapp_boost_tbl` | 加锁拷贝 0..2 条表项；表由 `/proc/sys/hmbird_II/topapp_boost` 写入 | 2026-12-15 起已接真实 sysctl，不再是恒空 |
| `hb_bpf_get_hmbird_feature_param` | 读 `preempt_protect_threshold`（默认 100000，范围 0..1000000） | 由 `hmbird_feature_ctl_params/preempt_protect_threshold` 写入并触发 trace |
| `hb_bpf_get_allow_mask` | 返回 mask_type 0/1/2；prefer_cluster / taskset_affinity 写 affinity_mask | setaffinity 的 mask1 路径未接（见 5.11 残留限制） |
| `hb_bpf_kick_cpu_if_idle` | 调 `scx_kick_cpu_if_idle()` → `scx_bpf_kick_cpu(cpu, SCX_KICK_IDLE)` | 通过 irq_work 延迟取目标 rq 锁并 `resched_curr()`，避免 enqueue 持锁路径嵌套 rq 锁；见 [SCX_DISPATCH_STARVE.md](SCX_DISPATCH_STARVE.md) |
| `hb_bpf_lpm_disallow_touch` | 置 `per_cpu(hb_lpm_disallow_jiffies, cpu)=jiffies`，由 WALT `sched_lpm_disallowed_time` 经 `android_vh_scx_sched_lpm_disallowed_time` 消费 | 消费 hook 已补，见 5.11 |
| `hb_bpf_sched_hook_excuting` | `preempt_disable_notrace()` + per-CPU 标记 + `preempt_enable_notrace()` | 与 17.0 反汇编一致 |
| `hb_bpf_boost_soft_min_freq` | 空实现 | 相机软最低频 boost 未搬；相机提频仍走 `hb_bpf_cpuperf_set` |

新增 sysctl `scx_enabled` 映射 `__hb_ops_enabled`（0/1，只读 0444，与 17.0
stock 一致），v2 插件用它判断调度器是否已启用；`qos_min_boost_khz` 只存储，
避免插件写入口失败。

**注意**：`boost_soft_min_freq` 空实现、`qos_min_boost_khz` 只存不用、
`sched_hook_excuting` 的 per-CPU 标志模块内无读者，意味着 v2 的相机软最低频
与 LPM 频率联动仍未完整生效；`topapp_boost`/`lpm_disallow_window`/`prefer_*`/
`taskset_affinity`/`boost_uclamp` 与 `hmbird_feature_ctl_params` 已补（见 5.11），
`kick_cpu_if_idle` 已改为 `SCX_KICK_IDLE`；scx 窗口内普通任务不派发的真正
根因是 6.6 core balance 范围漏掉 ext（见 [SCX_DISPATCH_STARVE.md](SCX_DISPATCH_STARVE.md)），
现已由 `put_prev_task_balance()` 的 ext 起点钳位与 balance 循环跳过 fair 修复。验收只能写
“v2 调度器已加载/SCENE 已进/调频链路通”，不能写“v2 已完整生效”。

### 5.2 为什么 hmbird_II 改成编进 vmlinux

2026-12-09 真机刷入独立 `oplus_bsp_sched_ext.ko` 后，manager 能启动，但
`/data/adb/modules/hmbird_userspace/run.log` 里三个 skeleton 全部 -22：

```text
libbpf: btf: type [142790]: referenced type [141768] is not FUNC_PROTO
libbpf: failed to load module [qti_thermal_vendor_hooks]'s BTF object #2: -22
libbpf: extern (func ksym) 'hb_bpf_cfg_coefficient_get': not found in kernel or module BTFs
libbpf: failed to load BPF skeleton 'hmbird_II': -22
```

连老 kfunc 都找不到，说明不是 v2 的 8 个新 kfunc 的问题，而是 libbpf 在加载
vendor 模块 BTF 时被坏模块（qti_thermal_vendor_hooks）打断，hmbird_II 的
模块 BTF 没被纳入解析。内核 BTF 被 sched_ext 回移改动后，stock vendor 模块
的 split BTF 与本内核不再匹配，这个错误会一直存在。

因此本目录改为 `CONFIG_OPLUS_BSP_SCHED_EXT=y`：hmbird_II 的 `hb_bpf_*`
直接进 vmlinux BTF，libbpf 解析 extern 时不再依赖模块 BTF；`main.c` 用
`late_initcall`，等 cpufreq/topology 就绪后再初始化。CI 用 System.map
断言内置符号，刷机包不再有 hmbird_II 模块。

**2026-12-10 真机结果**：内置化生效——run.log 的模块 BTF / `not found in kernel
or module BTFs` 已经消失，只剩 `Cannot find member cgroup_init in kernel BTF`
（-95）。这说明 kfunc 在内核 BTF 里已可见，卡住的是 v2 插件的 `sched_ext_ops`
带 `cgroup_*` 成员，而旧内核按 `CONFIG_EXT_GROUP_SCHED=n` 把这些字段编掉了。
修法见 `63d1200`：`include_linux_sched_ext_ops.h` 无条件保留这些字段（不是打开
EXT_GROUP_SCHED，6.6 没有 `task_group.scx_weight/scx_flags` 编不过），CI 用
`pahole -C sched_ext_ops` 断言 `cgroup_init` 在 vmlinux BTF 里。

设备上这套修复合入前的 boot 早于 10:49 的 AK3，所以真机仍在刷前状态；本 kit 的
AK3 已经和 CI run 48458884448 一致，刷入后这个 -95 才会消失。v2 插件内嵌的
`sched_ext_ops` BTF 是 39 成员/size 424，与本仓库头文件补上 cgroup 字段后的布局
一致，不存在“修了 cgroup_init 又缺下一个成员”的已知差距。

### 5.3 新 AK3 刷入后的 v2 BPF 加载差距（2026-12-10 真机 + 源码）

新 AK3（struct_ops 带 cgroup 字段）刷入、重启后，`run.log` 里的
`Cannot find member cgroup_init` / -95 已经消失；manager 继续加载三套
skeleton，暴露下一层 6.6 与 6.12 的差距：

```text
libbpf: prog 'btf_hmbird_feature_update': failed to find kernel BTF type ID of 'hmbird_feature_update': -22
libbpf: prog 'multimedia_select_cpu': BPF program load failed: Invalid argument
reg type unsupported for arg#0 function hmbird_pick_idle_preempt_cpu_wrapper#643
bpf_rcu_read_unlock is missing
libbpf: failed to load BPF skeleton 'hmbird_II': -22
libbpf: failed to load BPF skeleton 'multimedia': -22
libbpf: failed to load BPF skeleton 'CameraScene': -22
```

三处修复（本轮源码）：

1. **补 tracepoint**：v2 的 `tp_btf/hmbird_feature_update`、
   `tp_btf/hmbird_busy_pct_update` 需要内核有同名 trace event。6.6 回移版
   原先只有 `/proc/sys/hmbird_II/{feature,busy_pct}`，没有 tracepoint；
   在 `module/hmbird_II/trace_hmbird_II.h` 用 `hmbird_cfg_val` 增加两个
   event，并在 `hmbird_II_sysctl.c` 的 sysctl 写入路径触发它们。
2. **子程序指针参数**：`multimedia_select_cpu` 用 map_value 指针调用静态
   子程序 `hmbird_pick_idle_preempt_cpu_wrapper`，6.6 的
   `btf_check_subprog_call()` 只在 `is_global` 时放行，6.12 允许静态子程序
   按 BTF 类型大小检查内存；补丁改为调用参数检查传 `ptr_to_mem_ok=true`。
3. **子程序返回的 RCU 锁**：6.6 在每个 `BPF_EXIT` 上都检查
   `bpf_rcu_read_unlock`，子程序在 `bpf_rcu_read_lock()` 内 return 就报
   missing；6.12 只在最外层（`!curframe`）检查。补丁加 `curframe` 条件。

对应文件：`verifier_subprog_args.patch`、
`module/hmbird_II/trace_hmbird_II.h`、`module/hmbird_II/hmbird_II_sysctl.c`。
这些改动只在源码/本地 Docker 编译层验证过；要等 CI 重建 AK3 并在真机刷入
后才能确认三套 skeleton 是否全部加载。`vendor` 模块的
`btf: type ... is not FUNC_PROTO` / `[tango32] BTF -22` 仍会出现，但 libbpf
只把它当告警继续，不是本轮阻断点。

### 5.4 v2 的 6.6 标量边界差距（2026-12-10 刷 f3e7701c 后）

刷入带 5.3 修复的新 AK3、重启后真机结果：

- `hmbird_manager_register` 从 `none` 变成 `oplusHmbirdBpfM 7149`，manager
  进程存活，`CameraScene` skeleton 加载成功（`/proc/oplus_hmbird/scene_stat`
  里 `CameraScene 2 (load)`）；上一层的 `failed to find kernel BTF type ID`、
  `reg type unsupported`、`bpf_rcu_read_unlock is missing` 都没再出现。
- `hmbird_II` 与 `multimedia` 仍 `-13`，run.log 具体拒绝：
  - `hmbird_II_select_cpu`：`R2 unbounded memory access`，位置在
    `topapp_boost_tbl[i-1]`；源程序先用 `if (top_app_boost == 0) return`，
    6.6 的 `reg_set_min_max()` 只把“相等”分支标成 0，fallthrough 的
    `umin` 仍是 0，`i-1` 经 32 位零扩展后变成 0xffffffff。
  - `multimedia_tick`：`R3 unbounded memory access`，位置在
    `curr_table[new_index]`；同属 6.12 标量范围/精度比 6.6 强的差距。
- 因为 hmbird_II 没挂上 struct_ops，`scx_enabled` 仍 0、`scaling_governor`
  仍 walt；CameraScene 的加载只说明用户态 manager 能过 BTF/verifier 的前半段。

本轮修复：`verifier_jne_bounds.patch` 把 6.12 的“比较 != 常量时推开
min/max 边界”搬到 6.6：JNE 分支对 true_reg、JEQ 的 fallthrough 对 dst_reg
调用 `reg_refine_neq_const()`。这一条能修 hmbird_II 的 boost 表下标；如果
multimedia 的 `curr_table[new_index]` 还失败，需要继续把 6.12 的范围跟踪
（`regs_refine_cond_op`/`reg_bounds_sync` 的完整重写）回移，或先切 v1 基线。

### 5.5 生效口径：常驻挂载、场景触发与云控（2026-12-10）

hmbird（风驰）不是“开机就一直按 hmbird 调频”的常驻 governor，至少有三层要分开：

1. **内核/用户态挂载**：`hmbird_II` skeleton 能 open/load（`/proc/oplus_hmbird/scene_stat`
   里 hmbird_II `load_ret=1`），manager 进程注册；
2. **sched_ext 启用**：struct_ops attach 成功后 `scx_enabled=1`，`hmbird_enable`
   由 BPF init 的 `hb_bpf_hmbird_II_init_deinit(true)` 置成 `HMBIRD_II_SCENE`；
3. **场景触发**：`sys_hummingbird_scene_config.xml` 里 `<hmbird state="true">`
   的 sched 配置，或游戏/多媒体场景由 system_server/SceneManager 进入；只有这时
   `android_vh_task_should_scx` 才把任务切进 ext 类，hmbird 才真正参与调度/调频。
   空载时 `scaling_governor` 仍可能是 `walt`，**不能只凭 idle governor 判部署失败**。

本轮从 `tmp` 的整包 OTA 里核对到的场景/云控证据：

- 真机（RMX5010 17.0.1.200）的 `/system_ext/etc/sys_hummingbird_scene_config.xml`
  只有 2 个场景：`video_4k60`（hmbird state=false）与 `burstcapture`
  （hmbird state=true）；没有游戏 scene。
- 一加15 16.0.10.502 的 `my_product/etc/extension/sys_hummingbird_scene_config.xml`
  也只有微信视频小窗/大窗、抖音等多媒体 scene（hmbird state=true），没有游戏 scene。
- 两份包的 `sys_game_manager_config.json` 有游戏包名（sgame/pubgm/Yuanshen 等），
  但里面没有 hmbird 字段；游戏是否给 hmbird 下发 scene 由云控/GameManager 决定，
  当前 XML 里没有可复现的“游戏→hmbird”条目。
- 所以“是否需要伪造云控”目前没有代码证据：能把 `sys_hummingbird_scene_config.xml`
  下发成带游戏 scene 的版本才可能让游戏触发 hmbird；这份云控是否按
  `ro.product.model`/SoC 区分、是否包含 GT7P 的机型白名单，未知。
  一加15 16.0 的原厂 rc（`oplusHmbirdBpfManager.rc:17`）明确只在
  `ro.vendor.qti.soc_model=SM8850` 时给 CameraScene 的 soft_freq_min 做 chmod；
  真机 GT7P 的 `ro.vendor.qti.soc_model` 是 `SM8750`。两者同代但 SoC 字符串不同，
  云控/rc 按 SoC 区分时 GT7P 不会命中；抄一加15 的 scene XML 不能替代这个门，
  我们模块的 run.sh 已经自己 chmod 以绕过 rc。
- 可复现的最小场景验证：进相机 burstcapture（当前 XML 里唯一 hmbird state=true
  的 scene），或在已安装游戏（`sys_game_manager_config.json` 列表）里进入游戏，
  看 `/proc/oplus_hmbird/scene_stat`、`persist.sys.oplus.hmbird.bpf.scene.attached`、
  `scx_enabled`、`scaling_governor` 是否变化。只读脚本已把“已挂载未触发”和
  “场景已触发”分开输出。

### 5.6 相机场景离线取证：迅驰闪拍/连拍为什么没有 scene（2026-12-10）

真机没有“无影抓拍”，只有“迅驰闪拍”；4K60、普通连拍、迅驰闪拍实测
`scene.attached=none`、manager_info 0 行、`scx_enabled=0`、governor 仍 walt。
离线拆 realme 17 整包（`tmp/ota/rmx17`）与真机拉回的
`oplus-services.jar`、`libcsextimpl.so`、OplusCamera.apk 后，链路如下：

1. **XML 场景**：`/system_ext/etc/sys_hummingbird_scene_config.xml` 只有
   `id=50 description=video_4k60`（hmbird state=false）与
   `id=90 description=burstcapture`（state=true）。真实 XML 注释把 90 写成
   “无影抓拍（照片模式连拍，HAL description=burstcapture）”，并未出现
   “迅驰闪拍”；全包也找不到 `迅驰`/`xunchi`/`burstcapture` 的相机 HAL 映射表。
2. **消费端**：system_server `HmbirdSceneRecogManager.handleCameraScene`
   从 Bundle 取 `sceneId`，调 `HmbirdSceneMgr.getHmbirdSceneByDescription(sceneId)`
   做**精确** description 匹配；未知 description 只印
   `handleCameraScene failed, unknown sceneId=`，不会 attach。入口
   `notifyCameraHmbirdStatusChanged(begin, reason)` 由 `OplusUserAwareManager`
   的 osense event 9/type 3 调用，`parseCameraSceneIdFromReason` 只认 reason
   JSON 里的 `sceneId`。
3. **生产端**：OplusCamera 的 `OplusCameraSceneCollector` 只通过
   `OsenseResEventClient.requestSceneAction()` 发 `SCENE_CAMERA_REQUEST`，
   `scene` 字段是 `CameraPhoto` / `CameraVideo` / `CameraZoom`（见
   `pn/g.java` 的 Bundle 构造）；这是 `CameraRequestScene` 的内存/HANS 策略，
   不是 hmbird 的 scene。realme 的 `oplus-services.jar` 里
   `notifyCameraHmbirdStatusChanged` 只有定义和 osense 分发，**没有**
   `video_4k60`/`burstcapture` 的生产者；`libcsextimpl.so` 的 `CamHmbird`
   只写 `/proc/sys/hmbird_Camera/cam_thread_set_params`，而这个 proc 节点
   本仓库模块没有实现（相机 App 初始化时直接
   `hmbird task params node not found`，HmBirdExecutor 被禁用）。
4. **结论**：这不是 XML 少映射，也不是“再补一个 scene 90”能解决的；
   realme 相机侧没有把 `sceneId=burstcapture`（或等价 description）送到
   `HmbirdSceneRecogManager`。`CameraPhoto`/`CameraVideo` 与 XML 的
   `video_4k60`/`burstcapture` 之间没有找到转换层；“迅驰闪拍”更没有对应条目。
   要接通，必须在 vendor CameraService/HAL 或 system_server 侧加桥接，纯内核
   仓库改 XML/补 sysctl 都无法让相机场景进入 manager。此项需真机重新验证。
5. **multimedia -13 是否硬阻断**：现有运行期证据只到
   `hmbird_II load_ret=1`、`CameraScene load_ret=1`、`multimedia load_ret=-6`、
   `scx_enabled=0`、无 scene；manager 仍注册、未报“BPF manager disabled”。
   因此只能确认 `multimedia` 自身 skeleton 失败，**不能离线证明**它会阻断
   hmbird_II 的 attach；更直接的 attach 缺失原因是没有任何有效 scene。
   要区分，需要先让一个有效 scene（burstcapture 或游戏/云控）进来再看
   `scx_enabled`；若届时仍为 0，再回到 multimedia/attach 顺序排查。

### 5.7 游戏/云控链路离线取证：游戏 scene 从哪里来（2026-12-10）

一加15 16.0 与 17.0.1 的整包（`tmp/ota/plk15`、`tmp/ota/plk15_17`）里，
`/system_ext/etc/sys_hummingbird_scene_config.xml` 都只有相机 4K60/连拍；
`/my_product/etc/extension/sys_hummingbird_scene_config.xml` 只有微信/抖音
多媒体 scene（id=10，`hmbird state=true`）；`sys_game_manager_config.json`
只有帧率/超分/预加载白名单，**没有 hmbird 字段**，也没有游戏 scene。

游戏侧可离线确认的只有**数据驱动的 XML 通路**，没有 Java 游戏专用分支：

1. **加载器**：system_server `HmbirdRusParser` 读本地
   `/system_ext/etc/sys_hummingbird_scene_config.xml`、`my_product/etc/`、
   `/my_product/etc/extension/sys_hummingbird_scene_config.xml`、`odm/etc/`，
   或查 RUS 内容提供者
   `content://com.oplus.romupdate.provider.db/update_list`
   （`filtername="sys_hummingbird_scene_config"`，列 `version,xml`）。
   **RUS 返回非空时优先用云 XML，本地文件被忽略**；`RomUpdateObserver`
   收到更新后会重新解析。
2. **场景格式**：`<scene id delay description>` + `<fullwindow>/<floatwindow>/
   <splitwindow>` 的 `<packagename value=...><activity value=.../></packagename>`
   + `<baseconfig><sched><hmbird state="true" .../></sched></baseconfig>`。
   `delay` 必填（缺了 `Integer.parseInt` 直接丢弃）；`activity` 会被
   `checkActivity()` 精确比对，**不能用通配符**。
3. **固定槽位**：`HmbirdWinInfoManager.checkHmbirdScene()` 只认
   `id=10`（全屏+浮窗）、`20/30`（全屏媒体）、`40`（分屏），
   `notifyHmbirdAppStatus()` 也按这四个 id 分发；没有“任意游戏 id”分支。
   所以云 XML 若加游戏，必须复用 20/30/10/40 槽位；一个槽位只能命中
   `HmbirdSceneMgr.getHmbirdScene(id)` 返回的第一个 scene，不能无限多游戏。
4. **云控/机型门**：`HmbirdRusParser` 本地代码只用 filter name，没有
   model/SoC 判断；是否下发由 RUS 服务端决定，离线包看不到。能确认的本地
   SoC 门只有 `oplusHmbirdBpfManager.rc:17` 的
   `ro.vendor.qti.soc_model=SM8850` 相机 soft_freq chmod；GT7P 是 SM8750。
   因此“一加15 游戏云控会按 model/SM8850 白名单发给 GT7P”**没有证据**，
   改 `ro.product.model`/`ro.vendor.qti.soc_model` 去骗云控也没有验证过，
   且可能影响相机/EAS/OTA，不建议当作已确认方案。
5. **能否在 RMX5010 复刻**：
   - 若 RUS 云 XML 为空，可把带游戏 scene 的 XML 放到
     `/my_product/etc/extension/sys_hummingbird_scene_config.xml`（需 root/模块，
     且要保留原相机/多媒体 scene），走本地加载；能否 attach 仍需真机验证。
   - 若 RUS 已有 XML，本地文件会被覆盖，纯本地改 XML 不生效；要真正复刻
     游戏通路，得拿到/修改云 XML，或在 system_server 放开固定槽位/增加游戏
     识别，这不是内核仓库能完成的。
   - `tools/hmbird/game_scene_sample.xml` 给出一个可离线校验的样例
     （id=20、全屏、`hmbird state=true`、`delay`、`activity`），只作模板；
     推进设备前必须与现有 XML 合并，activity 用 `dumpsys activity` 实际值。
6. **结论**：一加15 的“风驰游戏内核”在本仓库能看到的用户态里没有独立游戏
   代码；游戏只能靠云 XML 复用 10/20/30/40 槽位。OTA 包没有游戏条目，
   云控是否给 GT7P 下发未知。此项需云 XML 或真机验证，不能宣称已复刻。

### 5.8 云控伪装请求可行性（2026-12-11，仅离线，不发送请求）

问：能否在电脑上伪装成 PLK110/SM8850 直接向 OTA/RUS 服务器请求
`sys_hummingbird_scene_config`？离线结论：**从这三个整包里还原不出可发的请求**。

1. **客户端只有 ContentProvider 查询**：`HmbirdRusParser.getRusXml()` 只查
   `content://com.oplus.romupdate.provider.db/update_list`
   （`filtername="sys_hummingbird_scene_config"`，列 `version,xml`），
   没有 HTTP URL、域名、token、签名、IMEI/serial/OAID 字段，也没有重试/
   加密代码。它把“有没有云 XML”完全交给 provider。
2. **Provider 不在整包里**：对一加15 16.0、一加15 17.0.1、realme 17 三个包
   全量扫 APK manifest，**没有任何 APK 声明
   `com.oplus.romupdate.provider.db` authority**；也没有 `com.oplus.romupdate`
   这个包。也就是说云端同步客户端要么是 `/data` 动态安装的，要么这两个
   机型根本没有 provider。没有 provider 时 `getRusXml` 返回空，直接回退
   本地 `/system_ext/etc`/`my_product/etc/extension` XML。
3. **服务端字段/鉴权不可见**：`HmbirdRusParser` 本地代码没有 model/SoC/版本
   判断，RUS 服务端是否按 `ro.product.model`、`ro.vendor.qti.soc_model`、
   region、运营商、签名 token 做白名单，离线包无法证明；唯一能确认的本地
   SoC 门仍是 rc 的 SM8850 相机 chmod。伪造 model/SoC 也没有服务端信任链。
4. **实测边界**：本轮**没有发出任何对外请求**，也没有伪造 IMEI/serial/OAID。
   原因是没有可还原的 endpoint/签名/字段，盲猜域名发出的请求只会是未鉴权
   垃圾请求，既不能证明服务端行为，也会把设备标识暴露给第三方。建议不要
   用真实设备标识去试；如果一定要做，只能在用户明确授权、使用无真实标识的
   测试环境、并接受 ToS/风控风险的前提下另行评估。
5. **对 RMX5010 的实际路径**：如果真机也没有 `com.oplus.romupdate` provider，
   本地 XML 就是实际生效路径（`tools/hmbird/game_scene_sample.xml` 可作为
   游戏 scene 模板）；如果真机 `/data` 有 provider 且返回云 XML，本地会被
   覆盖，此时需要拿到云 XML 或修改 provider 数据库，纯电脑请求不可行。
   云 XML 即使拿到，也要看游戏 scene 是否复用 10/20/30/40 槽位、activity
   是否匹配，否则 `checkHmbirdScene()` 仍不会命中。

### 5.9 真机 RUS provider / 本地 XML 实测（RMX5010 17.0.1.200，2026-12-11）

手机重新接上后只读确认：

1. `com.oplus.romupdate` **已安装并在跑**（pid 8646），provider authority
   `com.oplus.romupdate.provider.db` 可查；`update_list` 共 102 条 filter，
   但 **没有 `sys_hummingbird_scene_config`**，`filterName`/`filtername` 精确
   查询都返回 `No result found`。因此当前 hmbird 的场景来源只有本地 XML，
   不是云 XML。
2. 本地 scene：
   - `/system_ext/etc/sys_hummingbird_scene_config.xml` 只有
     `id=50 video_4k60`（state=false）与 `id=90 burstcapture`（state=true）；
   - `/my_product/etc/extension/sys_hummingbird_scene_config.xml` **不存在**，
     所以 realme 没有微信/抖音多媒体 scene，也没有游戏 scene。
   本地回退路径可用，但 `/my_product` 是 EROFS（`ro`），不能直接写入。
3. 游戏实测：`com.tencent.tmgp.sgame` 已安装，
   `cmd package resolve-activity -brief` 返回
   `com.tencent.tmgp.sgame/.SGameActivity`；按 `game_scene_sample.xml`
   生成了 `tools/hmbird/game_scene_sgame.xml`（id=20、全屏、
   `delay=0`、`packagename=com.tencent.tmgp.sgame`、
   `activity=com.tencent.tmgp.sgame.SGameActivity`、`hmbird state=true`）。
4. 落地条件：`HmbirdRusParser` 只在 system_server init / RUS 更新时解析；
   把文件放进 `/my_product/etc/extension` 后需要重启（或等 RUS 更新）才会
   被读取。由于 `/my_product` 只读，实际落地要走 KernelSU/Magisk 的
   `my_product` overlay（是否支持需真机验证）或临时 remount（本轮禁止写，
   未执行）。**本轮没有写设备，也没有验证游戏 attach。**
5. 如果后续 RUS 出现 `sys_hummingbird_scene_config`，云 XML 会覆盖本地；
   当前实测没有，所以本地游戏 scene 是可行的回退，不是已生效结论。

### 5.10 17.0 manager（libhmbirdm.so）切换与内核补点（2026-12-11）

背景：16.0 的 `libhmbird_v2.so` 在 RMX5010 上只要收到可解析的 scene 就在
`HmbirdSceneProcessor::processSceneEnter+352` SIGSEGV（栈破坏，x20–x26 被踩），
XML/bpf/state/governor 都无关。因此本轮不再修 16.0 用户态，改用一加15
17.0 的 manager（14KB `oplusHmbirdBpfManager` stub + `libhmbirdm.so`），并把
它访问而 6.6 回移版缺失的内核面补齐。

#### 17.0 用户态行为（反汇编 + 字符串，PLK110 17.0.1.201）

- stub 只 `access()` + `dlopen()` 两个固定路径：
  `/apex/vendor.oplus.hmbird/lib64/libhmbirdm.so`、
  `/system_ext/lib64/libhmbirdm.so`；realme 两个都不存在且 `/system_ext` 只读，
  所以模块打包时把第二条字符串等长改成 `/data/adb/hm/libhmbirdm.so`，启动前
  复制插件到该路径（只改 .rodata，不改代码/依赖）。
- 启动 gate：`sys.oplus.hmbird.manager.enable` 必须是 1；失败/退出时 manager
  自己把它写回 0。启动次数记在 `sys.oplus.hmbird.manager.start.time.count`，
  上限 4，超过后每 5s 重启直到 reboot；模块在 `post-fs-data.sh` 每次开机动一次
  重置为 1。17.0 不读 16.0 的 `force_version(_num)`。
- 场景识别：`isNewSceneRecogEnabled()` 用
  `ro.build.version.oplus.api > 0x25` 或 `sys.oplus.hmbird.scene_recog.test`
  决定新旧模式；`ro.board.platform` 以 `mt` 开头时禁用（RMX5010 是 `sun`，
  通过）。这两项不是需要改的内核节点。

#### 新增的五个节点（语义按 17.0 反汇编对齐）

| 节点 | 类型/读写 | 17.0 用法 | 本轮实现 |
|---|---|---|---|
| `/proc/sys/hmbird_II/uclamp_ctrl` | u32，0644 | `HmbirdProcConfig::updateHmbirdIIProcConfig` 写 0/1；BPF init 调 `hb_bpf_cfg_uclamp_ctrl_get()` | 存全局 `hb_uclamp_ctrl`；写入触发 `hmbird_uclamp_ctrl_update` tracepoint |
| `/proc/sys/hmbird_Camera/camera_sub_scene` | u32，0644 | `HmbirdCameraSubScene::syncToKernel(id,type=3)` 把相机 id 映射成位（50–89→bit4，90–99→bit2，100→bit1，>100→bit8）后写 int | 存 `hb_camera_sub_scene`；写入触发 `hmbird_update_camera_sub_scene(u64)`；kfunc 读回 |
| `/proc/sys/hmbird_Camera/kswapd0_boost` | 字符串，0644 | 从 XML 属性 `kswapd0Boost` 取字符串后写；日志 `Hmbird kswapd0Boost: %s` | 64B 文本槽，`proc_dostring`，不做消费 |
| `/proc/oplus_hmbird/params_backup` | 文本，0666 | `HmbirdParamsBackup::saveToProc()` 写 `key=value;key=value`；启动/恢复时读回 | 4KB 文本槽，读返回上次写入内容，不做语义解析 |
| `/sys/devices/system/cpu/cpufreq/policyN/hmbird/soft_freq_min_ua` | int kHz，0664 | `HmbirdCpuManager::enableSoftFreqMinUaBoost()` 先逐 policy 读旧值保存，再写 3200000，退出时恢复；`read/writeSoftFreqMinUaForPolicy` 按十进制整数解析 | 与 `soft_freq_min` 同一个 `hmbird_gov_tunables.soft_freq_min` 别名，boost/恢复都会真正落到 governor |

#### 新增的 7 个 kfunc（原型按 17.0 内嵌 BPF 对象的 BTF）

17.0 的三套 BPF 对象比 16.0 v2 多调：

```text
hb_bpf_cfg_camera_sub_scene()                          -> unsigned long
hb_bpf_cfg_uclamp_ctrl_get()                           -> u32
hb_bpf_get_hmbird_feature_param(u32)                   -> u32
hb_bpf_get_allow_mask(task, struct cpumask *, bool)    -> u32
hb_bpf_disallow_run_rq(task)                           -> void
hb_bpf_consume_wake_boost(task)                        -> u8
hb_bpf_sched_prop_update_masked(task, u64, u64)        -> void
```

实现是“能过 verifier/attach 的最小版”：camera/uclamp 读真实 sysctl 全局；
get_allow_mask 把 `p->cpus_ptr` 拷给 BPF；feature_param 返回 0；
disallow_run_rq/consume_wake_boost 为空实现；sched_prop_update_masked 按
`(old & ~mask) | (value & mask)` 更新 `scx->sched_prop`。**不是 17.0 完整语义**。

#### 新增的 6 个 tracepoint

17.0 的 tp_btf 程序按名字找内核 BTF，缺一个就 `failed to find kernel BTF
type ID`：

原型必须逐字对上 17.0 内嵌源码里的 `BPF_PROG(...)`；2026-12-11 刷入后真机
证明猜错会直接 -22：

```text
int BPF_PROG(btf_hmbird_uclamp_ctrl_update, unsigned int enable)
int BPF_PROG(btf_hmbird_feature_params_update, unsigned int param_idx, unsigned int val)
int BPF_PROG(btf_hmbird_dispatch_enqueue_locked,
             struct scx_dispatch_q *dsq, struct task_struct *p)
int BPF_PROG(btf_hmbird_task_can_run_on_rq, struct task_struct *p, struct rq *rq)
int BPF_PROG(btf_hmbird_update_camera_sub_scene, u64 sub_scene_bit)
int BPF_PROG(btf_hmbird_config_cam_task_effect,
             struct task_struct *p, unsigned int effect_type)
int BPF_PROG(btf_hb_sched_switch, u32 sched_mode,
             struct task_struct *prev, struct task_struct *next)
```

`hmbird_dispatch_enqueue_locked` / `hmbird_task_can_run_on_rq` 第一版被写成
`(task, task)`，真机 verifier 报
`kernel function hb_bpf_dsq_first_task args#0 expected pointer to STRUCT
scx_dispatch_q but R1 has a pointer to STRUCT task_struct`，hmbird_II 与
CameraScene 共用该 prog，双双 -22。现已按源码改成 `(scx_dispatch_q*, task*)`
和 `(task*, rq*)`，并在 trace 头里引入完整 `struct rq`/`scx_dispatch_q`
定义（只在头文件前向声明会让 BTF 变成 FWD，同样对不上）。
`hb_sched_switch` 也从 6.6 原实现的 4 参 `(bool, task*, task*, u32)` 收敛成
插件原型 `(u32, task*, task*)`，调用点传 `(u32)preempt`。

四个无调用点的事件只保证 attach；17.0 BPF 里对应状态跟踪会停在默认值，
这是“先让 manager 起来/场景不崩”的取舍，不是完整移植。

#### 刷入后的只读验证顺序

1. 内核与 dtbo：`uname -r`、`/proc/device-tree/soc/oplus,hmbird/config_type/type`
   仍为 `HMBIRD_EXT`；`ls /proc/sys/hmbird_II` 应包含 `uclamp_ctrl`，
   `ls /proc/sys/hmbird_Camera` 应包含 `camera_sub_scene`/`kswapd0_boost`，
   `ls /proc/oplus_hmbird` 应包含 `params_backup`。
2. 用户态模块：`cat /data/adb/modules/hmbird_userspace/module.prop` 应为
   `version=0.2-r0`；`run.log` 最后一次 start 应为 17.0 且没有
   `failed to find kernel BTF type ID` / `unknown kfunc` / `not found in
   kernel or module BTFs`。
3. manager 注册：`cat /proc/sys/hmbird/common/hmbird_manager_register` 非 none；
   `cat /proc/oplus_hmbird/scene_stat` 看 `hmbird_II` 的 `load_ret`；再
   `cat /proc/sys/hmbird_II/scx_enabled`，1 才表示 struct_ops 挂上。
4. 场景（需用户确认写入/重启后进行）：用原来的 binder 投喂方式发
   `hmbird_game` XML，观察 manager 是否还 SIGSEGV、`attach_ret` 是否变 1、
   `scx_enabled` 是否变 1；`/proc/oplus_hmbird/manager_info` 应有记录。
   若仍崩，`/data/tombstones` 的 pc 会落到 libhmbirdm.so，不再是
   `libhmbird_v2.so+0x137830`。

#### manager 启动循环止血与 multimedia -13

2026-12-11 真机刷入后，manager 每 5s exit 1，`stop_count=82/start_count=0`，
`start.time.count=135`，`init.svc=restarting`，run.log 11 分钟 21MB。模块服务
改为 `oneshot`：manager 启动失败只安静退出一次，不由 init 无限拉起；run.sh
启动时若 run.log >4MB 滚到 run.log.1。`start.time.count` 仍由
`post-fs-data.sh` 每次开机重置为 1。

修完 tracepoint 后还有 multimedia `-13`。17.0 的 `initializeSceneHandlers()`
对三个 handler 的 initialize 结果做 AND，任一失败就整体返回 false，manager
会退出；所以不能只修 hmbird_II/CameraScene。multimedia 的 verifier 原文是
`multimedia_tick` 的 `curr_table[new_index]` `R3 unbounded memory access`：
clang 把 `min(index, 999)` 编成“先 spill r1 → if (999>r1) 跳过 → r1=999 →
再 spill”，6.6 verifier 在第一个 spill（r1 仍无界）把栈槽记成 STACK_MISC，
后面读它就没有边界。6.12 能过。修法不是改 verifier，而是在打包时把内嵌
BPF 的 4 处同款 clamp 指令顺序改成“分支之后再 spill”
（`[if 999>r1 +1][r1=999][spill r1][ja +0]`），指令数/语义/BTF.ext 行号不变。
`build_userspace_module.py` 对这 4 个 32B 序列做 fail-loud 匹配；匹配不到就
拒绝打包，避免把未修的 libhmbirdm 当成可加载版本。**这是本插件版本专属的
二进制补丁，换 OTA 的 libhmbirdm.so 必须重新核对**。

#### 2026-12-11 CI 复核（push 触发，run 48744907899）

任务分支推 `7a00096` 触发 `Build_rmx5010`（`enable_hmbird_ext=true`、
`enable_bbg=false`），构建成功。新增的
`tools/hmbird/check_btf_tracepoints.py` 直接解析 `out/vmlinux` 的 `.BTF`，
7 个 tp_btf 原型全部 PASS：

```text
PASS btf_trace_hmbird_dispatch_enqueue_locked:
     ['PTR(STRUCT(scx_dispatch_q))', 'PTR(STRUCT(task_struct))']
PASS btf_trace_hmbird_task_can_run_on_rq:
     ['PTR(STRUCT(task_struct))', 'PTR(STRUCT(rq))']
PASS btf_trace_hb_sched_switch:
     ['INT(unsigned int)', 'PTR(STRUCT(task_struct))', 'PTR(STRUCT(task_struct))']
PASS btf_trace_hmbird_uclamp_ctrl_update / feature_params_update /
     update_camera_sub_scene / config_cam_task_effect
```

在旧内核 BTF 上跑同一脚本会准确报出上一版的三处错误（dispatch/task_can 都是
task*、hb_sched_switch 是 bool+4 参），说明该检查不是只查名字。
本次 AK3 在 kit 里的 sha256 为 `9ae729a9…`。

#### 已知风险

- 17.0 BPF 对象按 6.12/Android 17 编译，虽然 CO-RE 字段引用（`task_struct`/
  `rq`/`scx_*`/`cgroup`）在本仓库 6.6 回移头文件里都能对上，但 6.6 verifier
  对 17.0 更复杂的标量/子程序语义没有实测过；CI 只验证编译与 BTF/符号，
  必须刷入后看 `load_ret`。
- 17.0 manager 的 7 个 kfunc 是降级实现，`feature_params`、wake boost、
  dispatch/task_can_run 钩子都没有真实内核调用点；只能先验证“起来 + 场景不崩”，
  不能写成“17.0 完整生效”。
- 换回 16.0：安装 `hmbird_userspace_ksu-6.6.118.zip` 覆盖同 id 模块，卸载时
  会停服务并清 `/data/adb/hm/libhmbirdm.so`。

### 5.11 17.0 缺失 sysctl 节点与调优能力（2026-12-15）

相对酷安移植者 29 项 / stock OnePlus 15 17.0.1.201 KO 的 29 个叶子，本树补齐：

- `/proc/sys/hmbird_II/topapp_boost`：`N,demand:cpu[,demand:cpu]`（N=1..2，
  demand>=0x100，2 条时 demand/cluster 递增）；写入后填 `topapp_boost_ctl`
  表，`hb_bpf_get_topapp_boost_tbl` 返回真实表项。
- `/proc/sys/hmbird_II/lpm_disallow_window`：0..100（stock `proc_dointvec_minmax`，
  min=0/max=100）。`hb_bpf_lpm_disallow_touch` 记录 per-CPU jiffies，新增的
  vendor hook `android_vh_scx_sched_lpm_disallowed_time` 在 WALT
  `sched_lpm_disallowed_time()` 里询问，窗口内返回 shallowest c-state
  （10ms）；窗口外不影响原有 reserved/bias/GEAS 路径。
- `/proc/sys/hmbird_II/prefer_pri`（0/1/2）、`prefer_preempt2pri`（0/1）、
  `prefer_cpu2pri`（pid + 8bit hex mask）、`taskset_affinity`（pid + 8bit hex
  CPU mask）、`boost_uclamp`（0..1024）。
  - sched_prop 位对齐 stock 17.0 KO：`PREFER_PRI` 2-bit 字段在 bit50-51；
    `prefer_preempt2pri` 置 bit32+bit50，`prefer_cpu2pri` 置 CPU 位（8-15 +
    bit23）和 bit51；`boost_uclamp` 写 uclamp_val（36-46）并置 bit22；成功
    写 sysctl 后置 scene II bit61，这样 17.0 BPF 的
    `hb_bpf_task_sched_prop_with_scene` 才会消费这些位。
  - `taskset_affinity`/`prefer_cluster` 同时写 `scx_entity.affinity_mask` +
    `affinity_flags`（bit2），即 stock 17.0 `hb_bpf_get_allow_mask` 的数据源；
    `prefer_cluster` 保留 16.0 的 sched_prop cluster 位以兼容旧 v2 插件。
- `hmbird_II/hmbird_feature_ctl_params/preempt_protect_threshold`：
  `hmbird_param_desc` 默认 100000、范围 0..1000000，值变化发
  `hmbird_feature_params_update(index,val)`，`hb_bpf_get_hmbird_feature_param`
  返回真实值。
- `prefer_pri/prefer_preempt2pri/prefer_cpu2pri/taskset_affinity` 的输入格式
  与 stock 一致（后两者按 `%x` 解析），缓存仍按 cfg_type 存最近 8 条。

验证方式：CI 在 `Check sched_ext symbols` 里校验新符号、新 tracepoint 与
`hmbird_II_sysctl.c` 的节点名；源码层面 `/proc/sys/hmbird_II` 目录应有 29 个
直接节点（含保留的 critical_task、不含 stock 以外就没有的项）+ 1 个嵌套文件
`hmbird_feature_ctl_params/preempt_protect_threshold`，与 stock 28+1 相比只多
保留的 critical_task。真机验收前只能靠静态检查与 CI 编过；还需要刷入后写
各节点（topapp_boost、prefer_*、lpm_disallow_window、preempt_protect_threshold）
并观察 BPF 行为/频率与 dmesg。

残留限制：
- setaffinity 的 mask_type 1（`user_affinity_mask` + `android_vh_sched_setaffinity_early`
  handler）未搬，taskset_affinity 只走 mask_type 2；`hb_bpf_disallow_run_rq`
  的 bit3 标记无内核消费方。
- `boost_soft_min_freq`、`qos_min_boost_khz` 仍是降级项；`kick_cpu_if_idle` 已在
  同树合入 idle-kick 修复（`scx_kick_cpu_if_idle` → `SCX_KICK_IDLE`），普通任务
  派发另有 6.6 core balance 范围修复（见 [SCX_DISPATCH_STARVE.md](SCX_DISPATCH_STARVE.md)）。
- topapp_boost 默认表为空，必须由 HAL/gameopt 写入后才生效；LPM hook 返回
  10ms shallowest c-state 是参照 reserved 路径的保守值（stock KO 只给 bool，
  窗口剩余时间不外传）。
- sysctl 的 scene conflict 路径只告警并跳过（不覆盖 CameraScene 的 bit62），
  未复刻 stock KO 的“clear scene”特殊写法。

### 5.12 game_opt 所需 tracepoint 与 /proc/game_opt 恢复（2026-12-16）

背景：SELinux 修复后 gameopt-service（`hal_gameopt_oplus_aidl`）能绑定
manager 并发 hmbird type=1，但 FreqControl 因为 `/proc/game_opt` 不存在而失败，
gameopt 侧立即发 type=2 退出（非 5s 看门狗），`/proc/game_opt/cpu_max_freq`、
`cpu_min_freq` 节点也缺失。厂商 `oplus_bsp_game_opt.ko` 的 189 个 UND 中只缺
`__tracepoint_android_vh_check_preempt_curr_scx` 和
`__tracepoint_android_vh_scx_select_cpu_dfl`；原厂由
`oplus_bsp_sched_ext.ko` 提供，而本内核用内置 hmbird_II 取代它。

本轮补齐：

- `patch/sched_ext/game_opt_hooks.patch`：在 `include/trace/hooks/sched.h` 增加
  两个 `DECLARE_HOOK` 并在 `kernel/sched/vendor_hooks.c` 导出
  `EXPORT_TRACEPOINT_SYMBOL_GPL`；参数按原厂 sched_ext 反汇编调用点：
  `android_vh_scx_select_cpu_dfl(struct task_struct *p, int *cpu)`、
  `android_vh_check_preempt_curr_scx(struct rq *rq, struct task_struct *p,
  int wake_flags, int *preempt)`。
- `core/ext.c`：`scx_select_cpu_dfl()` 在 RCU 保护下询问 game_opt 的
  首选 CPU（检查 online/active/p->cpus_ptr 后才采用），
  `wakeup_preempt_scx()` 询问 `preempt` 并 `resched_curr(rq)`；未加载
  game_opt 时 tracepoint 静态键关闭，默认选核/抢占行为不变。
- `patch/sched_ext/vendor_gameopt_crc.tsv`：记录原厂 game_opt.ko `__versions`
  的期望 CRC：两个 game_opt tracepoint 为 `0x76ea25e7`/`0x890e50b1`，
  已存在的 lpm hook 为 `0xe6d5ecb8`。本树 genksyms 对前两个算出
  `0x88476e06`/`0xd8535ade`，所以 CI 在链接后运行
  `tools/walt/align_export_crc.py --crc-table patch/sched_ext/vendor_gameopt_crc.tsv`
  改写 `__kcrctab_gpl` 的 4 字节 CRC，再用 llvm-objcopy 从改写后的 vmlinux
  生成 Image，并在 Check sched_ext symbols 里 `--check` vmlinux 与 Image。
- 用户态模块 `hmbird_userspace` 的 `post-fs-data.sh`/`run.sh` 显式
  `insmod /vendor_dlkm/lib/modules/oplus_bsp_game_opt.ko`（兼容
  `/vendor/lib/modules/...`），不经 modprobe，不加载冲突的厂商
  `oplus_bsp_sched_ext.ko`；`sepolicy.rule` 保留 3240e2d 的 gameopt find /
  binder call transfer 与 KernelSU 无冒号语法修复；`customize.sh` 检查两个
  tracepoint 符号；`verify_hmbird.sh` 增加 game_opt 只读检查
  （`/sys/module/oplus_bsp_game_opt`、`/proc/game_opt`、
  `/proc/game_opt/cpu_max_freq`、`cpu_min_freq`）。

真机仍需验证：显式 insmod 后 dmesg 无 `Unknown symbol`/CRC 拒收、
`/proc/game_opt` 与 `cpu_max_freq`/`cpu_min_freq` 节点出现、gameopt 绑定
hmbird 后不再立即 type=2、FreqControl watchdog 不再 `write freq failed Bad
file descriptor`、attach 窗口内 `scx_enabled` 维持且无新的调度异常。若
game_opt 仍缺依赖模块（memlat/oplus_bsp_kpie/qcom_lpm 等），先看
`/data/adb/modules/hmbird_userspace/game_opt.log` 与 dmesg 的 Unknown symbol；
不要为了加载 game_opt 而 insmod 冲突的厂商 `oplus_bsp_sched_ext.ko`。

### 5.13 阶段 1 握手 + game_opt es4g/OGKI 兼容桥（2026-12-19）

真机现象：attach 窗口内王者关键/音频线程被拖慢欠载；`/proc/game_opt/es4g`
缺失、HAL 每秒 `set critical thread failed`；`/proc/sys/hmbird_II/heavy_boost`
是 `type=0`（HEAVY/TOP_TASK boost 分支未走）。

本轮内核侧改动：

- **rq[14] ops facade（阶段 1）**：`hmbird_II_legacy.c` 按一代
  `struct hmbird_ops` 布局提供 8 个函数指针（`hmbird_II_legacy_ops`），
  `ops[0].scx_enable` 返回 `__hb_ops_enabled`；`rq[14]` 在所有 possible CPU
  写入该指针。sched_assist `is_hmbird_enable()` 通过 KCFI hash `0x7f318e9b`
  后返回 true，5 个让位分支恢复。boost getters 按 KCFI hash
  `0x36b1c5a6`/`0x837de525` 实现，`boost_enable` 返回 0（scx governor 已被
  阻断，旧 boost 路径不会驱动调频），另两个返回 heavy_boost 参数。
- **rq[15] + task entity 兼容层**：game_opt OGKI init 要求所有 possible CPU
  的 `rq[15]` 非 0。为每 CPU 提供零初始化 `hmbird_legacy_rq`（`+0xe0..0xe3`
  为 pipeline/exclusive/period_disallow/nonperiod_disallow），并给所有任务
  `task->android_oem_data1[1]` 分配 `0x120` 字节 `hmbird_legacy_entity`
  （`+0xb0 sched_prop`、`+0xb8 top_task_prop`、`+0x10c
  critical_affinity_cpu=-1`，另含 sched_assist 读写的 `+0xb0/+0x110`）。
  `dup_task_struct` 钩子给新任务分配，`android_vh_free_task` 释放；late_initcall
  扫描已有进程/每 CPU idle/init_task。任一早期任务分配失败时不写 `rq[15]`，
  保持 game_opt gate 关闭，避免控制空实体。
- **game_opt scx governor 冲突**：放行 OGKI init 后 `hmbird_cpufreq_init()`
  会注册自己的 `scx` governor。新增 `scx_gov_conflict.patch` 在
  `cpufreq_register_governor()` 对名称 `scx` 打印
  `cpufreq: legacy scx governor hidden ...` 并**返回 0 但不加入
  `cpufreq_governor_list`**（unregister 也跳过），这样 available governors
  只有 hmbird_II 的 `hmbird`、不会出现第二个调频器，同时 game_opt 的
  `hmbird_cpufreq_init()` 继续执行并建立 `cluster_head` /
  `num_sched_clusters` / `scx_cluster`。若直接返回 -EEXIST，cluster_head
  保持全零，之后 `es4g` pipeline 的 `scx_boost_or_reset_all()` 会解引用
  空链表而 oops。隐藏 governor 永远不会 start，因此
  `scx_gov_start()` 设置的每 cluster boost 标志保持 0，
  `scx_boost_or_reset_all()` 遍历已初始化的 cluster 链表时全部跳过。
- **critical thread 桥接**：`hb_bpf_task_sched_prop()` 读取旧 entity：
  `top_task_prop & 0xff` 或 `critical_affinity_cpu` 0..7 判定为 critical，
  置 `PREFER_PREEMPT`（无 pri 时补 `PREFER_PRI1`）、`critical_affinity_cpu`
  映射为 `PREFER_CPU` mask + `PREFER_CPU_SET`，并**置 `SCENE_II` (bit61)**
  ——17.0 BPF 会按 bit61 门控 `sched_prop`，不置则整段被清零；其余
  `scx->sched_prop` 位保持不变。HAL/game_opt 标记的关键线程由此进入
  hmbird_II 的优先级/选核逻辑。
- **heavy_boost 默认值与真实触发**：17.0 libhmbirdm 的 BPF 调
  `hb_bpf_cpuperf_set()` 只用 flags 1/3/5（window rollover / task uclamp /
  camera），从不发旧的 HEAVY(2)/TOP_TASK(4) flag，所以只把默认
  `heavy_boost_param.type` 改成 6 并不会让 boost 分支运行。现在
  `hmbirdgov_update_freq()` 在正常 flag(1/3/5) 下自行合成：
  * `TOP_TASK_BOOST`：当前 `rq->curr` 的 legacy entity
    `top_task_prop & 0xff` 非 0（game_opt critical/top 线程）；
  * `HEAVY_BOOST`：window rollover 且 `rq->scx.cpuperf_target >=
    bottom_perf`（BPF 已经要求重载频率），或 BPF 显式发 2/4；
  命中后调用 `get_boost_cpuperf()`（floor 到 bottom_perf 或按
  boost_weight 放大）再更新频率并打 heavy/top boost systrace；HEAVY 仍置
  `hmbird_gov_heavy_boost_flag` 保持一次 rollover。后续显式 sysctl 写
  type=0 可关闭。注意这是内核侧合成触发（17.0 BPF 无 2/4），属新行为，
  需真机 A/B 观察频率/温度。
- **CI/离线自证**：`hmbird_II_legacy.c` 含 rq/task 偏移的
  `_Static_assert`（0xed0/0xed8/0xdc0/0xdc8）；CI 增补 System.map 符号、
  `tools/hmbird/check_kcfi.py` 校验 4 个 KCFI hash、cpufreq 阻断源码断言、
  heavy_boost 默认值与 AK3 标记；`verify_hmbird.sh` 增加
  `/proc/game_opt/es4g/es4ga_ctrl`、available governors 无 `scx`、
  legacy 桥符号、heavy_boost type 只读检查；`test_game_opt_legacy.py` 离线
  断言全部链路。

残余风险（真机必须确认）：

- game_opt 的 pipeline swap 路径仍默认关闭（`es4g` gpa_config 未传
  pipeline）；若 HAL 主动发 pipeline 命令，它会走 `scx_boost_or_reset_all` /
  `update_real_isolate_cpumask`。现在 cluster_head 已由
  `hmbird_cpufreq_init()` 正常初始化，hidden scx governor 从未 start 使
  `scx_boost_or_reset_all()` 的 per-cluster 标志为 0 而跳过
  `policy->governor_data` 解引用；但 pipeline 其余 game_opt 状态机未在真机
  验证，仍建议不要在验收时开启 pipeline。
- heavy_boost 的 2/4 分支现在是内核从 `rq->curr` / `cpuperf_target` 合成
  触发，不是 stock BPF 原路径；真机要观察频率是否提高、是否过热/耗电，
  并确认没有意外把普通重载抬满频。`rq->curr` 读取在 BPF/调频回调的
  RCU/调度上下文内，未加锁但只做启发式判断。
- 真机需确认：开机后 dmesg 出现 `hmbird_II: legacy bridge installed`、
  `/proc/game_opt/es4g/es4ga_ctrl` 存在、HAL logcat 无持续
  `set critical thread failed`、attach 时关键/音频线程不再欠载、退出回 walt
  且无新 panic/WARN；`/proc/sys/hmbird_II/heavy_boost` 应显示 type=6（若
  HAL/manager 写回 0 则以实际写源为准）。

### 5.14 hmbird_II attach 音频/蓝牙欠载修复（2026-12-19 续作）

真机对照（`out/rmx5010-game-stutter-analysis-20261219/EXPERIMENT-A-*`、
`EXPERIMENT-A2-*`）：v3 内核下 game_opt `es4g`/critical thread/heavy_boost
已生效；禁用 `hmbird_userspace`（无 hmbird manager/attach、`scx_enabled=0`、
governor=walt）后，无论是否加载 `game_opt.ko`，王者蓝牙 LHDC/SBC 都无电流声，
游戏内 `HAL write timeout`/`dropped wake` 计数为 0；启用 attach 后两者均复现
（`AudioFlinger: write() 34ms>30ms HAL write timeout! output 13`）。因此问题
在 hmbird_II attach 本身，game_opt 存在不是充分条件；之前 v2（无 `es4g`）
同样复现，也排除了本轮兼容桥是主因。

代码侧定位到三个 attach 后改变音频路径的调度行为，并在本轮修正：

- **RT/FIFO 线程被拉进 sched_ext**：`android_vh_task_should_scx()` 原来用
  `prio > 10` 作为条件，除最高优先级的中断线程外，连同 FIFO 的
  `FastMixer`（rtpri 3 / prio 96）、`AudioOut_*`（prio 98）、蓝牙 RT 线程都
  切成 ext 类，由 BPF 调度器代替核心 RT 调度；attach 前它们由 RT 类硬保证。
  BPF 在负载下任何一次延迟都会让 AudioFlinger 写 HAL 超过 20ms×1.5 阈值或
  让 A2DP 编码端欠载。现在只把 CFS 任务（`prio >= MAX_RT_PRIO`）交给 BPF，
  RT/FIFO 任务留在核心 `rt_sched_class`（`sched_fork`/`__setscheduler_prio`/
  `scx_setscheduler_class` 的 rt 分支都会生效）。
- **CFS 音频生产/效果/蓝牙线程在 BPF 中失优**：`AudioTrack`/`GameAudioEffect`/
  `AudioBoost`/`AudioFlinger` 等为 nice -16，`oplus_a2dp_*`/`bt_*` 线程多为
  nice 0；BPF 接管后没有 CFS nice 权重/RT 语义。在
  `hb_bpf_task_sched_prop()` 里按 comm 前缀识别音频/蓝牙线程，置
  `SCENE_II | PREFER_PREEMPT | PREFER_PRI1`（即 `PREFER_PREEMPT_0`），与
  game_opt critical 线程同级；不再要求 legacy entity 存在。
- **UX/sched_assist kfunc 仍是桩**：原 `hb_bpf_is_ux()` 固定 false、
  `hb_bpf_get_ux_state()` 固定 0，而 stock 17.0 从共享 task 实体读
  sched_assist 的 UX 状态位。6.6 上原厂 `oplus_bsp_sched_assist.ko` 把每任务
  状态放在 `task->android_oem_data1[0]`（0xdc0），UX 两个 32 位字在
  `+0x78/+0x7c`；现在 `hb_bpf_is_ux/get_ux_state` 按同一布局读取并还原 stock
  的位掩码语义（`0x7c0f/0x17c0f/0x20000/0xff000000`），并用
  `_Static_assert` 锁定偏移。`hb_bpf_task_prio_type()` 也据此把 ext 中的 UX
  任务报成 9 而非 7，BPF 的 `is_0_latency_aware`/`get_task_prio` 分支才真正
  生效。`hb_bpf_task_inlock()` 仍为 false（6.6 没有 locking-protection 任务
  状态，属已知降级）。

本轮未改 `cpus_reserved` 语义：HAL 游戏态写 `0xe0`（默认 `0xf0`）只是 BPF
core_ctl 允许停放的核心集合，负载升高时会 `try_to_reserved(..., false)` 解停；
保留该机制避免改变整机功耗策略。若真机仍复现，下一步再单变量对照
`cpus_reserved=0xf0/0`、关闭 manager 写 `uclamp_ctrl=1`/`feature=5` 以及
抓 attach 期 `AudioTrack`/`oplus_a2dp_*` 的 sched/CPU 时间线。

CI/离线自证：`Build_rmx5010.yml` 的 Check sched_ext symbols 增加 RT 豁免、
音频/蓝牙 comm 提优、sched_assist 偏移与 UX kfunc 实读断言；AK3
`hmbird_builtin.txt` 增加 `audio_path_guard=rt_exempt+prio_boost+ux_state`；
`test_game_opt_legacy.py` 增加对应离线断言。残余风险：音频线程 comm 前缀
依赖原厂命名（`Audio*`/`FastMixer`/`bt_*`/`a2dp`/`lhdc`/`oplus_a2dp*` 等），
若 HAL/编码线程改名需要补前缀；`hb_bpf_get_ux_state` 直接读 6.6
sched_assist 任务对象，若厂商 sched_assist 升级改变布局需同步更新并通过 CI
偏移断言；真机需确认 attach 后无 HAL write timeout/电流声，且游戏帧率/功耗
无回退。

## 6. 现有 FLASH.md 验证项的边界

`FLASH.md` 第 3 节的检查只能证明“内置 hmbird_II 初始化 + 控制面出现 +
governor 注册”，
**不能证明调频/调度在跑**。本机实测就是这组检查全过、但 `scaling_governor` 仍是
`walt`、manager 未注册。判定“是否生效”请用
`tools/hmbird/verify_hmbird.sh`，它把上面每条链路分开报 PASS/FAIL。

2026-12-10 起生成的 `FLASH.md` 还要求看 run.log 最后一次 manager 启动后有没有
`Cannot find member cgroup_init in kernel BTF` / `-95`：这是判断“AK3 是否真的
换成带 struct_ops cgroup 字段的内核”的直接证据，`uname -r` 在多次构建之间不变，
不能拿它区分。
