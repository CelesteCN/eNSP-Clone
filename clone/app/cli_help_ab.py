# -*- coding: utf-8 -*-
"""帮助显示选项（M8 起旧 old/shadow 模式已退役）。

``CLI_HELP_VALUES=1`` 控制参数位候选是否显示动态值；静态命令定义、
帮助与补全都只走命令树/help 树，不再读取旧帮助表，也没有回滚到旧表的
环境开关（旧路径已删除）。
"""

from __future__ import annotations

import os


def show_values() -> bool:
    return (os.environ.get("CLI_HELP_VALUES") or "0").strip().lower() in (
        "1", "true", "yes", "on")
