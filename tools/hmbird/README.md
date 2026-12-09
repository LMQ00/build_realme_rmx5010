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

输出按链路分组：内核 → DTBO → 模块 → 调速器 → 用户态调度器 → sched_ext/场景 →
结论。每项 `[PASS]/[FAIL]/[WARN]`，退出码 0 表示内核侧与用户态调度器都在位，
1 表示至少一环缺失。

判定依据和真机实测记录见 `patch/sched_ext/RUNTIME.md`。
