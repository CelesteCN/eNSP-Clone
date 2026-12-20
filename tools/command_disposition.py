# -*- coding: utf-8 -*-
"""M2b §8.3：把命令台账逐族落到六类处置，并检查证据字段。

映射：
  implemented  -> retain-implemented
  partial      -> retain-partial
  syntax-only  -> downgrade-syntax-only
  unsupported   -> downgrade-syntax-only（status 保留 unsupported，注明原因）
  deprecated   -> retire-deprecated
  removed      -> removed-unreachable

merge-dedupe / drop-unreachable 不在这里猜：可达性由 reachability.py
给结论；台账在构建时已把“同视图同语法”的行合并，重复行不会出现。

用法：
    python tools/command_disposition.py
    python tools/command_disposition.py --markdown docs/reports/COMMAND_DISPOSITION.md
"""

from __future__ import annotations

import argparse
import collections
import csv
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEDGER = os.path.join(ROOT, "docs", "command_ledger.csv")

CATEGORY = {
    "implemented": "retain-implemented",
    "partial": "retain-partial",
    "syntax-only": "downgrade-syntax-only",
    "unsupported": "downgrade-syntax-only",
    "deprecated": "retire-deprecated",
    "removed": "removed-unreachable",
}


def load(path=LEDGER):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def issues_of(row) -> list[str]:
    st = row["status"]
    out = []
    if st == "implemented":
        if not row["handler_id"]:
            out.append("implemented 缺 handler")
        if "cmd:" not in row["evidence"]:
            out.append("implemented 缺 test:cmd")
        if row["reference"] in ("", "UNKNOWN"):
            out.append("reference UNKNOWN（compatibility 只能 provisional）")
    elif st == "partial":
        if not row["known_defects"]:
            out.append("partial 缺 known_defects")
        if "cmd:" not in row["evidence"]:
            out.append("partial 缺 test:cmd")
    elif st in ("syntax-only", "unsupported"):
        if not row["notes"]:
            out.append("降级缺 notes")
    elif st in ("deprecated", "removed"):
        if not row["retirement"]:
            out.append("退役缺 retirement")
    return out


def summarize(rows):
    fam = collections.OrderedDict()
    for r in rows:
        key = r["family"] or "?"
        cat = CATEGORY.get(r["status"], "unknown")
        item = fam.setdefault(key, {"total": 0, "cats": collections.Counter(),
                                    "issues": []})
        item["total"] += 1
        item["cats"][cat] += 1
        for msg in issues_of(r):
            item["issues"].append((r["command_id"], msg))
    return fam


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markdown", default="")
    args = ap.parse_args()
    rows = load()
    fam = summarize(rows)
    totals = collections.Counter()
    for item in fam.values():
        totals.update(item["cats"])
    issue_rows = sum(len(v["issues"]) for v in fam.values())
    hard = 0
    for r in rows:
        st = r["status"]
        if st == "implemented" and (not r["handler_id"] or "cmd:" not in r["evidence"]):
            hard += 1
        if st == "partial" and not r["known_defects"]:
            hard += 1

    print(f"台账 {len(rows)} 行，命令族 {len(fam)} 个")
    for cat, n in sorted(totals.items()):
        print(f"  {cat:<24} {n}")
    print(f"证据缺口 {issue_rows} 条（其中阻断 {hard} 条）")

    if args.markdown:
        lines = ["# 命令处置表（M2b）", "",
                 f"台账：`docs/command_ledger.csv`（{len(rows)} 行，{len(fam)} 个命令族）",
                 "工具：`python tools/command_disposition.py`", "",
                 "## 总计", "",
                 "| 处置 | 行数 |", "|---|---:|"]
        for cat, n in sorted(totals.items()):
            lines.append(f"| {cat} | {n} |")
        lines += ["", f"证据缺口 {issue_rows} 条，其中阻断 {hard} 条。", "",
                  "## 逐族", "",
                  "| 族 | 合计 | retain | partial | downgrade | 证据缺口 |",
                  "|---|---:|---:|---:|---:|---:|"]
        for name, item in fam.items():
            c = item["cats"]
            lines.append(f"| `{name}` | {item['total']} | "
                         f"{c['retain-implemented']} | {c['retain-partial']} | "
                         f"{c['downgrade-syntax-only']} | {len(item['issues'])} |")
        if issue_rows:
            lines += ["", "## 证据缺口明细", ""]
            for name, item in fam.items():
                for cid, msg in item["issues"]:
                    lines.append(f"- `{name}` `{cid}`：{msg}")
        lines += ["", "## 说明", "",
                  "- `merge-dedupe`：台账构建时已把同视图同语法的命令合并，"
                  "本轮无重复行；跨视图同名命令不算重复。",
                  "- `drop-unreachable`：见 `docs/reports/COMMAND_REACHABILITY.md`，"
                  "9 个族死视图与死命令均为 0。",
                  "- `retain-partial` 的已知差异统一挂在 DEF-008，逐条 `missing:` "
                  "写在 status.spec，M4/M5 补网络与转发断言。",
                  "- `reference` 全部为 UNKNOWN，retain 类的 compatibility 只能到 provisional；"
                  "补参考版本是 M5 的前置工作。", ""]
        with open(args.markdown, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        print("写入", args.markdown)
    return 1 if hard else 0


if __name__ == "__main__":
    raise SystemExit(main())
