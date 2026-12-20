# -*- coding: utf-8 -*-
"""V2 §11.3 状态断言覆盖率统计（M5 起，门槛 80%）。

口径：status.spec 中标记为 class:config、状态为 implemented 或 partial 的
命令声明为分母；其 test:cmd 用例必须实际通过，且用例的 expect 中带有
config 或 runtime 状态断言块，才计入分子。同一 (view, path) 的重复声明
只计一次。台账别名行数另作参考输出，不重复计入分母。
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TREE = os.path.join(ROOT, "clone", "vrp_cmdtree")
TOOLS = os.path.join(TREE, "tools")
for p in (TREE, TOOLS):
    if p not in sys.path:
        sys.path.insert(0, p)

from vrp_cmdtree.status import parse_status_spec  # noqa: E402
import status_audit                              # noqa: E402

THRESHOLD = 80.0
SPEC = Path(TREE) / "specs" / "status.spec"
LEDGER = Path(ROOT) / "docs" / "command_ledger.csv"


def declarations():
    entries = parse_status_spec(SPEC.read_text(encoding="utf-8"))
    seen = set()
    out = []
    for e in entries:
        if e.cls != "config" or e.state not in ("implemented", "partial"):
            continue
        key = (e.view, e.path.lower())
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    return out


def has_state_assertion(case):
    expect = case.get("expect") or {}
    return bool(expect.get("config")) or bool(expect.get("runtime"))


def compute(spec_path=None, cases_path=None, check_pass=True):
    entries = declarations()
    cases = status_audit.load_cases(cases_path)
    by_id = {c["id"]: c for c in cases}
    passed = set()
    if check_pass:
        tmp = Path(tempfile.mkdtemp()) / "status_observed.json"
        code, result, _ = status_audit.run_audit(cases_path, str(tmp),
                                                 gate=False)
        passed = {cid for cid, row in result["cases"].items()
                  if row.get("cmd") == "pass"}
    covered, missing = [], []
    for e in entries:
        case = by_id.get(e.cmd_test)
        ok = bool(case and has_state_assertion(case)
                  and (not check_pass or e.cmd_test in passed))
        (covered if ok else missing).append(e)
    pct = 100.0 * len(covered) / len(entries) if entries else 0.0
    return entries, covered, missing, pct


def ledger_alias_stats(cases_path=None):
    cases = status_audit.load_cases(cases_path)
    by_id = {c["id"]: c for c in cases}
    rows = list(csv.DictReader(LEDGER.open(encoding="utf-8")))
    target = 0
    covered = 0
    for row in rows:
        if row["status"] not in ("implemented", "partial"):
            continue
        if "class=config" not in (row.get("notes") or ""):
            continue
        target += 1
        test = ""
        for part in (row.get("evidence") or "").split(","):
            if part.startswith("cmd:"):
                test = part[4:]
                break
        case = by_id.get(test)
        if case and has_state_assertion(case):
            covered += 1
    return target, covered


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="状态断言覆盖率")
    ap.add_argument("--cases", default="")
    ap.add_argument("--no-check", action="store_true",
                    help="只读用例声明，不实际执行")
    args = ap.parse_args(argv)
    entries, covered, missing, pct = compute(
        cases_path=args.cases or None, check_pass=not args.no_check)
    print("配置命令声明 %d 条；带状态断言并通过 %d 条"
          % (len(entries), len(covered)))
    print("状态断言覆盖率：%.1f%%（M5 目标 >= %.1f%%）"
          % (pct, THRESHOLD))
    if missing:
        print("缺状态断言：" + ", ".join(e.path for e in missing))
    lt, lc = ledger_alias_stats(args.cases or None)
    print("参考：台账 class=config 行 %d 条，其中关联用例含状态断言 %d 条（%.1f%%）"
          % (lt, lc, (100.0 * lc / lt) if lt else 0.0))
    return 0 if pct >= THRESHOLD else 1


if __name__ == "__main__":
    sys.exit(main())
