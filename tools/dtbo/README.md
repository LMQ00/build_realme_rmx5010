# DTBO hmbird 节点注入工具

`patch_hmbird_dtbo.py` 把 hmbird 的 DT 节点注入 DTBO 里
`oplus,project-id = 0x6018` 的 overlay：

- `/soc/oplus,hmbird/version_type { type = "HMBIRD_OGKI"; }`
  —— Ace 6（in-tree C hmbird）的版本声明；
- `/soc/oplus,hmbird/config_type { type = "HMBIRD_EXT"; }`
  —— 6.12 sched_ext + `hmbird_II` 模块的启用开关。

两个节点默认都注入，写在同一个 `target = <0xffffffff>`（`__fixups__/soc`
指回 `&soc`）的 fragment 里，追加在
最高 `fragment@N` 之后，现有结构偏移不变。也可以只注入其中一个：

```bash
# 只注入 version_type
python3 tools/dtbo/patch_hmbird_dtbo.py ... --config-type ""

# 只注入 config_type
python3 tools/dtbo/patch_hmbird_dtbo.py ... --type ""
```

## 本机 DTBO 结构

| entry | oplus,project-id | 说明 |
|---|---|---|
| 0 | 0x605f | 其他项目，不动 |
| 1 | 0x6018 | RMX5010（本机），会被修改 |
| 2 | 0x605e | 其他项目，不动 |
| 3 | 0x605f | 其他项目，不动 |
| 4 | 0x6018 | RMX5010（本机），会被修改 |
| 5 | 0x605e | 其他项目，不动 |

每个 entry 是一个 154 个 fragment 的 overlay。

## 用法

```bash
python3 tools/dtbo/patch_hmbird_dtbo.py \
  --input  /storage/emulated/0/Download/111/dtbo.img \
  --output /storage/emulated/0/Download/111/dtbo_hmbird_ext.img \
  --project-id 0x6018 \
  --type HMBIRD_OGKI \
  --config-type HMBIRD_EXT
```

可选：

- `--type VALUE`：`version_type` 的字符串，空串跳过；
- `--config-type VALUE`：`config_type` 的字符串，默认 `HMBIRD_EXT`，空串跳过；
- `--fragment N`：强制 fragment 编号；默认取现有最大编号 +1；
- `--pad-to N`：输出整分区镜像（N = 25,165,824）时使用；会把原镜像
  `total_size` 之后的非零尾部（AVB0 footer 在 `0x703000`）原样放回同一绝对
  偏移，再补零；
- `--dtc PATH`：指定 dtc。

要求 **dtc >= 1.7.1**（本工具用 1.7.2 验证）。dtc 1.7.0（Ubuntu 24.04
默认包）在 DTS round-trip 时会把 `\0` 开头的字符串转义解析错，导致
`oplus,panel-power-*-sequence` 这类属性被改写；工具检测到 1.7.0 会直接
报错退出，不会生成坏镜像。

## 整分区镜像与 AVB 尾部（不开机的坑）

RMX5010 的 `dtbo` 分区是 25,165,824 字节；DTBO blob 的 `total_size` 只有约
7.35 MB，`0x703000` 开始是 **AVB0 footer**，后面到分区末尾是零。只输出
`total_size` 大小的“精确镜像”会丢掉这段尾部：用 fastboot 写进去后，分区尾部
（包括 AVB0）不再是原厂内容，部分 bootloader/AVB 流程会拒绝启动。

所以给真机用的 dtbo 必须：

1. 文件大小 = 原分区大小 25,165,824；
2. `total_size` 之后的尾部（至少 `0x703000` 的 AVB0）保持原内容、原偏移。

`--pad-to 25165824`（或 `tools/flash/build_flash_kit.py` 默认的
`--pad-to auto`）会做这两件事，并把 AVBf.original_image_size 和 dtbo hash
descriptor 的 image_size/摘要更新到新 `total_size`；只把尾部原样拷回、不改
这两个尺寸会让 bootloader 按旧尺寸截断新增内容。vbmeta 签名不重签（设备必须
已关闭 AVB 验证）。仓库里的 `dtbo_hmbird_full_fit.img` 就是
25,165,824 字节、`0x703000` 有 AVB0 的已验证可开机样本；不要用只有 7.35 MB
的输出替换它。

## 算法

1. 大端解析 DTBO header（magic/header_size/entry_size/entry_count/
   entries_offset）。
2. 解析每个 entry 的 FDT root 属性，取 `oplus,project-id`。
3. 目标 entry 用 `dtc` 反编译；先做一次未修改的 round-trip，把原 FDT 和
   重编译后的 FDT 都解析成 `{节点路径: {属性: 原始字节}}` 做语义比较（不比较
   DTS 文本，避免不同 dtc 版本的格式差异）。
4. 若给了 `--pad-to`，重建后把原镜像 `total_size` 之后的非零尾部放回同一
   绝对偏移，再补零到 `--pad-to`；新 payload 越过尾部起点会直接报错，避免
   覆盖 AVB0。随后更新 AVBf.original_image_size 与 dtbo hash descriptor 的
   image_size/摘要（签名保持无效）。
5. 在根节点收尾前插入一个 fragment：

   ```dts
   fragment@N+1 {
       target = <0xffffffff>;
       __overlay__ {
           oplus,hmbird {
               version_type { type = "HMBIRD_OGKI"; };
               config_type  { type = "HMBIRD_EXT";  };
           };
       };
   };
   ```

   6.6 的 DTBO entry 反编译后，既有 fragment 的 `target` 是
   `0xffffffff` 占位、由 `__fixups__/soc` 指回 `&soc`。新 fragment 沿用同样
   写法：`target = <0xffffffff>`，并在 `__fixups__/soc` 里追加
   `"/fragment@N+1:target:0"`。
5. `dtc -@` 重编译后解析 FDT 断言：新 fragment 的 `target` 为
   `<0xffffffff>`、`oplus,hmbird/{version_type,config_type}` 的 `type` 值
   正确、fragment 集合只多一个新编号、`__fixups__/soc` 含新 fixup。
6. 重排 header + table + payload，更新 size/offset/total_size；原子写入输出。

## 幂等与安全

- 目标 entry 已含所需节点：跳过；重复运行输出字节一致。
- 只补缺失的节点（例如旧版工具只写了 `version_type`，本次会补上
  `config_type`）。
- 没有匹配的 project-id：退出码 2，不创建输出。
- 非目标 entry：逐字节比对，必须与输入相同。
- 原文件永不修改；输入输出相同路径会拒绝。

## 验证

```bash
strings -a dtbo_hmbird_ext.img | grep -c HMBIRD_OGKI   # 期望 2
strings -a dtbo_hmbird_ext.img | grep -c HMBIRD_EXT    # 期望 2
python3 tools/dtbo/patch_hmbird_dtbo.py --input dtbo_hmbird_ext.img \
  --output tmp/again.img                              # 幂等，输出可 cmp 相同
```

本仓库本轮用 `tmp/gt7pro原镜像/dtbo.img` + dtc 1.7.2 实测：输出
7,349,316 字节，两个 0x6018 entry（entry 1/4）各有 1 个 `HMBIRD_OGKI`
和 1 个 `HMBIRD_EXT`，重复运行 `cmp` 相同。dtc 1.7.0 会按上面的版本检查
拒绝运行。

## AVB

原 dtbo 在 0x703000 有 AVB0 footer。改数据后签名失效，本工具不伪造、不重签。
刷入前必须解锁并关闭验证，并备份原 dtbo。
