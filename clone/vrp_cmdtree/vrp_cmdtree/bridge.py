# -*- coding: utf-8 -*-
"""把命令树接进设备 —— 给 ensp-clone 用的胶水层。

接线的三个点
------------
1. 建一个 DeviceCLI（指定型号）：它按需懒加载该型号的命令树；
2. 把你**已经写好的**「一条条命令」注册成 handler（按完整命令路径，不用删旧代码）；
3. 控制台收到一行输入 -> cli.execute(line) -> 把返回文本打印出来。

关键点：旧代码一行都不用删。命令树只负责「哪些命令能打」和「? 提示」，
真正干活的还是你原来的实现，它们变成 handler 而已。
"""

import inspect
from typing import Callable, Dict, List, Optional

from .device import VrpDevice
from .loader import TreeStore


def _adapt(fn):
    """把用户函数包装成 (dev, node, tokens) 签名，按用户函数的参数个数自适应调用。"""
    try:
        n = len(inspect.signature(fn).parameters)
    except (TypeError, ValueError):
        n = 2

    def _h(dev, node, tokens):
        if n <= 0:
            return fn()
        if n == 1:
            return fn(node)
        if n == 2:
            return fn(node, tokens)
        return fn(dev, node, tokens)

    return _h


class DeviceCLI:
    """一台设备 + 一棵命令树。

    用法::

        store = TreeStore("ensp-clone/cmdtree")
        cli = DeviceCLI(store, model="USG6306F", sysname="FW1")
        cli.bind_methods(device)        # device.cmd_display_version() 之类自动注册
        ...
        text = cli.execute("display ap ?")
    """

    def __init__(self, store: TreeStore, model: str, sysname: str = "",
                 prompt: str = "", handlers: Optional[Dict[str, Callable]] = None,
                 unsupported_msg: str = "", extra: Optional[Dict[str, Callable]] = None):
        self.store = store
        self.model = model
        self.sysname = sysname or model
        # 按**型号或设备类型**取树：基础树 + 所属设备族的增量树（映射见 models.json）
        tree = store.load_for_model(model)
        self.tree = tree
        self.family = store.family_of(model)
        self.has_cli = tree is not None
        self.device = VrpDevice(
            tree,
            prompt=prompt or ("<" + self.sysname + ">"),
            sysname=self.sysname,
            handlers={k: _adapt(v) for k, v in (handlers or {}).items()},
            unsupported_msg=unsupported_msg or (
                "Error: NOT_IMPLEMENTED: command '{cmd}' is recognized "
                "but not implemented in this clone."
            ),
        ) if self.has_cli else None
        self.extra: Dict[str, Callable] = {}
        for k, v in (extra or {}).items():
            self.register_extra(k, v)

    # ---------- 命令入口 ----------
    @property
    def prompt(self) -> str:
        return self.device.prompt if self.device else ("<" + self.sysname + ">")

    def execute(self, line: str) -> str:
        """处理一行用户输入，返回要打印的文本。"""
        if not self.has_cli:
            return "Info: " + self.model + " 是虚拟网段设备，没有命令行。"
        text = self.device.handle(line)
        if text.startswith("Error: Unrecognized"):
            # 命令树里没有、但设备自己实现了 -> 走旧逻辑，不破坏已有功能
            fn = self._lookup_extra(line)
            if fn is not None:
                return fn(self.device, None, (line or "").strip().split())
        return text

    def suggest(self, line: str) -> List[str]:
        """Tab 补全候选。"""
        if not self.has_cli:
            return []
        return self.device.suggest(line)

    # ---------- handler 注册 ----------
    def register(self, path: str, fn) -> None:
        """按完整命令路径注册：register("display ap all", fn)。"""
        self.device.handlers[path.lower()] = _adapt(fn)

    def bind_methods(self, obj, prefix: str = "cmd_") -> int:
        """把对象上 cmd_xxx 形式的方法自动注册成 handler。

        cmd_display_ap_all  ->  "display ap all"

        方法可以写成 cmd_xxx(self)、cmd_xxx(self, node)、cmd_xxx(self, node, tokens)，
        参数个数自适应。返回注册条数。
        """
        count = 0
        for name in dir(obj):
            if not name.startswith(prefix):
                continue
            try:
                fn = getattr(obj, name)
            except Exception:
                continue
            if not callable(fn):
                continue
            path = name[len(prefix):].replace("_", " ")
            self.register(path, fn)
            count += 1
        return count

    # ---------- 树外的旧命令（迁移期兜底）----------
    def register_extra(self, path: str, fn) -> None:
        """命令树里没有、但设备已经实现的命令。"""
        self.extra[path.lower()] = _adapt(fn)

    def _lookup_extra(self, line: str):
        toks = (line or "").strip().split()
        for i in range(len(toks), 0, -1):
            fn = self.extra.get(" ".join(toks[:i]).lower())
            if fn:
                return fn
        return None
