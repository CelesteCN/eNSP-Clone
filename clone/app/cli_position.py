# -*- coding: utf-8 -*-
"""位置解析（Phase 1）。

只回答一个问题：光标现在在**哪个视图、哪条关键字路径、第几个参数位**。
``?`` 和 Tab 都读同一个 ``Position``，不再各自 ``split()``。

设计约束：

* 不 import ``app.vswitch`` / ``app.wlan`` / ``app.cmdtree_svc``；
* 不执行命令、不读配置、不发网络请求；
* 只依赖命令树节点的 ``children`` / ``slots`` 结构，方便独立单测。

关键字和参数可以交替出现，例如::

    ap 1 ap-group ap-group1
    ip address 1.1.1.1 255.255.255.0 secondary

所以进入参数位后不能假设后面全是参数；每个 token 都先试子命令，再试参数。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Sequence


@dataclass(frozen=True)
class Position:
    raw: str
    pos: int
    start: int
    view: str
    tokens: tuple[str, ...]
    prefix: str
    trailing_space: bool
    mid_line: bool
    kind: str                  # keyword | slot | end | unknown | ambiguous
    exact: bool
    path: tuple[str, ...]
    root: Any = None
    node: Any = None
    slot: Any = None
    slot_index: int = 0
    matches: tuple[str, ...] = ()


class FixedViewProvider:
    """Phase 1 只服务一棵当前视图；Phase 2 再换成作用域合并后的多视图。"""

    def __init__(self, view: Any):
        self.view = view

    def normalize_view(self, view: str) -> str:
        return view or ""

    def views_for(self, view: str) -> Sequence[Any]:
        return (self.view,) if self.view is not None else ()


class PositionResolver:
    def __init__(self, views: Any):
        self.views = views

    # ---------- 树工具 ----------
    @staticmethod
    def _children(node: Any, root: Any) -> dict:
        if node is None:
            return getattr(root, "nodes", {}) or {}
        return getattr(node, "children", {}) or {}

    @staticmethod
    def _slots(node: Any) -> list:
        return list(getattr(node, "slots", ()) or ()) if node is not None else []

    def _current_slot(self, node: Any, slot_index: int):
        slots = self._slots(node)
        if not slots:
            return None
        if slot_index < len(slots):
            return slots[slot_index]
        if getattr(slots[-1], "repeat", False):
            return slots[-1]
        return None

    def _can_consume(self, node: Any, slot_index: int) -> bool:
        return self._current_slot(node, slot_index) is not None

    @staticmethod
    def _match(children: dict, token: str) -> tuple[Any, tuple[str, ...]]:
        """返回 (精确节点或 None, 前缀匹配的显示名)。

        前缀匹配跳过 unsupported 节点，使 ?/Tab 隐藏的节点不会阻塞可见命令的
        唯一缩写；完整名称仍走精确匹配，以便执行层返回 FEATURE_UNSUPPORTED。
        """
        key = token.lower()
        exact = children.get(key)
        if exact is not None:
            return exact, ()
        names = tuple(n.name for k, n in children.items()
                      if k.startswith(key)
                      and getattr(n, "status", "") != "unsupported")
        return None, names

    def resolve(self, buf: str, pos: int | None = None, view: str = "") -> Position:
        raw = buf or ""
        pos = len(raw) if pos is None else max(0, min(int(pos), len(raw)))
        left = raw[:pos]
        start = max(left.rfind(" "), left.rfind("\t")) + 1
        trailing = bool(left) and left[-1] in (" ", "\t")
        words = left.split()
        if trailing:
            tokens = tuple(words)
            prefix = ""
        else:
            tokens = tuple(words[:-1])
            prefix = words[-1] if words else ""

        views = self.views.views_for(view)
        root = views[0] if views else None
        if root is None:
            return Position(raw, pos, start, view, tokens, prefix, trailing,
                            pos < len(raw), "unknown", False, (), None, None,
                            None, 0, ())

        node = None
        path: list[str] = []
        slot_index = 0
        last_value = False

        for tok in tokens:
            children = self._children(node, root)
            exact, names = self._match(children, tok)
            if exact is not None:
                node = exact
                path.append(exact.name.lower())
                slot_index = 0
                last_value = False
                continue
            if len(names) == 1:
                child = children.get(names[0].lower())
                if child is not None:
                    node = child
                    path.append(child.name.lower())
                    slot_index = 0
                    last_value = False
                    continue
            if len(names) > 1:
                return Position(raw, pos, start, view, tokens, prefix, trailing,
                                pos < len(raw), "ambiguous", False,
                                tuple(path), root, node, None, slot_index,
                                tuple(names))
            if node is not None and self._can_consume(node, slot_index):
                slot_index += 1
                last_value = True
                continue
            return Position(raw, pos, start, view, tokens, prefix, trailing,
                            pos < len(raw), "unknown", False, tuple(path),
                            root, node, None, slot_index, ())

        children = self._children(node, root)
        slot = self._current_slot(node, slot_index)

        if trailing:
            if node is not None and last_value:
                kind = "slot" if slot is not None else "end"
            elif children:
                kind = "keyword"
            elif slot is not None:
                kind = "slot"
            elif node is not None:
                kind = "end"
            else:
                kind = "keyword"
            matches = tuple(n.name for n in children.values())
            return Position(raw, pos, start, view, tokens, prefix, trailing,
                            pos < len(raw), kind, False, tuple(path), root,
                            node, slot, slot_index, matches)

        key = prefix.lower()
        if key:
            exact, names = self._match(children, key)
            if exact is not None:
                path.append(exact.name.lower())
                return Position(raw, pos, start, view, tokens, prefix, trailing,
                                pos < len(raw), "keyword", True, tuple(path),
                                root, exact, self._current_slot(exact, 0), 0, ())
            if names:
                kind = "ambiguous" if len(names) > 1 else "keyword"
                return Position(raw, pos, start, view, tokens, prefix, trailing,
                                pos < len(raw), kind, False, tuple(path), root,
                                node, slot, slot_index, names)
            if slot is not None:
                return Position(raw, pos, start, view, tokens, prefix, trailing,
                                pos < len(raw), "slot", False, tuple(path), root,
                                node, slot, slot_index, ())
            return Position(raw, pos, start, view, tokens, prefix, trailing,
                            pos < len(raw), "unknown", False, tuple(path), root,
                            node, slot, slot_index, ())

        # 空输入：列根候选
        return Position(raw, pos, start, view, tokens, prefix, trailing,
                        pos < len(raw), "keyword", False, tuple(path), root,
                        node, slot, slot_index,
                        tuple(n.name for n in children.values()))
