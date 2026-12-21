# -*- coding: utf-8 -*-
"""构建 GitHub Releases 在线发布资产（不把 Payload 提交到 Git 源码仓库）。

流程：
1. 从已验证的旧外部 Payload 中只读取 11 个正式条目，按规范顺序重新连续打包；
   自动剔除旧 Payload 中未被 manifest 引用的重复/遗留字节（旧 eNSP-Clone.exe 空洞）。
2. 将新 Payload 直接流式写入多个小于 2 GiB 的分卷，同时计算每个分卷和完整 Payload 的 SHA-256。
3. 生成内嵌在线清单并编译 Setup.exe，生成 manifest.json、SHA256SUMS.txt、许可证包和在线安装说明。

用法：
    python installer/build_github_release_assets.py \
        --source-payload dist/release-1.0.0/eNSP-Clone-Payload.dat \
        --desktop-exe desktop/dist/eNSP-Clone.exe \
        --out-dir dist/github-release-1.0.0

不传 --desktop-exe 时沿用源 Payload 内的桌面 exe；传入时用新构建的
desktop/dist/eNSP-Clone.exe 替换同名条目并重算整包、分卷和清单哈希。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

MAGIC = b"ENSPPK1\x00"
VERSION = "1.0.0"
TAG = "v1.0.0"
REPO = "CelesteCN/eNSP-Clone"
PART_SIZE_DEFAULT = 1900 * 1024 * 1024  # 1900 MiB，低于 GitHub 单附件 2 GiB 上限
CANONICAL_ENTRIES = [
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
MAX_GITHUB_ASSET = 2 * 1024 * 1024 * 1024  # 2 GiB（严格小于）


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_payload_manifest(path: Path):
    size = path.stat().st_size
    if size < 16:
        raise SystemExit("payload 文件过短: %s" % path)
    with path.open("rb") as f:
        f.seek(-16, 2)
        footer = f.read(16)
        if footer[8:] != MAGIC:
            raise SystemExit("payload footer 标识不匹配: %s" % path)
        manifest_len = struct.unpack("<Q", footer[:8])[0]
        if manifest_len <= 0 or manifest_len > 1024 * 1024 or manifest_len + 16 > size:
            raise SystemExit("payload manifest 长度非法: %d" % manifest_len)
        manifest_start = size - 16 - manifest_len
        f.seek(manifest_start)
        text = f.read(manifest_len).decode("utf-8")
    payload_size = -1
    entries = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = line.split("\t")
        if parts[0] == "SIZE" and len(parts) == 2:
            payload_size = int(parts[1])
        elif parts[0] == "FILE" and len(parts) == 5:
            name = parts[1]
            if name in entries:
                raise SystemExit("源 payload 存在重复条目: %s" % name)
            entries[name] = (int(parts[2]), int(parts[3]), parts[4])
    if payload_size < 0:
        raise SystemExit("源 payload 缺少 SIZE")
    payload_start = manifest_start - payload_size
    if payload_start != 0:
        raise SystemExit("仅支持外部 payload（起点应为 0，实际为 %d）" % payload_start)
    for name, (offset, length, digest) in entries.items():
        if offset < 0 or length < 0 or offset + length > payload_size:
            raise SystemExit("源 payload 条目越界: %s" % name)
    return payload_size, manifest_start, entries, text


class PartWriter:
    def __init__(self, out_dir: Path, prefix: str, max_part_size: int):
        if max_part_size >= MAX_GITHUB_ASSET:
            raise SystemExit("分卷上限必须严格小于 2 GiB")
        self.out_dir = out_dir
        self.prefix = prefix
        self.max_part_size = max_part_size
        self.parts = []
        self.f = None
        self.h = None
        self.part_name = ""
        self.part_written = 0
        self.idx = 0
        self.total_written = 0
        self.full_hash = hashlib.sha256()
        self.next_log = 512 * 1024 * 1024

    def _open_new(self):
        self.idx += 1
        self.part_name = "%s.part%03d" % (self.prefix, self.idx)
        path = self.out_dir / self.part_name
        self.f = path.open("wb")
        self.h = hashlib.sha256()
        self.part_written = 0
        print("创建分卷 %s" % self.part_name, flush=True)

    def _finish_current(self):
        if self.f is None:
            return
        self.f.flush()
        self.f.close()
        self.parts.append({"name": self.part_name, "size": self.part_written, "sha256": self.h.hexdigest()})
        print("完成分卷 %-36s size=%d sha256=%s" % (self.part_name, self.part_written, self.h.hexdigest()), flush=True)
        self.f = None
        self.h = None
        self.part_name = ""
        self.part_written = 0

    def write(self, data):
        view = memoryview(data)
        while len(view) > 0:
            if self.f is None:
                self._open_new()
            space = self.max_part_size - self.part_written
            take = min(len(view), space)
            chunk = view[:take]
            self.f.write(chunk)
            self.h.update(chunk)
            self.full_hash.update(chunk)
            self.part_written += take
            self.total_written += take
            view = view[take:]
            if self.part_written == self.max_part_size:
                self._finish_current()
            if self.total_written >= self.next_log:
                print("已写入 %d MiB ..." % (self.total_written // 1048576), flush=True)
                self.next_log += 512 * 1024 * 1024

    def finish(self):
        self._finish_current()
        return self.parts, self.total_written, self.full_hash.hexdigest()


def build_parts(source_payload: Path, out_dir: Path, part_size: int,
                desktop_exe: Path | None = None):
    source_size = source_payload.stat().st_size
    payload_data_size, manifest_start, old_entries, _old_text = read_payload_manifest(source_payload)
    missing = [n for n in CANONICAL_ENTRIES if n not in old_entries]
    extra = [n for n in old_entries if n not in CANONICAL_ENTRIES]
    if missing or extra:
        raise SystemExit("源 payload 条目集合不符合预期: missing=%r extra=%r" % (missing, extra))
    override_info = None
    if desktop_exe is not None:
        desktop_exe = Path(desktop_exe)
        if not desktop_exe.is_file():
            raise SystemExit("找不到新桌面 exe: %s" % desktop_exe)
        override_info = (desktop_exe.stat().st_size, sha256_file(desktop_exe))
    entries_new = []
    offset = 0
    for name in CANONICAL_ENTRIES:
        _old_off, length, digest = old_entries[name]
        if name == "eNSP-Clone.exe" and override_info is not None:
            length, digest = override_info
        entries_new.append({"name": name, "offset": offset, "size": length, "sha256": digest})
        offset += length
    data_size = offset
    lines = ["SIZE\t%d" % data_size]
    for e in entries_new:
        lines.append("FILE\t%s\t%d\t%d\t%s" % (e["name"], e["offset"], e["size"], e["sha256"]))
    payload_manifest = ("\n".join(lines) + "\n").encode("utf-8")
    total_size = data_size + len(payload_manifest) + 16

    part_prefix = "eNSP-Clone-Payload"
    writer = PartWriter(out_dir, part_prefix, part_size)
    with source_payload.open("rb") as src:
        for e in entries_new:
            if e["name"] == "eNSP-Clone.exe" and override_info is not None:
                stream = desktop_exe.open("rb")
            else:
                src_offset = old_entries[e["name"]][0]
                src.seek(src_offset)
                stream = src
            try:
                left = e["size"]
                h = hashlib.sha256()
                while left > 0:
                    chunk = stream.read(min(4 * 1024 * 1024, left))
                    if not chunk:
                        raise SystemExit("源条目读取提前结束: %s" % e["name"])
                    h.update(chunk)
                    writer.write(chunk)
                    left -= len(chunk)
            finally:
                if stream is not src:
                    stream.close()
            if h.hexdigest() != e["sha256"]:
                raise SystemExit("条目哈希不一致: %s" % e["name"])
            print("条目 %-40s offset=%-12d size=%-10d sha256=%s" %
                  (e["name"], e["offset"], e["size"], e["sha256"]), flush=True)
    writer.write(payload_manifest)
    writer.write(struct.pack("<Q", len(payload_manifest)))
    writer.write(MAGIC)
    parts, written, full_sha256 = writer.finish()
    if written != total_size:
        raise SystemExit("写入长度不一致: written=%d expected=%d" % (written, total_size))
    for p in parts:
        if p["size"] >= MAX_GITHUB_ASSET:
            raise SystemExit("分卷超过 2 GiB 上限: %s" % p)
    old_referenced = sum(v[1] for v in old_entries.values())
    removed_unreferenced = payload_data_size - old_referenced
    desktop = [e for e in entries_new if e["name"] == "eNSP-Clone.exe"]
    if len(desktop) != 1:
        raise SystemExit("正式 eNSP-Clone.exe 条目数量不是 1")
    return {
        "payload_name": "eNSP-Clone-Payload.dat",
        "payload_size": total_size,
        "payload_sha256": full_sha256,
        "payload_data_size": data_size,
        "payload_manifest_size": len(payload_manifest),
        "entries": entries_new,
        "parts": parts,
        "old_payload_size": source_size,
        "old_referenced_bytes": old_referenced,
        "removed_unreferenced_bytes": removed_unreferenced,
        "desktop_sha256": desktop[0]["sha256"],
    }


def make_embedded_manifest(info, base_url: str, version: str, tag: str, repo: str) -> str:
    lines = [
        "VERSION\t%s" % version,
        "TAG\t%s" % tag,
        "REPO\t%s" % repo,
        "BASE_URL\t%s" % base_url,
        "PAYLOAD_NAME\t%s" % info["payload_name"],
        "PAYLOAD_SIZE\t%d" % info["payload_size"],
        "PAYLOAD_SHA256\t%s" % info["payload_sha256"],
    ]
    for p in info["parts"]:
        lines.append("PART\t%s\t%d\t%s" % (p["name"], p["size"], p["sha256"]))
    return "\n".join(lines) + "\n"


def compile_setup(repo_root: Path, resource_text: str, out_exe: Path,
                  source_cs: Path | None = None):
    csc = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
    if not csc.is_file():
        raise SystemExit("找不到 Windows .NET Framework 4.x csc.exe: %s" % csc)
    source_cs = source_cs or (repo_root / "installer" / "ensp_setup.cs")
    if not source_cs.is_file():
        raise SystemExit("找不到安装器源码: %s" % source_cs)
    icon_file = repo_root / "desktop" / "assets" / "app_icon.ico"
    if not icon_file.is_file():
        raise SystemExit("找不到安装器图标: %s" % icon_file)
    work_dir = repo_root / "work" / "github-release-build"
    work_dir.mkdir(parents=True, exist_ok=True)
    resource_file = work_dir / "embedded-online-manifest.txt"
    resource_file.write_text(resource_text, encoding="utf-8", newline="\n")
    if out_exe.exists():
        out_exe.unlink()
    cmd = [
        str(csc), "-nologo", "-target:exe", "-platform:x64", "-optimize+",
        "-out:" + str(out_exe),
        "-win32icon:" + str(icon_file),
        "-resource:%s,eNSP.OnlineReleaseManifest.txt" % resource_file,
        str(source_cs),
    ]
    proc = subprocess.run(cmd, cwd=str(repo_root), capture_output=True, text=True,
                          encoding="mbcs", errors="replace")
    if proc.returncode != 0:
        raise SystemExit("csc 编译失败 rc=%d:\n%s\n%s" % (proc.returncode, proc.stdout, proc.stderr))
    print("已编译在线安装器: %s (%d B)" % (out_exe, out_exe.stat().st_size), flush=True)
    return resource_file


def build_licenses_zip(repo_root: Path, out_zip: Path):
    notices = repo_root / "THIRD_PARTY_NOTICES.md"
    ldir = repo_root / "THIRD_PARTY_LICENSES"
    if not notices.is_file() or not ldir.is_dir():
        raise SystemExit("缺少第三方许可证文件")
    files = []
    for p in sorted(ldir.rglob("*")):
        if p.is_file():
            files.append((p, "THIRD_PARTY_LICENSES/" + p.relative_to(ldir).as_posix()))
    if len(files) < 50:
        raise SystemExit("许可证目录文件不完整: %d < 50" % len(files))
    if out_zip.exists():
        out_zip.unlink()
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.write(notices, "THIRD_PARTY_NOTICES.md")
        for src, arc in files:
            z.write(src, arc)
        print("已生成许可证包 %s (%d 条目)" % (out_zip, len(files) + 1), flush=True)
    return len(files) + 1


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="构建 GitHub Releases 在线发布资产")
    root_default = Path(__file__).resolve().parent.parent
    ap.add_argument("--repo-root", default=str(root_default))
    ap.add_argument("--source-payload", default=str(root_default / "dist" / "release-1.0.0" / "eNSP-Clone-Payload.dat"))
    ap.add_argument("--desktop-exe", default="",
                    help="可选：用新构建的桌面 exe 替换源 Payload 内 eNSP-Clone.exe 条目")
    ap.add_argument("--out-dir", default=str(root_default / "dist" / "github-release-1.0.0"))
    ap.add_argument("--part-size", type=int, default=PART_SIZE_DEFAULT)
    ap.add_argument("--version", default=VERSION)
    ap.add_argument("--tag", default=TAG)
    ap.add_argument("--repo", default=REPO)
    ap.add_argument("--readme", default=str(root_default / "installer" / "ONLINE_INSTALL_README.txt"))
    args = ap.parse_args(argv)
    repo_root = Path(args.repo_root).resolve()
    source_payload = Path(args.source_payload).resolve()
    out_dir = Path(args.out_dir).resolve()
    if not source_payload.is_file():
        raise SystemExit("找不到源 payload: %s" % source_payload)
    out_dir.mkdir(parents=True, exist_ok=True)
    # 只允许覆盖本脚本管理的输出文件；不删除其他目录内容。
    for old in list(out_dir.glob("eNSP-Clone-Payload.part*")) + [out_dir / "eNSP-Clone-Setup.exe"]:
        if old.is_file():
            old.unlink()
    desktop_override = Path(args.desktop_exe).resolve() if args.desktop_exe else None
    info = build_parts(source_payload, out_dir, args.part_size, desktop_override)
    base_url = "https://github.com/%s/releases/download/%s" % (args.repo, args.tag)
    resource_text = make_embedded_manifest(info, base_url, args.version, args.tag, args.repo)
    work_dir = repo_root / "work" / "github-release-build"
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / "embedded-online-manifest.txt").write_text(resource_text, encoding="utf-8", newline="\n")
    (work_dir / "payload-build-info.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    setup_exe = out_dir / "eNSP-Clone-Setup.exe"
    compile_setup(repo_root, resource_text, setup_exe)

    # 复制必要说明与许可证
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        shutil.copyfile(repo_root / name, out_dir / name)
    readme = Path(args.readme)
    if not readme.is_file():
        raise SystemExit("找不到在线安装说明: %s" % readme)
    shutil.copyfile(readme, out_dir / "安装说明.txt")
    license_entries = build_licenses_zip(repo_root, out_dir / "THIRD_PARTY_LICENSES.zip")

    manifest = {
        "schema": 1,
        "version": args.version,
        "tag": args.tag,
        "repo": args.repo,
        "release_url": "https://github.com/%s/releases/tag/%s" % (args.repo, args.tag),
        "download_base_url": base_url,
        "installer": {
            "name": setup_exe.name,
            "version": args.version,
            "size": setup_exe.stat().st_size,
            "sha256": sha256_file(setup_exe),
            "embedded_manifest_sha256": hashlib.sha256(resource_text.encode("utf-8")).hexdigest(),
        },
        "payload": {
            "name": info["payload_name"],
            "size": info["payload_size"],
            "sha256": info["payload_sha256"],
            "data_size": info["payload_data_size"],
            "manifest_size": info["payload_manifest_size"],
            "entries": info["entries"],
            "removed_unreferenced_bytes": info["removed_unreferenced_bytes"],
            "desktop_sha256": info["desktop_sha256"],
        },
        "parts": [
            {
                "name": p["name"],
                "size": p["size"],
                "sha256": p["sha256"],
                "max_asset_bytes": MAX_GITHUB_ASSET - 1,
                "url": base_url + "/" + p["name"],
            }
            for p in info["parts"]
        ],
        "license_bundle": {
            "name": "THIRD_PARTY_LICENSES.zip",
            "entries": license_entries,
        },
        "requirements": {
            "os": "Windows 11 x64",
            "min_free_bytes_before_download": max(
                info["payload_size"] + 20 * 1024 * 1024 * 1024,
                info["payload_size"] * 2 + 256 * 1024 * 1024,
            ),
            "download_base_protocol": "https",
            "resume": "HTTP Range + ETag/If-Range",
        },
        "build": {
            "source_payload": source_payload.name,
            "desktop_exe_override": bool(desktop_override),
            "old_payload_size": info["old_payload_size"],
            "old_referenced_bytes": info["old_referenced_bytes"],
            "part_size_limit": args.part_size,
        },
    }
    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    # 生成 SHA256SUMS.txt（覆盖除自身外的所有发布附件）
    asset_names = sorted(p.name for p in out_dir.iterdir() if p.is_file() and p.name != "SHA256SUMS.txt")
    sums = []
    for name in asset_names:
        sums.append("%s  %s" % (sha256_file(out_dir / name), name))
    (out_dir / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n", encoding="utf-8", newline="\n")
    summary = {
        "out_dir": str(out_dir),
        "assets": asset_names + ["SHA256SUMS.txt"],
        "setup_size": setup_exe.stat().st_size,
        "setup_sha256": manifest["installer"]["sha256"],
        "payload_size": info["payload_size"],
        "payload_sha256": info["payload_sha256"],
        "removed_unreferenced_bytes": info["removed_unreferenced_bytes"],
        "parts": info["parts"],
        "manifest_sha256": sha256_file(manifest_path),
        "sha256sums_sha256": sha256_file(out_dir / "SHA256SUMS.txt"),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
