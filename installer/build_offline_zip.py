# -*- coding: utf-8 -*-
"""把安装器、独立 payload、安装说明、第三方许可证与 pyte 源码打成单一离线 ZIP 交付包（ZIP64，不压缩）。"""
import argparse
import hashlib
import json
import zipfile
from pathlib import Path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--launcher", required=True)
    ap.add_argument("--payload", required=True)
    ap.add_argument("--readme", default=str(Path(__file__).with_name("OFFLINE_INSTALL_README.txt")))
    default_root = Path(__file__).resolve().parent.parent
    ap.add_argument("--notices", default=str(default_root / "THIRD_PARTY_NOTICES.md"))
    ap.add_argument("--licenses-dir", default=str(default_root / "THIRD_PARTY_LICENSES"))
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    launcher = Path(args.launcher)
    payload = Path(args.payload)
    readme = Path(args.readme)
    notices = Path(args.notices)
    licenses_dir = Path(args.licenses_dir)
    for p in (launcher, payload, readme, notices, licenses_dir):
        if not p.exists():
            raise SystemExit("missing input: %s" % p)
    if not licenses_dir.is_dir():
        raise SystemExit("--licenses-dir 必须是目录: %s" % licenses_dir)
    required_license_files = [
        licenses_dir / "README.md",
        licenses_dir / "desktop" / "pyte-0.8.2.LICENSE",
        licenses_dir / "desktop" / "LGPL-3.0.txt",
        licenses_dir / "desktop" / "GPL-3.0.txt",
        licenses_dir / "desktop" / "sources" / "pyte-0.8.2" / "screens.py",
        licenses_dir / "desktop" / "sources" / "pyte-0.8.2" / "SHA256SUMS",
    ]
    for p in required_license_files:
        if not p.is_file():
            raise SystemExit("缺少分发许可证文件: %s" % p)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    files = [(launcher, "eNSP-Clone-Setup.exe"),
             (payload, "eNSP-Clone-Payload.dat"),
             (readme, "安装说明.txt"),
             (notices, "THIRD_PARTY_NOTICES.md")]
    for src in sorted(licenses_dir.rglob("*")):
        if src.is_file():
            rel = src.relative_to(licenses_dir).as_posix()
            files.append((src, "THIRD_PARTY_LICENSES/" + rel))
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as z:
        for src, arc in files:
            z.write(src, arcname=arc)
            print("zipped %-52s %d" % (arc, src.stat().st_size), flush=True)
    tmp.replace(out)
    h = hashlib.sha256()
    with open(out, "rb") as f:
        for b in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(b)
    print(json.dumps({"out": str(out), "size": out.stat().st_size, "sha256": h.hexdigest(),
                      "license_files": len(files) - 4},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
