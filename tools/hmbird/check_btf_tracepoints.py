#!/usr/bin/env python3
"""校验 vmlinux BTF 里 17.0 tracepoint 的参数形状。

2026-12-11 真机曾因 hmbird_dispatch_enqueue_locked /
hmbird_task_can_run_on_rq 的 TP_PROTO 猜成 (task, task) 而 -22；这个脚本直接
解析 out/vmlinux 的 .BTF，检查 btf_trace_* 的 typedef 原型（跳过 tracepoint
隐藏的第一个 void *__data 参数），避免只看名字存在就放行。
"""
import struct
import sys

KIND_NAMES = {1: "INT", 2: "PTR", 3: "ARRAY", 4: "STRUCT", 5: "UNION",
              6: "ENUM", 7: "FWD", 8: "TYPEDEF", 9: "VOLATILE", 10: "CONST",
              11: "RESTRICT", 12: "FUNC", 13: "FUNC_PROTO", 14: "VAR",
              15: "DATASEC", 16: "FLOAT", 17: "DECL_TAG", 18: "TYPE_TAG",
              19: "ENUM64"}
EXTRA = {1: 4, 2: 0, 3: 12, 4: 12, 5: 12, 6: 8, 7: 0, 8: 0, 9: 0,
         10: 0, 11: 0, 12: 0, 13: 8, 14: 4, 15: 12, 16: 0, 17: 4,
         18: 0, 19: 12}


def elf_btf(path):
    data = open(path, "rb").read()
    if data[:4] != b"\x7fELF":
        return data
    if data[4] != 2 or data[5] != 1:
        raise SystemExit("%s 不是 64 位小端 ELF" % path)
    shoff = struct.unpack_from("<Q", data, 0x28)[0]
    shentsize = struct.unpack_from("<H", data, 0x3A)[0]
    shnum = struct.unpack_from("<H", data, 0x3C)[0]
    shstrndx = struct.unpack_from("<H", data, 0x3E)[0]

    def sh(i):
        o = shoff + i * shentsize
        name, typ, flags, addr, off, size = struct.unpack_from("<IIQQQQ", data, o)
        return name, off, size

    stroff = sh(shstrndx)[1]
    for i in range(shnum):
        nameoff, off, size = sh(i)
        end = data.find(b"\0", stroff + nameoff)
        name = data[stroff + nameoff:end].decode("utf-8", "replace")
        if name == ".BTF":
            return data[off:off + size]
    raise SystemExit("%s 里没有 .BTF section" % path)


def parse(btf):
    magic, ver, flags, hdr_len, type_off, type_len, str_off, str_len = \
        struct.unpack_from("<HBBIIIII", btf, 0)
    if magic != 0xEB9F:
        raise SystemExit("BTF magic 不对：0x%x" % magic)
    tbase = hdr_len + type_off
    sbase = hdr_len + str_off

    def s(off):
        end = btf.find(b"\0", sbase + off)
        return btf[sbase + off:end].decode("utf-8", "replace")

    types = {}
    off = tbase
    tid = 1
    tend = tbase + type_len
    while off < tend:
        name_off, info, size = struct.unpack_from("<III", btf, off)
        kind = (info >> 24) & 0x1F
        vlen = info & 0xFFFF
        rec = {"kind": kind, "name": s(name_off), "size": size, "vlen": vlen}
        off += 12
        if kind in (4, 5):
            members = []
            for _ in range(vlen):
                no, ty, bo = struct.unpack_from("<III", btf, off)
                members.append((s(no), ty, bo))
                off += 12
            rec["members"] = members
        elif kind == 13:
            params = []
            for _ in range(vlen):
                no, ty = struct.unpack_from("<II", btf, off)
                params.append((s(no), ty))
                off += 8
            rec["params"] = params
        elif kind == 6:
            off += vlen * 8
        elif kind == 15:
            off += vlen * 12
        elif kind == 19:
            off += vlen * 12
        elif kind in EXTRA and EXTRA[kind]:
            off += EXTRA[kind]
        types[tid] = rec
        tid += 1
    return types


def canon(types, tid, depth=0):
    if depth > 16 or tid not in types:
        return "?%d" % tid
    r = types[tid]
    kind = r["kind"]
    if kind == 2:
        return "PTR(%s)" % canon(types, r["size"], depth + 1) if r["size"] else "PTR(void)"
    if kind in (8, 9, 10, 11, 18):
        return canon(types, r["size"], depth + 1)
    if kind == 1:
        return "INT(%s)" % r["name"]
    if kind == 4:
        return "STRUCT(%s)" % r["name"]
    if kind == 5:
        return "UNION(%s)" % r["name"]
    if kind == 7:
        return "FWD(%s)" % r["name"]
    if kind == 3:
        return "ARRAY(%s)" % canon(types, r["size"], depth + 1)
    return "%s(%s)" % (KIND_NAMES.get(kind, "K%d" % kind), r["name"])


def trace_proto(types, name):
    ids = [i for i, r in types.items()
           if r["kind"] == 8 and r["name"] == name]
    if not ids:
        raise SystemExit("BTF 里没有 TYPEDEF %s" % name)
    t = types[ids[0]]["size"]
    while True:
        r = types[t]
        if r["kind"] == 2:
            t = r["size"]
            continue
        if r["kind"] in (8, 9, 10, 11, 18):
            t = r["size"]
            continue
        break
    if types[t]["kind"] != 13:
        raise SystemExit("%s 不是 FUNC_PROTO（kind=%d）" % (name, types[t]["kind"]))
    args = [canon(types, ty) for _, ty in types[t]["params"]]
    if args and args[0] == "PTR(void)":
        args = args[1:]
    return args


EXPECT = {
    "btf_trace_hmbird_dispatch_enqueue_locked":
        ["PTR(STRUCT(scx_dispatch_q))", "PTR(STRUCT(task_struct))"],
    "btf_trace_hmbird_task_can_run_on_rq":
        ["PTR(STRUCT(task_struct))", "PTR(STRUCT(rq))"],
    "btf_trace_hb_sched_switch":
        ["INT(unsigned int)", "PTR(STRUCT(task_struct))", "PTR(STRUCT(task_struct))"],
    "btf_trace_hmbird_uclamp_ctrl_update": ["INT(unsigned int)"],
    "btf_trace_hmbird_feature_params_update":
        ["INT(unsigned int)", "INT(unsigned int)"],
    "btf_trace_hmbird_update_camera_sub_scene": ["INT(unsigned long long)"],
    "btf_trace_hmbird_config_cam_task_effect":
        ["PTR(STRUCT(task_struct))", "INT(unsigned int)"],
}


def main(path):
    types = parse(elf_btf(path))
    bad = 0
    for name, want in EXPECT.items():
        got = trace_proto(types, name)
        if got != want:
            print("FAIL %s: got %s want %s" % (name, got, want))
            bad += 1
        else:
            print("PASS %s: %s" % (name, got))
    if bad:
        raise SystemExit("%d 个 tracepoint 原型不匹配" % bad)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
