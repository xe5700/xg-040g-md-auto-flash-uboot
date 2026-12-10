#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把「裸 FIT」打包成 zxboot 认得的 HX5 过渡系统镜像（mtd3 用）。

为什么需要这一步（2026-12-07 真机实验结论）：
  HX5-9saLite 的 A 槽（mtd3 kernel0）里不是裸 FIT，而是
  「480 字节中兴头 + FIT」。zxboot 会校验这个头：
    · 0x54 总长 = 480 + 载荷长
    · 0x58 载荷长
    · 0x5c 头长（480）
    · 0x60 crc32(载荷)
    · 0x68 总长（与 0x54 相同）
    · 0x110 crc32(头[0x14:0x110])   ← 头自身校验
  只改长度不改 CRC、或者干脆不要头，写进去都起不来（会静默回退 B 槽）。

用法：
  # 用备份里的原厂 mtd3 当头模板（推荐）
  python3 hx5_pack_initramfs.py --fit immortalwrt-...-initramfs.itb \\
      --template backup_20261206_193554/mtd3_kernel0.bin \\
      --out hx5过渡固件.itb.bin

  # 不给 --template 时自动找：先看 ./hx5头模板.bin，再扫 backup_*/mtd3_*.bin
  python3 hx5_pack_initramfs.py --fit 裸FIT.itb.bin

只读本地文件，不连设备、不刷机。
"""
import argparse
import glob
import hashlib
import os
import struct
import sys
import zlib

MAGIC = bytes.fromhex("999999994444444455555555aaaaaaaa")
FIT_MAGIC = b"\xd0\x0d\xfe\xed"
HDR_SIZE = 480
OFF_TOTAL, OFF_PAYLOAD, OFF_HDRSZ = 0x54, 0x58, 0x5C
OFF_CRC_PAYLOAD, OFF_TOTAL2, OFF_CRC_HEAD = 0x60, 0x68, 0x110
NAME_OFF, NAME_LEN = 0x24, 12


def find_template(explicit=None):
    """找一个带魔数的 480 字节头模板，返回 (path, header_bytes)。"""
    if explicit:
        with open(explicit, "rb") as fp:
            head = fp.read(HDR_SIZE)
        if head[:16] != MAGIC:
            sys.exit(f"[✗] {explicit} 开头不是中兴头魔数，不能当模板。")
        return explicit, head
    cand = []
    if os.path.exists("hx5头模板.bin"):
        cand.append("hx5头模板.bin")
    # 新的备份优先：机器越新，mtd3 里的头越可能是「本机原厂」那份。
    # （过渡镜像的 mtd3 也带头、也能用，所以不强制要求原厂。）
    cand += sorted(glob.glob("backup_*/mtd3_*.bin"), key=lambda p: -os.path.getmtime(p))
    for path in cand:
        try:
            with open(path, "rb") as fp:
                head = fp.read(HDR_SIZE)
        except OSError:
            continue
        if head[:16] == MAGIC:
            return path, head
    sys.exit("[✗] 找不到头模板。请用 --template 指定备份里的 mtd3_kernel0.bin\n"
             "    （例如 backup_20261206_193554/mtd3_kernel0.bin）。")


def build(path_fit, template_path, out_path, name):
    """返回 (模板路径, 总长)。"""
    with open(path_fit, "rb") as fp:
        fit = fp.read()
    if fit[:4] != FIT_MAGIC:
        sys.exit(f"[✗] {path_fit} 开头不是 FIT 魔数（d0 0d fe ed），"
                 "这不像 initramfs.itb。")
    tpl_path, head = find_template(template_path)
    hdr = bytearray(head)
    total = HDR_SIZE + len(fit)
    struct.pack_into("<I", hdr, OFF_TOTAL, total)
    struct.pack_into("<I", hdr, OFF_PAYLOAD, len(fit))
    struct.pack_into("<I", hdr, OFF_HDRSZ, HDR_SIZE)
    struct.pack_into("<I", hdr, OFF_CRC_PAYLOAD, zlib.crc32(fit) & 0xFFFFFFFF)
    struct.pack_into("<I", hdr, OFF_TOTAL2, total)
    raw_name = name.encode("ascii", "replace")[:NAME_LEN]
    hdr[NAME_OFF:NAME_OFF + NAME_LEN] = raw_name.ljust(NAME_LEN, b"\x00")
    struct.pack_into("<I", hdr, OFF_CRC_HEAD, 0)
    struct.pack_into("<I", hdr, OFF_CRC_HEAD,
                     zlib.crc32(bytes(hdr[0x14:OFF_CRC_HEAD])) & 0xFFFFFFFF)
    with open(out_path, "wb") as fp:
        fp.write(bytes(hdr))
        fp.write(fit)
    return tpl_path, total


def verify(path):
    """按 zxboot 的规矩重新算一遍，全过才算成功。"""
    with open(path, "rb") as fp:
        blob = fp.read()
    head, payload = blob[:HDR_SIZE], blob[HDR_SIZE:]
    total, psz, hsz = struct.unpack_from("<3I", head, OFF_TOTAL)
    crc_p, dup, crc_h = (struct.unpack_from("<I", head, OFF_CRC_PAYLOAD)[0],
                         struct.unpack_from("<I", head, OFF_TOTAL2)[0],
                         struct.unpack_from("<I", head, OFF_CRC_HEAD)[0])
    checks = [
        ("魔数", head[:16] == MAGIC),
        ("头长=480", hsz == HDR_SIZE),
        ("总长一致", total == dup == len(blob)),
        ("载荷长", psz == len(payload)),
        ("载荷 CRC", crc_p == (zlib.crc32(payload) & 0xFFFFFFFF)),
        ("头 CRC", crc_h == (zlib.crc32(head[0x14:OFF_CRC_HEAD]) & 0xFFFFFFFF)),
        ("FIT 在 480 处", payload[:4] == FIT_MAGIC),
    ]
    return checks


def main():
    ap = argparse.ArgumentParser(description="把裸 FIT 打包成 HX5 mtd3 过渡系统镜像")
    ap.add_argument("--fit", required=True, help="裸 FIT（initramfs.itb）路径")
    ap.add_argument("--template", help="480 字节头模板（默认从备份 mtd3 里找）")
    ap.add_argument("--out", help="输出路径（默认 原文件名.hx5.img）")
    ap.add_argument("--name", default="ImmortalWrt ", help="写进头的镜像名（≤12 字节）")
    args = ap.parse_args()

    out = args.out or (os.path.splitext(args.fit)[0] + ".hx5.img")
    tpl, total = build(args.fit, args.template, out, args.name)
    print(f"[i] 头模板: {tpl}")
    print(f"[i] 载荷  : {args.fit}（{os.path.getsize(args.fit)} 字节）")
    print(f"[i] 输出  : {out}（{total} 字节）")

    bad = 0
    for label, ok in verify(out):
        print(f"    {'[✓]' if ok else '[✗]'} {label}")
        bad += 0 if ok else 1
    with open(out, "rb") as fp:
        digest = hashlib.sha256(fp.read()).hexdigest()
    print(f"[i] sha256: {digest}")
    if bad:
        sys.exit(f"[✗] 有 {bad} 项没通过，别拿去刷。")
    print("[✓] 打包完成，可以直接用 --mode flash 写进 mtd3。")


if __name__ == "__main__":
    main()
