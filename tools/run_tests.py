#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一测试入口（仅标准库）。

用法：
    python tools/run_tests.py
    python tools/run_tests.py --ui      # 额外运行桌面端界面冒烟

自动检测当前仓库是完整私有仓库还是公开快照：缺少私有命令树/证据数据时跳过对应门禁并明确提示。
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def child_env(extra=None):
    """子进程统一使用 UTF-8 输出，避免英文 Windows 的 cp1252 打印中文失败。"""
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    if extra:
        env.update(extra)
    return env


def _has_module(py: str, name: str) -> bool:
    try:
        r = subprocess.run(
            [py, "-c", "import importlib.util,sys; sys.exit(0 if importlib.util.find_spec(%r) else 1)" % name],
            capture_output=True, timeout=30, env=child_env())
        return r.returncode == 0
    except Exception:
        return False


def _desktop_python():
    if _has_module(sys.executable, "PIL") and _has_module(sys.executable, "pyte"):
        return sys.executable
    venv = ROOT / "desktop" / ".venv" / "Scripts" / "python.exe"
    if venv.is_file() and _has_module(str(venv), "PIL") and _has_module(str(venv), "pyte"):
        return str(venv)
    return None


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="eNSP Clone 统一测试入口")
    ap.add_argument("--ui", action="store_true", help="运行桌面端界面冒烟（需要桌面显示环境与依赖）")
    ap.add_argument("--no-desktop", action="store_true", help="跳过桌面端单元测试/冒烟")
    args = ap.parse_args(argv)

    passed = 0
    failed = []
    skipped = []

    def run_step(name, cmd, env=None, cwd=None):
        nonlocal passed
        print("== %s" % name)
        try:
            r = subprocess.run(cmd, cwd=cwd or ROOT, env=child_env(env),
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
        except Exception as exc:
            failed.append("%s: %s" % (name, exc))
            print("   FAIL (%s)" % exc)
            return False
        out = (r.stdout or "") + (r.stderr or "")
        if r.returncode == 0:
            passed += 1
            print("   ok")
            return True
        failed.append("%s (rc=%d)" % (name, r.returncode))
        print("   FAIL (rc=%d)" % r.returncode)
        tail = [ln for ln in out.splitlines() if ln.strip()][-15:]
        for ln in tail:
            print("   | " + ln)
        return False

    # 1) Python 语法编译检查
    print("== syntax compile")
    py_files = []
    for base in ("clone", "desktop", "installer", "tools"):
        d = ROOT / base
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*.py")):
            rel_parts = p.relative_to(ROOT).parts
            if any(part in {".venv", "__pycache__", "build", "dist", "work"} for part in rel_parts):
                continue
            py_files.append(p)
    syntax_errors = []
    for p in py_files:
        try:
            compile(p.read_text(encoding="utf-8"), str(p), "exec")
        except Exception as exc:
            syntax_errors.append("%s: %s" % (p.relative_to(ROOT), exc))
    if syntax_errors:
        failed.append("syntax compile (%d)" % len(syntax_errors))
        print("   FAIL (%d errors)" % len(syntax_errors))
        for e in syntax_errors[:20]:
            print("   | " + e)
    else:
        passed += 1
        print("   ok (%d files)" % len(py_files))

    # 2) 通用仓库检查（不依赖私有证据）
    run_step("dependency boundary", [sys.executable, str(ROOT / "tools" / "check_dependency_boundary.py")])
    # 2.1) 后端公开冒烟（demo 模式，不依赖 Docker / 私有数据；需要 clone 依赖）
    backend_smoke = ROOT / "clone" / "tests" / "test_backend_smoke.py"
    if backend_smoke.is_file():
        if _has_module(sys.executable, "fastapi"):
            run_step("backend smoke", [sys.executable, str(backend_smoke)])
        else:
            skipped.append("backend smoke（缺少 fastapi，安装 clone/requirements.lock.txt 后运行）")
            print("== backend smoke\n   skip: 缺少 fastapi")
    encoding_test = ROOT / "tools" / "test_run_tests_encoding.py"
    if encoding_test.is_file():
        run_step("test runner encoding test", [sys.executable, str(encoding_test)])
    docs_checker = ROOT / "tools" / "check_public_docs.py"
    if docs_checker.is_file():
        run_step("public docs check", [sys.executable, str(docs_checker)])
    gh_checker = ROOT / "tools" / "check_github_metadata.py"
    if gh_checker.is_file():
        run_step("github metadata check", [sys.executable, str(gh_checker)])
    dist_checker = ROOT / "tools" / "check_distribution_compliance.py"
    if dist_checker.is_file():
        run_step("distribution compliance", [sys.executable, str(dist_checker)])
    rel_verifier_test = ROOT / "tools" / "test_verify_release_artifacts.py"
    if rel_verifier_test.is_file():
        run_step("release artifact verifier test", [sys.executable, str(rel_verifier_test)])
    run_step("offline profile sync", [sys.executable, str(ROOT / "tools" / "sync_offline_profiles.py")])
    models = ROOT / "clone" / "vrp_cmdtree" / "specs" / "models.json"
    if models.is_file():
        run_step("profile registry", [sys.executable, str(ROOT / "tools" / "check_profiles.py")])
    else:
        skipped.append("profile registry（公开快照不含私有命令树 specs/models.json）")
        print("== profile registry\n   skip: 需要私有命令树 specs/models.json")

    # 3) 治理检查（仅完整私有仓库）
    gov_needed = [
        ROOT / "docs" / "project_facts.md",
        ROOT / "docs" / "known_defects.md",
        ROOT / "docs" / "ARCHITECTURE_BASELINE_V2.md",
    ]
    if all(p.is_file() for p in gov_needed):
        run_step("governance docs", [sys.executable, str(ROOT / "tools" / "check_governance_docs.py")])
    else:
        skipped.append("governance docs（公开快照不含私有治理文档）")
        print("== governance docs\n   skip: 需要私有治理文档")

    # 4) 私有完整测试（仅完整仓库数据存在时）
    test_all = ROOT / "clone" / "vrp_cmdtree" / "tests" / "test_all.py"
    cmdtree = ROOT / "clone" / "vrp_cmdtree" / "cmdtree"
    if test_all.is_file() and cmdtree.is_dir():
        run_step("cmdtree test_all", [sys.executable, str(test_all)])
    else:
        skipped.append("cmdtree test_all（公开快照不含私有测试/数据）")
        print("== cmdtree test_all\n   skip: 需要私有命令树测试夹具")

    # 5) 桌面端单元测试/界面冒烟
    if args.no_desktop:
        skipped.append("desktop tests（--no-desktop）")
    else:
        dpy = _desktop_python()
        if not dpy:
            skipped.append("desktop tests（缺少 Pillow/pyte，安装 desktop/requirements.txt 后运行）")
            print("== desktop tests\n   skip: 缺少桌面依赖")
        else:
            desktop_tests = [
                ("desktop test_app_paths", ROOT / "desktop" / "test_app_paths.py"),
                ("desktop test_wsl_runtime", ROOT / "desktop" / "test_wsl_runtime.py"),
                ("desktop test_console_screen", ROOT / "desktop" / "test_console_screen.py"),
                ("desktop test_license_docs", ROOT / "desktop" / "test_license_docs.py"),
            ]
            for name, path in desktop_tests:
                if path.is_file():
                    run_step(name, [dpy, str(path)])
            if args.ui:
                data_dir = tempfile.mkdtemp(prefix="ensp-test-data-")
                env = dict(os.environ)
                env["ENSP_NO_BACKEND"] = "1"
                env["ENSP_CLONE_DATA_DIR"] = data_dir
                try:
                    for name, rel in (("desktop smoke_ui", "desktop/smoke_ui.py"),
                                      ("desktop smoke_dialogs", "desktop/smoke_dialogs.py")):
                        path = ROOT / rel
                        if path.is_file():
                            run_step(name, [dpy, str(path)], env=env)
                finally:
                    shutil.rmtree(data_dir, ignore_errors=True)

    print("\nRESULT: passed=%d failed=%d skipped=%d" % (passed, len(failed), len(skipped)))
    for s in skipped:
        print("  SKIP: " + s)
    if failed:
        for f in failed:
            print("  FAIL: " + f)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
