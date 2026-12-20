# -*- coding: utf-8 -*-
"""M0：从 specs/ 生成命令台账 docs/command_ledger.csv（V2 §8.2）。

命令全集的定义（可复现）：
    specs/*.spec 里每一条命令定义行 = 一条命令；
    不同设备族中「视图 + 规范语法」完全相同的行合并为一行，用 profile_ids 标注适用族。
    status.spec 不是命令定义，不进入全集（它是实现状态声明）。

字段与 V2 §8.2 一致。M0 只做骨架：
    * status 以 status.spec 为准，未声明的默认 syntax-only；
    * compatibility 一律 UNKNOWN（版本登记未补齐，§2.5）；
    * handler_id 有 cmd_xxx 方法的写方法名，其余走旧分发器的写 legacy；
    * notes 写明判定依据，M4 再做逐条 handler 判定。

用法：
    python tools/build_command_ledger.py            # 写 docs/command_ledger.csv
    python tools/build_command_ledger.py --check    # 只对账，不写文件
"""

from __future__ import annotations

import argparse
import ast
import csv
import hashlib
import os
import re
import sys
from collections import OrderedDict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TREE = os.path.join(ROOT, "clone", "vrp_cmdtree")
SPECS = os.path.join(TREE, "specs")
APP = os.path.join(ROOT, "clone", "app")
CLONE = os.path.join(ROOT, "clone")
if TREE not in sys.path:
    sys.path.insert(0, TREE)
if CLONE not in sys.path:
    sys.path.insert(0, CLONE)

from vrp_cmdtree.spec import split_comment, view_name          # noqa: E402
from vrp_cmdtree.status import parse_status_spec               # noqa: E402

FAMILIES = ["base", "common", "ar", "ne", "s", "ce", "usg", "ac", "ap",
            "terminal"]
FIELDS = ["command_id", "canonical_syntax", "platform", "family",
          "profile_ids", "view_scope", "param_types", "handler_id", "status",
          "compatibility", "reference", "evidence", "known_defects",
          "retirement", "notes"]

_SLOT_RE = re.compile(r"<[^<>]+>(?:\.\.\.)?(?:@[A-Za-z_][\w:+-]*)?")

# 只存在于 SoftCLI（AP/USG）的方法；Switch/Ac 上由 legacy 分发器兜底。
SOFT_ONLY_METHODS = {"cmd_display_version", "cmd_display_interface_brief"}


def structured_handlers():
    """M5：结构化 handler 的 (view_scope, 关键字路径) -> handler_id。"""
    mapping = {}
    try:
        from app import ops_ac, ops_switch
        for mod in (ops_switch, ops_ac):
            mapping.update(getattr(mod, "LEDGER_HANDLERS", {}) or {})
    except Exception:
        pass
    return mapping


def handler_methods():
    """扫描 app/*.py，收集所有 cmd_xxx / op_xxx 方法名。"""
    names = set()
    for fn in os.listdir(APP):
        if not fn.endswith(".py"):
            continue
        try:
            tree = ast.parse(open(os.path.join(APP, fn), encoding="utf-8").read())
        except Exception:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name.startswith(("cmd_", "op_")):
                    names.add(node.name)
    return names


def canonical(line: str) -> str:
    return " ".join(line.split())


def keyword_path(syntax: str) -> str:
    return " ".join(t for t in syntax.split() if not _SLOT_RE.fullmatch(t))


def collect_rows():
    """返回 (rows, stats)。rows 已按 command_id 排序。"""
    rows = OrderedDict()
    per_family_lines = {}
    for fam in FAMILIES:
        path = os.path.join(SPECS, fam + ".spec")
        if not os.path.exists(path):
            continue
        view = "user"
        count = 0
        common_views = ""
        for lineno, raw in enumerate(open(path, encoding="utf-8"), 1):
            s = raw.strip()
            if not s or s.startswith("#"):
                continue
            body, _help = split_comment(s)
            if not body:
                continue
            v = view_name(body)
            if v is not None:
                if v.startswith("common"):
                    m = re.search(r"view=([^\s]+)", v)
                    common_views = m.group(1) if m else "all"
                    view = "common"
                else:
                    view = v
                    common_views = ""
                continue
            if "->" in body:
                body = body.rsplit("->", 1)[0].strip()
            if not body:
                continue
            count += 1
            syntax = canonical(body)
            scope = common_views if view == "common" else view
            key = (scope, syntax.lower())
            row = rows.get(key)
            if row is None:
                types = [_slot_type(t) for t in syntax.split() if _SLOT_RE.fullmatch(t)]
                row = {
                    "command_id": "c-" + hashlib.sha1(
                        ("%s|%s" % (scope, syntax.lower())).encode()).hexdigest()[:10],
                    "canonical_syntax": syntax,
                    "platform": "spec",
                    "family": (keyword_path(syntax).split() or ["<empty>"])[0].lower(),
                    "profile_ids": set(),
                    "view_scope": scope,
                    "param_types": " ".join(types),
                    "handler_id": "",
                    "status": "syntax-only",
                    "compatibility": "UNKNOWN",
                    "reference": "UNKNOWN",
                    "evidence": "spec:%s.spec:%d" % (fam, lineno),
                    "known_defects": "",
                    "retirement": "",
                    "notes": "",
                }
                rows[key] = row
            if not row["param_types"]:
                row["param_types"] = " ".join(
                    _slot_type(t) for t in syntax.split() if _SLOT_RE.fullmatch(t))
            row["profile_ids"].add("ALL" if fam == "base" else fam)
        per_family_lines[fam] = count
    return rows, per_family_lines


def _slot_type(token: str) -> str:
    """<x>@type / <x>...@type -> type；无类型写 text。"""
    m = re.search(r"@([A-Za-z_][\w:+-]*)", token)
    if not m:
        return "text"
    t = m.group(1)
    return t[:-1] if t.endswith("+") else t


def apply_status(rows, entries, methods):
    """把 status.spec 的状态写进台账；返回未命中的状态条目。"""
    unmatched = []
    structured = structured_handlers()
    prepared = []
    for e in entries:
        words = [w for w in e.path.split() if not _SLOT_RE.fullmatch(w)]
        prepared.append((e, " ".join(words).lower()))

    for row in rows.values():
        path = keyword_path(row["canonical_syntax"]).lower()
        best = None
        for e, epath in prepared:
            if not epath:
                continue
            if path == epath or path.startswith(epath + " "):
                if e.view and e.view not in row["view_scope"]:
                    continue
                if best is None or len(epath) > len(best[1]):
                    best = (e, epath)
        if best is None:
            row["notes"] = "M0 骨架：未声明状态，默认 syntax-only；M4 按 §8.4 判定"
            continue
        e = best[0]
        row["status"] = e.state
        prov = row["evidence"] if row["evidence"].startswith("spec:") else ""
        row["evidence"] = ",".join(x for x in (
            prov,
            "cmd:" + e.cmd_test if e.cmd_test else "",
            "net:" + e.net_test if e.net_test else "") if x)
        if e.defect:
            row["known_defects"] = e.defect
        if e.cls:
            row["notes"] = "class=%s；%s" % (
                e.cls, ("missing=" + e.missing) if e.missing else "证据见 evidence")
        elif e.reason:
            row["notes"] = "reason=" + e.reason
        else:
            row["notes"] = "状态来自 status.spec"

        if e.state in ("implemented", "partial"):
            # M8：按命令路径逐级向上找 cmd_* 方法，并把连字符规范成下划线
            # （display current-configuration -> cmd_display_current_configuration）。
            words = [w for w in re.split(r"[-_\s]+", e.path.lower()) if w]
            method = ""
            for n in range(len(words), 0, -1):
                cand = "cmd_" + "_".join(words[:n])
                if cand in SOFT_ONLY_METHODS:
                    profs = row["profile_ids"]
                    if "ALL" in profs or not profs <= {"ap", "usg"}:
                        continue
                if cand in methods:
                    method = cand
                    break
            row["handler_id"] = method
            path = keyword_path(row["canonical_syntax"]).lower()
            scopes = [x.strip() for x in row["view_scope"].split(",")]
            hit = None
            # 结构化 handler 也按最长前缀匹配（ip address dhcp-alloc -> ip address）
            parts = path.split()
            for scope in scopes:
                for n in range(len(parts), 0, -1):
                    hit = structured.get((scope, " ".join(parts[:n])))
                    if hit:
                        break
                if hit:
                    break
            if hit:
                row["handler_id"] = hit
            elif not row["handler_id"]:
                row["handler_id"] = "legacy"
                row["notes"] += "；行为由旧视图分发器提供"

    for row in rows.values():
        if row["status"] in ("implemented", "partial") and not row["handler_id"]:
            row["handler_id"] = "legacy"
        if row["status"] not in ("implemented", "partial"):
            row["handler_id"] = ""
        if row["status"] != "syntax-only" and not row["evidence"]:
            row["known_defects"] = ""
    # 状态条目里没有任何 spec 命令对得上的，单独报出来
    all_paths = [keyword_path(r["canonical_syntax"]).lower() for r in rows.values()]
    for e, epath in prepared:
        if not any(p == epath or p.startswith(epath + " ") for p in all_paths):
            unmatched.append(e.path)
    return unmatched


def write_csv(rows, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for row in sorted(rows.values(), key=lambda r: r["command_id"]):
            out = dict(row)
            out["profile_ids"] = ";".join(sorted(r for r in row["profile_ids"] if r != "ALL")) \
                if "ALL" not in row["profile_ids"] else "ALL"
            w.writerow({k: out.get(k, "") for k in FIELDS})


def build(write=True):
    rows, per_family = collect_rows()
    entries = []
    sp = os.path.join(SPECS, "status.spec")
    if os.path.exists(sp):
        entries = parse_status_spec(open(sp, encoding="utf-8").read())
    unmatched = apply_status(rows, entries, handler_methods())
    out = os.path.join(ROOT, "docs", "command_ledger.csv")
    if write:
        write_csv(rows, out)
    return rows, per_family, unmatched, out


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="生成 / 对账命令台账")
    ap.add_argument("--check", action="store_true", help="只对账，不写文件")
    args = ap.parse_args(argv)

    rows, per_family, unmatched, out = build(write=not args.check)
    print("命令全集：%d 行" % len(rows))
    for fam, n in per_family.items():
        print("  %-9s %3d 条定义" % (fam, n))
    if unmatched:
        print("status.spec 中未匹配到 spec 命令的条目：%s" % ", ".join(unmatched))
    if not args.check:
        print("已写入：%s" % out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
