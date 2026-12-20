# -*- coding: utf-8 -*-
"""Phase 2 help profile：只读的帮助树。

``cmdtree_help/`` 由 ``tools/build_help_trees.py`` 生成，和执行树
``cmdtree/`` 分离。这里只负责加载、应用 ``[common]`` 作用域，绝不执行命令。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parent.parent)
_TREE_DIR = os.path.join(_ROOT, "vrp_cmdtree")
if _TREE_DIR not in sys.path:
    sys.path.insert(0, _TREE_DIR)

from vrp_cmdtree.loader import TreeStore
from vrp_cmdtree.scope import CommonBlock, merge_common
from vrp_cmdtree.status import StatusEntry, apply_status, counts


class HelpTreeStore(TreeStore):
    """带 common 作用域的 help 树仓库。"""

    def __init__(self, root: str, max_cached: int = 4):
        super().__init__(root, max_cached=max_cached)
        self.blocks: list[CommonBlock] = []
        self.status_entries: list[StatusEntry] = []
        p = os.path.join(root, "common.json")
        if os.path.exists(p):
            try:
                raw = json.loads(Path(p).read_text(encoding="utf-8"))
                self.blocks = [CommonBlock.from_dict(x) for x in raw]
            except Exception:
                self.blocks = []
        sp = os.path.join(root, "status.json")
        if os.path.exists(sp):
            try:
                raw = json.loads(Path(sp).read_text(encoding="utf-8"))
                self.status_entries = [StatusEntry.from_dict(x) for x in raw]
            except Exception:
                self.status_entries = []

    def load_for_model(self, model: str):
        tree = super().load_for_model(model)
        if tree is None:
            return None
        fam = self.family_of(model) or ""
        tree, _conflicts = merge_common(tree, self.blocks, model, fam)
        apply_status(tree, self.status_entries, model)
        return tree


HELP_ROOT = os.path.join(_TREE_DIR, "cmdtree_help")
try:
    HELP_STORE = HelpTreeStore(HELP_ROOT)
    HELP_ERROR = ""
except Exception as e:       # 没有编译 help 树时静默退回执行树
    HELP_STORE = None
    HELP_ERROR = str(e)
