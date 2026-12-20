# -*- coding: utf-8 -*-
"""把启动器 + payload 合并成小型单文件 eNSP-Clone-Setup.exe。

注意：Windows 加载器会拒绝大于 4GiB 的 PE 可执行文件（x86/x64 均报 error 193）。
完整离线包（含 6 个镜像 + WSL MSI）超过 4GiB，产品交付请用 build_payload.py 生成
eNSP-Clone-Payload.dat，再用 build_offline_zip.py 生成单一离线 ZIP 包；本脚本仅用于
小型开发构建（例如 --no-images 的调试包）。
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
    ap.add_argument("--launcher", required=True)
    ap.add_argument("--rootfs-gz", required=True)
    ap.add_argument("--backend-tar", required=True)
    ap.add_argument("--kernel", required=True)
    ap.add_argument("--desktop-exe", required=True)
    ap.add_argument("--wsl-msi", default="")
    ap.add_argument("--image", action="append", default=[], metavar="PAYLOAD_NAME=LOCAL_PATH")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    items = [
        ("rootfs.tar.gz", Path(args.rootfs_gz)),
        ("backend.tar", Path(args.backend_tar)),
        ("bzImage-wsl-tipc-kvm", Path(args.kernel)),
        ("eNSP-Clone.exe", Path(args.desktop_exe)),
    ]
    if args.wsl_msi:
        items.append(("wsl.2.7.3.0.x64.msi", Path(args.wsl_msi)))
    for spec in args.image:
        if "=" not in spec:
            raise SystemExit("--image requires PAYLOAD_NAME=LOCAL_PATH: %r" % spec)
        name, path = spec.split("=", 1)
        if not name.startswith("images/"):
            raise SystemExit("image payload name must start with images/: %r" % name)
        items.append((name, Path(path)))
    for _, p in items:
        if not p.is_file():
            raise SystemExit("missing payload: %s" % p)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    launcher = Path(args.launcher)
    total_payload = 0
    entries = []
    with open(tmp, "wb") as dst:
        with open(launcher, "rb") as src:
            while True:
                b = src.read(4 * 1024 * 1024)
                if not b:
                    break
                dst.write(b)
        dst.flush()
        payload_start = dst.tell()
        for name, path in items:
            size = path.stat().st_size
            with open(path, "rb") as src:
                h = hashlib.sha256()
                offset = total_payload
                while True:
                    b = src.read(4 * 1024 * 1024)
                    if not b:
                        break
                    dst.write(b)
                    h.update(b)
                    total_payload += len(b)
            entries.append((name, offset, size, h.hexdigest()))
            print("payload %-24s offset=%-12d size=%-12d sha256=%s" % (name, offset, size, h.hexdigest()))
        lines = ["SIZE\t%d" % total_payload]
        for name, offset, size, digest in entries:
            lines.append("FILE\t%s\t%d\t%d\t%s" % (name, offset, size, digest))
        manifest = ("\n".join(lines) + "\n").encode("utf-8")
        dst.write(manifest)
        dst.write(struct.pack("<Q", len(manifest)))
        dst.write(MAGIC)
        dst.flush()
        end = dst.tell()
    tmp.replace(out)
    print(json.dumps({
        "out": str(out), "size": out.stat().st_size,
        "launcher_size": launcher.stat().st_size,
        "payload_start": payload_start, "payload_size": total_payload,
        "manifest_size": len(manifest), "sha256": sha256_stream(open(out, "rb")),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
