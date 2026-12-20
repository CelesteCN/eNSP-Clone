# -*- coding: utf-8 -*-
"""Phase 3：实现状态与证据（只作用于 help profile）。

四态：implemented / partial / syntax-only / unsupported。

* handler 只是线索，不能自动算 implemented；
* implemented 必须有 test:cmd:；
* config/action 还要 test:net:；
* unsupported 必须有 model/reason 证据；
* 未声明的一律 syntax-only。
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from typing import Dict, List, Sequence, Tuple

STATES = ("implemented", "partial", "syntax-only", "unsupported")
_HEADER_RE = re.compile(r"^\[status(?:\s+(.*))?\]$", re.I)
_LINE_RE = re.compile(r"^(.+?)\s*=\s*([a-z-]+)\s*$")
_META_RE = re.compile(
    r"(?:^|\s)(class|test:cmd|test:net|missing|model|reason|defect):\s*"
    r"(.*?)(?=\s+(?:class|test:cmd|test:net|missing|model|reason|defect):|$)")


class StatusError(ValueError):
    pass


@dataclass
class StatusEntry:
    path: str
    state: str = "syntax-only"
    view: str = ""
    models: Tuple[str, ...] = ()
    cls: str = ""
    cmd_test: str = ""
    net_test: str = ""
    missing: str = ""
    reason: str = ""
    defect: str = ""
    line: int = 0

    def to_dict(self) -> dict:
        return {"path": self.path, "state": self.state, "view": self.view,
                "models": list(self.models), "class": self.cls,
                "cmd_test": self.cmd_test, "net_test": self.net_test,
                "missing": self.missing, "reason": self.reason,
                "defect": self.defect, "line": self.line}

    @staticmethod
    def from_dict(d: dict) -> "StatusEntry":
        return StatusEntry(path=d.get("path", ""), state=d.get("state", "syntax-only"),
                           view=d.get("view", ""),
                           models=tuple(d.get("models") or ()),
                           cls=d.get("class", ""),
                           cmd_test=d.get("cmd_test", ""),
                           net_test=d.get("net_test", ""),
                           missing=d.get("missing", ""),
                           reason=d.get("reason", ""),
                           defect=d.get("defect", ""),
                           line=int(d.get("line") or 0))


def _meta(text: str) -> Dict[str, str]:
    out = {}
    for key, val in _META_RE.findall(text or ""):
        out[key] = val.strip()
    return out


def parse_status_spec(text: str) -> List[StatusEntry]:
    entries: List[StatusEntry] = []
    view = ""
    models: Tuple[str, ...] = ()
    in_status = False
    for lineno, raw in enumerate((text or "").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _HEADER_RE.match(line)
        if m:
            attrs = m.group(1) or ""
            vm = re.search(r"view=([^\s]+)", attrs)
            mm = re.search(r"model=([^\s]+)", attrs)
            view = vm.group(1) if vm else ""
            models = tuple(x for x in (mm.group(1).split(",") if mm else []) if x)
            in_status = True
            continue
        if line.startswith("[") and line.endswith("]"):
            in_status = False
            continue
        if not in_status:
            continue
        body, _, comment = line.partition("#")
        lm = _LINE_RE.match(body.strip())
        if not lm:
            raise StatusError(f"line {lineno}: expected 'command = state'")
        path, state = lm.group(1).strip(), lm.group(2).strip().lower()
        if state not in STATES:
            raise StatusError(f"line {lineno}: unknown state {state!r}")
        meta = _meta(comment)
        entries.append(StatusEntry(
            path=path, state=state, view=view, models=models,
            cls=meta.get("class", ""),
            cmd_test=meta.get("test:cmd", ""),
            net_test=meta.get("test:net", ""),
            missing=meta.get("missing", ""),
            reason=meta.get("reason", ""),
            defect=meta.get("defect", ""),
            line=lineno,
        ))
    return entries


def validate_entries(entries: Sequence[StatusEntry]) -> List[str]:
    errors = []
    for e in entries:
        where = f"line {e.line}: {e.path}"
        if e.state == "implemented" and not e.cmd_test:
            errors.append(f"{where}: implemented requires test:cmd:")
        if e.state == "implemented" and e.cls in ("config", "action"):
            if not e.net_test:
                errors.append(f"{where}: {e.cls} requires test:net:")
        if e.state == "partial" and (not e.cmd_test or not e.missing):
            errors.append(f"{where}: partial requires test:cmd: and missing:")
        if e.state == "unsupported" and not (e.reason or e.models):
            errors.append(f"{where}: unsupported requires reason/model")
    return errors


def _find_node(view, parts):
    cur = None
    for i, p in enumerate(parts):
        if cur is None:
            cur = view.nodes.get(p.lower())
        else:
            cur = cur.children.get(p.lower())
        if cur is None:
            return None
    return cur


def _resolve_inherit(nodes, parent: str = "") -> None:
    """枚举展开的子关键字（status="inherit"）跟随父节点状态。"""
    for n in nodes.values():
        if n.status == "inherit":
            n.status = parent or "syntax-only"
        _resolve_inherit(n.children, n.status)


def apply_status(tree, entries: Sequence[StatusEntry], model: str = "") -> Tuple[int, List[str]]:
    """把状态写到树节点；未声明的节点默认 syntax-only。

    返回 (匹配条目数, 未找到的路径)。
    """
    for view in tree.views.values():
        for node in view.nodes.values():
            for n in node.walk():
                if not n.status:
                    n.status = "syntax-only"
    applied = 0
    missing = []
    explicit = set()
    for e in entries:
        if e.models and not any(
                fnmatch.fnmatchcase(model.lower(), m.lower())
                for m in e.models):
            continue
        parts = e.path.split()
        views = ([tree.views[e.view]] if e.view and e.view in tree.views
                 else list(tree.views.values()))
        hit = False
        for view in views:
            node = _find_node(view, parts)
            if node is not None:
                node.status = e.state
                node.status_reason = e.reason
                node.status_tests = ",".join(x for x in (
                    f"cmd:{e.cmd_test}" if e.cmd_test else "",
                    f"net:{e.net_test}" if e.net_test else "") if x)
                explicit.add(id(node))
                hit = True
                applied += 1
        if not hit:
            missing.append(e.path)
    for view in tree.views.values():
        _resolve_inherit(view.nodes)
    # 父命令声明了状态（如 partial 的 dhcp select），其下未单独声明、
    # 仍为默认 syntax-only 的子命令继承父状态（dhcp select relay）。
    def inherit(nodes, parent_state=""):
        for n in nodes.values():
            if id(n) not in explicit and getattr(n, "status", "") == "syntax-only" \
                    and parent_state:
                n.status = parent_state
            state = n.status if n.status in ("implemented", "partial",
                                             "unsupported") else parent_state
            inherit(n.children, state)
    for view in tree.views.values():
        inherit(view.nodes)
    return applied, missing


def counts(tree) -> dict:
    out = {s: 0 for s in STATES}
    for view in tree.views.values():
        for node in view.nodes.values():
            for n in node.walk():
                out[n.status or "syntax-only"] = out.get(n.status or "syntax-only", 0) + 1
    out["total"] = sum(v for k, v in out.items() if k != "total")
    return out
