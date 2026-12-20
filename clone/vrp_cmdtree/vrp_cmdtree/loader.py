# -*- coding: utf-8 -*-
"""命令树仓库：懒加载 + gzip + LRU + 「基础树 / 设备族树」合并。

内存思路
--------
* 一棵完整 VRP 命令树大约几百 KB（gzip 后），远小于一个 VRP 虚拟机；
* 按「设备族」存成独立文件，只有真的打开该设备控制台时才加载；
* 同一时刻只保留最近 N 棵树（LRU），关掉控制台即可回收；
* 所有型号共用一棵 VRP 基础树，每个族只存差异。

型号 -> 族的映射放在 models.json（纯数据，可直接改）：
    {"exact": {"AR6700": "ar", ...}, "prefix": [{"prefix": "S", "family": "s"}]}
新增型号改一行 JSON 即可，不用重新编译命令树。
"""

import json
import os
import shutil
from collections import OrderedDict
from typing import Dict, List, Optional

from .model import CommandTree, View


class TreeStore:
    def __init__(self, root: str, max_cached: int = 4, base_model: str = "_base",
                 models_file: str = ""):
        self.root = root
        self.max_cached = max_cached
        self.base_model = base_model
        self.models_file = models_file or os.path.join(root, "models.json")
        self._cache: "OrderedDict[str, CommandTree]" = OrderedDict()
        self._models: Optional[dict] = None
        os.makedirs(root, exist_ok=True)

    # ---------- 路径 ----------
    def path(self, name: str) -> str:
        return os.path.join(self.root, name.replace("/", "_") + ".json.gz")

    def exists(self, name: str) -> bool:
        return os.path.exists(self.path(name))

    def list_models(self) -> List[str]:
        out = []
        for fn in sorted(os.listdir(self.root)):
            if fn.endswith(".json.gz"):
                out.append(fn[: -len(".json.gz")])
        return out

    # ---------- 型号 -> 族 ----------
    def models(self) -> dict:
        if self._models is None:
            self._models = self._load_models()
        return self._models

    def _load_models(self) -> dict:
        default = {"exact": {}, "prefix": []}
        if not os.path.exists(self.models_file):
            return default
        try:
            with open(self.models_file, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return default
        data.setdefault("exact", {})
        data.setdefault("prefix", [])
        return data

    def reload_models(self) -> dict:
        """改了 models.json 之后调用，重新读映射表。"""
        self._models = None
        return self.models()

    def resolve_model(self, model: str) -> Optional[str]:
        """型号 / 设备类型 -> 设备族 key。

        查找顺序：精确型号表 -> 设备库（货架）类型表 -> 前缀规则。
        设备库类型也算一等公民：App 里通常是先拖类型再选型号，
        所以只给 "S" / "CE" / "USG" 这种类型名也要能取到树。
        """
        m = (model or "").strip()
        if not m:
            return None
        cfg = self.models()
        low = m.lower()
        exact = cfg.get("exact") or {}
        if m in exact:
            return exact[m]
        for k, v in exact.items():
            if k.lower() == low:
                return v
        palette = cfg.get("_palette") or {}
        if m in palette:
            return palette[m]
        for k, v in palette.items():
            if k.lower() == low:
                return v
        for rule in cfg.get("prefix") or []:
            pfx = (rule.get("prefix") or "").lower()
            if pfx and low.startswith(pfx):
                return rule.get("family")
        return None

    def is_no_cli(self, model: str) -> bool:
        """该类型/型号是不是没有命令行（例如 CLOUD 虚拟网段设备）。"""
        m = (model or "").strip()
        if not m:
            return False
        low = m.lower()
        return any(str(x).lower() == low for x in (self.models().get("_no_cli") or []))

    # ---------- 存取 ----------
    def save(self, tree: CommandTree, name: str) -> str:
        p = self.path(name)
        tree.save(p)
        self._cache[name] = tree
        self._cache.move_to_end(name)
        while len(self._cache) > self.max_cached:
            self._cache.popitem(last=False)
        return p

    def load(self, name: str) -> Optional[CommandTree]:
        if name in self._cache:
            self._cache.move_to_end(name)
            return self._cache[name]
        p = self.path(name)
        if not os.path.exists(p):
            return None
        tree = CommandTree.load(p)
        self._cache[name] = tree
        while len(self._cache) > self.max_cached:
            self._cache.popitem(last=False)
        return tree

    def load_with_base(self, name: str) -> Optional[CommandTree]:
        """基础树 + 指定增量树。

        注意：必须**深拷贝**基础树再合并。merge() 会原地改 View 的 children，
        直接共享缓存里的基础树对象会导致「先加载 AC 的树，交换机树上就冒出
        display ap / capwap / wlan」这种串味。
        """
        own = self.load(name)
        base = self.load(self.base_model)
        if own is None:
            return base
        if base is None:
            return own
        cloned = CommandTree(base.model, base.version,
                             {k: View.from_dict(v.to_dict()) for k, v in base.views.items()})
        return cloned.merge(own)

    def load_for_model(self, model: str) -> Optional[CommandTree]:
        """按**设备型号或设备类型**取树：基础树 + 所属设备族的增量树。

        这是设备侧应该用的入口：调用方只知道型号（S6730H-V2）或
        设备库类型（S / CE / USG ...），映射交给 models.json。
        没有命令行的设备（如 CLOUD）返回 None。
        """
        if self.is_no_cli(model):
            return None
        fam = self.resolve_model(model)
        if fam is None:
            return self.load(self.base_model)
        return self.load_with_base(fam)

    def family_of(self, model: str) -> Optional[str]:
        return self.resolve_model(model)

    def unload(self, name: Optional[str] = None) -> None:
        if name is None:
            self._cache.clear()
        else:
            self._cache.pop(name, None)

    def stats(self) -> Dict[str, int]:
        return {
            "cached": len(self._cache),
            "max_cached": self.max_cached,
            "trees_on_disk": len(self.list_models()),
        }

    # ---------- 维护 ----------
    def install_models_json(self, src: str) -> str:
        """把型号映射表复制进仓库目录。"""
        if not os.path.exists(src):
            return self.models_file
        shutil.copyfile(src, self.models_file)
        self._models = None
        return self.models_file
