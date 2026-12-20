# -*- coding: utf-8 -*-
"""在不重写既有大文件条目的前提下，替换/追加离线 payload 条目并重写 manifest。

用法：
    python installer/patch_payload.py --base old.dat --out new.dat \\
        --replace eNSP-Clone.exe=desktop/dist/eNSP-Clone.exe

仅支持外部 payload 文件（payload 起点为 0）；base 文件保持不变。
旧条目数据保留在输出文件的原有偏移处，未被引用的旧条目字节不会影响安装器校验。
"""
import argparse
import hashlib
import json
import shutil
import struct
from collections import OrderedDict
from pathlib import Path

MAGIC = b"ENSPPK1\x00"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_manifest(path: Path):
    size = path.stat().st_size
    if size < 16:
        raise SystemExit("payload 文件过短: %s" % path)
    with path.open("rb") as fh:
        fh.seek(-16, 2)
        footer = fh.read(16)
        if footer[8:] != MAGIC:
            raise SystemExit("payload footer 标识不匹配: %s" % path)
        manifest_len = struct.unpack("<Q", footer[:8])[0]
        if manifest_len <= 0 or manifest_len > 1024 * 1024 or manifest_len + 16 > size:
            raise SystemExit("payload manifest 长度非法: %d" % manifest_len)
        manifest_start = size - 16 - manifest_len
        fh.seek(manifest_start)
        text = fh.read(manifest_len).decode("utf-8")
    payload_size = -1
    entries = OrderedDict()
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = line.split("\t")
        if parts[0] == "SIZE" and len(parts) == 2:
            payload_size = int(parts[1])
        elif parts[0] == "FILE" and len(parts) == 5:
            entries[parts[1]] = (int(parts[2]), int(parts[3]), parts[4])
    if payload_size < 0:
        raise SystemExit("payload manifest 缺少 SIZE")
    payload_start = manifest_start - payload_size
    if payload_start != 0:
        raise SystemExit("仅支持外部 payload（起点应为 0，实际为 %d）" % payload_start)
    for name, (offset, length, _digest) in entries.items():
        if offset < 0 or length < 0 or offset + length > payload_size:
            raise SystemExit("payload 条目越界: %s" % name)
    return payload_size, entries


def parse_spec(value: str):
    if "=" not in value:
        raise SystemExit("条目参数需要 NAME=LOCAL_PATH: %r" % value)
    name, raw_path = value.split("=", 1)
    name = name.strip()
    if not name or name.startswith("/") or ".." in Path(name).parts:
        raise SystemExit("非法条目名: %r" % name)
    path = Path(raw_path)
    if not path.is_file():
        raise SystemExit("条目文件不存在: %s" % path)
    return name, path


def main():
    ap = argparse.ArgumentParser(description="替换/追加外部离线 payload 条目")
    ap.add_argument("--base", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--replace", action="append", default=[], metavar="NAME=LOCAL_PATH")
    ap.add_argument("--add", action="append", default=[], metavar="NAME=LOCAL_PATH")
    args = ap.parse_args()
    base = Path(args.base)
    out = Path(args.out)
    if out.resolve() == base.resolve():
        raise SystemExit("--out 不能与 --base 相同（保留原始 payload）")
    payload_size, entries = read_manifest(base)
    replacements = [parse_spec(s) for s in args.replace]
    additions = [parse_spec(s) for s in args.add]
    for name, _path in replacements:
        if name not in entries:
            raise SystemExit("--replace 指定的条目不存在: %s" % name)
    for name, _path in additions:
        if name in entries:
            raise SystemExit("--add 指定的条目已存在: %s" % name)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    shutil.copyfile(base, tmp)
    with tmp.open("r+b") as fh:
        fh.seek(payload_size)
        fh.truncate(payload_size)
        for name, src in replacements + additions:
            offset = payload_size
            h = hashlib.sha256()
            size = 0
            with src.open("rb") as sf:
                while True:
                    chunk = sf.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
                    h.update(chunk)
                    size += len(chunk)
                    payload_size += len(chunk)
            if size != src.stat().st_size:
                raise SystemExit("读取期间文件大小变化: %s" % src)
            entries[name] = (offset, size, h.hexdigest())
            print("appended %-24s offset=%-12d size=%-10d sha256=%s"
                  % (name, offset, size, h.hexdigest()), flush=True)
        lines = ["SIZE\t%d" % payload_size]
        for name, (offset, size, digest) in entries.items():
            lines.append("FILE\t%s\t%d\t%d\t%s" % (name, offset, size, digest))
        manifest = ("\n".join(lines) + "\n").encode("utf-8")
        fh.write(manifest)
        fh.write(struct.pack("<Q", len(manifest)))
        fh.write(MAGIC)
        fh.flush()
    tmp.replace(out)
    print(json.dumps({"out": str(out), "size": out.stat().st_size,
                      "payload_size": payload_size, "manifest_size": len(manifest),
                      "entries": len(entries), "sha256": sha256_file(out)},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
