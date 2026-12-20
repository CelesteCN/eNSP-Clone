# -*- coding: utf-8 -*-
"""MobaXterm 风格的终端外观 + 语法高亮。

只负责 Tk Text 的配色和正则高亮，不碰 pyte/websocket。
两个终端入口（独立 ConsoleWin、设备设置的“命令行”tab）共用。
"""
import re

# MobaXterm 默认配色（来自 MobaXterm.ini 的 [Colors]）
BG = "#000000"
FG = "#ECECEC"
CURSOR = "#B4B4C0"
SELECT_BG = "#264F78"
SELECT_FG = "#FFFFFF"

# 语法高亮颜色：IP/MAC 的品红紫是从 MobaXterm 截图里取的色值
IP_COLOR = "#FF36FF"
URL_COLOR = "#36FFFF"
ERROR_COLOR = "#FF6060"
WARNING_COLOR = "#FFFF36"
OK_COLOR = "#60FF60"
PROMPT_COLOR = "#6060FF"

FONT_FAMILY = "Consolas"
FONT_SIZE = 10

TAGS = ("syn_prompt", "syn_url", "syn_mac", "syn_ip",
        "syn_err", "syn_warn", "syn_ok")

# 行首的 VRP 提示符：<R1>、[R1]、[R1-GigabitEthernet0/0/1]
_RE_PROMPT = re.compile(
    r"^(?:<[A-Za-z][A-Za-z0-9_.-]*>|\[[A-Za-z][A-Za-z0-9_.-]*(?:-[^\]\s]+)?\])")
# IPv4：只取点分四段，后面跟着的 /24 或空格 24 不上色
_RE_IP = re.compile(
    r"(?<![\d.])(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
    r"(?:\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}(?![\d.])")
# MAC：华为 00E0-FCD1-0C78 / 00e0.fcd1.0c78，思科 00:e0:fc:d1:0c:78
_RE_MAC = re.compile(
    r"\b(?:[0-9A-Fa-f]{4}[-.]){2}[0-9A-Fa-f]{4}\b"
    r"|\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")
_RE_URL = re.compile(r"\b(?:https?|ftp)://[^\s<>\"']+", re.IGNORECASE)
_RE_KEYWORDS = re.compile(
    r"\b(?:(?P<syn_err>error|errors|failed|failure|denied|invalid|"
    r"unrecognized|unreachable|timeout|timed\s+out|abort(?:ed)?|down|"
    r"disabled)"
    r"|(?P<syn_warn>warning|warnings|warn|caution|notice)"
    r"|(?P<syn_ok>up|ok|success|successful|succeeded|enabled|active|"
    r"connected|accepted|allowed|passed))\b",
    re.IGNORECASE)

_RULES = (
    ("syn_mac", _RE_MAC),
    ("syn_ip", _RE_IP),
    ("syn_url", _RE_URL),
)


def configure(widget, font=None, bg=BG, fg=FG,
              font_family=FONT_FAMILY, font_size=FONT_SIZE):
    """把 Text 配成 MobaXterm 配色，并注册高亮用的 tag。"""
    widget.configure(
        bg=bg, fg=fg, insertbackground=CURSOR, insertwidth=2,
        selectbackground=SELECT_BG, selectforeground=SELECT_FG,
        font=font if font is not None else (font_family, font_size))
    widget.tag_configure("syn_prompt", foreground=PROMPT_COLOR)
    widget.tag_configure("syn_err", foreground=ERROR_COLOR)
    widget.tag_configure("syn_warn", foreground=WARNING_COLOR)
    widget.tag_configure("syn_ok", foreground=OK_COLOR)
    widget.tag_configure("syn_mac", foreground=IP_COLOR)
    widget.tag_configure("syn_ip", foreground=IP_COLOR)
    # URL 最后注册，优先级最高：URL 里的 IP 保持青色下划线
    widget.tag_configure("syn_url", foreground=URL_COLOR, underline=True)


def clear(widget):
    for tag in TAGS:
        try:
            widget.tag_remove(tag, "1.0", "end")
        except Exception:
            pass


def apply(widget, enabled=True, raise_tags=()):
    """按行扫描 Text 内容并打高亮 tag。

    enabled=False 时只清掉旧 tag。连续输出时每帧调用，430 行以内够快。
    """
    clear(widget)
    if not enabled:
        return
    try:
        data = widget.get("1.0", "end-1c")
    except Exception:
        return
    if not data:
        return
    for lineno, line in enumerate(data.split("\n"), start=1):
        if not line:
            continue
        # 行首提示符：<R1> / [R1] / [R1-GigabitEthernet0/0/1]
        if line[0] in "<[":
            m = _RE_PROMPT.match(line)
            if m:
                try:
                    widget.tag_add("syn_prompt", f"{lineno}.0",
                                   f"{lineno}.{m.end()}")
                except Exception:
                    pass
        if "://" in line:
            _tag_matches(widget, lineno, "syn_url", _RE_URL, line)
        if "." in line:
            _tag_matches(widget, lineno, "syn_ip", _RE_IP, line)
        if ":" in line or "-" in line:
            _tag_matches(widget, lineno, "syn_mac", _RE_MAC, line)
        for m in _RE_KEYWORDS.finditer(line):
            tag = m.lastgroup
            if tag:
                try:
                    widget.tag_add(tag, f"{lineno}.{m.start()}",
                                   f"{lineno}.{m.end()}")
                except Exception:
                    pass
    for tag in raise_tags:
        try:
            widget.tag_raise(tag)
        except Exception:
            pass


def _tag_matches(widget, lineno, tag, rgx, line):
    for m in rgx.finditer(line):
        try:
            widget.tag_add(tag, f"{lineno}.{m.start()}",
                           f"{lineno}.{m.end()}")
        except Exception:
            pass
