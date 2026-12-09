#!/usr/bin/env python3
"""Inject OPLUS hmbird DT nodes into a DTBO.

Two nodes are supported, each in its own fragment with target = <&soc>:

  /soc/oplus,hmbird/version_type { type = "HMBIRD_OGKI"; }
  /soc/oplus,hmbird/config_type  { type = "HMBIRD_EXT";  }

version_type selects the in-tree (Ace 6 style) hmbird stack; config_type is
what the 6.12 hmbird_II sched_ext module reads to decide whether to init.
Only entries whose root oplus,project-id matches --project-id are touched
(default 0x6018 = RMX5010).  Each target entry gets the new fragments appended
after the highest existing fragment@N so no existing structure offset moves.
The original file is never modified: output is written atomically to
--output.

The FDT text is produced/compiled with dtc (stdin/stdout, no temp files).
Before inserting anything we verify that a dtc round-trip of the untouched
entry is lossless; after inserting we verify the fragment, the __fixups__/soc
entry, the preserved fragment set, and that non-target entries are byte
identical to the input.
"""
import argparse
import hashlib
import os
import pathlib
import re
import struct
import subprocess
import sys

DTBO_MAGIC = 0xD7B7AB1E
FDT_MAGIC = 0xD00DFEED
FRAG_RE = re.compile(r"\bfragment@(\d+)\s*\{")
ROOT_CLOSE_RE = re.compile(r"\n\};\s*\Z")

FRAGMENT = """\n\tfragment@{idx} {{\n\t\ttarget = <0xffffffff>;\n\n\t\t__overlay__ {{\n\t\t\toplus,hmbird {{\n{nodes}\t\t}};\n\t}};\n}};\n"""
NODE = """\t\t\t{node} {{\n\t\t\t\ttype = "{typ}";\n\t\t\t}};\n"""


def die(msg, code=1):
    print("error: %s" % msg, file=sys.stderr)
    raise SystemExit(code)


def align4(n):
    return (n + 3) & ~3


def cstr(buf, off):
    end = buf.find(b"\x00", off)
    if end < 0:
        die("unterminated string at %d" % off)
    return buf[off:end].decode("utf-8", "replace")


def check_dtc(dtc):
    try:
        r = subprocess.run([dtc, "--version"], stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True)
    except FileNotFoundError:
        die("找不到 dtc，请安装 device-tree-compiler")
    if r.returncode != 0:
        die("dtc --version 失败: %s" % r.stderr.strip())
    return r.stdout.strip()


def parse_dtc_version(dtc):
    out = check_dtc(dtc)
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
    if not m:
        die("无法解析 dtc 版本: %s" % out)
    return tuple(int(x) for x in m.groups())


def run_dtc(dtc, args, data):
    r = subprocess.run([dtc, "-qq"] + args, input=data,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if r.returncode != 0:
        die("dtc %s 失败: %s" % (" ".join(args), r.stderr.decode("utf-8", "replace")[:800]))
    return r.stdout


def fdt_root_props(blob):
    if len(blob) < 40:
        die("FDT 太短")
    magic, total, off_struct, off_strings, off_rsv, ver, last, cpuid, size_str, size_struct = \
        struct.unpack_from(">10I", blob, 0)
    if magic != FDT_MAGIC:
        die("FDT magic 错误: 0x%08x" % magic)
    if total > len(blob):
        die("FDT total_size %d 超过 entry 大小 %d" % (total, len(blob)))
    strings = blob[off_strings:off_strings + size_str]
    pos = off_struct
    depth = 0
    props = {}
    while True:
        if pos + 4 > len(blob):
            die("FDT struct 越界")
        tok = struct.unpack_from(">I", blob, pos)[0]
        pos += 4
        if tok == 1:          # BEGIN_NODE
            end = blob.find(b"\x00", pos)
            if end < 0:
                die("FDT node 名未终止")
            pos = align4(end + 1)
            depth += 1
        elif tok == 2:        # END_NODE
            depth -= 1
        elif tok == 3:        # PROP
            ln, nameoff = struct.unpack_from(">II", blob, pos)
            pos += 8
            val = blob[pos:pos + ln]
            pos = align4(pos + ln)
            if depth == 1:
                props[cstr(strings, nameoff)] = val
        elif tok == 4:        # NOP
            pass
        elif tok == 9:        # END
            break
        else:
            die("FDT token 0x%x 无法识别" % tok)
    return props


def fragment_set(dts):
    return set(int(x) for x in FRAG_RE.findall(dts))
def fdt_tree(blob):
    """Parse an FDT blob into {path: {prop: raw bytes}} for semantic compare."""
    magic, total, off_struct, off_strings, off_rsv, ver, last, cpuid, size_str, size_struct = \
        struct.unpack_from(">10I", blob, 0)
    if magic != FDT_MAGIC:
        die("FDT magic 错误: 0x%08x" % magic)
    strings = blob[off_strings:off_strings + size_str]
    pos = off_struct
    tree = {}
    path = ""
    while True:
        if pos + 4 > len(blob):
            die("FDT struct 越界")
        tok = struct.unpack_from(">I", blob, pos)[0]
        pos += 4
        if tok == 1:          # BEGIN_NODE
            end = blob.find(b"\x00", pos)
            if end < 0:
                die("FDT node 名未终止")
            name = blob[pos:end].decode("utf-8", "replace")
            pos = align4(end + 1)
            if not name:          # root node
                path = ""
            else:
                path = path + "/" + name if path else "/" + name
            tree.setdefault(path, {})
        elif tok == 2:        # END_NODE
            path = path.rsplit("/", 1)[0]
        elif tok == 3:        # PROP
            ln, nameoff = struct.unpack_from(">II", blob, pos)
            pos += 8
            tree[path][cstr(strings, nameoff)] = blob[pos:pos + ln]
            pos = align4(pos + ln)
        elif tok == 4:        # NOP
            pass
        elif tok == 9:        # END
            break
        else:
            die("FDT token 0x%x 无法识别" % tok)
    return tree


def fragment_set_tree(tree):
    return set(int(m.group(1)) for m in
               (re.match(r"^/fragment@(\d+)$", k) for k in tree) if m)




def add_soc_fixup(dts, frag_idx):
    """Append the new fragment to __fixups__/soc so the loader patches target."""
    path = "/fragment@%d:target:0" % frag_idx
    lines = dts.splitlines(keepends=True)
    for i, line in enumerate(lines):
        if re.match(r"\s*soc = \"", line) and line.rstrip().endswith(";"):
            tail = line.rstrip()
            lines[i] = tail[:-1] + ', "%s";\n' % path
            return "".join(lines), path
    die("找不到 __fixups__/soc 属性")


def patch_entry(dtc, blob, nodes, idx):
    orig_tree = fdt_tree(blob)
    dts = run_dtc(dtc, ["-I", "dtb", "-O", "dts", "-"], blob).decode("utf-8")

    # Sanity: this dtc must round-trip the untouched entry without changing the
    # FDT semantics.  Compare parsed trees, not DTS text, so harmless
    # formatting differences between dtc versions don't matter.
    rt = run_dtc(dtc, ["-I", "dts", "-O", "dtb", "-@", "-o", "/dev/stdout", "-"], dts.encode())
    if fdt_tree(rt) != orig_tree:
        die("dtc %s 的 DTS round-trip 改变了 entry 语义，拒绝继续"
            % ".".join(str(x) for x in parse_dtc_version(dtc)))

    old_frags = fragment_set_tree(orig_tree)
    if idx in old_frags:
        die("fragment@%d 已存在" % idx)
    m = ROOT_CLOSE_RE.search(dts)
    if not m:
        die("找不到根节点收尾 };")
    body = "".join(NODE.format(node=node, typ=typ) for node, typ in nodes)
    frag = FRAGMENT.format(idx=idx, nodes=body)
    new_dts, fixup_path = add_soc_fixup(dts[:m.start()] + frag + dts[m.start():], idx)
    new_blob = run_dtc(dtc, ["-I", "dts", "-O", "dtb", "-@", "-o", "/dev/stdout", "-"], new_dts.encode())

    tree = fdt_tree(new_blob)
    frag_path = "/fragment@%d" % idx
    if frag_path not in tree:
        die("新 entry 缺少 %s" % frag_path)
    if tree[frag_path].get("target") != b"\xff\xff\xff\xff":
        die("新 entry 的 target 不是 <0xffffffff>")
    for node, typ in nodes:
        npath = frag_path + "/__overlay__/oplus,hmbird/" + node
        if npath not in tree:
            die("新 entry 缺少 %s" % npath)
        if tree[npath].get("type") != typ.encode() + b"\x00":
            die("新 entry 的 %s 值不是 %s" % (node, typ))
    if fragment_set_tree(tree) != old_frags | {idx}:
        die("fragment 集合异常：期望 %s，实际 %s"
            % (sorted(old_frags | {idx}), sorted(fragment_set_tree(tree))))
    fixup = tree.get("/__fixups__", {}).get("soc", b"")
    if fixup_path.encode() not in fixup:
        die("__fixups__/soc 里没有 %s" % fixup_path)
    return new_blob


def _be32(buf, off):
    return struct.unpack_from(">I", buf, off)[0]


def _be64(buf, off):
    return struct.unpack_from(">Q", buf, off)[0]


def update_avb(image, new_total):
    """更新 AVBf.original_image_size 与 dtbo hash descriptor 的 image_size/digest。

    只改尺寸和摘要，不重签 vbmeta（签名仍然无效，设备必须已关闭 AVB 验证）。
    返回 (footer_updated, desc_updated)。
    """
    if len(image) < 64:
        return False, False
    foot_off = len(image) - 64
    if image[foot_off:foot_off + 4] != b"AVBf":
        print("warning: 末尾没有 AVBf footer，跳过 AVB 尺寸更新")
        return False, False
    voff = _be64(image, foot_off + 20)
    vsize = _be64(image, foot_off + 28)
    if voff + 256 > len(image) or image[voff:voff + 4] != b"AVB0":
        print("warning: AVB footer 指到的 vbmeta 无效，跳过 AVB 尺寸更新")
        return False, False
    auth = _be64(image, voff + 12)
    desc_off = _be64(image, voff + 96)
    desc_size = _be64(image, voff + 104)
    p = voff + 256 + auth + desc_off
    end = p + desc_size
    updated = False
    while p + 16 <= end and p + 16 <= len(image):
        tag = _be64(image, p)
        following = _be64(image, p + 8)
        if tag == 0:
            break
        if tag == 2 and p + 132 <= len(image):
            image_size = _be64(image, p + 16)
            alg = bytes(image[p + 24:p + 56]).split(b"\x00")[0].decode("ascii", "replace")
            pn = _be32(image, p + 56)
            salt_len = _be32(image, p + 60)
            digest_len = _be32(image, p + 64)
            name_off = p + 132
            name = bytes(image[name_off:name_off + pn])
            salt_off = name_off + pn
            digest_off = salt_off + salt_len
            if name == b"dtbo" and image_size == new_total:
                updated = True
                break
            if name == b"dtbo" and digest_off + digest_len <= len(image):
                import hashlib
                salt = bytes(image[salt_off:digest_off])
                digest = hashlib.new(alg, salt + bytes(image[:new_total])).digest()
                if len(digest) != digest_len:
                    die("AVB 摘要长度不一致：%s 期望 %d 实际 %d" % (alg, digest_len, len(digest)))
                struct.pack_into(">Q", image, p + 16, new_total)
                image[digest_off:digest_off + digest_len] = digest
                updated = True
                print("avb: dtbo hash descriptor image_size=%d digest=%s"
                      % (new_total, digest.hex()[:16]))
                break
        p += 16 + following
    struct.pack_into(">Q", image, foot_off + 12, new_total)
    print("avb: footer original_image_size=%d" % new_total)
    return True, updated


def append_tail(image, data, old_total, pad_to):
    """把原镜像 total_size 之后的非零尾部（RMX5010 的 AVB0 footer 在 0x703000）
    原样放回同一绝对偏移，再补零到 pad_to。返回 (image, tail_offset)。

    只在 --pad-to 时启用：精确 total_size 输出没有空间保留尾部。
    """
    tail_start = len(data)
    for i in range(old_total, len(data)):
        if data[i]:
            tail_start = i
            break
    if not pad_to:
        return image, None
    if tail_start < len(data):
        if pad_to < tail_start:
            die("--pad-to %d 小于尾部数据偏移 %d（会截断 AVB/尾部）" % (pad_to, tail_start))
        if len(image) > tail_start:
            die("新镜像 %d 已越过尾部数据偏移 %d" % (len(image), tail_start))
        image += b"\x00" * (tail_start - len(image))
        image += data[tail_start:min(len(data), pad_to)]
    if len(image) < pad_to:
        image += b"\x00" * (pad_to - len(image))
    return image, tail_start if tail_start < len(data) else None


def main():
    ap = argparse.ArgumentParser(description="给 DTBO 注入 HMBIRD_OGKI 版本节点")
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--project-id", default="0x6018", help="oplus,project-id，默认 0x6018")
    ap.add_argument("--type", default="HMBIRD_OGKI",
                    help="version_type 的值，空字符串表示不注入")
    ap.add_argument("--config-type", default="HMBIRD_EXT",
                    help="config_type 的值，空字符串表示不注入")
    ap.add_argument("--fragment", type=int, default=0, help="强制 fragment 编号；默认最大+1")
    ap.add_argument("--dtc", default="dtc")
    ap.add_argument("--pad-to", type=lambda s: int(s, 0), default=0,
                    help="补零到指定字节数（给需要整分区镜像的刷写工具）")
    args = ap.parse_args()

    inp = pathlib.Path(args.input)
    out = pathlib.Path(args.output)
    if not inp.is_file():
        die("输入不存在: %s" % inp)
    if inp.resolve() == out.resolve():
        die("--input 与 --output 不能是同一个文件")

    dtc_ver = check_dtc(args.dtc)
    dtc_version = parse_dtc_version(args.dtc)
    # dtc 1.7.0 (Ubuntu 24.04) mangles string escapes on DTS round-trip, which
    # corrupts properties like oplus,panel-power-*-sequence. 1.7.1 fixed it.
    if dtc_version < (1, 7, 1):
        die("dtc %s 的字符串转义 round-trip 有损，请用 dtc >= 1.7.1（本工具用 1.7.2 验证）"
            % dtc_ver)
    project_id = int(args.project_id, 0)

    data = inp.read_bytes()
    if len(data) < 32:
        die("文件太短，不是 DTBO")
    magic, total, header_size, entry_size, entry_count, entries_offset, page_size, version = \
        struct.unpack_from(">8I", data, 0)
    if magic != DTBO_MAGIC:
        die("DTBO magic 错误: 0x%08x（期望 0x%08x）" % (magic, DTBO_MAGIC))
    if header_size != 32 or entry_size != 32:
        die("不支持的 DTBO header/entry size: %d/%d" % (header_size, entry_size))
    if entries_offset + entry_count * entry_size > len(data):
        die("DTBO 表越界")
    if total > len(data):
        die("DTBO total_size %d 超过文件大小 %d" % (total, len(data)))

    print("dtc: %s" % dtc_ver)
    print("input: %s (%d bytes, sha256 %s)" % (inp, len(data), hashlib.sha256(data).hexdigest()))
    print("entries: %d, total_size: %d" % (entry_count, total))

    entries = []
    for i in range(entry_count):
        sz, off, ent_id, rev, c0, c1, c2, c3 = struct.unpack_from(">8I", data, entries_offset + i * entry_size)
        if off + sz > len(data) or sz < 40:
            die("entry %d 越界或过小" % i)
        blob = data[off:off + sz]
        props = fdt_root_props(blob)
        pid = None
        if "oplus,project-id" in props:
            raw = props["oplus,project-id"]
            if len(raw) == 4:
                pid = struct.unpack(">I", raw)[0]
            elif len(raw) == 8:
                pid = struct.unpack(">II", raw)[0]
        entries.append({"i": i, "size": sz, "off": off, "id": ent_id, "rev": rev,
                        "custom": (c0, c1, c2, c3), "blob": blob, "pid": pid})
        print("  entry %d: size=%d project=%s%s" % (
            i, sz, ("0x%x" % pid) if pid is not None else "absent",
            "  <-- target" if pid == project_id else ""))

    targets = [e for e in entries if e["pid"] == project_id]
    if not targets:
        die("没有任何 entry 的 oplus,project-id == 0x%x" % project_id, code=2)

    for e in targets:
        wanted = []
        if args.type and args.type.encode() not in e["blob"]:
            wanted.append(("version_type", args.type))
        if args.config_type and args.config_type.encode() not in e["blob"]:
            wanted.append(("config_type", args.config_type))
        if not wanted:
            print("  entry %d 已包含所需节点，保持原样" % e["i"])
            continue

        if args.fragment:
            idx = args.fragment
        else:
            idx = max(fragment_set(run_dtc(args.dtc, ["-I", "dtb", "-O", "dts", "-"],
                                          e["blob"]).decode("utf-8")), default=0) + 1
        print("  entry %d: 注入 fragment@%d (%s)" % (
            e["i"], idx, ", ".join("%s=%s" % (n, t) for n, t in wanted)))
        e["new_blob"] = patch_entry(args.dtc, e["blob"], wanted, idx)

    # Rebuild the container: header + table + sequential payload.
    cur = entries_offset + entry_count * entry_size
    table = bytearray()
    payload = bytearray()
    for e in entries:
        blob = e.get("new_blob", e["blob"])
        table += struct.pack(">8I", len(blob), cur, e["id"], e["rev"], *e["custom"])
        payload += blob
        cur += len(blob)
    new_total = cur
    header = struct.pack(">8I", magic, new_total, header_size, entry_size,
                         entry_count, entries_offset, page_size, version)
    image = header + table + payload

    if args.pad_to and args.pad_to < new_total:
        die("--pad-to %d 小于镜像 %d" % (args.pad_to, new_total))
    image, tail_off = append_tail(image, data, total, args.pad_to)
    if tail_off is not None:
        tail = data[tail_off:min(len(data), args.pad_to)]
        if image[tail_off:tail_off + len(tail)] != tail:
            die("尾部数据（AVB footer）没有被原样保留")
        print("preserve tail: 0x%x..0x%x" % (tail_off, tail_off + len(tail)))
    if args.pad_to:
        image = bytearray(image)
        update_avb(image, new_total)

    # Post checks.
    m2, t2, h2, e2, c2, o2, p2, v2 = struct.unpack_from(">8I", image, 0)
    if (m2, t2, h2, e2, c2, o2, p2, v2) != (magic, new_total, header_size, entry_size,
                                            entry_count, entries_offset, page_size, version):
        die("重建后的 header 不自洽")
    for e in entries:
        sz, off = struct.unpack_from(">II", image, entries_offset + e["i"] * entry_size)
        blob = image[off:off + sz]
        if struct.unpack_from(">I", blob, 0)[0] != FDT_MAGIC:
            die("entry %d 的 FDT magic 错误" % e["i"])
        if e["pid"] == project_id:
            for node, typ in (("version_type", args.type),
                              ("config_type", args.config_type)):
                if not typ:
                    continue
                if blob.count(typ.encode()) != 1:
                    die("entry %d 的 %s=%s 数量不是 1" % (e["i"], node, typ))
                if node.encode() not in blob:
                    die("entry %d 缺少 %s" % (e["i"], node))
        elif blob != e["blob"]:
            die("非目标 entry %d 被意外修改" % e["i"])

    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_bytes(image)
    os.replace(tmp, out)
    os.chmod(out, 0o644)
    print("output: %s (%d bytes, sha256 %s)" % (out, len(image), hashlib.sha256(image).hexdigest()))
    print("OK")


if __name__ == "__main__":
    main()
