# -*- coding: utf-8 -*-
"""M7：Profile × View × Command 覆盖矩阵（V2 §11.3）。

输出每个 Profile 的：
  * 可达视图数与全部命令路径（裁剪后的 help 树，即用户能看到/帮助投影的树）；
  * 节点状态分布、参数位数量、可执行 handler 数量；
  * 台账中适用该 Profile 的命令数与状态分布。

--write 会把完整矩阵写入 docs/reports/PROFILE_VIEW_COMMAND_MATRIX.{md,json}。
矩阵仅统计声明数据与编译产物，不执行命令、不连接 Docker。

用法：
    python tools/profile_matrix.py           # 机检并打印摘要
    python tools/profile_matrix.py --write   # 同时落盘报告
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLONE = os.path.join(ROOT, "clone")
TREE = os.path.join(CLONE, "vrp_cmdtree")
for p in (CLONE, TREE):
    if p not in sys.path:
        sys.path.insert(0, p)

from app import profiles                                  # noqa: E402
from app.cli_help_tree import HELP_STORE                   # noqa: E402
from vrp_cmdtree.model import CommandTree                  # noqa: E402

LEDGER = os.path.join(ROOT, "docs", "command_ledger.csv")
REPORT_MD = os.path.join(ROOT, "docs", "reports", "PROFILE_VIEW_COMMAND_MATRIX.md")
REPORT_JSON = os.path.join(ROOT, "docs", "reports", "PROFILE_VIEW_COMMAND_MATRIX.json")
STATES = ("implemented", "partial", "syntax-only", "unsupported")

# Profile 的设备族 -> 台账 profile_ids 标签
FAMILY_TAGS = {
    "s": {"s"}, "ce": {"ce"}, "ac": {"ac"}, "ap": {"ap"},
    "usg": {"usg"}, "ar": {"ar"}, "ne": {"ne"}, "terminal": {"terminal"},
}


def _ledger_rows():
    with open(LEDGER, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _applicable(row, tags):
    raw = (row.get("profile_ids") or "").strip()
    if not raw:
        return False
    vals = {x.strip().lower() for x in raw.replace(",", ";").split(";") if x.strip()}
    return "all" in vals or bool(vals & tags)


def build_matrix(profile_list=None):
    reg = profiles.registry()
    ps = profile_list or reg.all()
    ledger = _ledger_rows()
    out = {
        "schema": 1,
        "profiles": [],
        "summary": {"profiles": len(ps), "views": 0, "commands": 0,
                    "matrix_rows": 0},
    }
    for p in ps:
        raw = HELP_STORE.load_for_model(p.model_id) if p.model_id else None
        entry = {
            "profile_id": p.profile_id,
            "model_id": p.model_id,
            "family": p.family,
            "runtime_adapter": p.runtime_adapter,
            "capabilities": dict(p.capabilities),
            "has_cli": raw is not None,
            "views": 0,
            "commands": 0,
            "slots": 0,
            "handlers": 0,
            "states": {s: 0 for s in STATES},
            "ledger": {"total": 0, "states": {s: 0 for s in STATES}},
            "rows": [],
        }
        if raw is not None:
            tree = CommandTree.from_dict(raw.to_dict())
            trimmed = reg.apply_capabilities(tree, p)
            entry["trimmed"] = trimmed
            for vkey in sorted(tree.views):
                view = tree.views[vkey]
                entry["views"] += 1

                def walk(nodes, path):
                    for node in nodes.values():
                        cmd_path = path + [node.name]
                        status = getattr(node, "status", "") or "syntax-only"
                        if status not in STATES:
                            status = "syntax-only"
                        entry["commands"] += 1
                        entry["slots"] += len(getattr(node, "slots", []) or [])
                        if getattr(node, "handler", ""):
                            entry["handlers"] += 1
                        entry["states"][status] += 1
                        entry["rows"].append({
                            "view": vkey,
                            "path": " ".join(cmd_path),
                            "status": status,
                            "handler": getattr(node, "handler", ""),
                            "slots": len(getattr(node, "slots", []) or []),
                        })
                        walk(node.children, cmd_path)

                walk(view.nodes, [])
        tags = FAMILY_TAGS.get(p.family, set())
        for row in ledger:
            if _applicable(row, tags):
                entry["ledger"]["total"] += 1
                st = (row.get("status") or "").strip()
                if st in entry["ledger"]["states"]:
                    entry["ledger"]["states"][st] += 1
        out["profiles"].append(entry)
        out["summary"]["views"] += entry["views"]
        out["summary"]["commands"] += entry["commands"]
        out["summary"]["matrix_rows"] += len(entry["rows"])
    return out


def render_md(matrix):
    lines = [
        "# Profile × View × Command 矩阵（M7）",
        "",
        "由 `python tools/profile_matrix.py --write` 生成；统计裁剪后的 help 树"
        "（与用户 `?`/Tab 投影同源）和命令台账。",
        "",
        "| Profile | 型号 | 运行时 | 视图 | 命令路径 | 参数位 | handler | implemented | partial | syntax-only | unsupported | 台账适用 |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for e in matrix["profiles"]:
        st = e["states"]
        lines.append(
            "| %s | %s | %s | %d | %d | %d | %d | %d | %d | %d | %d | %d |"
            % (e["profile_id"], e["model_id"], e["runtime_adapter"],
               e["views"], e["commands"], e["slots"], e["handlers"],
               st["implemented"], st["partial"], st["syntax-only"],
               st["unsupported"], e["ledger"]["total"]))
    s = matrix["summary"]
    lines += [
        "",
        "合计：%d 个 Profile，%d 个视图，%d 条命令路径（%d 条矩阵行）。"
        % (s["profiles"], s["views"], s["commands"], s["matrix_rows"]),
        "",
        "口径：",
        "- `has_cli=false`（Cloud 虚拟网段）计入 Profile 总数但不产生视图/命令行；",
        "- 状态来自 `cmdtree_help/status.json` 应用后的节点状态，未声明默认 syntax-only；",
        "- 台账适用列按 `profile_ids` 含 `ALL` 或对应设备族标签统计。",
        "",
    ]
    return "\n".join(lines)


def write_report(matrix):
    Path(REPORT_MD).write_text(render_md(matrix), encoding="utf-8")
    Path(REPORT_JSON).write_text(json.dumps(matrix, ensure_ascii=False, indent=2),
                                 encoding="utf-8")


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Profile×View×Command 矩阵")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--check", action="store_true",
                    help="门禁模式（默认打印并返回 0；保留兼容）")
    args = ap.parse_args(argv)
    m = build_matrix()
    errors = []
    reg = profiles.registry()
    for e in m["profiles"]:
        if e["profile_id"] == "cloud":
            continue
        if e["has_cli"] and (e["views"] == 0 or e["commands"] == 0):
            errors.append("%s 没有视图或命令路径" % e["profile_id"])
        if e["commands"] != len(e["rows"]):
            errors.append("%s 命令计数与矩阵行不一致" % e["profile_id"])
    if len(m["profiles"]) != len(reg.all()):
        errors.append("矩阵 Profile 数与注册表不一致")
    for e in m["profiles"]:
        print("%-14s %-14s views=%-2d commands=%-4d implemented=%-2d partial=%-2d ledger=%d"
              % (e["profile_id"], e["model_id"], e["views"], e["commands"],
                 e["states"]["implemented"], e["states"]["partial"],
                 e["ledger"]["total"]))
    print("矩阵：%d Profile / %d 视图 / %d 命令路径 / %d 矩阵行" % (
        m["summary"]["profiles"], m["summary"]["views"],
        m["summary"]["commands"], m["summary"]["matrix_rows"]))
    if args.write:
        write_report(m)
        print("已写入 docs/reports/PROFILE_VIEW_COMMAND_MATRIX.{md,json}")
    if errors:
        print("阻断项 %d 条：" % len(errors))
        for e in errors:
            print("  - " + e)
        return 1
    print("Profile×View×Command 矩阵门禁通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
