# -*- coding: utf-8 -*-
"""`[common ...]` 作用域解析与合并（Phase 2，只用于 help profile）。

设计约束
--------
* 只合并到帮助树，不进入执行树；
* 同一个路径参数签名不一致时不合并，记录 ``common_conflict``；
* 两个 common 块对同一路径给出不同签名时记录 ``common_source_conflict``；
* 本地定义优先，common 只补缺失部分。
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .model import CommandTree, Node, View
from .spec import parse_spec

_HEADER_RE = re.compile(r"^\[common(?:\s+(.*))?\]$", re.I)
_ATTR_RE = re.compile(r"([A-Za-z_][\w-]*)\s*=\s*([^\s]+)")
_ALIASES = {
    "switch": {"s", "ce"},
    "router": {"ar", "ne"},
    "wlan": {"ac", "ap"},
    "firewall": {"usg"},
    "ap": {"ap"},
    "pc": {"terminal"},
    "sta": {"terminal"},
}


class ScopeError(ValueError):
    pass


@dataclass
class CommonBlock:
    family: Tuple[str, ...] = ()
    models: Tuple[str, ...] = ()
    views: Tuple[str, ...] = ()
    level: str = ""
    body: str = ""
    header: str = ""
    line: int = 0

    def to_dict(self) -> dict:
        return {"family": list(self.family), "models": list(self.models),
                "views": list(self.views), "level": self.level,
                "body": self.body, "header": self.header, "line": self.line}

    @staticmethod
    def from_dict(d: dict) -> "CommonBlock":
        return CommonBlock(
            family=tuple(d.get("family") or ()),
            models=tuple(d.get("models") or ()),
            views=tuple(d.get("views") or ()),
            level=str(d.get("level") or ""),
            body=str(d.get("body") or ""),
            header=str(d.get("header") or ""),
            line=int(d.get("line") or 0),
        )


def _split_values(text: str) -> Tuple[str, ...]:
    return tuple(x.strip() for x in (text or "").split(",") if x.strip())


def parse_common_spec(text: str) -> List[CommonBlock]:
    """解析 ``[common ...]`` 块；块外的内容忽略。"""
    blocks: List[CommonBlock] = []
    cur: Optional[CommonBlock] = None
    body: List[str] = []
    start_line = 0

    def flush():
        if cur is not None:
            cur.body = "\n".join(body)
            blocks.append(cur)

    for lineno, raw in enumerate((text or "").splitlines(), 1):
        line = raw.strip()
        m = _HEADER_RE.match(line)
        if m:
            flush()
            attrs_text = m.group(1) or ""
            attrs = {}
            for key, value in _ATTR_RE.findall(attrs_text):
                key = key.lower()
                if key not in ("family", "model", "models", "view", "views", "level"):
                    raise ScopeError(f"line {lineno}: unknown common attribute {key!r}")
                attrs[key] = value
            # 未写 = 所有；写了空值也按所有处理
            cur = CommonBlock(
                family=_split_values(attrs.get("family", "")),
                models=_split_values(attrs.get("model", attrs.get("models", ""))),
                views=_split_values(attrs.get("view", attrs.get("views", ""))),
                level=attrs.get("level", ""),
                header=line,
                line=lineno,
            )
            body = []
            start_line = lineno + 1
            continue
        if cur is not None:
            # 允许块内空行和注释；不把块外的普通视图声明吞进来
            if line.startswith("[") and line.endswith("]"):
                raise ScopeError(
                    f"line {lineno}: nested view/common header inside common block")
            body.append(raw)
    flush()
    return blocks


def _normalize_view(view: str) -> str:
    return (view or "").strip().lower().replace("iface", "interface")


def _family_ok(block: CommonBlock, family: str) -> bool:
    if not block.family:
        return True
    fam = (family or "").lower()
    for want in block.family:
        w = want.lower()
        if w == fam:
            return True
        if fam in _ALIASES.get(w, set()):
            return True
        if w in _ALIASES and fam in _ALIASES[w]:
            return True
    return False


def matches(block: CommonBlock, model: str, family: str, view: str) -> bool:
    if not _family_ok(block, family):
        return False
    if block.models:
        m = (model or "").lower()
        if not any(fnmatch.fnmatchcase(m, p.lower()) for p in block.models):
            return False
    if block.views:
        v = _normalize_view(view)
        if not any(_normalize_view(x) == v for x in block.views):
            return False
    return True


def _sig(node: Node) -> Tuple[Tuple[str, str, bool], ...]:
    return tuple((s.spec, s.type or "text", bool(s.repeat)) for s in node.slots)


def _clone(node: Node) -> Node:
    return Node.from_dict(node.to_dict())


def _merge_nodes(base: Dict[str, Node], over: Dict[str, Node],
                 path: Tuple[str, ...], conflicts: List[dict]) -> None:
    for key, on in over.items():
        cur_path = path + (key,)
        bn = base.get(key)
        if bn is None:
            base[key] = _clone(on)
            continue
        if _sig(bn) != _sig(on):
            conflicts.append({
                "path": " ".join(cur_path), "kind": "common_conflict",
                "local": [list(x) for x in _sig(bn)],
                "common": [list(x) for x in _sig(on)],
            })
            continue
        # 参数签名一致：递归合并子命令；本地字段优先
        _merge_nodes(bn.children, on.children, cur_path, conflicts)
        if not bn.help and on.help:
            bn.help = on.help
        if not bn.enter and on.enter:
            bn.enter = on.enter
        if not bn.handler and on.handler:
            bn.handler = on.handler
        if not bn.out and on.out:
            bn.out = on.out


def merge_common(tree: CommandTree, blocks: Sequence[CommonBlock],
                 model: str, family: str) -> Tuple[CommandTree, List[dict]]:
    """把匹配的 common 块合并进 tree（原地），返回冲突列表。"""
    conflicts: List[dict] = []
    seen: Dict[Tuple[str, Tuple[str, ...]], Tuple[Tuple[str, str, bool], ...]] = {}

    for block in blocks:
        views = list(block.views) if block.views else list(tree.views)
        for view_key in views:
            # common 里写的是树视图 key；允许 iface -> interface 归一化
            target = tree.views.get(view_key)
            if target is None:
                target = tree.views.get(_normalize_view(view_key))
            if target is None or not matches(block, model, family, view_key):
                continue
            body = block.body.strip()
            if not body:
                continue
            part = parse_spec(f"[{target.key}]\n{body}", model=model,
                              profile="help")
            pv = part.views.get(target.key)
            if pv is None:
                continue
            # 检测两个 common 块对同一路径给出不同签名
            for key, node in pv.nodes.items():
                seen_key = (target.key, (key,))
                sig = _sig(node)
                prev = seen.get(seen_key)
                if prev is not None and prev != sig:
                    conflicts.append({
                        "path": f"{target.key}/{key}",
                        "kind": "common_source_conflict",
                        "first": [list(x) for x in prev],
                        "second": [list(x) for x in sig],
                    })
                    continue
                seen[seen_key] = sig
            _merge_nodes(target.nodes, pv.nodes, (target.key,), conflicts)
    return tree, conflicts


def conflicts_to_dict(conflicts: Sequence[dict]) -> dict:
    out = {"common_conflict": [], "common_source_conflict": []}
    for c in conflicts:
        out.setdefault(c.get("kind", "common_conflict"), []).append(c)
    return out
