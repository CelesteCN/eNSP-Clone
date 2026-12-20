#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验证发布产物：桌面 exe 的许可证导出与离线 ZIP 的许可证/载荷一致性（仅标准库）。

用法：
    python tools/verify_release_artifacts.py --desktop-exe desktop/dist/eNSP-Clone.exe
    python tools/verify_release_artifacts.py --zip dist/eNSP-Clone-Offline-Setup-OpenSource-RC2.zip
    python tools/verify_release_artifacts.py --zip dist/xxx.zip --full \\
        --setup-local dist/open-source-rc2/eNSP-Clone-Setup.exe \\
        --payload-local dist/open-source-rc2/eNSP-Clone-Payload.dat
"""
from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOTICE_NAME = "THIRD_PARTY_NOTICES.md"
LICENSE_DIR = "THIRD_PARTY_LICENSES"
README_ARC = "安装说明.txt"
SETUP_ARC = "eNSP-Clone-Setup.exe"
PAYLOAD_ARC = "eNSP-Clone-Payload.dat"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def stream_digests(reader):
    """读取二进制流，返回 (size, sha256, crc32)。"""
    h = hashlib.sha256()
    crc = 0
    size = 0
    while True:
        chunk = reader.read(4 * 1024 * 1024)
        if not chunk:
            break
        h.update(chunk)
        crc = zlib.crc32(chunk, crc)
        size += len(chunk)
    return size, h.hexdigest(), crc & 0xFFFFFFFF


def expected_bundle(root: Path):
    """返回 (公开许可证相对路径列表, errors)。"""
    root = Path(root)
    errors = []
    notice = root / NOTICE_NAME
    ldir = root / LICENSE_DIR
    files = [NOTICE_NAME]
    if not notice.is_file():
        errors.append("缺少 %s" % NOTICE_NAME)
    if not ldir.is_dir():
        errors.append("缺少目录 %s" % LICENSE_DIR)
    else:
        for p in sorted(ldir.rglob("*")):
            if p.is_file():
                files.append(p.relative_to(root).as_posix())
    return files, errors


def compare_license_tree(root: Path, dest: Path, require_minimum: bool = True):
    """比较导出目录与仓库许可证包，返回 (errors, file_count)。"""
    root = Path(root)
    dest = Path(dest)
    expected, errors = expected_bundle(root)
    if require_minimum and len(expected) < 51:
        errors.append("仓库许可证包不完整: %d < 51" % len(expected))
    if not dest.is_dir():
        return errors + ["导出目录不存在: %s" % dest], len(expected)
    actual = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
    exp_set = set(expected)
    act_set = set(actual)
    for rel in sorted(exp_set - act_set):
        errors.append("导出缺少文件: %s" % rel)
    for rel in sorted(act_set - exp_set):
        errors.append("导出存在多余文件: %s" % rel)
    for rel in sorted(exp_set & act_set):
        if (root / rel).read_bytes() != (dest / rel).read_bytes():
            errors.append("导出文件内容不一致: %s" % rel)
    return errors, len(expected)


def verify_desktop_exe(exe: Path, root: Path, timeout: int = 180):
    """启动冻结 exe 的 --export-licenses，并核对全部许可证文件。"""
    exe = Path(exe)
    errors = []
    if not exe.is_file():
        return ["桌面 exe 不存在: %s" % exe], 0
    with tempfile.TemporaryDirectory(prefix="ensp-license-export-") as td:
        out = Path(td) / "export"
        try:
            proc = subprocess.run(
                [str(exe), "--export-licenses=" + str(out)],
                capture_output=True, timeout=timeout,
            )
        except Exception as exc:
            return ["运行桌面 exe 失败: %s" % exc], 0
        if proc.returncode != 0:
            errors.append("--export-licenses 返回码 %d" % proc.returncode)
        exp_errors, count = compare_license_tree(root, out)
        errors.extend(exp_errors)
    return errors, count


def verify_zip_archive(zip_path: Path, root: Path, setup_local: Path | None = None,
                       payload_local: Path | None = None, full: bool = False,
                       require_minimum: bool = True):
    """检查离线 ZIP 条目集合、许可证/说明内容与可选的大文件一致性。"""
    root = Path(root)
    zip_path = Path(zip_path)
    errors = []
    bundle, bundle_errors = expected_bundle(root)
    errors.extend(bundle_errors)
    license_files = [rel for rel in bundle if rel.startswith(LICENSE_DIR + "/")]
    if require_minimum and len(license_files) < 50:
        errors.append("仓库许可证目录文件不完整: %d < 50" % len(license_files))
    readme_local = root / "installer" / "OFFLINE_INSTALL_README.txt"
    if not readme_local.is_file():
        errors.append("缺少本地安装说明: %s" % readme_local)
    if not zip_path.is_file():
        return errors + ["离线 ZIP 不存在: %s" % zip_path], {}

    expected_entries = {SETUP_ARC, PAYLOAD_ARC, README_ARC, NOTICE_NAME} | set(license_files)
    info = {}
    try:
        with zipfile.ZipFile(zip_path) as z:
            names = z.namelist()
            if len(names) != len(set(names)):
                errors.append("ZIP 存在重复条目")
            if any(i.compress_type != zipfile.ZIP_STORED for i in z.infolist()):
                errors.append("离线 ZIP 应按 ZIP_STORED 无压缩存储")
            actual = set(names)
            for name in sorted(expected_entries - actual):
                errors.append("ZIP 缺少条目: %s" % name)
            for name in sorted(actual - expected_entries):
                errors.append("ZIP 存在多余条目: %s" % name)
            if readme_local.is_file():
                if README_ARC not in actual:
                    errors.append("ZIP 缺少条目: %s" % README_ARC)
                elif z.read(README_ARC) != readme_local.read_bytes():
                    errors.append("安装说明与安装器说明文件不一致")
            for rel in bundle:
                if rel not in actual:
                    errors.append("ZIP 缺少许可证条目: %s" % rel)
                elif z.read(rel) != (root / rel).read_bytes():
                    errors.append("ZIP 许可证内容不一致: %s" % rel)

            def check_local(arc: str, local_path: Path | None, label: str):
                if local_path is None:
                    return
                local_path = Path(local_path)
                if not local_path.is_file():
                    errors.append("%s 本地文件不存在: %s" % (label, local_path))
                    return
                if arc not in actual:
                    return
                zi = z.getinfo(arc)
                local_size = local_path.stat().st_size
                if zi.file_size != local_size:
                    errors.append("%s 大小不一致: zip=%d local=%d" % (label, zi.file_size, local_size))
                if not full:
                    return
                with local_path.open("rb") as lf:
                    lsize, lsha, lcrc = stream_digests(lf)
                with z.open(arc) as zf:
                    zsize, zsha, zcrc = stream_digests(zf)
                if not (lsize == zsize == zi.file_size and lcrc == zcrc == zi.CRC and lsha == zsha):
                    errors.append("%s 完整校验不一致: %s" % (label, arc))
                info["%s_size" % label] = zsize
                info["%s_sha256" % label] = zsha

            check_local(SETUP_ARC, setup_local, "setup")
            check_local(PAYLOAD_ARC, payload_local, "payload")
            info.update({"entries": len(names),
                         "license_files": len(license_files),
                         "full": bool(full),
                         "size": zip_path.stat().st_size})
    except zipfile.BadZipFile as exc:
        errors.append("无法读取 ZIP: %s" % exc)
    return errors, info


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="验证 eNSP Clone 发布产物的许可证与 ZIP 内容")
    ap.add_argument("--repo-root", default=str(ROOT))
    ap.add_argument("--desktop-exe", help="冻结桌面 exe，运行 --export-licenses 核对许可证包")
    ap.add_argument("--zip", help="离线安装 ZIP 路径")
    ap.add_argument("--setup-local", help="离线 ZIP 内 Setup.exe 对应的本地文件")
    ap.add_argument("--payload-local", help="离线 ZIP 内 Payload.dat 对应的本地文件")
    ap.add_argument("--full", action="store_true", help="流式校验 ZIP 内 Setup/Payload 的 CRC32 与 SHA-256")
    args = ap.parse_args(argv)
    if not args.desktop_exe and not args.zip:
        ap.error("至少需要 --desktop-exe 或 --zip")
    root = Path(args.repo_root).resolve()
    errors = []
    if args.desktop_exe:
        errs, count = verify_desktop_exe(Path(args.desktop_exe), root)
        errors.extend(errs)
        if not errs:
            print("desktop exe ok (license_files=%d)" % count)
    if args.zip:
        errs, info = verify_zip_archive(
            Path(args.zip), root, setup_local=Path(args.setup_local) if args.setup_local else None,
            payload_local=Path(args.payload_local) if args.payload_local else None,
            full=args.full,
        )
        errors.extend(errs)
        if not errs:
            print("offline zip ok (entries=%d license_files=%d full=%s)"
                  % (info["entries"], info["license_files"], info["full"]))
    if errors:
        print("release artifact verification FAILED (%d)" % len(errors))
        for err in errors:
            print("  - " + err)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
