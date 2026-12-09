# hmbird 运行期：谁在什么场景调用它，以及现在到底有没有生效

本文回答两个问题，并给出可复现的判定方法：

1. 已经刷进去的 `hmbird` 调速器现在有没有作用？
2. 什么场景会调用 hmbird？

结论先行（2026-12-09，RMX5010 真机只读采集）：

- **内核侧在位**：sched_ext 内核、`ext_sched_class`、`HMBIRD_EXT` dtbo、`oplus_bsp_sched_ext.ko`、
  `/proc/sys/hmbird_II`、`/proc/sys/hmbird_Camera` 都在，`hmbird` governor 也已注册
  （`scaling_available_governors` 里有 `hmbird`）。
- **运行期没生效**：当前 `scaling_governor=walt`；`hmbird_manager_register=none`；
  `oplusHmbirdBpfManager` 进程不在；没有 BPF struct_ops，`hmbird_enable` 进不了
  `HMBIRD_II_SCENE`，`hmbird` governor 也不参与调频。
- **根因是用户态缺件，不是内核没编进去**：
  1. realme 原厂只有 manager 壳 `/system_ext/bin/oplusHmbirdBpfManager` 和它的 rc，
     **没有 `libhmbirdm.so`、没有 `vendor.oplus.hmbird.apex`**；
  2. realme 的 rc 只在 `ro.kernel.version=6.12` / `6.18` 时启动 manager，本机是 `6.6`；
  3. 一加 15（17.0.1.201）的 `libhmbirdm.so` 里的 BPF 调度器依赖 `bpf_iter_bits`
     （6.6.118 没有）和 15 个本仓库 16.0 源码里不存在的 `hb_bpf_*` kfunc。

> 只读验证命令：`adb shell su -c 'sh -s' < tools/hmbird/verify_hmbird.sh`
> （脚本只读，不写 sysctl、不加载模块、不启动服务）。

## 1. 内核侧调用链

模块 init（`patch/sched_ext/module/main.c:33`）依次做：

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

### 什么场景会调用 hmbird

| 场景 | 触发者 | 证据 |
|---|---|---|
| 开机常驻 | init rc：`sys.boot_completed=1` + 内核版本匹配 | `/system_ext/etc/init/oplusHmbirdBpfManager.rc` |
| 相机 4K60 录像 `id=50 video_4k60` | system_server → hummingbird HAL → manager | `/system_ext/etc/sys_hummingbird_scene_config.xml`：`hmbird state=false fps=60 phr=1,80,100 coefficient=900,1024,1024` |
| 相机连拍/无影抓拍 `id=90 burstcapture` | 同上；`hmbird state=true fps=30 phr=50,100 freq_policy=1,0 busy_pct=100` | 同上 |
| camera 线程级提频/隔离 | Camera HAL `libcsextimpl.so` 的 `CamHmbird` | 字符串 `/proc/sys/hmbird_Camera/cam_thread_set_params`；本仓库模块没有这个入口 |
| 小窗 / 后台相机 / 悬浮窗 | system_server `HmBirdWinManager`（`FLAG_HMBIRD_WIN`、`HmbirdWinInfoManager`） | `oplus-framework.jar` / `oplus-services.jar` 字符串 |
| multimedia 子场景 | `libhmbirdm.so` 的 `multimedia_*` struct_ops + `/proc/sys/hmbird_Camera/camera_sub_scene` | `strings libhmbirdm.so` |

这些场景全部依赖 manager 先启动并加载 BPF 调度器；manager 不在时，
写场景配置、写 `/proc/sys/hmbird_Camera`、system_server attach 场景都不会让
`hmbird` 真正参与调度/调频。

## 3. 真机现状（2026-12-09，只读采集）

```text
uname -r                 6.6.118-android15-8-g9bc34d5b0c79-abogki537459655-4k
ro.kernel.version        6.6
tainted                  4610（FORCE_LOAD 原厂 KO，预期）
dtbo                     version_type=HMBIRD_OGKI  config_type=HMBIRD_EXT
module                   oplus_bsp_sched_ext 已加载（srcversion 8C918D5B69234B1440501C8）
/proc/sys/hmbird_II      存在（hmbird_debug/frame_per_sec/...）
/proc/sys/hmbird_Camera  存在（8 项，无 cam_thread_set_params）
governor                 scaling_governor=walt；available 含 hmbird
manager                  /proc/sys/hmbird/common/hmbird_manager_register = none
manager_pid              0；ps 里没有 oplusHmbirdBpfManager
用户态文件               manager 壳 + rc + scene xml 在位；libhmbirdm.so/APEX 缺失
场景配置                 2 个：video_4k60、burstcapture
```

`tools/hmbird/verify_hmbird.sh` 的判定输出：`PASS=10 FAIL=6 WARN=5`，
退出码 1，结论“hmbird 未生效”。

## 4. 与一加 15（17.0.1.201）的差距

从 `vendor.oplus.hmbird.apex`（OP15 包）里解出的 `libhmbirdm.so` 内嵌 3 个 BPF ELF，
用 `bpftool btf dump` 取外部符号，与本仓库 `patch/sched_ext/module` 的 kfunc 对比：

- 内核核心 kfunc：`bpf_cpumask_*`、`bpf_iter_num_*` 在 6.6.118 的 BTF 里有；
  **`bpf_iter_bits_{new,next,destroy}` 没有**，而 3 个 BPF 对象都用了
  `bpf_for_each(bits, ...)`。
- 模块 kfunc：缺 15 个（`BTF_ID_FLAGS` 口径）：

  ```text
  hb_bpf_boost_soft_min_freq        hb_bpf_cfg_busy_pct_get
  hb_bpf_cfg_camera_sub_scene       hb_bpf_cfg_hmbird_feat_get
  hb_bpf_cfg_uclamp_ctrl_get        hb_bpf_consume_wake_boost
  hb_bpf_disallow_run_rq            hb_bpf_get_allow_mask
  hb_bpf_get_hmbird_feature_param   hb_bpf_get_topapp_boost_tbl
  hb_bpf_kick_cpu_if_idle           hb_bpf_lpm_disallow_touch
  hb_bpf_sched_hook_excuting        hb_bpf_sched_prop_update_masked
  hb_bpf_task_prio_type
  ```

- 模块 sysctl：17.0 的 lib 还会写 `/proc/sys/hmbird_II/scx_enabled`、`busy_pct`、
  `feature`、`uclamp_ctrl`、`qos_min_boost_khz`；本仓库 16.0 源码没有这些文件。
- OnePlusOSS 公开的 sm8850 分支只有 `sm8850_b_16.0.0_oneplus_15`（本仓库使用的
  就是它），**没有 17.x 源码**。也就是说 17.0 的用户态无法用公开内核源码对齐。

结论：直接拿 17.0.1.201 的 `libhmbirdm.so` 塞进 6.6 内核，BPF 加载会在 verifier
阶段因为缺 kfunc 失败；要推进只能“补内核/模块”或“换匹配的 16.x 用户态”。

## 5. 继续移植的步骤（按依赖顺序）

1. **补 `bpf_iter_bits`**：把 6.12 的 `bpf_iter_bits_{new,next,destroy}` 回移到
   6.6.118 的 `kernel/bpf/helpers.c`（`KF_ITER_NEW/NEXT/DESTROY` 6.6 已支持），
   并在 CI 里用 `bpftool btf dump file out/vmlinux` 断言三个 kfunc 存在。
2. **补模块 kfunc 或换 16.x 用户态**：
   - 优先找一加 15 **16.x** 固件：它的 `libhmbirdm.so` 与公开的 16.0 模块源码同代，
     缺的 kfunc 面会小很多；或
   - 按 17.0 用户态补上面 15 个 kfunc + 5 个 sysctl（没有公开 17.x 源码，需要从
     模块 BTF/字符串反推，成本高）。
3. **把用户态缺件补上**：`libhmbirdm.so` 不在 realme 分区里，需要从一加固件解出后
   用 KernelSU 模块 bind mount 到 `/system_ext/lib64/libhmbirdm.so`（manager 自带
   这个回退路径，见其字符串），并在 6.6 上补一条 init rc 启动
   `oplusHmbirdBpfManager`（原 rc 的 6.12/6.18 条件在 6.6 永远不会触发）。
4. **按场景验收**：开机看 `hmbird_manager_register` 变成 `oplusHmbirdBpfManager <pid>`，
   `scaling_governor` 被切到 hmbird，`/proc/sys/hmbird_II/scx_enabled` 为 1；
   再进相机 4K60 / 连拍，观察 `/proc/oplus_hmbird/scene_stat` 与
   `/sys/.../policyN/hmbird/soft_freq_*` 是否变化。

## 6. 现有 FLASH.md 验证项的边界

`FLASH.md` 第 3 节的检查只能证明“模块加载 + 控制面出现 + governor 注册”，
**不能证明调频/调度在跑**。本机实测就是这组检查全过、但 `scaling_governor` 仍是
`walt`、manager 未注册。判定“是否生效”请用
`tools/hmbird/verify_hmbird.sh`，它把上面每条链路分开报 PASS/FAIL。
