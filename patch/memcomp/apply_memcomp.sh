#!/bin/bash
# 把 nakixii/memcomp RFC v1 回移到 RMX5010 的 6.6.118 内核树。
#
# 用法：apply_memcomp.sh <内核源码目录>
#
# 设计要点：
#   * 新增文件（mm/memcomp.c、mm/memcomp/、头文件、文档、selftest 与
#     KUnit 兼容用的 lib/kunit/user_alloc.c）整份拷贝到内核树。
#   * 已有文件的集成点（swap 编码、vmscan/rmap/shmem/userfaultfd/migrate/
#     page_io/mincore/memcontrol 等）由 memcomp_6.6.patch 应用；补丁基于
#     6.6.118（2a4726b1）生成，带 sha256 自检。
#   * gki_defconfig 强制 memcomp 的互斥约束：ZRAM/ZSWAP=n、SWAP=y、
#     MEMCOMP=y，默认压缩机 zstd。
#   * 脚本幂等性：内核树已包含 memcomp 时直接失败，避免半应用状态。
set -euo pipefail

COMMON="${1:?用法: apply_memcomp.sh <内核源码目录>}"
PATCH_DIR="$(cd "$(dirname "$0")" && pwd)"

fail() {
	echo "::error::$*"
	exit 1
}

[ -d "$COMMON/kernel/sched" ] || fail "${COMMON} 不像内核源码目录"
[ -f "$COMMON/Makefile" ] || fail "${COMMON}/Makefile 不存在"

if [ -e "$COMMON/mm/memcomp.c" ] || [ -e "$COMMON/include/linux/memcomp.h" ]; then
	fail "内核树已经包含 memcomp（或存在残留），拒绝重复应用"
fi

VER=$(awk -F'=' '/^VERSION[ \t]*=/{gsub(/ /,"",$2); print $2; exit}' "$COMMON/Makefile")
PAT=$(awk -F'=' '/^PATCHLEVEL[ \t]*=/{gsub(/ /,"",$2); print $2; exit}' "$COMMON/Makefile")
SUB=$(awk -F'=' '/^SUBLEVEL[ \t]*=/{gsub(/ /,"",$2); print $2; exit}' "$COMMON/Makefile")
[ "${VER}.${PAT}.${SUB}" = "6.6.118" ] || \
	fail "memcomp 回移只针对 6.6.118（当前 ${VER}.${PAT}.${SUB}）"

if [ -f "$PATCH_DIR/SHA256SUMS" ]; then
	echo "== 校验 memcomp 补丁与新增源码哈希 =="
	(cd "$PATCH_DIR" && sha256sum -c SHA256SUMS)
fi

cd "$COMMON"

echo "== [1/3] 拷贝 memcomp 新增文件 =="
cp -a "$PATCH_DIR/src/." "$COMMON/"
for f in mm/memcomp.c include/linux/memcomp.h mm/memcomp_rmap.h \
	 mm/memcomp/api.h mm/memcomp_rmap.h mm/memcomp/tests/suite.h; do
	[ -f "$f" ] || fail "拷贝后缺少 $f"
done
echo "  mm/memcomp.c + mm/memcomp/（含 tests/）+ include/linux/memcomp.h"

echo "== [2/3] 应用已有文件的 memcomp 集成补丁 =="
PATCH_LOG=$(mktemp)
trap 'rm -f "$PATCH_LOG"' EXIT
if ! patch -p1 --forward --batch --no-backup-if-mismatch -F 3 \
	< "$PATCH_DIR/memcomp_6.6.patch" > "$PATCH_LOG" 2>&1; then
	cat "$PATCH_LOG"
	fail "memcomp_6.6.patch 应用失败"
fi
cat "$PATCH_LOG"

echo "== [3/3] 调整 gki_defconfig（memcomp 与 zram/zswap 互斥）=="
DEFCONFIG=arch/arm64/configs/gki_defconfig
[ -f "$DEFCONFIG" ] || fail "缺少 ${DEFCONFIG}"

# memcomp 的 Kconfig 硬性要求 ZRAM=n、ZSWAP=n、SWAP=y。
# 先清掉旧的行，再写入明确的最终值，避免 defconfig 里重复/冲突。
sed -i \
	-e '/^CONFIG_ZRAM=/d' -e '/^CONFIG_ZRAM_/d' \
	-e '/^# CONFIG_ZRAM is not set$/d' \
	-e '/^CONFIG_ZSWAP=/d' -e '/^CONFIG_ZSWAP_/d' \
	-e '/^# CONFIG_ZSWAP is not set$/d' \
	-e '/^CONFIG_SWAP=/d' -e '/^# CONFIG_SWAP is not set$/d' \
	-e '/^CONFIG_MEMCOMP=/d' \
	-e '/^CONFIG_MEMCOMP_DEFAULT_COMPRESSOR=/d' \
	-e '/^CONFIG_CRYPTO_ZSTD=/d' -e '/^# CONFIG_CRYPTO_ZSTD is not set$/d' \
	"$DEFCONFIG"
cat >> "$DEFCONFIG" <<'EOF'

# memcomp backport: ZRAM/ZSWAP must be off, default compressor zstd.
# CONFIG_ZRAM is not set
# CONFIG_ZSWAP is not set
CONFIG_SWAP=y
CONFIG_MEMCOMP=y
CONFIG_MEMCOMP_DEFAULT_COMPRESSOR="zstd"
CONFIG_CRYPTO_ZSTD=y
EOF

grep -q '^config MEMCOMP$' mm/Kconfig || fail "mm/Kconfig 未包含 CONFIG_MEMCOMP"
grep -q 'depends on MMU && 64BIT && CRYPTO && SWAP && ZRAM=n && !ZSWAP' mm/Kconfig || \
	fail "CONFIG_MEMCOMP 依赖约束缺失"
grep -q '__setup("memcomp.compressor="' mm/memcomp.c || fail "缺少 memcomp.compressor 启动参数"
# 6.6 在 setup_swap_map_and_extents() 里才定 p->max；bitmap 必须在那之后分配，
# 否则按 p->max=0 分配到 0 大小对象，之后 set_bit/clear_bit 会写越界。
setup_line=$(grep -n 'nr_extents = setup_swap_map_and_extents(p, swap_header, swap_map,' mm/swapfile.c | head -1 | cut -d: -f1)
alloc_line=$(grep -n 'error = swap_memcomp_transport_alloc(p);' mm/swapfile.c | head -1 | cut -d: -f1)
[ -n "$setup_line" ] && [ -n "$alloc_line" ] && [ "$alloc_line" -gt "$setup_line" ] || \
	fail "swap_memcomp_transport_alloc 必须在 setup_swap_map_and_extents 之后（p->max 已确定）"
grep -q 'mm_kobj, &memcomp_attr_group' mm/memcomp.c || fail "缺少 /sys/kernel/mm/memcomp sysfs 注册"
grep -qx 'CONFIG_MEMCOMP=y' "$DEFCONFIG" || fail "gki_defconfig 缺少 CONFIG_MEMCOMP=y"
grep -qx 'CONFIG_SWAP=y' "$DEFCONFIG" || fail "gki_defconfig 缺少 CONFIG_SWAP=y"
grep -qx '# CONFIG_ZRAM is not set' "$DEFCONFIG" || fail "gki_defconfig 未关闭 ZRAM"
grep -qx '# CONFIG_ZSWAP is not set' "$DEFCONFIG" || fail "gki_defconfig 未关闭 ZSWAP"
if grep -qE '^CONFIG_(ZRAM|ZSWAP)' "$DEFCONFIG"; then
	fail "gki_defconfig 仍有启用的 ZRAM/ZSWAP 配置"
fi

echo "memcomp 已接入 6.6.118：SWAP=y, MEMCOMP=y, ZRAM=n, ZSWAP=n, compressor 默认 zstd"
