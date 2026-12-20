# -*- coding: utf-8 -*-
"""vrp_cmdtree —— 华为 VRP 命令树工具包。

把 VRP 的 ? 帮助当成「数据」来管理：
  * model.py   命令树数据模型（视图 / 节点 / 参数位）+ JSON 存取 + ? 渲染
  * console.py 极简 TCP 控制台客户端（eNSP 类模拟器的设备控制台就是 TCP 口）
  * harvest.py 递归 ? 采集器：从任意一台真机/镜像设备扒出完整命令树
  * device.py  运行时：把命令树绑到设备上，驱动 ? 提示、解析、视图跳转、派发
  * spec.py    手工维护命令的 DSL（一个型号没有镜像时，用它补差异）
  * loader.py  懒加载 / gzip / LRU / 「基础树 + 型号增量」合并
"""

from .model import CommandTree, Node, Slot, View, normalize_prompt
from .device import VrpDevice
from .loader import TreeStore

__all__ = [
    "CommandTree",
    "Node",
    "Slot",
    "View",
    "normalize_prompt",
    "VrpDevice",
    "TreeStore",
]

__version__ = "0.1.0"
