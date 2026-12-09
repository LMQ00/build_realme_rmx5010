# RMX5010 刷写清单

本文件是 `tools/flash/build_flash_kit.py` 生成产物的示例/占位；仓库不再保存带
固定 AK3 哈希的清单，避免把旧内核包误当成当前构建。实际刷机时用 CI 的
`enable_hmbird_ext=true` AK3、原厂 `dtbo.img` 和用户态模块重新生成：

```bash
python3 tools/flash/build_flash_kit.py \
  --stock-dtbo  /path/dtbo.img \
  --ak3         /path/AK3_<ksuver>_realme_GT7pro_BakaSU.zip \
  --hmbird-userspace /path/hmbird_userspace_ksu-6.6.118.zip \
  --lz4-ksu     /path/lz4kds-ksu-6.6.118.zip \
  --out         ./out/flash-kit
```

要求：

- AK3 必须由本分支 `enable_hmbird_ext=true` 构建，且包内含
  `hmbird_builtin.txt`（内容 `hmbird_builtin=CONFIG_OPLUS_BSP_SCHED_EXT=y`）；
  工具会拒绝旧的 `=m` AK3。
- `dtbo.img` 用设备当前 ROM 的原厂镜像；工具输出整分区 25,165,824 字节并保留
  `0x703000` 的 AVB0 尾部、更新 AVB 尺寸/摘要。
- hmbird_II 已编进内核，清单里不再有独立 hmbird_II 模块；只需用户态
  `hmbird_userspace_ksu-*.zip`。
- 生成的 `FLASH.md` 会带本次产物的 sha256 与逐分区步骤；以生成版为准。
