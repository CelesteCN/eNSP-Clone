# -*- coding: utf-8 -*-
"""依赖边界门禁（V2 §11.5）：Engine 不得 import 具体设备实现。

Engine 范围：clone/vrp_cmdtree/vrp_cmdtree/*.py
禁止：import app / vswitch / wlan / driver / ops_switch / ops_ac / catalog /
profiles / main / store（含 from ... import）。
Profile 声明模块（clone/app/profiles.py）禁止 import 具体设备模块
（vswitch / wlan / driver / main / store / ops_switch / ops_ac / catalog）。
"""

from __future__ import annotations

import argparse
import ast
import glob
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CLONE = os.path.join(ROOT, "clone")
ENGINE_DIR = os.path.join(CLONE, "vrp_cmdtree", "vrp_cmdtree")
PROFILES = os.path.join(CLONE, "app", "profiles.py")

FORBIDDEN_ENGINE = ("app", "vswitch", "wlan", "driver", "ops_switch",
                    "ops_ac", "catalog", "profiles", "main", "store")
FORBIDDEN_PROFILE = ("vswitch", "wlan", "driver", "ops_switch", "ops_ac",
                     "catalog", "main", "store")


def _imports(source: str):
    out = []
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        return [("<syntax error>", str(e))]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                out.append((a.name, "import"))
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level:
                # 相对导入：Engine 内部相对导入合法；跨出包的 app.* 由绝对名检测。
                mod = "." * node.level + mod
            out.append((mod, "from"))
            for a in node.names:
                out.append((mod + "." + a.name if mod else a.name, "from"))
    return out


def _hits(module: str, forbidden) -> bool:
    if module.startswith("."):
        return False
    root = module.split(".")[0]
    return root in forbidden


def check_source(kind: str, source: str) -> list[str]:
    forbidden = FORBIDDEN_ENGINE if kind == "engine" else FORBIDDEN_PROFILE
    errors = []
    for mod, how in _imports(source):
        if mod == "<syntax error>":
            errors.append("语法错误：%s" % how)
            continue
        if mod.startswith("."):
            if kind == "profile":
                stripped = mod.lstrip(".")
                if stripped and stripped.split(".")[0] in forbidden:
                    errors.append("禁止的依赖：%s %s" % (how, mod))
            continue
        if _hits(mod, forbidden):
            errors.append("禁止的依赖：%s %s" % (how, mod))
    return errors


def check() -> tuple[list[str], int]:
    errors = []
    files = sorted(glob.glob(os.path.join(ENGINE_DIR, "*.py")))
    for path in files:
        with open(path, encoding="utf-8") as f:
            src = f.read()
        for e in check_source("engine", src):
            errors.append("%s: %s" % (os.path.relpath(path, ROOT), e))
    if os.path.exists(PROFILES):
        with open(PROFILES, encoding="utf-8") as f:
            src = f.read()
        for e in check_source("profile", src):
            errors.append("%s: %s" % (os.path.relpath(PROFILES, ROOT), e))
    return errors, len(files)


def main() -> int:
    ap = argparse.ArgumentParser()
    args = ap.parse_args()
    errors, n = check()
    print("依赖边界检查：Engine 文件 %d 个 + profiles.py" % n)
    if errors:
        print("阻断项 %d 条：" % len(errors))
        for e in errors:
            print("  - " + e)
        return 1
    print("依赖边界门禁通过")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    raise SystemExit(main())
