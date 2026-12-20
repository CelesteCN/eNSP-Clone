# -*- coding: utf-8 -*-
"""命令族冲突检测（V2 §5.4）。

编译命令树时，基础树（base.spec）与设备族增量（s/ac/...spec）在同一视图
重复声明同一条规范命令路径（关键字 + 参数位形状相同）视为冲突；只有
Profile 中显式声明 override（带 reason / source / test_id）才允许覆盖。
检查在 build_trees.py 编译前执行，也在 CI 门禁中单独执行。
"""

from __future__ import annotations

import os
from typing import Dict, List, Tuple

from .spec import split_comment, view_name


def _normalize(syntax: str) -> str:
    return " ".join((syntax or "").split()).lower()


def collect_commands(spec_dir: str, family: str) -> List[dict]:
    path = os.path.join(spec_dir, family + ".spec")
    if not os.path.exists(path):
        return []
    out = []
    view = "user"
    rel = "specs/%s.spec" % family
    with open(path, encoding="utf-8") as f:
        for lineno, raw in enumerate(f, 1):
            s = raw.strip()
            if not s or s.startswith("#"):
                continue
            body, _help = split_comment(s)
            if not body:
                continue
            v = view_name(body)
            if v is not None:
                view = v
                continue
            if "->" in body:
                body = body.rsplit("->", 1)[0].strip()
            if not body:
                continue
            syntax = " ".join(body.split())
            out.append({
                "view": view,
                "syntax": syntax,
                "normalized": _normalize(syntax),
                "source": "%s:%d" % (rel, lineno),
            })
    return out


def _override_key(view: str, syntax: str) -> Tuple[str, str]:
    return (str(view or "").strip().lower(),
            _normalize(str(syntax or "")))


def find_conflicts(spec_dir: str, families: List[str],
                   overrides_by_family: Dict[str, List[dict]]):
    """返回 (report, errors)。

    report 每项：
      {family, view, syntax, sources: [base_src, family_src], override: dict|None}
    errors 包含未声明 override 的冲突、无效/未命中 override、同族重复定义。
    """
    base = collect_commands(spec_dir, "base")
    base_map = {(c["view"].lower(), c["normalized"]): c for c in base}
    report: List[dict] = []
    errors: List[str] = []

    for fam in families:
        cmds = collect_commands(spec_dir, fam)
        if not cmds:
            continue
        # 同一 spec 内重复声明（相同视图与语法）
        seen = {}
        for c in cmds:
            k = (c["view"].lower(), c["normalized"])
            if k in seen:
                errors.append("family %s 内部重复定义：%s `%s`（%s 与 %s）" % (
                    fam, c["view"], c["syntax"], seen[k]["source"], c["source"]))
            else:
                seen[k] = c

        ovs = overrides_by_family.get(fam) or []
        ov_map: Dict[Tuple[str, str], dict] = {}
        for ov in ovs:
            k = _override_key(ov.get("view", ""), ov.get("syntax", ""))
            if not k[1]:
                errors.append("family %s override 缺 syntax：%r" % (fam, ov))
                continue
            if k in ov_map:
                errors.append("family %s override 重复：%s %s" % (fam, k[0], k[1]))
                continue
            for field in ("reason", "source", "test_id"):
                if not str(ov.get(field, "")).strip():
                    errors.append("family %s override %s %s 缺 %s" % (
                        fam, k[0], k[1], field))
            if "specs/" not in str(ov.get("source", "")):
                errors.append("family %s override %s %s 的 source 未指向 specs/" % (
                    fam, k[0], k[1]))
            ov_map[k] = ov

        used = set()
        for c in cmds:
            k = (c["view"].lower(), c["normalized"])
            base_c = base_map.get(k)
            if base_c is None:
                continue
            ov = ov_map.get(k)
            if ov is not None:
                used.add(k)
            report.append({
                "family": fam,
                "view": c["view"],
                "syntax": c["syntax"],
                "sources": [base_c["source"], c["source"]],
                "override": ov,
            })
            if ov is None:
                errors.append(
                    "命令族冲突：family %s view %s 命令 `%s` 同时由 %s 与 %s 声明，"
                    "未在 Profile.overrides 里声明 override（需 reason/source/test_id）"
                    % (fam, c["view"], c["syntax"],
                       base_c["source"], c["source"]))
        for k in ov_map:
            if k not in used:
                errors.append("family %s 的 override 未命中实际冲突：%s `%s`" % (
                    fam, k[0], k[1]))
    return report, errors
