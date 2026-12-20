# -*- coding: utf-8 -*-
"""M5 handler 签名 / undo 声明 / 台账 handler_id 门禁（§6.6、§11.5）。

检查：
  1. ops_switch / ops_ac 的 _TABLE handler 都是
     handler(ctx: ExecutionContext, args: TypedArgs) -> ExecutionResult；
  2. 每个结构化 handler 都在 UNDO_POLICY 里有声明（inverse/dedicated/none）；
  3. 模块里不存在未挂到 _TABLE 的孤儿 op_* handler；
  4. 台账里 handler_id 为 op_* 的行必须能解析到结构化 handler。
"""

from __future__ import annotations

import csv
import inspect
import os
import sys
from typing import get_type_hints

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TREE = os.path.join(ROOT, "clone", "vrp_cmdtree")
CLONE = os.path.join(ROOT, "clone")
for p in (TREE, CLONE):
    if p not in sys.path:
        sys.path.insert(0, p)

from app import ops_ac, ops_switch  # noqa: E402
from app.execution import (ExecutionContext, ExecutionResult,  # noqa: E402
                           TypedArgs)

LEDGER = os.path.join(ROOT, "docs", "command_ledger.csv")
UNDO_KINDS = {"inverse", "dedicated", "none"}


def check():
    errors = []
    known_ids = set()
    modules = (ops_switch, ops_ac)
    for mod in modules:
        name = mod.__name__
        table = getattr(mod, "_TABLE", {})
        undo = getattr(mod, "UNDO_POLICY", {})
        table_ids = set()
        for path, fn in table.items():
            hid = getattr(fn, "__name__", "")
            table_ids.add(hid)
            known_ids.add(hid)
            sig = inspect.signature(fn)
            hints = get_type_hints(fn)
            params = list(sig.parameters.values())
            if [p.name for p in params] != ["ctx", "args"]:
                errors.append(f"{name}:{path} {hid} 参数名不是 (ctx, args)")
            if hints.get("ctx") is not ExecutionContext:
                errors.append(f"{name}:{path} {hid} ctx 注解不是 ExecutionContext")
            argt = hints.get("args")
            if not (isinstance(argt, type) and issubclass(argt, TypedArgs)):
                errors.append(f"{name}:{path} {hid} args 不是 TypedArgs 子类")
            if hints.get("return") is not ExecutionResult:
                errors.append(f"{name}:{path} {hid} 返回注解不是 ExecutionResult")
            policy = undo.get(hid)
            if policy not in UNDO_KINDS:
                errors.append(f"{name}:{hid} 缺少合法 undo 声明（{policy!r}）")
        funcs = {k for k, v in vars(mod).items()
                 if k.startswith("op_") and callable(v)
                 and getattr(v, "__module__", "") == name}
        for fn_name in sorted(funcs - table_ids):
            errors.append(f"{name}:{fn_name} 是孤儿 handler，未挂到 _TABLE")
    with open(LEDGER, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    structured_rows = 0
    for row in rows:
        hid = (row.get("handler_id") or "").strip()
        if hid.startswith("op_"):
            structured_rows += 1
            if hid not in known_ids:
                errors.append(
                    f"台账行 {row.get('canonical_syntax')} 的 handler {hid} 未注册")
    stats = {"handlers": len(known_ids), "structured_rows": structured_rows}
    return errors, stats


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    errors, stats = check()
    print("结构化 handler %d 个；台账结构化行 %d 条"
          % (stats["handlers"], stats["structured_rows"]))
    if errors:
        print("阻断项 %d 条：" % len(errors))
        for e in errors:
            print("  - " + e)
        return 1
    print("handler 契约门禁通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
