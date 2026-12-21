#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""校验 GitHub Releases 在线发布资产（manifest、SHA256SUMS、分卷合并、内嵌清单、许可证包）。

用法：
    python tools/verify_github_release.py --release-dir dist/github-release-1.0.0
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import io
import json
import os
import struct
import subprocess
import sys
import zipfile
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAGIC = b"ENSPPK1\x00"
EXPECTED_VERSION = "1.0.0.0"
EXPECTED_DESKTOP_SHA256 = "466e8b4213edecf28016522fddcd5bc62fefa5ba37753b4a6d01b9c6687ad169"
EXPECTED_ASSETS = {
    "LICENSE",
    "THIRD_PARTY_LICENSES.zip",
    "THIRD_PARTY_NOTICES.md",
    "eNSP-Clone-Payload.part001",
    "eNSP-Clone-Payload.part002",
    "eNSP-Clone-Payload.part003",
    "eNSP-Clone-Setup.exe",
    "manifest.json",
    "安装说明.txt",
    "SHA256SUMS.txt",
}
EXPECTED_ENTRIES = [
    "rootfs.tar.gz",
    "backend.tar",
    "bzImage-wsl-tipc-kvm",
    "eNSP-Clone.exe",
    "wsl.2.7.3.0.x64.msi",
    "images/ensp-cloud_1.0.0.tar",
    "images/ensp-euleros-base_1.0.0.tar",
    "images/ensp-lite_Lite-25.101.001-x86_64.tar",
    "images/ensp-pc-sta_fixed.tar",
    "images/ensp-pc_1.0.0.tar",
    "images/ensp-svrp_1.0.0.tar",
]
MAX_ASSET = 2 * 1024 * 1024 * 1024


def win_file_version(path: Path):
    """用 Windows 版本 API 读取 VS_FIXEDFILEINFO 的 FileVersion。"""
    if os.name != "nt":
        return None
    try:
        v = ctypes.windll.version
        v.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        v.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        v.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
        v.GetFileVersionInfoW.restype = wintypes.BOOL
        v.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR,
                                     ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
        v.VerQueryValueW.restype = wintypes.BOOL
        dummy = wintypes.DWORD()
        size = v.GetFileVersionInfoSizeW(str(path), ctypes.byref(dummy))
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        if not v.GetFileVersionInfoW(str(path), 0, size, buf):
            return None
        ptr = ctypes.c_void_p()
        length = wintypes.UINT()
        if not v.VerQueryValueW(ctypes.cast(buf, ctypes.c_void_p), "\\",
                                ctypes.byref(ptr), ctypes.byref(length)):
            return None
        data = ctypes.string_at(ptr, 52)
        _sig, _struct, fv_ms, fv_ls = struct.unpack_from("<IIII", data, 0)
        return "%d.%d.%d.%d" % (fv_ms >> 16, fv_ms & 0xffff, fv_ls >> 16, fv_ls & 0xffff)
    except Exception:
        return None


def win_icon_count(path: Path):
    if os.name != "nt":
        return None
    try:
        return int(ctypes.windll.shell32.ExtractIconExW(str(path), -1, None, None, 0))
    except Exception:
        return 0


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


class MultiPartReader(io.RawIOBase):
    """按序读取多个分卷，支持分卷边界与 seek。"""

    def __init__(self, paths):
        self.paths = [Path(p) for p in paths]
        self.files = [p.open("rb") for p in self.paths]
        self.sizes = [p.stat().st_size for p in self.paths]
        self.offsets = []
        pos = 0
        for s in self.sizes:
            self.offsets.append(pos)
            pos += s
        self.total = pos
        self.pos = 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=io.SEEK_SET):
        if whence == io.SEEK_SET:
            self.pos = offset
        elif whence == io.SEEK_CUR:
            self.pos += offset
        elif whence == io.SEEK_END:
            self.pos = self.total + offset
        else:
            raise ValueError("invalid whence")
        if self.pos < 0:
            raise ValueError("negative seek")
        return self.pos

    def read(self, size=-1):
        if size is None or size < 0:
            size = self.total - self.pos
        if size == 0 or self.pos >= self.total:
            return b""
        size = min(size, self.total - self.pos)
        out = bytearray()
        left = size
        while left > 0 and self.pos < self.total:
            # 找到当前 pos 所在分卷
            idx = 0
            lo, hi = 0, len(self.offsets) - 1
            while lo <= hi:
                mid = (lo + hi) // 2
                if self.offsets[mid] <= self.pos:
                    idx = mid
                    lo = mid + 1
                else:
                    hi = mid - 1
            inside = self.pos - self.offsets[idx]
            f = self.files[idx]
            f.seek(inside)
            want = min(left, self.sizes[idx] - inside)
            chunk = f.read(want)
            if not chunk:
                break
            out.extend(chunk)
            self.pos += len(chunk)
            left -= len(chunk)
        return bytes(out)

    def readinto(self, b):
        data = self.read(len(b))
        b[:len(data)] = data
        return len(data)

    def close(self):
        if not self.closed:
            for f in self.files:
                try:
                    f.close()
                except Exception:
                    pass
        super().close()


def verify_release(release_dir: Path, repo_root: Path, run_setup_info: bool = True):
    errors = []
    release_dir = Path(release_dir)
    repo_root = Path(repo_root)
    if not release_dir.is_dir():
        return ["发布目录不存在: %s" % release_dir], {}

    actual = {p.name for p in release_dir.iterdir() if p.is_file()}
    if actual != EXPECTED_ASSETS:
        for name in sorted(EXPECTED_ASSETS - actual):
            errors.append("缺少发布附件: %s" % name)
        for name in sorted(actual - EXPECTED_ASSETS):
            errors.append("存在多余发布附件: %s" % name)

    # SHA256SUMS.txt 完整性
    sums_path = release_dir / "SHA256SUMS.txt"
    listed = {}
    if sums_path.is_file():
        for raw in sums_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line:
                continue
            parts = line.split("  ", 1)
            if len(parts) != 2:
                errors.append("SHA256SUMS 行格式非法: %s" % raw)
                continue
            listed[parts[1]] = parts[0].strip().lower()
        expected_listed = EXPECTED_ASSETS - {"SHA256SUMS.txt"}
        if set(listed) != expected_listed:
            errors.append("SHA256SUMS 覆盖文件集合不一致: missing=%r extra=%r" %
                          (sorted(expected_listed - set(listed)), sorted(set(listed) - expected_listed)))
        for name, digest in listed.items():
            p = release_dir / name
            if p.is_file():
                got = sha256_file(p)
                if got != digest:
                    errors.append("SHA256SUMS 哈希不一致: %s" % name)
    else:
        errors.append("缺少 SHA256SUMS.txt")

    manifest_path = release_dir / "manifest.json"
    manifest = {}
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append("manifest.json 解析失败: %s" % exc)
    if not manifest:
        return errors, {}

    setup = release_dir / "eNSP-Clone-Setup.exe"
    if setup.is_file():
        inst = manifest.get("installer", {})
        if inst.get("name") != setup.name:
            errors.append("manifest installer.name 不一致")
        if inst.get("size") != setup.stat().st_size:
            errors.append("manifest installer.size 不一致")
        if inst.get("sha256") != sha256_file(setup):
            errors.append("manifest installer.sha256 不一致")
        if inst.get("version") != manifest.get("version"):
            errors.append("manifest installer.version 不一致")
        if os.name == "nt":
            if win_file_version(setup) != EXPECTED_VERSION:
                errors.append("Setup.exe 版本资源不是 %s: %r" %
                              (EXPECTED_VERSION, win_file_version(setup)))
            if (win_icon_count(setup) or 0) < 1:
                errors.append("Setup.exe 缺少图标资源")

    parts_meta = manifest.get("parts", [])
    part_paths = [release_dir / p.get("name", "") for p in parts_meta]
    if not parts_meta:
        errors.append("manifest 缺少 parts")
    for pmeta, ppath in zip(parts_meta, part_paths):
        if pmeta.get("name") != ppath.name or not ppath.is_file():
            errors.append("分卷不存在: %s" % pmeta.get("name"))
            continue
        size = ppath.stat().st_size
        if size != pmeta.get("size"):
            errors.append("分卷大小不一致: %s" % ppath.name)
        if size >= MAX_ASSET:
            errors.append("分卷超过 GitHub 2 GiB 上限: %s (%d)" % (ppath.name, size))
        if pmeta.get("sha256") != sha256_file(ppath):
            errors.append("分卷 SHA-256 不一致: %s" % ppath.name)

    payload_meta = manifest.get("payload", {})
    payload_size = payload_meta.get("size")
    payload_sha = payload_meta.get("sha256")
    if part_paths and all(p.is_file() for p in part_paths):
        total_parts_size = sum(p.stat().st_size for p in part_paths)
        if total_parts_size != payload_size:
            errors.append("分卷总大小与 manifest payload.size 不一致: %d != %s" % (total_parts_size, payload_size))
        reader = MultiPartReader(part_paths)
        try:
            # 1) 全量 Payload SHA-256
            h = hashlib.sha256()
            left = reader.total
            while left > 0:
                chunk = reader.read(min(4 * 1024 * 1024, left))
                if not chunk:
                    break
                h.update(chunk)
                left -= len(chunk)
            got_payload_sha = h.hexdigest()
            if reader.total != payload_size:
                errors.append("合并后 Payload 大小与清单不一致: %d != %s" % (reader.total, payload_size))
            if got_payload_sha != payload_sha:
                errors.append("合并后 Payload SHA-256 与清单不一致: %s != %s" % (got_payload_sha, payload_sha))
            if payload_meta.get("sha256") != manifest.get("installer", {}).get("embedded_manifest_sha256") and False:
                pass
            # 2) 解析内部 manifest / footer
            if reader.total >= 16:
                reader.seek(-16, io.SEEK_END)
                footer = reader.read(16)
                if footer[8:] != MAGIC:
                    errors.append("合并 Payload footer 标识错误")
                else:
                    import struct
                    mlen = struct.unpack("<Q", footer[:8])[0]
                    if mlen <= 0 or mlen > 1024 * 1024 or mlen + 16 > reader.total:
                        errors.append("合并 Payload manifest 长度非法: %d" % mlen)
                    else:
                        mstart = reader.total - 16 - mlen
                        reader.seek(mstart)
                        text = reader.read(mlen).decode("utf-8")
                        data_size = -1
                        entries = {}
                        for raw in text.splitlines():
                            line = raw.strip()
                            if not line:
                                continue
                            cols = line.split("\t")
                            if cols[0] == "SIZE" and len(cols) == 2:
                                data_size = int(cols[1])
                            elif cols[0] == "FILE" and len(cols) == 5:
                                entries[cols[1]] = (int(cols[2]), int(cols[3]), cols[4])
                        if data_size < 0:
                            errors.append("内部 manifest 缺少 SIZE")
                        if data_size != mstart:
                            errors.append("内部 manifest 数据区大小不一致: %d != %d" % (data_size, mstart))
                        if payload_meta.get("data_size") != data_size:
                            errors.append("manifest payload.data_size 不一致")
                        if payload_meta.get("manifest_size") != mlen:
                            errors.append("manifest payload.manifest_size 不一致")
                        if list(entries.keys()) != EXPECTED_ENTRIES:
                            errors.append("内部条目集合/顺序不符合预期: %r" % list(entries.keys()))
                        manifest_entries = {e.get("name"): e for e in payload_meta.get("entries", [])}
                        if set(manifest_entries) != set(EXPECTED_ENTRIES) or len(payload_meta.get("entries", [])) != len(EXPECTED_ENTRIES):
                            errors.append("manifest payload.entries 条目集合不一致")
                        contiguous = 0
                        for name in EXPECTED_ENTRIES:
                            if name not in entries:
                                continue
                            off, size, digest = entries[name]
                            if off != contiguous:
                                errors.append("内部条目不是连续无空洞: %s offset=%d expected=%d" % (name, off, contiguous))
                            contiguous = off + size
                            me = manifest_entries.get(name, {})
                            if me.get("offset") != off or me.get("size") != size or me.get("sha256") != digest:
                                errors.append("manifest payload.entries 与内部 manifest 不一致: %s" % name)
                            if off < 0 or size < 0 or off + size > data_size:
                                errors.append("内部条目越界: %s" % name)
                                continue
                            # 逐条目哈希校验
                            hh = hashlib.sha256()
                            reader.seek(off)
                            left_e = size
                            while left_e > 0:
                                chunk = reader.read(min(4 * 1024 * 1024, left_e))
                                if not chunk:
                                    break
                                hh.update(chunk)
                                left_e -= len(chunk)
                            if left_e != 0 or hh.hexdigest() != digest:
                                errors.append("内部条目 SHA-256 校验失败: %s" % name)
                            if name == "eNSP-Clone.exe" and digest != payload_meta.get("desktop_sha256"):
                                errors.append("manifest desktop_sha256 不一致")
                        if contiguous != data_size:
                            errors.append("内部条目总大小与数据区不一致")
                        if payload_meta.get("desktop_sha256") != EXPECTED_DESKTOP_SHA256:
                            errors.append("正式 eNSP-Clone.exe SHA-256 与已验证冻结产物不一致")
                        desktop_repo = repo_root / "desktop" / "dist" / "eNSP-Clone.exe"
                        if desktop_repo.is_file():
                            if sha256_file(desktop_repo) != payload_meta.get("desktop_sha256"):
                                errors.append("仓库 desktop/dist/eNSP-Clone.exe 与发布 Payload 内正式 exe 不一致")
                            if os.name == "nt":
                                if win_file_version(desktop_repo) != EXPECTED_VERSION:
                                    errors.append("桌面 exe 版本资源不是 %s: %r" %
                                                  (EXPECTED_VERSION, win_file_version(desktop_repo)))
                                if (win_icon_count(desktop_repo) or 0) < 1:
                                    errors.append("桌面 exe 缺少图标资源")
        finally:
            reader.close()

    # 内嵌在线清单一致性：运行 Setup.exe --release-info（仅 Windows）
    if run_setup_info and setup.is_file():
        if os.name == "nt":
            try:
                p = subprocess.run([str(setup), "--release-info"], capture_output=True, timeout=60)
                text = p.stdout.decode("utf-8", errors="replace")
                if p.returncode != 0:
                    errors.append("Setup.exe --release-info 失败 rc=%d: %s" % (p.returncode, text[:300]))
                else:
                    info = {}
                    parts = []
                    for line in text.splitlines():
                        if line.startswith("PART="):
                            parts.append(line[len("PART="):].split("\t"))
                        elif "=" in line:
                            k, v = line.split("=", 1)
                            info[k.strip()] = v.strip()
                    if info.get("RELEASE_VERSION") != manifest.get("version"):
                        errors.append("内嵌清单 version 不一致")
                    if info.get("RELEASE_TAG") != manifest.get("tag"):
                        errors.append("内嵌清单 tag 不一致")
                    if info.get("RELEASE_REPO") != manifest.get("repo"):
                        errors.append("内嵌清单 repo 不一致")
                    if info.get("RELEASE_BASE_URL") != manifest.get("download_base_url"):
                        errors.append("内嵌清单 base url 不一致")
                    if info.get("PAYLOAD_NAME") != payload_meta.get("name"):
                        errors.append("内嵌清单 payload name 不一致")
                    if str(payload_meta.get("size")) != info.get("PAYLOAD_SIZE"):
                        errors.append("内嵌清单 payload size 不一致")
                    if info.get("PAYLOAD_SHA256") != payload_meta.get("sha256"):
                        errors.append("内嵌清单 payload sha256 不一致")
                    exp_parts = [[p.get("name"), str(p.get("size")), p.get("sha256")] for p in parts_meta]
                    if parts != exp_parts:
                        errors.append("内嵌清单分卷与 manifest.json 不一致")
            except Exception as exc:
                errors.append("运行 Setup.exe --release-info 异常: %s" % exc)
        else:
            errors.append("非 Windows 环境无法验证 Setup.exe --release-info")

    # 许可证包/说明文件与仓库一致性
    for asset, local in [
        ("LICENSE", repo_root / "LICENSE"),
        ("THIRD_PARTY_NOTICES.md", repo_root / "THIRD_PARTY_NOTICES.md"),
        ("安装说明.txt", repo_root / "installer" / "ONLINE_INSTALL_README.txt"),
    ]:
        ap = release_dir / asset
        if ap.is_file() and local.is_file() and ap.read_bytes() != local.read_bytes():
            errors.append("发布附件与仓库源文件不一致: %s" % asset)
    zip_path = release_dir / "THIRD_PARTY_LICENSES.zip"
    if zip_path.is_file():
        try:
            with zipfile.ZipFile(zip_path) as z:
                names = set(z.namelist())
                want = {"THIRD_PARTY_NOTICES.md"}
                ldir = repo_root / "THIRD_PARTY_LICENSES"
                for p in ldir.rglob("*"):
                    if p.is_file():
                        want.add("THIRD_PARTY_LICENSES/" + p.relative_to(ldir).as_posix())
                if len(want) < 51:
                    errors.append("仓库许可证文件不足 51")
                for w in sorted(want - names):
                    errors.append("许可证包缺少: %s" % w)
                for w in sorted(names - want):
                    errors.append("许可证包存在多余条目: %s" % w)
                for rel in sorted(want & names):
                    if rel == "THIRD_PARTY_NOTICES.md":
                        local = repo_root / rel
                    else:
                        local = ldir / rel[len("THIRD_PARTY_LICENSES/"):]
                    if z.read(rel) != local.read_bytes():
                        errors.append("许可证包内容不一致: %s" % rel)
        except Exception as exc:
            errors.append("许可证包无法读取: %s" % exc)

    info = {
        "assets": len(actual),
        "setup_size": setup.stat().st_size if setup.is_file() else 0,
        "setup_sha256": sha256_file(setup) if setup.is_file() else "",
        "payload_size": payload_size,
        "payload_sha256": payload_sha,
        "parts": len(parts_meta),
        "part_sizes": [p.get("size") for p in parts_meta],
        "entries": len(EXPECTED_ENTRIES),
    }
    return errors, info


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="校验 GitHub Releases 在线发布资产")
    ap.add_argument("--release-dir", default=str(ROOT / "dist" / "github-release-1.0.0"))
    ap.add_argument("--repo-root", default=str(ROOT))
    ap.add_argument("--skip-release-info", action="store_true")
    args = ap.parse_args(argv)
    errors, info = verify_release(Path(args.release_dir), Path(args.repo_root), not args.skip_release_info)
    if errors:
        print("GITHUB RELEASE VERIFICATION FAILED (%d)" % len(errors))
        for e in errors:
            print("  - " + e)
        return 1
    print("GITHUB RELEASE VERIFICATION OK " + json.dumps(info, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
