# -*- coding: utf-8 -*-
"""CLI 视图状态（M3：唯一状态源 + 视图栈）。

旧引擎用 ``self.view``（``iface`` / ``vlanif`` / ``wlan`` ...），命令树用
``tree.dev.view_key``（``interface`` / ``vlan`` / ``ap`` ...）。M3 起
``ViewState`` 是唯一记录点：``self.view`` 只是只读别名，tree key 由
``TREE_VIEWS`` 在这里推导，``TreeMixin.set_view()`` 不再写第二份。

``stack`` 记录从根视图到当前视图的父链，``quit`` 用 ``leave()`` 弹栈，
不再由每个 handler 各自猜“上一级是谁”。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional


@dataclass
class ViewState:
    """一份 CLI 视图状态。

    ``cli_view`` 是旧引擎的视图名，``tree_view`` 是命令树的视图 key；
    两者通过 ``mapping``（即各 CLI 的 ``TREE_VIEWS``）关联。
    """

    cli_view: str = "user"
    tree_view: str = ""
    mapping: Dict[str, str] = field(default_factory=dict)
    stack: List[str] = field(default_factory=list)
    renderer: Optional[Callable[[str], str]] = None

    def __post_init__(self) -> None:
        if not self.stack:
            self.stack = [self.cli_view]

    def set(self, cli_view: str, tree_view: str) -> None:
        """绝对切换；调用方给出两个值（测试/兼容用）。"""
        self.cli_view = cli_view
        self.tree_view = tree_view
        self.stack = [cli_view]

    def _apply(self, cli_view: str) -> None:
        self.cli_view = cli_view
        self.tree_view = self.mapping.get(cli_view, "")

    def enter(self, cli_view: str, parents: Dict[str, str]) -> None:
        """按父链重建视图栈；父链缺项时挂到 system 下。"""
        path = []
        seen = set()
        cur = cli_view
        while cur and cur not in seen:
            path.append(cur)
            seen.add(cur)
            if cur == "user":
                break
            cur = parents.get(cur, "system" if cur != "system" else "user")
        path.reverse()
        if path and path[0] != "user":
            path.insert(0, "user")
        self.stack = path or [cli_view]
        self._apply(cli_view)

    def leave(self, fallback: str = "user") -> str:
        """弹到父视图；根视图再 quit 时留在 fallback。"""
        if len(self.stack) > 1:
            self.stack.pop()
        else:
            self.stack = [fallback]
        self._apply(self.stack[-1])
        return self.cli_view

    def sync_from_tree(self, cli_view: str) -> None:
        """按 CLI 视图重新推导 tree 视图（mapping 为空时得到空串）。"""
        self._apply(cli_view)

    def set_tree(self, tree_view: str) -> None:
        """服务视图临时改 tree key；CLI 视图与栈不动。"""
        self.tree_view = tree_view

    def expected_tree(self, cli_view: Optional[str] = None) -> str:
        return self.mapping.get(cli_view if cli_view is not None
                               else self.cli_view, "")

    def render_prompt(self) -> str:
        """prompt 的唯一入口：由当前视图交给 CLI 注册的渲染器。"""
        if self.renderer is None:
            return ""
        return self.renderer(self.cli_view) or ""

    def matches(self, cli_view: str, tree_view: Optional[str] = None) -> bool:
        expected = (self.expected_tree(cli_view) if tree_view is None
                    else tree_view)
        return self.cli_view == cli_view and self.tree_view == expected
