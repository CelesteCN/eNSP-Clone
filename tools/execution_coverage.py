# -*- coding: utf-8 -*-
"""V2 §11.3 执行覆盖率统计（M5 门槛 80%）。

口径：具备有效 handler 且带 cmd 执行证据的命令 / 标记为应实现
（implemented + partial）的命令。分母按台账行统计，未标记为应实现
的 syntax-only / unsupported 行不计入分母。
"""

from __future__ import annotations

import csv
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEDGER = os.path.join(ROOT, "docs", "command_ledger.csv")
THRESHOLD = 80.0


def load(path=LEDGER):
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def coverage(rows):
    target = [r for r in rows if r["status"] in ("implemented", "partial")]
    covered = [r for r in target
               if (r.get("handler_id") or "").strip()
               and "cmd:" in (r.get("evidence") or "")]
    pct = (100.0 * len(covered) / len(target)) if target else 0.0
    return len(target), len(covered), pct


def main() -> int:
    rows = load()
    target, covered, pct = coverage(rows)
    print("台账 %d 行；标记为应实现 %d 行；有效 handler+cmd 证据 %d 行"
          % (len(rows), target, covered))
    print("执行覆盖率：%.1f%%（M5 目标 >= %.1f%%）" % (pct, THRESHOLD))
    return 0 if pct >= THRESHOLD else 1


if __name__ == "__main__":
    sys.exit(main())
