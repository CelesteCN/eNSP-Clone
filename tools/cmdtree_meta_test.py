# -*- coding: utf-8 -*-
"""M7：命令树自动元测试（V2 §11.1 / §14.2 M7）。

逐 Profile 加载 help 树（已合并 common 作用域并应用状态），按 Profile 能力裁剪后
自动遍历全部视图、全部关键字节点，检查四条投影一致性：

* help 投影：父命令后的 ``?`` 候选包含所有可见子关键字，隐藏 unsupported；
* tab 投影：父命令后的 Tab 关键字候选与可见子关键字集合一致；
* 语法投影：规范关键字路径能被 DeviceCLI._walk 解析回同一节点；
* 缩写投影：每个唯一前缀都能在 help/tab 中补出唯一规范词；歧义前缀列出全部。

只读编译产物，不修改命令树、不连接 Docker、不写状态。
用法：
    python tools/cmdtree_meta_test.py [--out result.json]
"""

from __future__ import annotations

import argparse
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
from app.cli_candidates import build_candidates            # noqa: E402
from app.cli_help_tree import HELP_STORE                   # noqa: E402
from app.cli_position import FixedViewProvider, PositionResolver  # noqa: E402
from app.cli_providers import default_registry             # noqa: E402
from vrp_cmdtree.device import VrpDevice                   # noqa: E402
from vrp_cmdtree.model import CommandTree                  # noqa: E402

CORE_PROFILES = (
    "s5700", "ce6800", "ac6605", "airengine_9700",
    "usg6000f", "ar6700", "ne40e",
)


def _load_tree(profile):
    raw = HELP_STORE.load_for_model(profile.model_id)
    if raw is None:
        return None, []
    tree = CommandTree.from_dict(raw.to_dict())
    removed = profiles.registry().apply_capabilities(tree, profile)
    return tree, removed


def _visible_children(node):
    return {c.name for c in node.children.values()
            if getattr(c, "status", "") != "unsupported"}


def check_profile(profile, registry=None):
    """检查一个 Profile 的 help 树，返回统计与失败明细。"""
    registry = registry or default_registry()
    tree, removed = _load_tree(profile)
    result = {
        "profile_id": profile.profile_id,
        "model": profile.model_id,
        "trimmed": removed,
        "views": 0,
        "nodes": 0,
        "keyword_nodes": 0,
        "leaf_nodes": 0,
        "checks": {
            "help": 0, "tab": 0, "syntax": 0, "abbr": 0, "leaf": 0,
        },
        "failures": [],
    }
    if tree is None:
        result["failures"].append({
            "kind": "tree_missing", "profile": profile.profile_id,
            "detail": profile.model_id,
        })
        return result
    dev = VrpDevice(tree, prompt="<META>", sysname="META")
    reg = profiles.registry()
    for vkey, view in tree.views.items():
        result["views"] += 1
        dev.view_key = vkey
        dev.stack = [vkey]
        resolver = PositionResolver(FixedViewProvider(view))

        def fail(kind, **kw):
            if len(result["failures"]) < 200:
                result["failures"].append(
                    {"kind": kind, "profile": profile.profile_id,
                     "view": vkey, **kw})

        def check_children(parent_cmd, parent_node, visible):
            # ? 与 Tab 必须共用同一份可见子关键字集合
            pos = resolver.resolve(parent_cmd + " ", len(parent_cmd) + 1, vkey)
            if pos.kind != "keyword":
                fail("help_projection", command=parent_cmd,
                     detail="position=%s" % pos.kind)
                return
            _, help_rows = build_candidates(pos, None, "help", registry)
            _, tab_rows = build_candidates(pos, None, "tab", registry)
            help_words = {c.word for c in help_rows
                          if c.kind == "keyword" and c.word != "<cr>"}
            tab_words = {c.word for c in tab_rows if c.kind == "keyword"}
            result["checks"]["help"] += 1
            result["checks"]["tab"] += 1
            if not visible <= help_words:
                fail("help_missing", command=parent_cmd,
                     missing=sorted(visible - help_words))
            if help_words & visible != visible:
                pass
            if tab_words != visible:
                fail("tab_mismatch", command=parent_cmd,
                     expected=sorted(visible), got=sorted(tab_words))
            # unsupported 节点不得出现在帮助/Tab
            hidden = {c.name for c in parent_node.children.values()
                      if getattr(c, "status", "") == "unsupported"}
            if hidden & (help_words | tab_words):
                fail("unsupported_leak", command=parent_cmd,
                     leaked=sorted(hidden & (help_words | tab_words)))
            # 缩写：每个比完整词短的前缀都要按同一规则投影
            names = sorted(visible)
            exact_words = {c.name.lower() for c in parent_node.children.values()}
            for name in names:
                low = name.lower()
                if len(low) < 2:
                    continue
                for i in range(1, len(low)):
                    pfx = low[:i]
                    if pfx in exact_words:
                        continue  # 完整词优先精确匹配，不再进入歧义/缩写投影
                    hits = [n for n in names if n.lower().startswith(pfx)]
                    buf = (parent_cmd + " " if parent_cmd else "") + pfx
                    apos = resolver.resolve(buf, len(buf), vkey)
                    result["checks"]["abbr"] += 1
                    if len(hits) == 1:
                        if apos.kind != "keyword":
                            fail("abbr_resolve", command=buf,
                                 detail="%s/%s" % (apos.kind, apos.matches))
                            continue
                        _, hr = build_candidates(apos, None, "help", registry)
                        _, tr = build_candidates(apos, None, "tab", registry)
                        hw = {c.word for c in hr if c.kind == "keyword"}
                        tw = {c.word for c in tr if c.kind == "keyword"}
                        if name not in hw or name not in tw:
                            fail("abbr_candidate", command=buf,
                                 expected=name, help=sorted(hw), tab=sorted(tw))
                    elif len(hits) > 1:
                        if apos.kind != "ambiguous":
                            fail("abbr_ambiguous", command=buf,
                                 expected=sorted(hits), detail=apos.kind)
                        else:
                            _, hr = build_candidates(apos, None, "help", registry)
                            hw = {c.word for c in hr if c.kind == "keyword"}
                            if not set(hits) <= hw:
                                fail("abbr_ambiguous_help", command=buf,
                                     expected=sorted(hits), help=sorted(hw))

        def walk(nodes, path):
            for node in nodes.values():
                result["nodes"] += 1
                tokens = path + [node.name]
                cmd = " ".join(tokens)
                nd, err, _p = dev._walk(tokens)
                result["checks"]["syntax"] += 1
                if err or nd is not node:
                    fail("syntax", command=cmd,
                         error=(err or "")[:120],
                         got=(nd.name if nd is not None else None),
                         expected=node.name)
                if node.children:
                    result["keyword_nodes"] += 1
                    if getattr(node, "status", "") != "unsupported":
                        check_children(cmd, node, _visible_children(node))
                    walk(node.children, tokens)
                else:
                    result["leaf_nodes"] += 1
                    pos = resolver.resolve(cmd + " ", len(cmd) + 1, vkey)
                    result["checks"]["leaf"] += 1
                    if node.slots:
                        if pos.kind != "slot":
                            fail("leaf_slot", command=cmd,
                                 detail="position=%s" % pos.kind)
                    elif pos.kind != "end":
                        fail("leaf_end", command=cmd,
                             detail="position=%s" % pos.kind)
                    # 叶节点 help 至少给出 <cr> 或首个参数位；Tab 不显示 slot 提示
                    _, hr = build_candidates(pos, None, "help", registry)
                    _, tr = build_candidates(pos, None, "tab", registry)
                    if not hr:
                        fail("leaf_help_empty", command=cmd)
                    if any(c.word.startswith("<") for c in tr):
                        fail("tab_slot_leak", command=cmd,
                             tab=[c.word for c in tr])

        # 根视图也要检查 ? / Tab
        result["keyword_nodes"] += 1
        check_children("", None if not hasattr(view, "nodes") else _RootProxy(view),
                       {c.name for c in view.nodes.values()
                        if getattr(c, "status", "") != "unsupported"})
        walk(view.nodes, [])
    total_checks = sum(result["checks"].values())
    result["total_checks"] = total_checks
    result["passed"] = not result["failures"]
    return result


class _RootProxy:
    """给根候选检查提供与 Node 相同的 children/status 接口。"""

    def __init__(self, view):
        self.children = view.nodes
        self.status = ""


def run_meta_tests(profile_ids=CORE_PROFILES):
    reg = profiles.registry()
    results = []
    for pid in profile_ids:
        prof = reg.get(pid)
        if prof is None:
            results.append({
                "profile_id": pid, "model": "", "views": 0, "nodes": 0,
                "checks": {}, "total_checks": 0, "passed": False,
                "failures": [{"kind": "profile_missing", "profile": pid}],
            })
            continue
        results.append(check_profile(prof))
    total = {
        "profiles": len(results),
        "views": sum(r["views"] for r in results),
        "nodes": sum(r["nodes"] for r in results),
        "keyword_nodes": sum(r["keyword_nodes"] for r in results),
        "leaf_nodes": sum(r["leaf_nodes"] for r in results),
        "checks": sum(r["total_checks"] for r in results),
        "failures": sum(len(r["failures"]) for r in results),
        "passed_profiles": sum(1 for r in results if r["passed"]),
        "rate": 0.0,
    }
    if total["checks"]:
        total["rate"] = round(100.0 * (total["checks"] - total["failures"])
                              / total["checks"], 2)
    return {"summary": total, "profiles": results}


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="命令树自动元测试")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    report = run_meta_tests()
    s = report["summary"]
    print("Profile %d/%d 通过；视图 %d；节点 %d（关键字 %d / 叶 %d）"
          % (s["passed_profiles"], s["profiles"], s["views"], s["nodes"],
             s["keyword_nodes"], s["leaf_nodes"]))
    print("Help/Tab/语法/缩写/LF 检查 %d 项；失败 %d 项；一致率 %.2f%%"
          % (s["checks"], s["failures"], s["rate"]))
    for r in report["profiles"]:
        print("  %-14s model=%-14s views=%-2d nodes=%-4d checks=%-5d %s"
              % (r["profile_id"], r["model"], r["views"], r["nodes"],
                 r.get("total_checks", 0), "pass" if r["passed"] else "FAIL"))
        for f in r["failures"][:5]:
            print("    - %s %s" % (f.get("kind"), str(f)[:180]))
    if args.out:
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False,
                                              indent=2), encoding="utf-8")
    return 0 if s["failures"] == 0 and s["profiles"] == len(CORE_PROFILES) else 1


if __name__ == "__main__":
    sys.exit(main())
