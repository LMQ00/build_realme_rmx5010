# D 基线：attach 回滚路径 `enqueue_task_fair` 的 `list_add double add`

2026-12-14 在 RMX5010（D 基线整包：in-tree WALT 只编入不导出、厂商
`sched-walt.ko` **原样 stock 不空心化**、dtbo `9364ec93…`、17.0 用户态
manager、feeder 已装）上复现：manager 空闲正常（`attach_ret=0`、
`scx_enabled=0`、`governor=walt`），feeder 投喂 `type=1` 约 5 秒后内核
panic 重启。

```text
list_add double add: new=ffffff88f5eabb78, prev=ffffff8b6e355700, next=ffffff88f5eabb78.
kernel BUG at lib/list_debug.c:37!
CPU: 7 PID: 22051 Comm: sched_ext_ops_h
Call trace:
 __list_add_valid_or_report+0x88/0xdc
 enqueue_task_fair+0x380/0x734
 enqueue_task+0x94/0x188
 sched_enq_and_set_task+0x54/0xa4
 scx_ops_disable_workfn+0x600/0x9d4
 kthread_worker_fn+0x11c/0x264
```

## 结论

回滚本身没有错；错在**回滚之前 fair 的 `cfs_tasks` 已经被污染**：

1. D 基线的活跃 WALT 是 stock 预编译 `sched-walt.ko`，它编译时
   `CONFIG_OPLUS_FEATURE_SCHED_ASSIST=y`，所以
   `android_rvh_replace_next_task_fair` 回调只把选择转发给 stock
   `oplus_bsp_sched_assist.ko` 的
   `android_rvh_replace_next_task_fair_handler()`；
2. 这两个 KO 编译时都**没有** `task_on_scx()` 过滤（`llvm-nm -u` 里没有
   `ext_sched_class`/`scx`/`task_on_scx` 符号），sched_assist 的 UX 选择
   会把已经被 sched_ext 接管的 ext 类任务当作 fair 的 next 交回来；
3. `pick_next_task_fair()` 的 `done` 路径无条件
   `list_move(&p->se.group_node, &rq->cfs_tasks)`。这个任务 fair 从未
   入队（`se->on_rq == 0`），于是 `group_node` 被挂进 `rq->cfs_tasks`，
   但 `on_rq` 仍是 0；
4. 之后 `scx_ops_disable_workfn()` 把任务换回 fair，
   `enqueue_task_fair() -> account_entity_enqueue()` 对同一个节点再
   `list_add(&se->group_node, &rq->cfs_tasks)`，`lib/list_debug.c` 判定
   `new == next`（节点已经在链表头），BUG → panic。

sched_ext 的 enable/disable 换类循环里，fair 的选择钩子都会跑：
enable 时 `__scx_ops_enabled` 在换类循环**之前**打开，disable 时
`__scx_ops_switched_all` 先清、`__scx_ops_enabled` 要等换类循环**之后**
才关，所以两个窗口 `scx_enabled()` 都是 true。污染可以在 enable 窗口
种下，也可以在 disable 回滚过程中由还没换回 fair 的 ext 任务被 fair 挑中
产生；panic 只是在回滚入队时被引爆。

## 反汇编对位（不是猜）

用与 CI 相同的 clang（`clang-r510928`，Android 18.0.0）在本树按 D 变体
编译出带符号 vmlinux（`CONFIG_DEBUG_INFO=y`），再对 panic 栈里的每个
`+offset` 做 `llvm-addr2line --inlines -f`。四个帧**全部对到同一条链**：

```bash
# 0xffffffc080100430 = enqueue_task_fair；+0x380 就是真机栈里的偏移
llvm-addr2line --inlines -f -e out/vmlinux 0xffffffc0801007b0
__list_add_valid        include/linux/list.h:0
__list_add              include/linux/list.h:150
list_add                include/linux/list.h:169
account_entity_enqueue  kernel/sched/fair.c:3688
enqueue_entity          kernel/sched/fair.c:5399
enqueue_task_fair       kernel/sched/fair.c:6854
```

- `enqueue_task_fair` 里**唯一**一处 `bl __list_add_valid_or_report` 就是
  内联的 `account_entity_enqueue()` 的
  `list_add(&se->group_node, &rq->cfs_tasks)`（fair.c:3688）；这条 `bl`
  在 `+0x37c`，返回地址正是 `+0x380`；
- 其余三个帧在同一个 clang 构建里也对到完全相同的偏移：
  - `enqueue_task+0x94`：`enqueue_task()` 里 `blr x8`
    （`p->sched_class->enqueue_task()`）的下一条指令；
  - `sched_enq_and_set_task+0x54`：`bl enqueue_task` 的下一条指令；
  - `scx_ops_disable_workfn+0x600`：换类循环里
    `bl sched_enq_and_set_task` 的返回地址（`+0x5fc` 的 `bl`）；
- 本机构建里 `enqueue_task_fair` 是 0x730（真机 0x734）、
  `sched_enq_and_set_task` 是 0xa0（真机 0xa4）——函数尾部多出的 4 字节来自
  CI 构建里我们没复刻的其它配置项，**不影响上面四个调用点的偏移**；
  `scx_ops_disable_workfn` 的大小（0x9d4）与真机完全一致。

也就是说，真机的 `enqueue_task_fair+0x380` **就是** fair 的
`account_entity_enqueue()` 对 `se->group_node` 的 `list_add()`，不是
rbtree、不是 WALT 自己的 BUG。

复现口径（不要用宿主机裸跑内核工具链，Docker 里跑）：

```bash
docker run --rm -v <6.6.118 树>:/work -v <clang-r510928>:/clang \
  rmx-kbuild:clang18 bash -lc '
    export PATH=/clang/bin:$PATH
    make -j16 LLVM=1 ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- \
      CC=clang LD=ld.lld HOSTLD=ld.lld O=/work/out-d \
      KCFLAGS+=-O2 KCFLAGS+=-Wno-error gki_defconfig
    make -j16 LLVM=1 ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- \
      CC=clang LD=ld.lld HOSTLD=ld.lld O=/work/out-d \
      KCFLAGS+=-O2 KCFLAGS+=-Wno-error Image'
```

同一个构建也核对了修法确实落地：

- `fair_pick_replace_next_task()` 的 `__traceiter_android_rvh_replace_next_task_fair`
  调用在 `__scx_ops_enabled` 静态键之后（`llvm-addr2line` 显示
  `fair_pick_replace_next_task` fair.c:8562，两个调用点分别 8631/8665）；
- `pick_next_task_fair()` 的 MRU 段先 `ldr w8, [p, #0x108]`
  （`p->se.on_rq`，se=`p+0xc0`、`on_rq` 在 se+0x48），只有非 0 才走
  `list_del_entry_valid/list_add_valid` 的 `list_move`；
- `WARN_ON_ONCE(task_on_scx(p))` 的静态键跳板（`arch_static_branch`）和
  `p->sched_class == &ext_sched_class` 比较都在，`brk #0x800` 只在
  “SCX 已启用且 fair 拿到 ext 任务”时触发。

## 为什么 stock sched_assist 会挑 ext 任务

stock `sched_assist.ko` 的替换入口先查 `is_hmbird_enable()`：

```text
android_rvh_replace_next_task_fair_handler:
  bl is_hmbird_enable
  tbnz w0, #0, .return          # hmbird 接管时整体跳过
  bl oplus_replace_next_task_fair
  ...
  bl set_next_entity            # 把挑中的 se 设成 cfs_rq->curr
```

`is_hmbird_enable()`：

```text
is_hmbird_enable:
  ldr x8, [sa_hmbird_ops]
  cbz x8, .false
  ldr x8, [x8]                  # ops->[0] 函数指针
  ... CFI 检查 ...
  blr x8
```

`sa_hmbird_ops` 由 `hmbird_sched_ops_init()` 从
`this_rq() + 0xed0` 取出。`0xed0` 正是
`struct rq.android_oem_data1[HMBIRD_OPS_IDX=14]`（`0xe60 + 14*8`），
只有 in-tree hmbird（`CONFIG_HMBIRD_SCHED`）初始化时才会写入。
本仓库这条路径明确 `# CONFIG_HMBIRD_SCHED is not set`（由内置
hmbird_II 取代），内置 hmbird_II 也不用 `android_oem_data1`，所以该槽位
为 0 → `is_hmbird_enable()` 返回 false → **sched_assist 的 UX 替换一直是
开着的**。这也是为什么 E（厂商 KO 空心化、改用 in-tree WALT）没有这条
栈：in-tree WALT 的 `walt_fair_task()` 带 `task_on_scx()` 过滤，ext 任务
根本不会进 MVP/UX 候选。

## 修法

两个改动都在 `sched_ext_core.patch`（`kernel/sched/fair.c`）：

1. **判据：`scx_enabled()` 时不调用厂商 next-task 替换钩子**。
   新增 `fair_pick_replace_next_task()`，两处
   `trace_android_rvh_replace_next_task_fair()` 都走它：

   ```c
   if (!scx_enabled())
           trace_android_rvh_replace_next_task_fair(...);
   ```

   不 attach 时 `scx_enabled()` 为 false，行为与以前逐字节一致；attach
   的 enable/disable 两个换类窗口都不会再让 fair 拿到 ext 任务。

2. **断言：fair 的 MRU `list_move` 只对真正入队的实体做**。
   `pick_next_task_fair()` 的 `done` 路径改成：

   ```c
   if (p->se.on_rq)
           list_move(&p->se.group_node, &rq->cfs_tasks);
   else
           WARN_ON_ONCE(task_on_scx(p));
   ```

   判据是 `se->on_rq`（fair 是否真的把该实体入队），不是
   `p->on_rq`（core 的入队标志，SCX 任务在跑时也是 QUEUED）。如果以后
   还有别的厂商路径把 ext 任务塞给 fair，至少不会再污染 `cfs_tasks`，
   并且留一次 WARN + 栈方便取证，而不是等到回滚时 `list_add double add`
   panic。

修法保持厂商 KO 原样（D 的取舍：不空心化、不动 stock 模块），单点改动、
可回滚；默认（不 attach）路径不变。

行为取舍：attach 期间厂商 UX/MVP 的 fair next-task 替换不再参与（detach 后
自动恢复）。这正是期望的语义——ext 任务归 BPF 调度器，fair 只应该调度它
真正入队的任务；stock 模块没有 `task_on_scx()` 过滤，无法只跳过 ext 候选。

### 另一个被排除的方向

- **不是 WALT 自己的 `WALT_BUG`/ravg**：那条栈是
  `fixup_cumulative_runnable_avg ← update_history ← walt_irq_work`，
  顶层不是 `lib/list_debug.c`；本轮 D 的 last_kmsg 里也没有 WALT_BUG。
- **不是 `sched_enq_and_set_task` 的锁/deq 语义漏了 dequeue**：换类循环
  用旧类（ext）的 `dequeue_task`，fair 侧状态在 enable 换类时已经清过；
  只要 fair 状态干净，回滚的 `enqueue_task_fair()` 只会 `list_add` 一次。
- **不是 hmbird_II 的 `should_pick` 把任务留成 ext**：那会走
  `enqueue_task_scx()`，栈顶不会出现 `enqueue_task_fair()`。
- **不是 in-tree WALT**：D 是 `WALT_COMPILE_ONLY/NO_EXPORTS`，in-tree
  WALT 不注册 hook、不跑 initcall；活跃的是 stock `sched-walt.ko`。

## 以后同类问题怎么查

1. 先看 panic 是不是 `lib/list_debug.c` 的 `list_add double add`，记下
   `new/prev/next`。`new == next` = 节点已经在链表头，典型是 `list_move`
   或重复 `list_add`。
2. `prev` 一般就是链表头。本内核 `rq->cfs_tasks` 在 `struct rq + 0xbc0`
   （CI 构建可同样用 `gdb ptype /o struct rq` 确认），`prev - 0xbc0` 应该
   落在 per-cpu rq 区（`ffffff8...`）。`new - offsetof(task, se.group_node)`
   可以反推 `task_struct`/`se`。
3. 别只看 `p->on_rq`：fair 链表和 rbtree 的账本在 `se->on_rq` 上。
   ext 类任务在 SCX 里跑时 `p->on_rq` 仍是 `QUEUED`，但 `se->on_rq == 0`。
4. 用带符号 vmlinux 对 frame offset 做 `llvm-addr2line --inlines -f`；
   栈里的 `+offset` 是 `bl` 的**返回地址**，用 `bl` 的下一条指令对源码。
   对不上整 8/4 字节时先比对函数大小和编译器版本，别直接否定。
5. 查 fair 里写 `group_node` 的点：`account_entity_enqueue()`
   （要求 `!se->on_rq`）、`set_next_task_fair()` 和
   `pick_next_task_fair()` 的 `done`（`list_move`）。6.6 的 `done` 路径
   没有 `on_rq` 守卫，是这类污染的入口。
6. 查 fair 的 vendor hook 注册者：
   `trace_android_rvh_replace_next_task_fair`、
   `trace_android_rvh_before_pick_task_fair`、
   `trace_android_rvh_after_{enqueue,dequeue}_task`。对每个 KO 跑
   `llvm-nm -u sched-walt.ko | grep -iE 'ext_sched_class|scx|task_on_scx'`：
   如果为空，就说明这个预编译模块不知道 sched_ext，它挑任务的行为必须在
   内核调用点挡住，不能指望改 KO。
7. 检查 stock sched_assist 的门：`is_hmbird_enable()` 依赖
   `rq.android_oem_data1[14]`，只有 in-tree hmbird 会填；本仓库
   `CONFIG_HMBIRD_SCHED=n` 时它恒为 0，sched_assist 的 UX 替换是活的。
8. 修完至少验证：attach → 10 分钟稳定 → detach/exit → 再 attach；每次都
   看 `SYSTEM_LAST_KMSG.txt` 有没有新的 `list_add`/WARN，以及
   `uptime`/`boot_id` 是否连续。

## 上机验证顺序（D 包）

1. 刷内核（AK3）→ 重启；确认 D 身份：`/proc/config.gz` 里
   `CONFIG_WALT_COMPILE_ONLY=y`、`CONFIG_WALT_NO_EXPORTS=y`、
   `CONFIG_SCHED_WALT=y`、`CONFIG_OPLUS_BSP_SCHED_EXT=y`，
   `__ksymtab_(sched_ravg_window|walt_)` 全带 `[sched_walt]` 标签，
   dtbo sha256 `9364ec93…`，`uname` 的 KERNEL_TIME 是 CI 值。
2. `feeder.sh status`：基线应为 `attach_ret=0`、`scx_enabled=0`、
   `scene.attached=none`、governor=`walt`。
3. `feeder.sh attach 60`。
4. 成功判据：`attach_ret=1`、`scx_enabled=1`、policy0/4/6/7 里存在的
   policy `scaling_governor=hmbird`、logcat 有 `HMBIRD_II_ENTER` /
   `attach:1` / `setGovernor`、`scene.attached=<scene>`。
5. 稳定观察 10 分钟：`uptime` 连续、无 `list_add`/`Oops`；
   `dmesg | grep -iE 'list_add|sched_ext|scx'` 干净。
6. `feeder.sh exit` 回退：`attach_ret=0`、`scx_enabled=0`、governor 回
   `walt`、设备不重启、last_kmsg 无第二次 `list_add double add`。
7. 如果仍 panic：优先取 `/data/persist_log/backup/SYSTEM_LAST_KMSG.txt`
   （只保留 WARN/ERR，不能用它判断 enable 走到了哪一步；`console-ramoops-0`
   在本机是损坏副本，别用）；记录 `boot_id`、`boot.reason.history`、
   `uptime` 和 `list_add double add` 的 `new/prev/next` 三地址。
