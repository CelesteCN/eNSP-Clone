# -*- coding: utf-8 -*-
"""候选集合与统一查询（Phase 1）。

静态候选来自命令树，动态候选来自按 ``Slot.type`` 注册的 Provider。
``?`` 和 Tab 都调用 ``build_candidates()``，只是展示策略不同：

* ``?``   : 关键字 + 参数位提示；默认不显示动态值
* ``Tab`` : 关键字 + 动态值；不显示参数位提示
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from .cli_position import Position

_KIND_ORDER = {"keyword": 0, "value": 1, "slot": 2}


@dataclass(frozen=True)
class Candidate:
    word: str
    help: str = ""
    kind: str = "keyword"          # keyword | value | slot
    source: str = ""               # tree / ifname / vlan / ssid / ap ...
    status: str = ""
    show_in_help: bool = True
    show_in_tab: bool = True


class CandidateSet:
    def __init__(self):
        self._items: list[Candidate] = []
        self._seen: dict[str, int] = {}

    def add(self, c: Candidate) -> None:
        if not c.word:
            return
        key = c.word.lower()
        if key not in self._seen:
            self._seen[key] = len(self._items)
            self._items.append(c)
            return
        i = self._seen[key]
        old = self._items[i]
        if _KIND_ORDER.get(c.kind, 9) < _KIND_ORDER.get(old.kind, 9):
            self._items[i] = c
        elif not old.help and c.help:
            self._items[i] = Candidate(old.word, c.help, old.kind, old.source,
                                       old.status, old.show_in_help,
                                       old.show_in_tab)

    def extend(self, items: Iterable[Candidate]) -> None:
        for c in items:
            self.add(c)

    def merge(self, other: "CandidateSet") -> None:
        self.extend(other._items)

    def for_help(self, show_values: bool = False) -> list[Candidate]:
        out = []
        for c in self._items:
            if not c.show_in_help or c.status == "unsupported":
                continue
            if c.kind == "value" and not show_values:
                continue
            out.append(c)
        return out

    def for_tab(self) -> list[Candidate]:
        return [c for c in self._items
                if c.show_in_tab and c.kind != "slot"
                and c.status != "unsupported"
                and not c.word.startswith("<")]

    def all(self) -> list[Candidate]:
        return list(self._items)

    def words(self) -> list[tuple[str, str]]:
        return [(c.word, c.help) for c in self._items]


def _children(position: Position, node: Any = None) -> dict:
    parent = position.node if node is None else node
    if parent is None:
        return getattr(position.root, "nodes", {}) or {}
    return getattr(parent, "children", {}) or {}


def _add_keyword(cs: CandidateSet, node: Any, source: str = "tree") -> None:
    if node is not None:
        cs.add(Candidate(getattr(node, "name", ""), getattr(node, "help", ""),
                         "keyword", source,
                         getattr(node, "status", "") or ""))


def _add_slot_hint(cs: CandidateSet, slot: Any) -> None:
    if slot is not None:
        cs.add(Candidate(getattr(slot, "spec", ""), getattr(slot, "help", ""),
                         "slot", "tree", show_in_tab=False))


def _digit_extension(prefix: str, word: str) -> bool:
    """word 是不是 prefix 后面又接了纯数字（Vlanif1 → Vlanif100）。

    真机 Tab 不会把 1 补成 100；在我们这里补了就成了“自动多写一个 1”，
    用户接着敲数字就变成 Vlanif1100。这种只多出数字的候选一律不补。
    """
    p, w = prefix.lower(), word.lower()
    if not p or not w.startswith(p):
        return False
    tail = w[len(p):]
    return bool(tail) and tail.isdigit()


def _values(position: Position, cli: Any, registry: Any) -> list[Candidate]:
    slot = position.slot
    if slot is None or registry is None:
        return []
    out: list[Candidate] = []
    typ = getattr(slot, "type", "text") or "text"
    for provider in registry.for_type(typ):
        try:
            items = provider.candidates(position, cli) or ()
        except Exception:
            # Provider 只读，出错不能影响用户输入
            continue
        for c in items:
            if not isinstance(c, Candidate):
                c = Candidate(str(c), kind="value",
                              source=getattr(provider, "name", typ))
            if position.prefix and not c.word.lower().startswith(position.prefix.lower()):
                continue
            if _digit_extension(position.prefix, c.word):
                continue
            out.append(c)
    out.sort(key=lambda c: c.word.lower())
    return out


def build_candidates(position: Position, cli: Any, mode: str, registry: Any,
                     show_values: bool = False) -> tuple[int, list[Candidate]]:
    """返回 (替换起点, 候选)。mode = help | tab。"""
    cs = CandidateSet()
    if position.kind == "unknown":
        return position.start, []
    if position.kind == "end":
        if mode == "help":
            cs.add(Candidate("<cr>", "", "keyword", "tree", show_in_tab=False))
        return position.start, cs.for_help(show_values) if mode == "help" else []

    if position.kind == "ambiguous":
        parent = _children(position)
        for name in position.matches:
            _add_keyword(cs, parent.get(name.lower()))
        return position.start, (cs.for_help(show_values) if mode == "help"
                                else cs.for_tab())

    if position.kind == "keyword":
        node = position.node
        if position.exact and not position.trailing_space:
            if mode == "tab":
                cs.add(Candidate(position.prefix, "", "keyword", "tree"))
                return position.start, cs.for_tab()
            # ? 在一个完整词后面：列它的子命令和参数位
            for child in _children(position, node).values():
                _add_keyword(cs, child)
            _add_slot_hint(cs, position.slot)
            if not cs.all():
                cs.add(Candidate("<cr>", "", "keyword", "tree", show_in_tab=False))
            return position.start, cs.for_help(show_values)

        if position.exact and position.trailing_space:
            for child in _children(position, node).values():
                _add_keyword(cs, child)
        else:
            parent = _children(position)
            for name in position.matches:
                _add_keyword(cs, parent.get(name.lower()))
        if position.slot is not None:
            _add_slot_hint(cs, position.slot)
            if mode == "tab" or show_values:
                for c in _values(position, cli, registry):
                    cs.add(c)
        # M2a：可选组断开后，这个节点本身也是合法命令
        if position.trailing_space and getattr(node, "allow_end", False):
            cs.add(Candidate("<cr>", "", "keyword", "tree", show_in_tab=False))
        return position.start, (cs.for_help(show_values) if mode == "help"
                                else cs.for_tab())

    if position.kind == "slot":
        _add_slot_hint(cs, position.slot)
        if mode == "tab" or show_values:
            for c in _values(position, cli, registry):
                cs.add(c)
        return position.start, (cs.for_help(show_values) if mode == "help"
                                else cs.for_tab())

    return position.start, []
