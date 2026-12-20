# -*- coding: utf-8 -*-
"""M2b §11.3：结构语法覆盖率。

口径（明确写进报告，避免和真机语法一致率混淆）：
  分母 = 台账行 × 该行声明的 Profile 数；
  分子 = 能在对应 Profile 的 help 树里解析到同名路径、
         且路径上的参数类型都在 ALLOWED_TYPES 里的次数。

参考版本尚未采集，所以这是“结构下限”，不是 C0/C1 的参考语法一致率。
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLONE = os.path.join(ROOT, "clone")
TREE = os.path.join(CLONE, "vrp_cmdtree")
for p in (CLONE, TREE):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.cli_help_tree import HELP_STORE          # noqa: E402
from app.cmdtree_svc import TreeView              # noqa: E402
from vrp_cmdtree.params import is_known           # noqa: E402

LEDGER = os.path.join(ROOT, "docs", "command_ledger.csv")
MODEL = {
    "ALL": "S5700", "common": "S5700",
    "s": "S5700", "ce": "CE6800", "usg": "USG6000F-E",
    "ac": "AC6605", "ap": "AirEngine 9700",
    "ar": "AR6700", "ne": "NE40E", "terminal": "PC-Client",
}
_SLOT = re.compile(r"<[^<>]+>(?:\.\.\.)?(?:@[A-Za-z_][\w:+-]*)?")


def _slot_type(token: str) -> str:
    m = re.search(r"@([A-Za-z_][\w:+-]*)", token)
    if not m:
        return "text"
    t = m.group(1)
    return t[:-1] if t.endswith("+") else t


def split_row(syntax: str):
    """canonical -> (关键字 token 列表, 参数类型列表)。

    参数位可能带空格（``<lacp|manual load-balance>``），所以先整体抽出，
    再从剩下的文本里取关键字。
    """
    slots = _SLOT.findall(syntax)
    rest = _SLOT.sub(" ", syntax)
    if "->" in rest.split():
        rest = rest.split("->")[0]
    words = [w for w in rest.split() if w not in ("[", "]", "{", "}", "|")]
    # <a|b> 这类枚举在树里编译成子关键字，不是 Slot；不算“参数位”。
    return words, [_slot_type(t) for t in slots if "|" not in t]


def resolve(tree, view: str, words):
    """返回 (末节点, 路径上所有参数位类型, 错误)。"""
    tree.sync(view)
    dev = tree.cli.device
    key, v = dev.resolve_view(view)
    if v is None:
        return None, [], f"视图 {view} 不存在"
    node = None
    slots = []
    for i, w in enumerate(words):
        cand = v.nodes if node is None else node.children
        nxt = cand.get(w.lower())
        if nxt is None:
            return None, slots, "路径缺: " + " ".join(words[:i + 1])
        node = nxt
        slots.extend(x.type for x in node.slots)
    return node, slots, ""


def measure():
    """返回 (covered, total, failures)；failures 为 (row, profile, reason)。"""
    with open(LEDGER, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    cache = {}
    total = ok = 0
    bad = []
    for r in rows:
        words, types = split_row(r["canonical_syntax"])
        for prof in (r["profile_ids"] or "ALL").split(";"):
            prof = prof.strip()
            model = MODEL.get(prof)
            total += 1
            if not model:
                bad.append((r, prof, "未知 Profile"))
                continue
            tree = cache.get(model)
            if tree is None:
                tree = cache[model] = TreeView(model, "D1", store=HELP_STORE)
            view = (r["view_scope"] or "user").split(",")[0]
            if view == "all":
                view = "system"
            node, slots, why = (resolve(tree, view, words)
                                if (tree and tree.ok) else (None, [], "没有树"))
            if node is None:
                bad.append((r, prof, why))
                continue
            unknown = [t for t in types if not is_known(t)]
            if unknown:
                bad.append((r, prof, "未知类型: " + ",".join(unknown)))
                continue
            # 只查“参数位整体丢失”；父子命令共享参数位的情况不算错，
            # 严格的逐位对齐留给 Golden Session 的参考语法比对。
            if types and not slots:
                bad.append((r, prof, "参数位丢失"))
                continue
            ok += 1
    return ok, total, bad


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markdown", default="")
    args = ap.parse_args()
    ok, total, bad = measure()
    pct = (ok / total * 100) if total else 0.0
    print(f"结构语法覆盖率 {ok}/{total} = {pct:.2f}%（目标 ≥ 95%）")
    for r, prof, why in bad[:20]:
        print(f"  {r['command_id']} {prof} {r['canonical_syntax']} :: {why}")
    if len(bad) > 20:
        print(f"  ... 其余 {len(bad) - 20} 条")

    if args.markdown:
        lines = ["# 结构语法覆盖率（M2b）", "",
                 "工具：`python tools/syntax_coverage.py`", "",
                 "## 口径", "",
                 "- 分母：台账行 × 该行声明的 Profile 数；",
                 "- 分子：能在对应 Profile 的 help 树里解析到同名路径，",
                 "  且参数类型都在 `ALLOWED_TYPES` 里；",
                 "- 参考版本尚未采集，本指标是结构下限，不等于真机语法一致率。", "",
                 "## 结果", "",
                 f"- 覆盖：**{ok}/{total} = {pct:.2f}%**（M2b 目标 ≥ 95%）",
                 f"- 未覆盖：{len(bad)} 条", ""]
        if bad:
            lines += ["| 命令 | Profile | 语法 | 原因 |", "|---|---|---|---|"]
            for r, prof, why in bad:
                lines.append(f"| `{r['command_id']}` | {prof} | "
                             f"`{r['canonical_syntax']}` | {why} |")
            lines.append("")
        with open(args.markdown, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        print("写入", args.markdown)
    return 0 if pct >= 95.0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
