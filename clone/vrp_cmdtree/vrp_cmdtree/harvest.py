# -*- coding: utf-8 -*-
"""递归 ? 采集器：把一台真机（任意型号）的完整命令树扒成 JSON。

原理
----
VRP 的 ? 输出就是「当前命令位置的候选表」。所以只要不停地问
「<路径> ?」，把返回的候选再拼到路径后面继续问，就能把整棵树走一遍。

关键点
------
1. 只用 ? 查询，不真正执行命令 —— 不会污染设备配置（除非要进视图）。
2. 视图是分开的：进入 system-view / interface 之后要另起一棵树。
3. 设备的 prompt 带着 sysname，采集时归一化成星号，同一份树能复用到同型号所有设备。
"""

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .console import Console
from .model import CommandTree, Node, Slot, View, normalize_prompt

HELP_LINE_RE = re.compile(r"^\s+(\S+)\s*(.*)$")
SKIP_MARKERS = (
    "Error:", "Info:", "Warning:", "Fatal:", "Unrecognized", "Incomplete",
    "Wrong parameter", "Too many parameters", "not supported",
)
IFACE_RE = re.compile(
    r"\b(GigabitEthernet|XGigabitEthernet|FastEthernet|Ethernet|100GE|40GE|25GE|10GE|GE|XGE|MEth)\S*"
)


@dataclass
class HarvestConfig:
    max_nodes: int = 8000          # 单个视图最多采集多少节点
    max_depth: int = 12            # 命令路径最大深度
    max_views: int = 16            # 最多采集几个视图
    interface_sample: int = 2       # 每个型号最多取几个接口做样本
    enable_view_enter: Tuple[str, ...] = ("system-view", "interface")
    view_enter_instances: Dict[str, str] = field(default_factory=dict)
    # 需要的话手动指定实例：{"vlan": "10", "ospf": "1", "bgp": "1"}


def parse_help(output: str, prompt: str = "") -> List[Tuple[str, str]]:
    """把 ? 的输出解析成 [(候选, 说明)]。

    prompt 传入当前设备的 prompt，用来把回显行排除掉；
    注意不能简单地按「尖括号」过滤——<1-4094> 这类参数位也是尖括号。
    """
    rows: List[Tuple[str, str]] = []
    want_prompt = (prompt or "").strip()
    for raw in (output or "").splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        if any(s in line for s in SKIP_MARKERS):
            continue
        m = HELP_LINE_RE.match(line)
        if not m:
            continue
        tok = m.group(1)
        if want_prompt and tok == want_prompt:
            continue
        rows.append((tok, m.group(2).strip()))
    return rows


class Harvester:
    def __init__(self, console: Console, config: Optional[HarvestConfig] = None,
                 model: str = "", version: str = "", sysname: str = ""):
        self.console = console
        self.cfg = config or HarvestConfig()
        self.model = model
        self.version = version
        self.sysname = sysname
        self.tree = CommandTree(model=model, version=version)

    # ---------- 入口 ----------
    def harvest(self) -> CommandTree:
        prompt = self.console.prompt or self.console.connect()
        self.sysname = self.sysname or self._detect_sysname(prompt)
        self._harvest_from(prompt, [])
        return self.tree

    def _detect_sysname(self, prompt: str) -> str:
        s = (prompt or "").strip()
        if s.startswith("<") and s.endswith(">"):
            return s[1:-1].strip()
        if s.startswith("[") and s.endswith("]"):
            return s[1:-1].split("-")[0].strip()
        return ""

    # ---------- 递归采集 ----------
    def _harvest_from(self, prompt: str, path: List[str]) -> None:
        key = normalize_prompt(prompt, self.sysname)
        if key in self.tree.views or len(self.tree.views) >= self.cfg.max_views:
            return
        view = self._harvest_view(key, prompt, path)
        self.tree.add_view(view)
        for cmd, node in self._entries(view):
            newp = self._enter(cmd)
            if not newp:
                continue
            node.enter = normalize_prompt(newp, self.sysname)
            self._harvest_from(newp, path + [cmd])
            self._back()

    def _harvest_view(self, key: str, prompt: str, path: List[str]) -> View:
        view = View(key=key, prompt=prompt, path=list(path))
        queue: List[Tuple[List[str], Optional[Node]]] = [([], None)]
        count = 0
        while queue:
            if count >= self.cfg.max_nodes:
                break
            p, parent = queue.pop(0)
            if len(p) >= self.cfg.max_depth:
                continue
            cmd = (" ".join(p) + " ?").strip()
            out = self.console.exec(cmd)
            for tok, desc in parse_help(out, self.console.prompt):
                if tok == "<cr>":
                    continue
                if tok.startswith("<"):
                    # 参数位：<1-4094> / <G|E|M>... / <ip-address> <mask>
                    if parent is not None:
                        parent.slots.append(Slot(tok, desc))
                    continue
                node = Node(name=tok, help=desc)
                if parent is None:
                    view.nodes[tok.lower()] = node
                else:
                    parent.children[tok.lower()] = node
                count += 1
                queue.append((p + [tok], node))
        return view

    # ---------- 视图进出 ----------
    def _entries(self, view: View) -> List[Tuple[str, Node]]:
        res: List[Tuple[str, Node]] = []
        for key, node in view.nodes.items():
            if key not in self.cfg.enable_view_enter:
                continue
            if key == "system-view":
                res.append((key, node))
                continue
            inst = self.cfg.view_enter_instances.get(key)
            if inst is None and key == "interface":
                insts = self._interface_instances()
                if not insts:
                    continue
                inst = insts[0]
            if not inst:
                continue
            res.append((key + " " + inst, node))
        return res

    def _interface_instances(self) -> List[str]:
        out = self.console.exec("display interface brief")
        names: List[str] = []
        for line in (out or "").splitlines():
            for m in IFACE_RE.finditer(line):
                nm = m.group(0)
                if nm not in names:
                    names.append(nm)
        return names[: max(1, self.cfg.interface_sample)] if self.cfg.interface_sample else names

    def _enter(self, cmd: str) -> Optional[str]:
        before = self.console.prompt
        self.console.exec(cmd)
        after = self.console.prompt
        if not after or after == before:
            return None
        return after

    def _back(self) -> None:
        self.console.exec("return")
