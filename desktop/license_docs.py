# -*- coding: utf-8 -*-
"""访问随桌面程序分发的第三方许可证与 pyte 源码。"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

NOTICE_NAME = "THIRD_PARTY_NOTICES.md"
LICENSE_DIR_NAME = "THIRD_PARTY_LICENSES"


def bundle_root() -> Path:
    """返回许可证包根目录（打包后在 _MEIPASS/licenses，源码树在仓库根）。"""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    packaged = base / "licenses"
    if (packaged / NOTICE_NAME).is_file() and (packaged / LICENSE_DIR_NAME).is_dir():
        return packaged
    source = Path(__file__).resolve().parent.parent
    if (source / NOTICE_NAME).is_file() and (source / LICENSE_DIR_NAME).is_dir():
        return source
    raise FileNotFoundError("找不到第三方许可证包（THIRD_PARTY_NOTICES.md / THIRD_PARTY_LICENSES）")


def bundle_files() -> list[str]:
    """列出许可证包内的全部文件，使用相对根目录的 POSIX 路径。"""
    root = bundle_root()
    files = [NOTICE_NAME]
    for path in sorted((root / LICENSE_DIR_NAME).rglob("*")):
        if path.is_file():
            files.append(path.relative_to(root).as_posix())
    return files


def _safe_file(rel: str) -> Path:
    root = bundle_root().resolve()
    rel = (rel or "").replace("\\", "/").strip()
    if not rel or rel.startswith("/") or ".." in Path(rel).parts:
        raise ValueError("非法的许可证路径: %r" % rel)
    path = (root / rel).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        raise ValueError("许可证路径越出包目录: %r" % rel)
    if not path.is_file():
        raise FileNotFoundError(rel)
    return path


def read_bundle_file(rel: str) -> str:
    """读取许可证包内的文本文件。"""
    return _safe_file(rel).read_text(encoding="utf-8", errors="replace")


def export_bundle(dest) -> list[str]:
    """把 THIRD_PARTY_NOTICES.md 与 THIRD_PARTY_LICENSES/ 完整导出到 dest。"""
    root = bundle_root()
    target = Path(dest)
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(root / NOTICE_NAME, target / NOTICE_NAME)
    lic_dst = target / LICENSE_DIR_NAME
    if lic_dst.exists():
        shutil.rmtree(lic_dst)
    shutil.copytree(root / LICENSE_DIR_NAME, lic_dst)
    files = bundle_files()
    missing = [rel for rel in files if not (target / rel).is_file()]
    if missing:
        raise OSError("许可证导出不完整: %s" % ", ".join(missing[:3]))
    return files


def handle_cli(argv) -> bool:
    """处理无界面的许可证导出参数：--export-licenses=DIR 或 --export-licenses DIR。"""
    args = list(argv)
    dest = None
    if args and args[0].startswith("--export-licenses="):
        dest = args[0].split("=", 1)[1]
    elif len(args) >= 2 and args[0] == "--export-licenses":
        dest = args[1]
    if dest is None:
        return False
    dest = dest.strip()
    if not dest:
        raise ValueError("导出目录不能为空")
    export_bundle(dest)
    return True
