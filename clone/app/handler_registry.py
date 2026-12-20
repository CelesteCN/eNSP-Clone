# -*- coding: utf-8 -*-
"""M4：handler 注册表。

命令树只负责“这行命令合不合法”，真正干活的函数按 handler_id 注册在这里。
迁移期旧视图分发器作为一个名为 ``legacy`` 的 handler 适配进来，等 M5/M8
把它拆成逐条命令的 handler。
"""

from __future__ import annotations

import inspect
from typing import Callable, Dict, Optional


def _adapt(fn: Callable) -> Callable:
    """把不同参数个数的旧方法包成统一的 (dev, node, tokens) 签名。"""
    try:
        n = len(inspect.signature(fn).parameters)
    except (TypeError, ValueError):
        n = 2

    def _call(dev, node, tokens):
        if n <= 0:
            return fn()
        if n == 1:
            return fn(node)
        if n == 2:
            return fn(node, tokens)
        return fn(dev, node, tokens)

    return _call


class HandlerRegistry:
    """handler_id -> 可调用对象，同时维护 ``命令路径 -> handler``。

    执行查找（``DeviceCLI._lookup_handler``）通过 ``get(path)`` 查路径；
    ``get(handler_id)`` 也能查 ID，所以可以当作普通 dict 使用。
    """

    def __init__(self) -> None:
        self._handlers: Dict[str, Callable] = {}
        self._paths: Dict[str, Callable] = {}
        self._sources: Dict[str, str] = {}

    def register(self, handler_id: str, fn: Callable, source: str = "") -> None:
        if not handler_id or not callable(fn):
            raise ValueError("handler_id 和可调用对象都不能为空")
        self._handlers[handler_id] = _adapt(fn)
        self._sources[handler_id] = source

    def register_path(self, path: str, handler_id: str) -> None:
        """把命令路径指向已注册的 handler_id（用于带连字符的别名）。"""
        fn = self.resolve(handler_id)
        if fn is not None:
            self._paths[path.lower()] = fn

    def set_path(self, path: str, adapter: Callable) -> None:
        """给命令路径挂一个适配器；不改 handler_id 表本身。"""
        if callable(adapter):
            self._paths[(path or "").lower()] = _adapt(adapter)

    def bind_methods(self, obj, prefix: str = "cmd_") -> int:
        count = 0
        for name in dir(obj):
            if not name.startswith(prefix):
                continue
            try:
                fn = getattr(obj, name)
            except Exception:
                continue
            if callable(fn):
                self.register(name, fn, source=type(obj).__name__)
                path = name[len(prefix):].replace("_", " ").lower()
                self._paths[path] = self._handlers[name]
                count += 1
        return count

    # ---------- dict 兼容：供 DeviceCLI / VrpDevice 直接查 handler ----------
    def get(self, key: str, default=None):
        k = (key or "").lower()
        if k in self._paths:
            return self._paths[k]
        return self._handlers.get(key, default)

    def __getitem__(self, key: str):
        fn = self.get(key)
        if fn is None:
            raise KeyError(key)
        return fn

    def __setitem__(self, key: str, fn: Callable) -> None:
        if callable(fn):
            self._paths[(key or "").lower()] = _adapt(fn)

    def __contains__(self, key: str) -> bool:
        return key in self._handlers or (key or "").lower() in self._paths

    def __iter__(self):
        return iter(sorted(self._paths))

    def resolve(self, handler_id: str) -> Optional[Callable]:
        return self._handlers.get(handler_id)

    def has(self, handler_id: str) -> bool:
        return handler_id in self._handlers

    def ids(self):
        return sorted(self._handlers)

    def source_of(self, handler_id: str) -> str:
        return self._sources.get(handler_id, "")
