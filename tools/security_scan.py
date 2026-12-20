#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""高置信度密钥/令牌/私钥/敏感文件名扫描（仅标准库，不联网）。

用法：
    python tools/security_scan.py [--root PATH]

扫描 Git 跟踪文件（非 Git 目录时回退遍历仓库文件），跳过二进制/大文件/缓存目录。
只输出命中规则与位置，不输出疑似秘密文本内容。发现命中时返回 1。
"""
from __future__ import annotations

import argparse
import fnmatch
import os
import re
import subprocess
import sys
from pathlib import Path

DEFAULT_ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {
    ".git", ".venv", "venv", "__pycache__", "node_modules", "work", "dist",
    "build", "export", "backups", "wsl", "labs", "captures", "logs", "pro",
    "temp", "probe", ".pytest_cache", ".mypy_cache",
}
BINARY_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".cur", ".pdf", ".zip",
    ".gz", ".tgz", ".7z", ".rar", ".tar", ".exe", ".dll", ".msi", ".so",
    ".dylib", ".qcow2", ".img", ".vdi", ".vmdk", ".iso", ".vhd", ".vhdx",
    ".pyc", ".pyo", ".whl", ".db", ".sqlite", ".docx", ".xlsx", ".pptx",
}
SENSITIVE_NAME_PATTERNS = [
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*",
    "credentials*", "secrets*",
]
RULES = [
    ("github-token", re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}")),
    ("openai-sk-token", re.compile(r"\bsk-[A-Za-z0-9]{20,}")),
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private-key-pem", re.compile(r"-----BEGIN (?:RSA |OPENSSH |EC |DSA )?PRIVATE KEY-----")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}")),
    ("credential-assignment", re.compile(
        r"(?i)\b(?:_?pw|password|passwd|pwd|api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token)"
        r"\b\s*[:=]\s*[\"'][^\"'\s]{4,}[\"']")),
]
MAX_BYTES = 2 * 1024 * 1024


def _tracked_files(root: Path):
    try:
        top = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            capture_output=True, check=False)
        if top.returncode == 0:
            toplevel = Path(top.stdout.decode("utf-8", "replace").strip()).resolve()
        else:
            toplevel = None
        # 只有 root 本身是 Git 仓库顶层时使用 ls-files；快照位于父仓库子目录时走遍历
        if toplevel == root.resolve():
            res = subprocess.run(
                ["git", "-C", str(root), "-c", "core.quotepath=false", "ls-files", "-z"],
                capture_output=True, check=False)
            if res.returncode == 0:
                return [Path(p.decode("utf-8", "replace")) for p in res.stdout.split(b"\0") if p]
    except Exception:
        pass
    out = []
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            rel = Path(base, name).relative_to(root)
            out.append(rel)
    return sorted(out)


def _should_skip(rel: Path):
    if any(part in SKIP_DIRS for part in rel.parts[:-1]):
        return True
    if rel.suffix.lower() in BINARY_EXTS:
        return True
    return False


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="扫描高置信度密钥/令牌/私钥")
    ap.add_argument("--root", default=str(DEFAULT_ROOT))
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    findings = []
    scanned = 0
    for rel in _tracked_files(root):
        rel_posix = rel.as_posix()
        name = rel.name
        for pat in SENSITIVE_NAME_PATTERNS:
            if fnmatch.fnmatchcase(name, pat):
                findings.append((rel_posix, 0, "sensitive-filename:" + pat))
                break
        if _should_skip(rel):
            continue
        path = root / rel
        try:
            size = path.stat().st_size
            if size > MAX_BYTES:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        if b"\x00" in data[:4096]:
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = data.decode("utf-8", "replace")
        scanned += 1
        for lineno, line in enumerate(text.splitlines(), 1):
            for rule, regex in RULES:
                if regex.search(line):
                    findings.append((rel_posix, lineno, rule))
                    break
    print("security scan: scanned=%d findings=%d" % (scanned, len(findings)))
    for rel, line, rule in findings:
        loc = "%s:%d" % (rel, line) if line else rel
        print("  FINDING %s [%s]" % (loc, rule))
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
