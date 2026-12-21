#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""检查二进制分发所需的许可证包、pyte LGPL 源码与打包配置（仅标准库）。"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTE_SRC = ROOT / "THIRD_PARTY_LICENSES" / "desktop" / "sources" / "pyte-0.8.2"
PYTE_FILES = {
    "__init__.py", "__main__.py", "charsets.py", "control.py", "escape.py",
    "graphics.py", "modes.py", "screens.py", "streams.py", "py.typed",
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    errors = []
    required = [
        ROOT / "THIRD_PARTY_NOTICES.md",
        ROOT / "THIRD_PARTY_LICENSES" / "README.md",
        ROOT / "THIRD_PARTY_LICENSES" / "desktop" / "pyte-0.8.2.LICENSE",
        ROOT / "THIRD_PARTY_LICENSES" / "desktop" / "LGPL-3.0.txt",
        ROOT / "THIRD_PARTY_LICENSES" / "desktop" / "GPL-3.0.txt",
        PYTE_SRC / "SHA256SUMS",
        ROOT / "desktop" / "license_docs.py",
        ROOT / "desktop" / "eNSP-Clone.spec",
        ROOT / "desktop" / "version_info.txt",
        ROOT / "desktop" / "make_app_icon.py",
        ROOT / "desktop" / "assets" / "app_icon.png",
        ROOT / "desktop" / "assets" / "app_icon.ico",
        ROOT / "installer" / "build_offline_zip.py",
        ROOT / "installer" / "build_github_release_assets.py",
        ROOT / "installer" / "ONLINE_INSTALL_README.txt",
        ROOT / "RELEASING.md",
        ROOT / "tools" / "verify_github_release.py",
        ROOT / "tools" / "verify_release_artifacts.py",
        ROOT / "tools" / "test_verify_release_artifacts.py",
    ]
    for path in required:
        if not path.is_file():
            errors.append("缺少文件: %s" % path.relative_to(ROOT))

    sums = PYTE_SRC / "SHA256SUMS"
    listed = set()
    if sums.is_file():
        for line in sums.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            parts = line.split("  ", 1)
            if len(parts) != 2:
                errors.append("SHA256SUMS 行格式错误: %r" % line)
                continue
            digest, name = parts
            listed.add(name)
            target = PYTE_SRC / name
            if not target.is_file():
                errors.append("pyte 源码缺失: %s" % name)
            elif sha256(target) != digest:
                errors.append("pyte 源码哈希不匹配: %s" % name)
        if listed != PYTE_FILES:
            errors.append("pyte 源码清单不完整: %s" % sorted(PYTE_FILES - listed))
        extra = sorted(p.name for p in PYTE_SRC.iterdir()
                       if p.is_file() and p.name not in PYTE_FILES | {"SHA256SUMS"})
        if extra:
            errors.append("pyte 源码目录存在未登记文件: %s" % extra)

    spec = (ROOT / "desktop" / "eNSP-Clone.spec").read_text(encoding="utf-8") if (ROOT / "desktop" / "eNSP-Clone.spec").is_file() else ""
    for marker in ("THIRD_PARTY_NOTICES.md", "THIRD_PARTY_LICENSES", "ENSP_PYTE_SOURCE", "licenses",
                   "app_icon.ico", "version_info.txt"):
        if marker not in spec:
            errors.append("PyInstaller spec 缺少分发配置: %s" % marker)

    offline = (ROOT / "installer" / "build_offline_zip.py").read_text(encoding="utf-8") if (ROOT / "installer" / "build_offline_zip.py").is_file() else ""
    for marker in ("THIRD_PARTY_NOTICES.md", "THIRD_PARTY_LICENSES"):
        if marker not in offline:
            errors.append("离线 ZIP 打包脚本缺少许可证文件收录: %s" % marker)
    online = (ROOT / "installer" / "build_github_release_assets.py").read_text(encoding="utf-8") if (ROOT / "installer" / "build_github_release_assets.py").is_file() else ""
    for marker in ("THIRD_PARTY_NOTICES.md", "THIRD_PARTY_LICENSES.zip", "SHA256SUMS.txt", "安装说明.txt",
                   "-win32icon:", "--desktop-exe"):
        if marker not in online:
            errors.append("在线 Release 打包脚本缺少发布资产: %s" % marker)
    setup_cs = (ROOT / "installer" / "ensp_setup.cs").read_text(encoding="utf-8") if (ROOT / "installer" / "ensp_setup.cs").is_file() else ""
    for marker in ('AssemblyVersion("1.0.0.0")', 'AssemblyFileVersion("1.0.0.0")', 'AssemblyProduct("eNSP Clone")'):
        if marker not in setup_cs:
            errors.append("安装器源码缺少版本资源: %s" % marker)

    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8") if (ROOT / "THIRD_PARTY_NOTICES.md").is_file() else ""
    for marker in ("sources/pyte-0.8.2", "许可证与第三方声明", "ENSP_PYTE_SOURCE"):
        if marker not in notices:
            errors.append("THIRD_PARTY_NOTICES.md 缺少说明: %s" % marker)

    # 直接导入桌面端标准库辅助模块，确认源码树能读取完整许可证包
    sys.path.insert(0, str(ROOT / "desktop"))
    try:
        import license_docs
        files = license_docs.bundle_files()
        if "THIRD_PARTY_NOTICES.md" not in files:
            errors.append("license_docs 未包含总声明")
        if not any(f.endswith("sources/pyte-0.8.2/screens.py") for f in files):
            errors.append("license_docs 未包含 pyte 源码")
        if not any(f.endswith("pyte-0.8.2.LICENSE") for f in files):
            errors.append("license_docs 未包含 pyte 许可证")
        for rel in ("THIRD_PARTY_LICENSES/backend/idna-3.20.LICENSE.md",
                    "THIRD_PARTY_LICENSES/backend/starlette-1.10.0.LICENSE.md",
                    "THIRD_PARTY_LICENSES/backend/uvicorn-0.55.0.LICENSE.md"):
            if rel not in files:
                errors.append("许可证包缺少文件: %s" % rel)
        if len(files) < 51:
            errors.append("许可证包文件不完整: %d < 51" % len(files))
    except Exception as exc:
        errors.append("license_docs 导入/读取失败: %s" % exc)

    if errors:
        print("distribution compliance FAILED (%d)" % len(errors))
        for err in errors:
            print("  - " + err)
        return 1
    print("distribution compliance ok (pyte_source_files=%d license_bundle_files=%d)"
          % (len(listed), len(files)))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
