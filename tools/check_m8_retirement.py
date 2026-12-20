# -*- coding: utf-8 -*-
"""M8 旧路径退役门禁（代码/基线/桌面离线表/退役清单）。

检查项：
  1. clone/app 中不存在旧静态帮助表、old/shadow 帮助模式与旧分发兜底
     （VIEW_HELP/DISPLAY_HELP/AP_HELP/_help_table/merge_rows/tree_after/
      _canonical_legacy/_legacy_handler/CLI_HELP_MODE）；
  2. SwitchCLI/AcCLI 的 execute() 不再直接调用 _legacy 兜底，且不存在仍委托
     _legacy 的 cmd_* 包装（DEF-012 已关闭，回归即阻断）；
  3. 帮助快照复生成后与批准基线 m3_new.json 逐字节一致（旧表删除无行为漂移）；
  4. 桌面端离线 Profile 表与 Profile 生成结果一致（DEF-009）；
  5. §8.6 退役清单机检通过；
  6. 灰度观察期证据或经项目负责人批准的正式豁免必须在案（DEF-011）。

用法：
    python tools/check_m8_retirement.py
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
APP = os.path.join(ROOT, "clone", "app")
TREE = os.path.join(ROOT, "clone", "vrp_cmdtree")
SNAPSHOT = os.path.join(TREE, "reports", "help_snapshots", "m3_new.json")
BASELINE_SHA = "f99f620af20a03d8e5653d8c9e563fab26706e6a78a21df91f6def89f674071a"

FORBIDDEN = (
    "VIEW_HELP", "DISPLAY_HELP", "AP_HELP", "_help_table",
    "_help_with_tree_old", "_complete_with_tree_old", "merge_rows",
    "_legacy_handler", "tree_after", "_canonical_legacy",
    "CLI_HELP_MODE",
)


def source_checks():
    errors = []
    for fn in sorted(os.listdir(APP)):
        if not fn.endswith(".py"):
            continue
        path = os.path.join(APP, fn)
        text = Path(path).read_text(encoding="utf-8")
        for token in FORBIDDEN:
            if token in text:
                errors.append("旧路径残留：%s 出现 %s" % (fn, token))
        if fn in ("vswitch.py", "wlan.py"):
            tree = ast.parse(text)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                        and node.name == "execute":
                    for sub in ast.walk(node):
                        if isinstance(sub, ast.Call) and isinstance(
                                sub.func, ast.Attribute) and sub.func.attr == "_legacy":
                            errors.append("%s:%d execute() 仍直接调用 _legacy 兜底"
                                          % (fn, sub.lineno))
    # 旧 legacy handler 不得再注册
    svc = Path(os.path.join(APP, "cmdtree_svc.py")).read_text(encoding="utf-8")
    if 'register("legacy"' in svc or "register('legacy'" in svc:
        errors.append("cmdtree_svc.py 仍注册 legacy handler")
    return errors


def snapshot_check():
    """复生成帮助快照，必须与批准基线逐字节一致。"""
    errors = []
    if not os.path.exists(SNAPSHOT):
        return ["缺批准帮助基线：%s" % SNAPSHOT]
    out = os.path.join(tempfile.mkdtemp(), "m8_help.json")
    cmd = [sys.executable, os.path.join(TREE, "tools", "help_snapshot.py"),
           "--help-mode", "new", "--compact", "--source", "new", "--out", out]
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True)
    if proc.returncode != 0:
        return ["帮助快照复生成失败（rc=%s）" % proc.returncode]
    got = hashlib.sha256(Path(out).read_bytes()).hexdigest()
    if got != BASELINE_SHA:
        errors.append("帮助快照哈希变化：%s != %s" % (got, BASELINE_SHA))
    if hashlib.sha256(Path(SNAPSHOT).read_bytes()).hexdigest() != BASELINE_SHA:
        errors.append("m3_new.json 本身与批准哈希不一致")
    return errors


def downstream_checks():
    errors = []
    try:
        import check_retirement
        errs, _stats = check_retirement.check()
        errors.extend(errs)
    except Exception as e:
        errors.append("退役清单检查异常：%s" % e)
    try:
        import sync_offline_profiles
        errors.extend(sync_offline_profiles.check())
    except Exception as e:
        errors.append("桌面端离线 Profile 检查异常：%s" % e)
    return errors


def legacy_wrapper_count():
    """仍把实现体委托给 _legacy 的 cmd_* 包装数量（DEF-012，回归即阻断）。"""
    count = 0
    for fn in ("vswitch.py", "wlan.py"):
        path = os.path.join(APP, fn)
        if not os.path.exists(path):
            continue
        tree = ast.parse(Path(path).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                    and node.name.startswith("cmd_"):
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Call) and isinstance(
                            sub.func, ast.Attribute) and sub.func.attr == "_legacy":
                        count += 1
                        break
    return count


def gray_observation_present():
    for cand in ("docs/reports/gray_observation", "clone/logs/help_ab.jsonl"):
        if os.path.exists(os.path.join(ROOT, cand)):
            return True
    return False


def gray_observation_waiver():
    """DEF-011 的正式豁免是否已按 ADR-013 归档并经项目负责人批准。"""
    adr = os.path.join(ROOT, "docs", "adr",
                       "ADR-013-M8-gray-observation-waiver.md")
    baseline = os.path.join(ROOT, "docs", "ARCHITECTURE_BASELINE_V2.md")
    if not os.path.exists(adr) or not os.path.exists(baseline):
        return False
    text = Path(adr).read_text(encoding="utf-8")
    if ("状态：**Approved**" not in text
            or "确认人：项目负责人" not in text
            or "关联缺陷：DEF-011" not in text):
        return False
    base_text = Path(baseline).read_text(encoding="utf-8")
    return bool(re.search(r"^\|\s*ADR-013\s*\|[^\n]*\|\s*Approved\s*\|",
                          base_text, re.M))


def check():
    errors = []
    errors.extend(source_checks())
    n = legacy_wrapper_count()
    if n:
        errors.append("%d 个 cmd_* handler 仍把实现体委托给 _legacy（DEF-012 回归）" % n)
    errors.extend(snapshot_check())
    errors.extend(downstream_checks())
    if not gray_observation_present() and not gray_observation_waiver():
        errors.append("灰度观察证据不在案，且无项目负责人批准的 ADR-013 豁免（DEF-011）")
    return errors


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    errors = check()
    if errors:
        print("M8 旧路径退役门禁阻断 %d 条：" % len(errors))
        for e in errors:
            print("  - " + e)
        return 1
    print("M8 旧路径退役门禁通过（旧帮助表/old/shadow 模式/直连 legacy 兜底与 "
          "cmd_* 包装已移除；帮助基线逐字节一致；桌面离线表与 Profile 同步；退役清单通过）")
    if not gray_observation_present() and gray_observation_waiver():
        print("M8 灰度观察：按 ADR-013 正式豁免（项目负责人 2026-12-15 批准；DEF-011 Closed）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
