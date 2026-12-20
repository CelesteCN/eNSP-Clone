# -*- coding: utf-8 -*-
"""构建独立离线 payload（eNSP-Clone-Payload.dat）：entries + manifest + footer。

完整产品包超过 Windows PE 的 4GiB 可执行文件上限，因此安装器本体为小型 x64 exe，
数据由同目录的 eNSP-Clone-Payload.dat 承载，再由 build_offline_zip.py 打成单一离线 ZIP。
"""
import argparse
import hashlib
import json
import struct
from pathlib import Path

MAGIC = b"ENSPPK1\x00"


def sha256_stream(f):
    h = hashlib.sha256()
    while True:
        b = f.read(4 * 1024 * 1024)
        if not b:
            break
        h.update(b)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rootfs-gz", required=True)
    ap.add_argument("--backend-tar", required=True)
    ap.add_argument("--kernel", required=True)
    ap.add_argument("--desktop-exe", required=True)
    ap.add_argument("--wsl-msi", required=True)
    ap.add_argument("--image", action="append", required=True, metavar="PAYLOAD_NAME=LOCAL_PATH")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    items = [
        ("rootfs.tar.gz", Path(args.rootfs_gz)),
        ("backend.tar", Path(args.backend_tar)),
        ("bzImage-wsl-tipc-kvm", Path(args.kernel)),
        ("eNSP-Clone.exe", Path(args.desktop_exe)),
        ("wsl.2.7.3.0.x64.msi", Path(args.wsl_msi)),
    ]
    for spec in args.image:
        if "=" not in spec:
            raise SystemExit("--image requires PAYLOAD_NAME=LOCAL_PATH")
        name, path = spec.split("=", 1)
        if not name.startswith("images/"):
            raise SystemExit("image name must start with images/: %r" % name)
        items.append((name, Path(path)))
    for _, p in items:
        if not p.is_file():
            raise SystemExit("missing payload: %s" % p)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    total = 0
    entries = []
    try:
        with open(tmp, "wb") as dst:
            for name, path in items:
                offset = total
                h = hashlib.sha256()
                size = 0
                with open(path, "rb") as src:
                    while True:
                        b = src.read(4 * 1024 * 1024)
                        if not b:
                            break
                        dst.write(b)
                        h.update(b)
                        size += len(b)
                        total += len(b)
                if size != path.stat().st_size:
                    raise IOError("size changed while reading: %s" % path)
                entries.append((name, offset, size, h.hexdigest()))
                print("payload %-42s offset=%-12d size=%-12d sha256=%s" % (name, offset, size, h.hexdigest()), flush=True)
            lines = ["SIZE\t%d" % total]
            for name, offset, size, digest in entries:
                lines.append("FILE\t%s\t%d\t%d\t%s" % (name, offset, size, digest))
            manifest = ("\n".join(lines) + "\n").encode("utf-8")
            dst.write(manifest)
            dst.write(struct.pack("<Q", len(manifest)))
            dst.write(MAGIC)
            dst.flush()
    except Exception:
        try:
            tmp.unlink()
        except Exception:
            pass
        raise
    tmp.replace(out)
    print(json.dumps({
        "out": str(out), "size": out.stat().st_size,
        "payload_size": total, "manifest_size": len(manifest),
        "entries": len(entries), "sha256": sha256_stream(open(out, "rb")),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
