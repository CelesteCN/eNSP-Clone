# -*- coding: utf-8 -*-
"""治理文档机检：事实账本与缺陷登记表（V2 §12.3 / §13.1）。

只做能机检的部分：
    * 阶段状态只能是规定词表；
    * 已完成阶段必须有确认人和日期，待复核阶段必须有证据；
    * 报告状态必须与事实账本一致；
    * 基线 §12.3 的阶段状态必须与事实账本一致；
    * 基线 §13.1 不复制缺陷明细，以 known_defects.md 为唯一维护点；
    * 缺陷 ID 唯一、状态合法、目标阶段非空。

用法：
    python tools/check_governance_docs.py
"""

from __future__ import annotations

import argparse
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FACTS = os.path.join(ROOT, "docs", "project_facts.md")
DEFECTS = os.path.join(ROOT, "docs", "known_defects.md")
BASELINE = os.path.join(ROOT, "docs", "ARCHITECTURE_BASELINE_V2.md")
REPORTS = {
    "M0": os.path.join(ROOT, "docs", "reports", "M0_REPORT.md"),
    "M1": os.path.join(ROOT, "docs", "reports", "M1_REPORT.md"),
    "M2a": os.path.join(ROOT, "docs", "reports", "M2A_REPORT.md"),
    "M2b": os.path.join(ROOT, "docs", "reports", "M2B_REPORT.md"),
    "M3": os.path.join(ROOT, "docs", "reports", "M3_REPORT.md"),
    "M4": os.path.join(ROOT, "docs", "reports", "M4_REPORT.md"),
    "M5": os.path.join(ROOT, "docs", "reports", "M5_REPORT.md"),
    "M6": os.path.join(ROOT, "docs", "reports", "M6_REPORT.md"),
    "M7": os.path.join(ROOT, "docs", "reports", "M7_REPORT.md"),
    "M8": os.path.join(ROOT, "docs", "reports", "M8_REPORT.md"),
}

PHASE_STATES = {"未开始", "进行中", "待复核", "已完成", "已作废"}
DEFECT_STATES = {"Open", "Deferred", "Closed"}


def _rows(path):
    """抽取 markdown 表格行（去掉分隔行），返回 [[cell, ...], ...]。"""
    rows = []
    in_table = False
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if s.startswith("|"):
                cells = [c.strip() for c in s.strip("|").split("|")]
                if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                    continue
                rows.append(cells)
                in_table = True
            elif in_table:
                in_table = False
    return rows


def _phase_key(name):
    """把「M2a DSL 扩展」这类行名收敛成 M2a；聚合行返回空。"""
    if "至" in name or "–" in name or "-" in name:
        return ""
    m = re.match(r"(M\d+[a-z]?)", name)
    return m.group(1) if m else ""


def _report_status(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    m = re.search(r"状态：\s*\*\*(.+?)\*\*", text)
    return m.group(1).strip() if m else ""


def check(facts=FACTS, defects=DEFECTS):
    errors = []
    if not os.path.exists(facts):
        return ["缺事实账本：%s" % facts]
    if not os.path.exists(defects):
        return ["缺缺陷登记表：%s" % defects]

    # ---- 阶段账本 ----
    phase_rows = [r for r in _rows(facts)
                  if len(r) >= 7 and (r[0].startswith("旧 Phase") or
                                      r[0].startswith("M"))]
    if not phase_rows:
        errors.append("事实账本里没有阶段行")
    facts_state = {}
    for r in phase_rows:
        phase, state = r[0], r[1]
        if state not in PHASE_STATES:
            errors.append("阶段 %s 的状态非法：%r" % (phase, state))
            continue
        key = _phase_key(phase)
        if key:
            facts_state[key] = state
        if key and state == "已完成":
            confirmer = r[5] if len(r) > 5 else ""
            date = r[6] if len(r) > 6 else ""
            if not confirmer or "待" in confirmer:
                errors.append("阶段 %s 已完成但缺确认人" % phase)
            if not date or date == "—":
                errors.append("阶段 %s 已完成但缺确认日期" % phase)
        if key and state == "待复核":
            if len(r) < 5 or not r[4] or r[4] == "—":
                errors.append("阶段 %s 待复核但缺证据" % phase)

    # ---- 报告状态与事实账本一致 ----
    for key, path in REPORTS.items():
        if not os.path.exists(path):
            errors.append("缺 %s 报告：%s" % (key, path))
            continue
        if key not in facts_state:
            errors.append("事实账本缺 %s 行" % key)
            continue
        got = _report_status(path)
        if got != facts_state[key]:
            errors.append("%s 报告状态为 %r，事实账本为 %r"
                          % (key, got, facts_state[key]))

    # ---- 基线 §12.3 与事实账本一致 ----
    if not os.path.exists(BASELINE):
        errors.append("缺基线：%s" % BASELINE)
    else:
        base_state = {}
        for r in _rows(BASELINE):
            if len(r) < 2:
                continue
            key = _phase_key(r[0])
            if key and r[1] in PHASE_STATES:
                base_state[key] = r[1]
        for key, state in facts_state.items():
            if key not in base_state:
                errors.append("基线 §12.3 缺 %s 行" % key)
            elif base_state[key] != state:
                errors.append("基线 §12.3 的 %s 为 %r，事实账本为 %r"
                              % (key, base_state[key], state))
        with open(BASELINE, encoding="utf-8") as fh:
            base_text = fh.read()
        if "docs/known_defects.md" not in base_text:
            errors.append("基线 §13.1 未指向 known_defects.md")
        if re.search(r"^\|\s*DEF-\d{3}\s*\|", base_text, re.M):
            errors.append("基线 §13.1 复制了缺陷明细，应只保留登记表指针")

    # ---- 缺陷登记 ----
    ids = []
    for r in _rows(defects):
        if not r or not re.fullmatch(r"DEF-\d{3}", r[0]):
            continue
        ids.append(r[0])
        if len(r) < 8:
            errors.append("%s 列数不足（需要 8 列）" % r[0])
            continue
        state = r[6].strip("*` ")
        if state not in DEFECT_STATES:
            errors.append("%s 状态非法：%r" % (r[0], r[6]))
        if not r[5] or r[5] == "—":
            errors.append("%s 缺目标阶段" % r[0])
    if len(ids) != len(set(ids)):
        errors.append("缺陷 ID 重复：%s" % ids)

    # ---- 报告 ----
    for name, path in REPORTS.items():
        if not os.path.exists(path):
            errors.append("缺 %s 报告：%s" % (name, path))
            continue
    return errors


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="治理文档机检")
    ap.add_argument("--facts", default=FACTS)
    ap.add_argument("--defects", default=DEFECTS)
    args = ap.parse_args(argv)
    errors = check(args.facts, args.defects)
    if errors:
        print("阻断项 %d 条：" % len(errors))
        for e in errors:
            print("  - " + e)
        return 1
    print("治理文档门禁通过（阶段状态、缺陷登记、报告齐备）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
