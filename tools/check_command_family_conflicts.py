# -*- coding: utf-8 -*-
"""命令族冲突门禁（M6 §5.4，可独立运行，也由 build_trees.py 编译前调用）。"""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CLONE = os.path.join(ROOT, "clone")
TREE = os.path.join(CLONE, "vrp_cmdtree")
for p in (HERE, CLONE, TREE):
    if p not in sys.path:
        sys.path.insert(0, p)

from app import profiles                               # noqa: E402
from vrp_cmdtree.family_conflicts import find_conflicts  # noqa: E402

SPECS = os.path.join(TREE, "specs")
FAMILIES = ["ar", "ne", "s", "ce", "usg", "ac", "ap", "terminal"]


def check():
    reg = profiles.registry()
    overrides = {}
    for p in reg.all():
        if p.family in FAMILIES:
            overrides.setdefault(p.family, []).extend(p.overrides)
    return find_conflicts(SPECS, FAMILIES, overrides)


def main() -> int:
    report, errors = check()
    print("命令族冲突 %d 处，显式 override %d 处" % (
        len(report), sum(1 for x in report if x.get("override"))))
    if errors:
        print("阻断项 %d 条：" % len(errors))
        for e in errors:
            print("  - " + e)
        return 1
    print("命令族冲突门禁通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
