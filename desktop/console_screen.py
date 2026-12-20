# -*- coding: utf-8 -*-
"""把 pyte 的终端屏幕按窗口大小重建。

pyte 的 ``HistoryScreen.resize`` 在缩小时只是从顶部删除行，而且不会把这些行
放进 scrollback；如果窗口先放大再缩小，屏幕缓冲区会被清空，渲染出来就是
「上半屏旧输出 + 中间一大段空白 + 底部新提示符」。

这里不调用 ``resize``，而是把当前历史 + 可见行取出来，按新尺寸重新建一个
``HistoryScreen`` 再把文本喂回去，滚动内容保持连续。
"""

from __future__ import annotations

import pyte


def screen_lines(screen) -> list[str]:
    cols = screen.columns
    hist = ["".join(l[x].data for x in range(cols)).rstrip()
            for l in screen.history.top]
    # 当前 pyte 的 display 已经是 List[str]；历史行是字符 dict。
    disp = [l.rstrip() for l in screen.display]
    return hist + disp


def rebuild(screen, rows: int, cols: int, history: int = 1000):
    """返回 (screen, stream)：内容按新尺寸重排，尾部空行丢掉。"""
    lines = screen_lines(screen)
    while lines and not lines[-1].strip():
        lines.pop()
    new = pyte.HistoryScreen(cols, rows, history=max(int(history), 500))
    stream = pyte.Stream(new)
    if lines:
        stream.feed("\r\n".join(lines))
    return new, stream
