# -*- coding: utf-8 -*-
"""工程台面风格的终端配色 + 语法高亮。

石墨色屏幕、暖白正文、低饱和语义色；不再使用 MobaXterm 的霓虹配色。
只负责 Tk Text 的配色和正则高亮，不碰 pyte/websocket。
两个终端入口（独立 ConsoleWin、设备设置的“命令行”tab）共用。
"""
import re

# 深色终端屏幕：中性石墨底 + 暖白字，长时间读配置不刺眼。
BG = "#111315"
FG = "#E4E1DA"
CURSOR = "#D8D5CD"
SELECT_BG = "#2E536B"
SELECT_FG = "#F4F1EA"

# 低饱和语义色：在深色屏幕上保持 4.5:1 以上对比，但不像霓虹灯。
# 颜色只表达语义：提示符、地址、链接、错误、警告、成功。
IP_COLOR = "#D9AE78"
URL_COLOR = "#7FB8B2"
ERROR_COLOR = "#E08379"
WARNING_COLOR = "#D8BC7C"
OK_COLOR = "#8DBE96"
PROMPT_COLOR = "#8FB3D1"

# 旧版本默认的 MobaXterm 纯黑/品红配色，用于无损迁移已保存的设置。
LEGACY_DEFAULT_FG = "#ECECEC"
LEGACY_DEFAULT_BG = "#000000"

# pyte 的 16 个 ANSI 前景色，同样改为暖石墨体系，避免设备彩色回显
# 把整屏变成红绿黄蓝的霓虹灯。顺序与 SGR 30-37 / 90-97 一致。
ANSI_COLORS = (
    "#111315", "#C97A73", "#7FAE86", "#C9AE74",
    "#7C9FC0", "#B38DAE", "#78B0B0", "#D8D5CD",
    "#7B7E80", "#E08D82", "#91C59A", "#DCC182",
    "#93B7D8", "#C9A4C4", "#8FC7C6", "#F0EDE5",
)


def migrate_legacy_colors(data):
    """把旧版本的默认终端配色迁移到新主题；用户改过的颜色不动。"""
    if not isinstance(data, dict):
        return data
    fg = str(data.get("cli_fg") or "").upper()
    bg = str(data.get("cli_bg") or "").upper()
    if fg == LEGACY_DEFAULT_FG and bg == LEGACY_DEFAULT_BG:
        data["cli_fg"] = FG
        data["cli_bg"] = BG
    return data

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
    """把 Text 配成暖石墨终端配色，并注册高亮用的 tag。"""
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
    # URL 最后注册，优先级最高：URL 里的 IP 保持链接色下划线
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
