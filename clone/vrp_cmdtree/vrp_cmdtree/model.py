# -*- coding: utf-8 -*-
"""VRP 命令树数据模型。

设计要点
--------
1. 华为 VRP 的 ? 帮助本质是「命令树」，不是代码。树 = 视图 -> 节点 -> 子节点/参数位。
2. 视图（view）是关键：user / system / interface / vlan ... 同一个 display 在不同
   视图下能打的子命令完全不同，所以树必须按视图分开存。
3. prompt 归一化：真机 prompt 里带 sysname（<WAC1> / [WAC1] / [WAC1-GE0/0/1]），
   采集时把 sysname 换成星号，这样同一份树能套用到所有同型号设备。
"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

# VRP ? 输出的排版：缩进 + 关键字列宽 + 说明
HELP_INDENT = 4
HELP_GAP = 5


@dataclass
class Slot:
    """一个参数位：<1-4094> / <G|E|M>... / <cr>

    type   参数类型（ifname / vlan-id / ipv4 / ssid ...），供 Provider 注册用
    repeat 是否可重复吃值（@type+），只是解析标记，不影响旧执行链
    """

    spec: str
    help: str = ""
    type: str = "text"
    repeat: bool = False
    # M2a：<1-4094> 解析出的数值范围；None 表示 spec 没写范围。
    min: Optional[int] = None
    max: Optional[int] = None
    # M2a：尾部可选参数（[<name>]）标记；缺省值也合法。
    optional: bool = False

    def to_dict(self) -> dict:
        return {"spec": self.spec, "help": self.help,
                "type": self.type, "repeat": self.repeat,
                "min": self.min, "max": self.max,
                "optional": self.optional}

    @staticmethod
    def from_dict(d: dict) -> "Slot":
        return Slot(spec=d.get("spec", ""), help=d.get("help", ""),
                    type=d.get("type", "text"),
                    repeat=bool(d.get("repeat", False)),
                    min=d.get("min"), max=d.get("max"),
                    optional=bool(d.get("optional", False)))


@dataclass
class Node:
    """命令树节点。

    name    关键字，如 display / all / online-fail-record
    help    VRP ? 输出里跟着的说明文字
    slots   该关键字后面可以跟的参数位
    enter   执行该命令后进入的视图 key（归一化 prompt）
    handler 运行时处理函数名（留空 = 语法合法但本克隆版不模拟行为）
    out     模拟输出模板
    """

    name: str
    help: str = ""
    children: Dict[str, "Node"] = field(default_factory=dict)
    slots: List[Slot] = field(default_factory=list)
    enter: str = ""
    handler: str = ""
    out: str = ""
    status: str = ""
    status_reason: str = ""
    status_tests: str = ""
    # M2a：该节点本身就是合法命令（后面还可以有子命令）。
    # 由 spec 里 [optional] 组展开后标记，用于 ? 的 <cr> 和「不完整命令」判定。
    allow_end: bool = False

    def child(self, name: str) -> Optional["Node"]:
        return self.children.get(name.lower())

    def add(self, node: "Node") -> "Node":
        self.children[node.name.lower()] = node
        return node

    def walk(self) -> Iterable["Node"]:
        yield self
        for c in self.children.values():
            for n in c.walk():
                yield n

    def size(self) -> int:
        return sum(1 for _ in self.walk())

    def candidates(self, prefix: str = "") -> List[Tuple[str, str]]:
        """当前位置可用的候选：(名字, 说明)。

        prefix 非空时只保留以它开头的关键字；没有任何关键字命中时再列出参数位。
        """
        p = prefix.lower()
        res: List[Tuple[str, str]] = []
        for key, node in sorted(self.children.items()):
            if key.startswith(p):
                res.append((node.name, node.help))
        if not p or not res:
            for s in self.slots:
                res.append((s.spec, s.help))
        return res

    def render_help(self, prefix: str = "") -> str:
        """渲染成 VRP 风格的 ? 输出。"""
        cands = self.candidates(prefix)
        if self.allow_end and not prefix:
            cands = list(cands) + [("<cr>", "")]
        if not cands:
            return ""
        width = max(len(n) for n, _ in cands)
        col = HELP_INDENT + width + HELP_GAP
        lines = []
        for n, h in cands:
            lines.append(" " * HELP_INDENT + n.ljust(col - HELP_INDENT) + (h or ""))
        return "\n".join(lines)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "help": self.help,
            "slots": [s.to_dict() for s in self.slots],
            "enter": self.enter,
            "handler": self.handler,
            "out": self.out,
            "status": self.status,
            "status_reason": self.status_reason,
            "status_tests": self.status_tests,
            "allow_end": self.allow_end,
            "children": {k: v.to_dict() for k, v in self.children.items()},
        }

    @staticmethod
    def from_dict(d: dict) -> "Node":
        n = Node(
            name=d.get("name", ""),
            help=d.get("help", ""),
            slots=[Slot.from_dict(s) for s in d.get("slots", [])],
            enter=d.get("enter", ""),
            handler=d.get("handler", ""),
            out=d.get("out", ""),
            status=d.get("status", ""),
            status_reason=d.get("status_reason", ""),
            status_tests=d.get("status_tests", ""),
            allow_end=bool(d.get("allow_end", False)),
        )
        for k, v in (d.get("children") or {}).items():
            n.children[k] = Node.from_dict(v)
        return n


@dataclass
class View:
    """一个视图的命令树。

    key     归一化 prompt，例如 "[*-GigabitEthernet0/0/1]"
    prompt  采集时看到的真实 prompt
    path    进入该视图要敲的命令序列，例如 ["system-view", "interface GigabitEthernet0/0/1"]
    """

    key: str
    prompt: str = ""
    path: List[str] = field(default_factory=list)
    nodes: Dict[str, Node] = field(default_factory=dict)

    def root_candidates(self, prefix: str = "") -> List[Tuple[str, str]]:
        p = prefix.lower()
        res = [(n.name, n.help) for k, n in self.nodes.items() if k.startswith(p)]
        res.sort(key=lambda kv: kv[0].lower())
        return res

    def size(self) -> int:
        return sum(n.size() for n in self.nodes.values())

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "prompt": self.prompt,
            "path": list(self.path),
            "nodes": {k: v.to_dict() for k, v in self.nodes.items()},
        }

    @staticmethod
    def from_dict(d: dict) -> "View":
        v = View(key=d.get("key", ""), prompt=d.get("prompt", ""), path=list(d.get("path", [])))
        for k, n in (d.get("nodes") or {}).items():
            v.nodes[k] = Node.from_dict(n)
        return v


class CommandTree:
    """一台设备（一个型号）的完整命令树：若干视图合在一起。"""

    def __init__(self, model: str = "", version: str = "", views: Optional[Dict[str, View]] = None):
        self.model = model
        self.version = version
        self.views: Dict[str, View] = views or {}

    # ---------- 视图 ----------
    def view(self, key: str) -> Optional[View]:
        return self.views.get(key)

    def add_view(self, view: View) -> View:
        self.views[view.key] = view
        return view

    def view_keys(self) -> List[str]:
        return list(self.views.keys())

    def size(self) -> int:
        return sum(v.size() for v in self.views.values())

    # ---------- 序列化 ----------
    def to_dict(self) -> dict:
        return {
            "model": self.model,
            "version": self.version,
            "views": {k: v.to_dict() for k, v in self.views.items()},
        }

    @staticmethod
    def from_dict(d: dict) -> "CommandTree":
        t = CommandTree(model=d.get("model", ""), version=d.get("version", ""))
        for k, v in (d.get("views") or {}).items():
            t.views[k] = View.from_dict(v)
        return t

    def save(self, path: str) -> str:
        """保存为 JSON；.gz 后缀自动 gzip（命令树压缩比很高，内存/磁盘都省）。"""
        data = json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if path.endswith(".gz"):
            with gzip.open(path, "wb") as f:
                f.write(data)
        else:
            with open(path, "wb") as f:
                f.write(data)
        return path

    @staticmethod
    def load(path: str) -> "CommandTree":
        if path.endswith(".gz"):
            with gzip.open(path, "rb") as f:
                raw = f.read()
        else:
            with open(path, "rb") as f:
                raw = f.read()
        return CommandTree.from_dict(json.loads(raw.decode("utf-8")))

    # ---------- 合并 ----------
    def merge(self, other: "CommandTree") -> "CommandTree":
        """把 other（型号增量树）合并进自己（基础树）。

        规则：other 里存在的节点覆盖同名节点；other 缺失的分支保留基础树的。
        典型用法：一份 VRP 公共基础树 + 每个型号一份几十 KB 的差异树。
        """
        for key, ov in other.views.items():
            base = self.views.get(key)
            if base is None:
                self.views[key] = ov
                continue
            base.nodes = _merge_nodes(base.nodes, ov.nodes)
            if ov.path:
                base.path = ov.path
        return self


def _merge_nodes(base: Dict[str, Node], over: Dict[str, Node]) -> Dict[str, Node]:
    out = dict(base)
    for k, node in over.items():
        if k in out:
            merged = Node.from_dict(out[k].to_dict())
            merged.children = _merge_nodes(merged.children, node.children)
            if node.slots:
                merged.slots = node.slots
            if node.help:
                merged.help = node.help
            if node.enter:
                merged.enter = node.enter
            if node.handler:
                merged.handler = node.handler
            if node.out:
                merged.out = node.out
            out[k] = merged
        else:
            out[k] = node
    return out


def normalize_prompt(prompt: str, sysname: str = "") -> str:
    """把 prompt 里的 sysname 换成星号，得到跨设备通用的视图 key。

    "<WAC1>"                     -> "<*>"
    "[WAC1]"                     -> "[*]"
    "[WAC1-GigabitEthernet0/0/1]" -> "[*-GigabitEthernet0/0/1]"
    """
    s = (prompt or "").strip()
    if not s:
        return s
    if len(s) >= 2 and s[0] == "<" and s[-1] == ">":
        return "<*>"
    if len(s) >= 2 and s[0] == "[" and s[-1] == "]":
        inner = s[1:-1]
        if sysname and inner.startswith(sysname):
            rest = inner[len(sysname):]
            return "[*" + rest + "]"
        if not sysname and "-" not in inner:
            return "[*]"
        return "[" + inner + "]"
    return s
