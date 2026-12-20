# -*- coding: utf-8 -*-
"""M2b §8.5：逐族复核（机器可核部分）。

每个命令族检查：
  * 台账行都能在对应 Profile 的 help 树解析到；
  * implemented 有 handler 与证据；
  * partial 挂了缺陷号并写明 missing；
  * unsupported 写明 reason；
  * 处置类别不出现未知值。

人工签字不在本工具里；输出供负责人抽查。
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CLONE = os.path.join(ROOT, "clone")
TREE = os.path.join(CLONE, "vrp_cmdtree")
for p in (HERE, CLONE, TREE):
    if p not in sys.path:
        sys.path.insert(0, p)

import syntax_coverage as cov                      # noqa: E402
from app.cli_help_tree import HELP_STORE           # noqa: E402
from app.cmdtree_svc import TreeView               # noqa: E402

LEDGER = os.path.join(ROOT, "docs", "command_ledger.csv")
DISPOSITION = {
    "implemented": "retain-implemented",
    "partial": "retain-partial",
    "syntax-only": "downgrade-syntax-only",
    "unsupported": "downgrade-syntax-only",
}


def _rows():
    with open(LEDGER, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def review():
    rows = _rows()
    trees = {}

    def tree_for(prof):
        model = cov.MODEL.get(prof)
        if not model:
            return None
        if model not in trees:
            trees[model] = TreeView(model, "D1", store=HELP_STORE)
        t = trees[model]
        return t if t.ok else None

    def path_ok(r):
        words, _types = cov.split_row(r["canonical_syntax"])
        prof = (r["profile_ids"] or "ALL").split(";")[0].strip()
        tree = tree_for(prof)
        if tree is None:
            return False, f"没有 {prof} 的树"
        view = (r["view_scope"] or "user").split(",")[0]
        if view == "all":
            view = "system"
        node, _slots, why = cov.resolve(tree, view, words)
        return node is not None, why

    fams = {}
    for r in rows:
        fams.setdefault(r["family"], []).append(r)

    out, problems = [], []
    for fam in sorted(fams):
        items = fams[fam]
        counts = {k: 0 for k in DISPOSITION}
        faults = []
        for r in items:
            st = r["status"]
            counts[st] = counts.get(st, 0) + 1
            if st not in DISPOSITION:
                faults.append(f"{r['canonical_syntax']}: 未知状态 {st}")
                continue
            if st == "implemented":
                if not r["handler_id"]:
                    faults.append(f"{r['canonical_syntax']}: 缺 handler_id")
                if not r["evidence"]:
                    faults.append(f"{r['canonical_syntax']}: 缺证据")
            if st == "partial":
                if "DEF-" not in (r["known_defects"] or ""):
                    faults.append(f"{r['canonical_syntax']}: partial 未挂缺陷")
                if "missing=" not in (r["notes"] or ""):
                    faults.append(f"{r['canonical_syntax']}: 未写 missing")
            if st == "unsupported" and "reason=" not in (r["notes"] or ""):
                faults.append(f"{r['canonical_syntax']}: unsupported 未写 reason")
            ok, why = path_ok(r)
            if not ok:
                faults.append(f"{r['canonical_syntax']}: {why}")
        verdict = "通过" if not faults else "需处理"
        if faults:
            problems.append((fam, faults))
        out.append({
            "family": fam,
            "rows": len(items),
            "counts": counts,
            "defects": sorted({d for r in items
                               for d in (r["known_defects"] or "").split(";") if d}),
            "dispositions": sorted({DISPOSITION[r["status"]] for r in items
                                    if r["status"] in DISPOSITION}),
            "sample": items[0]["canonical_syntax"],
            "verdict": verdict,
            "faults": faults,
        })
    return out, problems


def _md(fams, problems):
    lines = ["# 逐族复核（M2b）", "",
             "工具：`python tools/family_review.py --markdown docs/reports/FAMILY_REVIEW.md`", "",
             "口径：机器可核部分（路径解析、证据字段、缺陷挂账、unsupported 理由）。",
             "人工抽查签字由项目负责人完成；本轮按用户 2026-12-13 指示由执行者代核。", "",
             f"- 命令族：**{len(fams)}**",
             f"- 台账行：**{sum(f['rows'] for f in fams)}**",
             f"- 通过：**{len(fams) - len(problems)}**",
             f"- 需处理：**{len(problems)}**", ""]
    if problems:
        lines += ["## 需处理", ""]
        for fam, faults in problems:
            lines += [f"### {fam}", ""] + [f"- {x}" for x in faults] + [""]
    lines += ["## 全表", "",
              "| 族 | 条数 | implemented | partial | syntax-only | unsupported | 缺陷 | 处置 | 结论 |",
              "|---|---:|---:|---:|---:|---:|---|---|---|"]
    for f in fams:
        c = f["counts"]
        lines.append(
            f"| {f['family']} | {f['rows']} | {c.get('implemented', 0)} | "
            f"{c.get('partial', 0)} | {c.get('syntax-only', 0)} | "
            f"{c.get('unsupported', 0)} | {', '.join(f['defects']) or '—'} | "
            f"{', '.join(f['dispositions'])} | {f['verdict']} |")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markdown", default="")
    args = ap.parse_args()
    fams, problems = review()
    print(f"命令族 {len(fams)}，通过 {len(fams) - len(problems)}，需处理 {len(problems)}")
    for fam, faults in problems[:10]:
        print(" ", fam, faults[:3])
    if args.markdown:
        with open(args.markdown, "w", encoding="utf-8") as f:
            f.write(_md(fams, problems))
        print("写入", args.markdown)
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
