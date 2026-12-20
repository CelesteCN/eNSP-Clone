# -*- coding: utf-8 -*-
"""V2 §8.7 命令台账门禁（M0 版）。

检查项：
    1. 台账行数 = spec 命令全集（视图 + 规范语法，跨族去重）
    2. 必填字段非空；command_id 唯一；视图 + 语法唯一
    3. status 取值合法
    4. implemented 必须有可解析的 handler_id（cmd_xxx 方法，或旧分发器 legacy）
    5. partial / syntax-only 必须有关联证据或缺陷编号
    6. unsupported 必须写明原因（notes）
    7. status.spec 的每条状态都能在台账里找到对应命令

用法：
    python tools/check_command_ledger.py
退出码 0 = 通过，1 = 有阻断项（CI 语义）。
"""

from __future__ import annotations

import argparse
import csv
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, TOOLS)

import build_command_ledger as bld   # noqa: E402

CSV_PATH = os.path.join(ROOT, "docs", "command_ledger.csv")
STATUSES = {"implemented", "partial", "syntax-only", "unsupported",
            "deprecated", "removed"}
REQUIRED = ["command_id", "canonical_syntax", "platform", "family",
            "profile_ids", "view_scope", "status", "compatibility",
            "reference", "notes"]


def check(csv_path=CSV_PATH):
    """返回 (errors, stats)。errors 为空表示门禁通过。"""
    errors = []
    if not os.path.exists(csv_path):
        return ["台账不存在：%s" % csv_path], {}

    with open(csv_path, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))

    live, per_family = bld.collect_rows()
    expected = len(live)
    stats = {"rows": len(rows), "expected": expected,
             "per_family": per_family, "by_status": {}}

    if len(rows) != expected:
        errors.append("行数不一致：台账 %d 行，spec 命令全集 %d 行"
                      % (len(rows), expected))

    ids = set()
    keys = set()
    methods = bld.handler_methods()
    for i, row in enumerate(rows, 2):
        where = "第 %d 行（%s）" % (i, row.get("command_id", "?"))
        for field in REQUIRED:
            if not (row.get(field) or "").strip():
                errors.append("%s：字段 %s 为空" % (where, field))
        status = (row.get("status") or "").strip()
        stats["by_status"][status] = stats["by_status"].get(status, 0) + 1
        if status not in STATUSES:
            errors.append("%s：status 非法 %r" % (where, status))
        cid = row.get("command_id", "")
        if cid in ids:
            errors.append("%s：command_id 重复" % where)
        ids.add(cid)
        key = (row.get("view_scope", ""), row.get("canonical_syntax", "").lower())
        if key in keys:
            errors.append("%s：视图 + 语法重复" % where)
        keys.add(key)

        if status in ("implemented", "partial"):
            hid = (row.get("handler_id") or "").strip()
            if not hid:
                errors.append("%s：%s 缺 handler_id" % (where, status))
            elif hid != "legacy" and hid not in methods:
                errors.append("%s：handler %s 在 app/ 里找不到" % (where, hid))
        if status == "implemented":
            if not (row.get("evidence") or "").strip():
                errors.append("%s：implemented 缺 evidence" % where)
        if status in ("partial", "syntax-only"):
            if not (row.get("evidence") or row.get("known_defects") or "").strip():
                errors.append("%s：%s 缺 evidence / known_defects" % (where, status))
        if status == "unsupported":
            if not (row.get("notes") or "").strip():
                errors.append("%s：unsupported 缺原因说明" % where)
        if status in ("deprecated", "removed"):
            if not (row.get("retirement") or "").strip():
                errors.append("%s：%s 缺 retirement 说明" % (where, status))
        if not ((row.get("reference") or "").strip()
                or (row.get("evidence") or "").strip()):
            errors.append("%s：reference 与 evidence 同时为空" % where)

    # status.spec 的每条状态必须落在台账里
    entries = bld.parse_status_spec(
        open(os.path.join(bld.SPECS, "status.spec"), encoding="utf-8").read()) \
        if os.path.exists(os.path.join(bld.SPECS, "status.spec")) else []
    all_paths = {(r.get("view_scope", ""), bld.keyword_path(r.get("canonical_syntax", "")).lower())
                 for r in rows}
    for e in entries:
        epath = " ".join(w for w in e.path.split() if not bld._SLOT_RE.fullmatch(w)).lower()
        hit = any(
            (not e.view or e.view in scope)
            and (p == epath or p.startswith(epath + " "))
            for scope, p in all_paths)
        if not hit:
            errors.append("status.spec 条目未落在台账：%s" % e.path)

    return errors, stats


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="命令台账门禁")
    ap.add_argument("--csv", default=CSV_PATH)
    args = ap.parse_args(argv)

    errors, stats = check(args.csv)
    print("台账行数：%s / spec 全集：%s" % (stats.get("rows"), stats.get("expected")))
    for fam, n in (stats.get("per_family") or {}).items():
        print("  %-9s %3d 条定义" % (fam, n))
    print("状态分布：%s" % stats.get("by_status"))
    if errors:
        print("\n阻断项 %d 条：" % len(errors))
        for e in errors:
            print("  - " + e)
        return 1
    print("\n门禁通过（0 阻断项）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
