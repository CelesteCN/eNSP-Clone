#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""检查公开文档相对链接与第三方许可证文件（仅标准库）。

用法：
    python tools/check_public_docs.py
"""
from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PUBLIC_DOCS = [
    "README.md",
    "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md",
    "SECURITY.md",
    "GOVERNANCE.md",
    "RELEASING.md",
    "TRADEMARK.md",
    "THIRD_PARTY_NOTICES.md",
    "THIRD_PARTY_LICENSES/README.md",
    "desktop/assets/README.md",
    "docs/DEVICE_COMPATIBILITY_EVIDENCE_STANDARD.md",
    "docs/QUICKSTART.md",
    "docs/FAQ.md",
    "docs/ARCHITECTURE.md",
    "CHANGELOG.md",
    ".github/PULL_REQUEST_TEMPLATE.md",
]

REQUIRED_FILES = [
    "LICENSE",
    "clone/requirements.lock.txt",
    "desktop/requirements.txt",
    "clone/web/vendor/xterm.js",
    "clone/web/vendor/addon-fit.js",
    "clone/web/vendor/xterm.css",
    "clone/web/vendor/xterm-5.5.0.LICENSE.txt",
    "clone/web/vendor/addon-fit-0.10.0.LICENSE.txt",
    "desktop/eNSP-Clone.spec",
    "desktop/version_info.txt",
    "desktop/assets/app_icon.png",
    "desktop/assets/app_icon.ico",
    "THIRD_PARTY_LICENSES/backend",
    "THIRD_PARTY_LICENSES/desktop",
    "THIRD_PARTY_LICENSES/desktop/sources/pyte-0.8.2/SHA256SUMS",
    "desktop/license_docs.py",
    "tools/check_distribution_compliance.py",
    "installer/build_offline_zip.py",
    "RELEASING.md",
    "tools/verify_release_artifacts.py",
    "installer/build_github_release_assets.py",
    "installer/ONLINE_INSTALL_README.txt",
    "tools/verify_github_release.py",
    "tools/test_verify_release_artifacts.py",
    "tools/check_github_metadata.py",
    "tools/test_run_tests_encoding.py",
    ".github/workflows/ci.yml",
    ".github/dependabot.yml",
    ".github/ISSUE_TEMPLATE/device-compatibility.yml",
    ".github/ISSUE_TEMPLATE/cli-bug.yml",
    ".github/ISSUE_TEMPLATE/feature-request.yml",
    ".github/ISSUE_TEMPLATE/config.yml",
]

VENDOR_HASHES = {
    "clone/web/vendor/xterm.js": "1f991ac3b4b283ebf96e60ae23a00a52765dd3a2e46fa6fdda9f1aab032f7495",
    "clone/web/vendor/addon-fit.js": "bdaefa370b1bfc42ee88d46fe6072400902a4d4b2d45cd93438dda9b23c97089",
    "clone/web/vendor/xterm.css": "ba8e6985669488981ccf40c0cefe3aba80722cb6c92de7ad628b0bd717faf2b6",
}

LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _check_links(doc: Path):
    errors = []
    text = doc.read_text(encoding="utf-8")
    in_fence = False
    links = 0
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        # 去掉行内代码，避免把示例中的 [x](y) 当链接
        clean = re.sub(r"`[^`]*`", "", line)
        for match in LINK_RE.finditer(clean):
            target = match.group(1).strip()
            if target.startswith("<") and target.endswith(">"):
                target = target[1:-1].strip()
            # 处理可选标题（"path" "title"）
            if " " in target and not target.startswith(("http://", "https://")):
                target = target.split(" ", 1)[0]
            if not target or target.startswith(("#", "http://", "https://", "mailto:")):
                continue
            target = target.split("#", 1)[0]
            if not target:
                continue
            links += 1
            candidate = (doc.parent / target).resolve()
            try:
                candidate.relative_to(ROOT.resolve())
            except ValueError:
                errors.append("%s:%d 链接越出仓库: %s" % (doc.relative_to(ROOT), lineno, target))
                continue
            if not candidate.exists():
                errors.append("%s:%d 链接目标不存在: %s" % (doc.relative_to(ROOT), lineno, target))
    return links, errors


def main() -> int:
    errors = []
    missing = [rel for rel in REQUIRED_FILES if not (ROOT / rel).exists()]
    for rel in missing:
        errors.append("缺少必需文件/目录: %s" % rel)
    link_count = 0
    docs_checked = 0
    for rel in PUBLIC_DOCS:
        path = ROOT / rel
        if not path.is_file():
            errors.append("缺少公开文档: %s" % rel)
            continue
        docs_checked += 1
        links, errs = _check_links(path)
        link_count += links
        errors.extend(errs)
    for rel, expected in VENDOR_HASHES.items():
        path = ROOT / rel
        if path.is_file():
            actual = _sha256(path)
            if actual != expected:
                errors.append("第三方文件哈希不匹配: %s" % rel)
    if errors:
        print("public docs check FAILED (%d)" % len(errors))
        for e in errors:
            print("  - " + e)
        return 1
    print("public docs ok (docs=%d links=%d third_party_files=%d)"
          % (docs_checked, link_count, len(VENDOR_HASHES)))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
