#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""eNSP 克隆 - 自用 Windows 桌面版（原生 Tk 界面 + WSL Docker 后端）"""
import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

import device_settings
import console_screen
import terminal_style

import pyte

try:
    import topo_import          # eNSP .topo -> 本项目场景
    import topo_export          # 本项目场景 -> eNSP .topo
    import print_render         # 拓扑渲染成图片（打印用）
    import pcap_view            # 内置抓包查看器
except Exception:              # 打包漏了也不能整个界面起不来
    topo_import = None
    topo_export = None
    print_render = None
    pcap_view = None

import urllib.request
import urllib.error

import wsl_runtime
import app_paths
import license_docs

try:
    import ctypes
    ctypes.windll.user32.SetProcessDPIAware()
except Exception:
    pass

BASE = "http://127.0.0.1:8010"
LAST_ERROR = {"text": "", "at": 0.0}
ERROR_HOOK = None          # 界面注册的回调：接口失败时把原因显示出来
DATA_ROOT = app_paths.data_root()
SETTINGS_PATH = DATA_ROOT / "settings.json"
CAPTURES_DIR = DATA_ROOT / "captures"
LABS_DIR = DATA_ROOT / "labs"
PRINT_DIR = DATA_ROOT / "work" / "print"
PAPER_DIR = DATA_ROOT / "paper"
LOGS_DIR = DATA_ROOT / "logs"

# ---- 画布常量（只在这里改，别再散落） ----
AP_COVER_RADIUS = 380      # AP 光圈半径的兜底值；实际用后端 /api/state 下发的 cover_radius
                           # （定义在 clone/app/catalog.py，只留一处）
GRID_STEP_DEFAULT = 100    # 网格步长默认值
DEV_ICON_BASE = 56         # 图标绘制基础尺寸（超采样前）
DEV_ICON_SIZE = 76         # 画布上图标显示尺寸
DEV_HIT_X = 52             # 图标点击命中：横向半宽

DEFAULT_SETTINGS = {
    "language": "中文",
    "show_device_label": True,      # 显示设备名
    "show_device_model": False,     # 显示设备型号（eNSP 默认只显示名字）
    "show_iface_label": True,       # 总显示接口标签
    "grid_visible": True,
    "grid_step": GRID_STEP_DEFAULT,
    "snap": True,                   # 自动对齐
    "background": "",               # 背景图片
    "background_stretch": False,
    "work_w": 2000,
    "work_h": 2000,
    "cli_log": True,                # 记录日志
    "cli_lines": 200,               # 显示行数
    "cli_path": str(LOGS_DIR),
    "cli_alpha": 1.0,               # 不透明
    "cli_font_family": "Consolas",
    "cli_font_size": 10,
    "cli_font_style": "Normal",
    "cli_fg": terminal_style.FG,
    "cli_bg": terminal_style.BG,
    "text_font_family": "Consolas",
    "text_font_size": 10,
    "text_font_style": "Normal",
    "text_fg": "#000000",
    "text_bg": "#90ee90",
    "mem_protect": True,
    "mem_floor": 50,
    "auto_update": False,
    "backend_idle_minutes": 10,     # 无运行设备时自动释放专用 WSL 后端的空闲分钟数，0=关闭
    "wireshark": "",
    "vlc": "",
    "virtualbox": "",
    "local_ip": "127.0.0.1",
    "local_port": 8010,
    "remote_servers": [],           # [[ip, port], ...]
}

TEXT_BOX_WIDTH = 320        # 文本框自动换行宽度

# ---- 界面令牌（中性灰底盘 + 单一蓝色 + 状态色）----
TOOLBAR_BG = "#f4f6f8"
MENUBAR_BG = "#fafbfc"
PANEL_BG = "#fbfcfd"
PANEL_HEAD = "#eef2f6"
PANEL_LINE = "#d5dde5"
SEP_LINE = "#c6d0da"
TOOL_HOVER = "#e3ebf3"
TOOL_PRESS = "#d5e0ec"
TEXT_MAIN = "#1f2a35"
TEXT_SUB = "#55636f"
TEXT_MUT = "#6b7a89"
TEXT_DIS = "#a5b0ba"
LINK_IDLE = "#4a7fb5"
LINK_HOVER = "#2f6fb3"
LINK_SEL = "#1f6fd0"
SEL_BLUE = "#1f6fd0"
GRID_MINOR = "#e9eff5"
GRID_MAJOR = "#dbe4ec"
STATE_RUN = "#2ea043"
STATE_START = "#d99518"
STATE_STOP = "#8b98a5"
STATE_ERR = "#c94a4a"
COVER_RING = "#cfe0f2"
COVER_FILL = "#f2f7fc"

# ---- 终端窗口令牌（暖石墨机壳 + 暖白文字 + 低饱和语义色）----
CONSOLE_CHROME = "#17191C"
CONSOLE_BAR = "#1C1F22"
CONSOLE_TAB = "#24282C"
CONSOLE_RECESS = "#111315"
CONSOLE_LINE = "#2E3237"
CONSOLE_BORDER = "#34383D"
CONSOLE_HOVER = "#2A2E32"
CONSOLE_TEXT = "#E4E1DA"
CONSOLE_TEXT_SUB = "#B4B0A6"
CONSOLE_TEXT_MUT = "#9D9990"
CONSOLE_ACCENT = "#4C8FD6"
CONSOLE_OK = "#7FB38A"
CONSOLE_WARN = "#D0A45C"

# 界面基准尺寸（逻辑像素，实际按 DPI 缩放）
TOOLBAR_H = 38
TOOL_ICON = 24
TOOL_BTN = 32
SHELF_W = 200
SHELF_ICON = 28
SHELF_ROW = 34

HERE = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
ASSETS = HERE / "assets"


def _load_offline_profiles():
    """离线兜底表由 tools/sync_offline_profiles.py 从 Profile 生成（DEF-009）。"""
    try:
        data = json.loads((HERE / "offline_profiles.json").read_text(
            encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


_OFFLINE = _load_offline_profiles()
# 没有后端时用的设备表：端口数/接口前缀/port_base 全部来自离线 Profile 文件
LOCAL_CATALOG = {
    key: {k: val[k] for k in ("label", "ports", "if_prefix", "port_base")
          if k in val}
    for key, val in (_OFFLINE.get("catalog") or {}).items()
}


def _offline_iface_spec():
    out = {}
    for key, raw in (_OFFLINE.get("iface_spec") or {}).items():
        try:
            out[key] = (str(raw[0]), int(raw[1]), int(raw[2]),
                        list(raw[3] or []))
        except Exception:
            continue
    return out


START_BACKEND = "bash /opt/ensp-clone/scripts/start_all.sh"


def api(path, method="GET", data=None, timeout=30):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(
        BASE + path, data=body, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as f:
            raw = f.read().decode("utf-8", "replace")
            LAST_ERROR["text"] = ""
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        try:
            detail = e.read().decode("utf-8", "replace").strip()[:160]
        except Exception:
            detail = ""
        LAST_ERROR["text"] = f"{method} {path} → HTTP {e.code} {detail}".strip()
        LAST_ERROR["at"] = time.time()
        _fire_error(LAST_ERROR["text"])
        return None
    except Exception as e:
        LAST_ERROR["text"] = f"{method} {path} → {e}"
        LAST_ERROR["at"] = time.time()
        _fire_error(LAST_ERROR["text"])
        return None


def _fire_error(text):
    """把失败原因交给界面（没有界面就只记在 LAST_ERROR 里）。"""
    if ERROR_HOOK is None:
        return
    try:
        ERROR_HOOK(text)
    except Exception:
        pass


def examples_dir(settings=None):
    """返回示例拓扑目录：环境变量/设置覆盖，或数据目录/源码旁 examples，最后回退用户主目录。"""
    env = os.environ.get("ENSP_CLONE_EXAMPLES_DIR", "").strip()
    if env:
        return Path(env)
    st = settings if isinstance(settings, dict) else load_settings()
    val = str(st.get("examples_dir") or "").strip()
    if val:
        return Path(val)
    for cand in (DATA_ROOT / "examples",
                 Path(__file__).resolve().parent.parent / "examples"):
        if cand.is_dir():
            return cand
    return Path.home()


def bootstrap_password(settings=None):
    """模拟设备首次启动的设置密码：环境变量/设置优先，未配置时每次会话随机生成。"""
    env = os.environ.get("ENSP_CLONE_VRP_INIT_PASSWORD", "").strip()
    if env:
        return env
    st = settings if isinstance(settings, dict) else {}
    val = str(st.get("vrp_init_password") or "").strip()
    if val:
        return val
    return "Vrp" + secrets.token_hex(5) + "!"


def wireshark_path(settings=None):
    """找本机的 Wireshark：先用设置里填的，再找常见安装位置。"""
    if settings:
        custom = (settings.get("wireshark") or "").strip()
        if custom and Path(custom).is_file():
            return custom
    cands = [
        Path(r"C:\Program Files\Wireshark\Wireshark.exe"),
        Path(r"C:\Program Files (x86)\Wireshark\Wireshark.exe"),
        Path(r"D:\Program Files\Wireshark\Wireshark.exe"),
    ]
    for p in cands:
        if p.is_file():
            return str(p)
    found = shutil.which("wireshark")
    return found or ""


def load_settings():
    """读设置（缺项用默认值补）。"""
    data = dict(DEFAULT_SETTINGS)
    try:
        if SETTINGS_PATH.is_file():
            saved = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                data.update(saved)
    except Exception:
        pass
    terminal_style.migrate_legacy_colors(data)
    return data


def save_settings(data):
    try:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
    except Exception:
        pass


def backend_alive(timeout=2):
    if os.environ.get("ENSP_NO_BACKEND") == "1":
        return False
    return api("/api/state", timeout=timeout) is not None


def start_backend_async(on_ok):
    """通过运行管理器拉起专用 WSL 发行版后台，界面不阻塞；成功后回调 on_ok()。"""
    if os.environ.get("ENSP_NO_BACKEND") == "1":
        return
    wsl_runtime.start_backend_async(on_ok, on_fail=_fire_error, on_warn=_fire_error)


HELP_TEXT = """eNSP 克隆 — 使用说明

【放置设备】
  左侧点设备图标 → 在画布上点一下放置。

【连线】
  1. 点工具栏「连线」
  2. 点第一台设备 → 弹窗选接口
  3. 点第二台设备 → 弹窗选接口
  已占用的接口显示「已占用 -> 对端设备」，不能选。
  线两端会标出接口名；右键线可以删除。
  两端都在运行时，改线后需要重启设备才生效（会提示）。

【启动 / 停止】
  工具栏「启动全部 / 停止全部」，或右键单台设备。
  VRP 起来约 90 秒，状态栏会显示「VRP 就绪 3/6」，设备点是黄色=启动中。

【控制台】
  双击设备打开黑框控制台，直接敲华为命令。
  改完配置记得 commit，再 save。

【选择与编辑】
  空白处拖动 = 框选；Shift+单击 = 加选；框选后拖动可整组移动。
  Delete 删除选中设备；右键设备可设置、查看接口、复制配置、抓包。

【抓包】
  工具 → 正在抓包 可看/停止；右键设备 → 抓包… 选端口。
  pcap 存到数据目录下的 captures（可用 ENSP_CLONE_DATA_DIR 覆盖），可自动用 Wireshark 打开。

【拓扑文件】
  .topo 是原版 eNSP 的格式，可直接打开/导出；导入后会归档到数据目录下的 labs。
  另存为实验 / 打开实验 用来管理自己的实验。

【快捷键】
  Ctrl+N / Ctrl+O / Ctrl+S    新建 / 打开 / 保存
  Ctrl+C / Ctrl+V             复制 / 粘贴设备
  Delete                      删除选中
  F5 / F6                     启动全部 / 停止全部
  F2                          设备属性
  Ctrl+滚轮                    缩放
  Esc                         回到选择模式
"""


class TabBook(tk.Frame):
    """老式页签（像 eNSP）：一排带方框的按钮，选中那个变白，下面是内容区。"""

    def __init__(self, master, **kw):
        super().__init__(master, **kw)
        self.bar = tk.Frame(self, bg="#dfe8f2")
        self.bar.pack(fill="x")
        self.body = tk.Frame(self, bg="#f0f0f0")
        self.body.pack(fill="both", expand=True)
        self.var = tk.IntVar(value=0)
        self.pages = []
        self.btns = []

    def add(self, frame, text=""):
        i = len(self.pages)
        rb = tk.Radiobutton(self.bar, text=text, indicatoron=0, variable=self.var, value=i,
                            command=lambda i=i: self.select(i),
                            relief="raised", bd=1, padx=16, pady=4,
                            bg="#eef3f8", activebackground="#ffffff",
                            selectcolor="#ffffff", cursor="hand2",
                            font=("Microsoft YaHei", 9))
        rb.pack(side="left", padx=(0, 2), pady=4)
        self.pages.append(frame)
        self.btns.append(rb)
        if i == 0:
            frame.pack(fill="both", expand=True)
        return frame

    def select(self, i):
        for j, f in enumerate(self.pages):
            if j == i:
                f.pack(fill="both", expand=True)
            else:
                f.pack_forget()
        try:
            self.var.set(i)
        except Exception:
            pass

    def index(self, what="end"):
        return len(self.pages) - 1 if what == "end" else 0


class Tooltip:
    """鼠标停留一会儿就在控件下方弹出的小提示（样式照 eNSP）。"""

    def __init__(self, widget, text, delay=400):
        self.widget = widget
        self.text = text
        self.delay = delay
        self._after = None
        self._tip = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self.hide, add="+")
        widget.bind("<ButtonPress>", self.hide, add="+")

    def _schedule(self, _ev=None):
        self.hide()
        self._after = self.widget.after(self.delay, self.show)

    def show(self):
        if self._tip is not None or not self.text:
            return
        try:
            x = self.widget.winfo_rootx()
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 2
        except Exception:
            return
        tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        tip.configure(bg="#5a5a5a")
        tk.Label(tip, text=self.text, bg="#ffffe1", fg="#000000",
                 font=("Microsoft YaHei", 9), padx=6, pady=2,
                 bd=0, justify="left").pack(padx=1, pady=1)
        tip.update_idletasks()
        w = tip.winfo_width()
        sw = self.widget.winfo_screenwidth()
        if x + w > sw:
            x = sw - w - 4
        tip.wm_geometry(f"+{x}+{y}")
        self._tip = tip

    def hide(self, _ev=None):
        if self._after is not None:
            try:
                self.widget.after_cancel(self._after)
            except Exception:
                pass
            self._after = None
        if self._tip is not None:
            try:
                self._tip.destroy()
            except Exception:
                pass
            self._tip = None


class DarkScrollbar(tk.Canvas):
    """终端专用的窄深色滚动条（Tk 原生 Scrollbar 在 Windows 上会亮白）。"""

    def __init__(self, master, command=None, width=15, bg=None):
        self.bg_color = bg or terminal_style.BG
        super().__init__(master, width=width, bg=self.bg_color, bd=0,
                         highlightthickness=0)
        self.command = command
        self.first = 0.0
        self.last = 1.0
        self._drag_y = None
        self._drag_first = 0.0
        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", lambda _e: setattr(self, "_drag_y", None))
        self.bind("<MouseWheel>", self._on_wheel)

    def set(self, first, last):
        try:
            self.first = float(first)
            self.last = float(last)
        except Exception:
            self.first, self.last = 0.0, 1.0
        self._draw()

    def _geom(self):
        w = max(int(self.winfo_width()), 15)
        h = max(int(self.winfo_height()), 1)
        span = max(self.last - self.first, 0.0)
        thumb = max(30, int(span * h))
        if span >= 0.999:
            thumb = h
        top = int(self.first * h)
        top = max(0, min(top, max(h - thumb, 0)))
        return w, h, top, thumb, span

    def _draw(self):
        self.delete("all")
        w, h, top, thumb, span = self._geom()
        self.create_rectangle(0, 0, w, h, fill=self.bg_color, outline="")
        if span >= 0.999:
            fill, outline, mark = "#1D2023", "#292D31", "#454A4F"
        else:
            fill, outline, mark = "#3B3F43", "#575C61", "#B4B0A6"
        if span > 0:
            self.create_rectangle(3, top + 2, w - 3, top + thumb - 2,
                                  fill=fill, outline=outline)
            cy = top + thumb // 2
            for dy in (-4, 0, 4):
                self.create_line(w // 2 - 2, cy + dy, w // 2 + 2, cy + dy,
                                 fill=mark)

    def _press(self, ev):
        w, h, top, thumb, span = self._geom()
        if span <= 0 or span >= 0.999:
            return
        if top <= ev.y <= top + thumb:
            self._drag_y = ev.y
            self._drag_first = self.first
        else:
            self.command("scroll", -1 if ev.y < top else 1, "pages")

    def _drag(self, ev):
        if self._drag_y is None or not self.command:
            return
        h = max(self.winfo_height(), 1)
        span = max(self.last - self.first, 0.0)
        first = self._drag_first + (ev.y - self._drag_y) / h
        first = max(0.0, min(max(1.0 - span, 0.0), first))
        self.command("moveto", first)

    def _on_wheel(self, ev):
        if not self.command:
            return
        self.command("scroll", -1 if ev.delta > 0 else 1, "units")


class ConsoleWin(tk.Toplevel):
    """真正的终端窗口：黑底，直接在窗口里敲，VRP 回显，支持光标移动/翻页/颜色。"""

    def __init__(self, master, dev, history=""):
        super().__init__(master)
        self.dev = dev
        self.master_app = master
        self.title(f"{dev['name']}")
        win_w, win_h = 1040, 660
        self.geometry(f"{win_w}x{win_h}")
        try:
            px = master.winfo_rootx() + max((master.winfo_width() - win_w) // 2, 0)
            py = master.winfo_rooty() + max((master.winfo_height() - win_h) // 2, 0)
            px = min(max(px, 0), max(self.winfo_screenwidth() - win_w - 8, 0))
            py = min(max(py, 0), max(self.winfo_screenheight() - win_h - 60, 0))
            self.geometry(f"{win_w}x{win_h}+{int(px)}+{int(py)}")
        except Exception:
            pass
        self.minsize(680, 420)
        self.configure(bg=CONSOLE_CHROME)
        self.q = queue.Queue()
        self.ws = None
        self.alive = True
        self.cols = 110
        self.rows = 32
        self._conn_state = "connecting"
        self._conn_shown = None
        self.dirty = False
        self.last_size = (self.cols, self.rows)
        # AR 镜像首次启动会要求设置登录密码；这几个字段用于自动填，用户不用手输
        self._pw = bootstrap_password(getattr(master, "settings", None))
        self._pw_state = 0
        self._pw_intro = False
        self._pw_t0 = time.time()

        # 对齐 eNSP：cfg/config_sys.ini 的 [cli_font] fontname=Courier New,
        # fontsize=100（即 10pt）, forecolor=65535(COLORREF BGR -> 青), backgroundcolor=0
        st = getattr(master, "settings", {}) or {}
        try:
            self.attributes("-alpha", float(st.get("cli_alpha", 1.0)))
        except Exception:
            pass
        self._log_cfg = (bool(st.get("cli_log", True)), st.get("cli_path", ""))
        fam = st.get("cli_font_family", terminal_style.FONT_FAMILY)
        size = int(st.get("cli_font_size", terminal_style.FONT_SIZE))
        style = st.get("cli_font_style", "Normal").lower()
        self.font = tkfont.Font(
            family=fam, size=size,
            weight="bold" if "bold" in style else "normal",
            slant="italic" if "italic" in style else "roman")
        self.cli_fg = st.get("cli_fg", terminal_style.FG)
        self.cli_bg = st.get("cli_bg", terminal_style.BG)
        self.char_w = max(1, self.font.measure("W"))
        self.line_h = max(1, self.font.metrics("linespace"))

        lines = int(st.get("cli_lines", 200) or 200)
        self._hist_lines = max(lines * 5, 500)
        self.screen = pyte.HistoryScreen(self.cols, self.rows,
                                        history=self._hist_lines)
        self.stream = pyte.Stream(self.screen)

        # 桌面终端外观：中性暖石墨机壳 + 暖白文字；不再用蓝灰分层色块。
        # 蓝色只留给当前会话标签，其余层次靠间距、字色和 1px 分隔线。
        CHROME_BG = CONSOLE_CHROME
        BAR_BG = CONSOLE_BAR
        TOOL_BG2 = CONSOLE_BAR
        LINE = CONSOLE_LINE
        ACTIVE = CONSOLE_ACCENT
        TEXT = CONSOLE_TEXT
        SECONDARY = CONSOLE_TEXT_SUB
        MUTED = CONSOLE_TEXT_MUT
        self.syn_on = tk.BooleanVar(self, value=True)

        # 1) 菜单栏
        menubar = tk.Frame(self, bg=CHROME_BG, height=28)
        menubar.pack(fill="x", side="top")
        menubar.pack_propagate(False)
        tk.Label(menubar, text=dev.get("name", "终端"), bg=CHROME_BG,
                 fg=SECONDARY, font=("Microsoft YaHei UI", 9), padx=8).pack(
                     side="left", padx=(4, 6), pady=3)

        def add_menu(label, entries):
            mb = tk.Menubutton(menubar, text=label, bg=CHROME_BG, fg=SECONDARY,
                               activebackground=CONSOLE_HOVER, activeforeground=TEXT,
                               relief="flat", bd=0, highlightthickness=0,
                               font=("Microsoft YaHei UI", 9), padx=9, pady=4)
            menu = tk.Menu(mb, tearoff=0)
            for ent in entries:
                if ent is None:
                    menu.add_separator()
                elif isinstance(ent, tuple) and len(ent) == 2 and isinstance(ent[1], tk.BooleanVar):
                    menu.add_checkbutton(label=ent[0], variable=ent[1],
                                         command=self._toggle_syntax)
                else:
                    label_, fn = ent
                    menu.add_command(label=label_, command=fn)
            mb.configure(menu=menu)
            mb.pack(side="left")

        add_menu("会话", [("保存日志", lambda: self.save_cli_log()), None,
                           ("关闭终端", lambda: self._on_close())])
        add_menu("编辑", [("复制", lambda: self.copy_sel()),
                           ("粘贴", lambda: self.paste_clip())])
        add_menu("视图", [("语法高亮", self.syn_on), None,
                           ("清屏", lambda: self.clear_screen())])
        tk.Frame(self, bg=LINE, height=1).pack(fill="x", side="top")

        # 2) 会话标签条
        head = tk.Frame(self, bg=BAR_BG, height=40)
        head.pack(fill="x", side="top")
        head.pack_propagate(False)
        kind = str(dev.get("type") or "").lower()
        badge_map = {
            "router": "AR", "ar": "AR", "switch": "SW", "s": "SW",
            "wireless": "AC", "ac": "AC", "ap": "AP", "pc": "PC",
            "sta": "STA", "cloud": "CL", "firewall": "FW", "usg": "FW",
            "ne": "NE", "ce": "CE", "qemu": "VM",
        }
        badge = badge_map.get(kind)
        if not badge:
            badge = (kind[:2].upper() if kind else "DEV")
        tk.Label(head, text=badge, bg=CONSOLE_TAB, fg=TEXT,
                 font=("Segoe UI", 8, "bold"), width=3, pady=3).pack(
                     side="left", padx=(12, 8), pady=8)
        chip = tk.Frame(head, bg=CONSOLE_RECESS, highlightbackground=CONSOLE_BORDER,
                        highlightthickness=1)
        chip.pack(side="left", pady=(5, 0), anchor="s")
        tabrow = tk.Frame(chip, bg=CONSOLE_RECESS)
        tabrow.pack(fill="x")
        tk.Label(tabrow, text=dev["name"], bg=CONSOLE_RECESS, fg=TEXT,
                 font=("Microsoft YaHei UI", 9, "bold")).pack(
                     side="left", padx=(12, 10), pady=5)
        xlab = tk.Label(tabrow, text="×", bg=CONSOLE_RECESS, fg=MUTED,
                        font=("Segoe UI", 10), cursor="hand2")
        xlab.pack(side="left", padx=(0, 8), pady=3)
        xlab.bind("<Button-1>", lambda e: self._on_close())
        xlab.bind("<Enter>", lambda e: xlab.configure(fg=TEXT, bg=CONSOLE_HOVER))
        xlab.bind("<Leave>", lambda e: xlab.configure(fg=MUTED, bg=CONSOLE_RECESS))
        tk.Frame(tabrow, bg=ACTIVE, height=2).place(
            relx=0, rely=1.0, relwidth=1.0, height=2, anchor="sw")
        tk.Frame(head, bg=BAR_BG).pack(side="left", fill="both", expand=True)
        self.lbl_conn = tk.Label(head, text="● 连接中…", bg=BAR_BG, fg=CONSOLE_WARN,
                                 font=("Microsoft YaHei UI", 8))
        self.lbl_conn.pack(side="right", padx=12, pady=8)
        tk.Frame(self, bg=LINE, height=1).pack(fill="x", side="top")

        # 3) 工具栏
        tool = tk.Frame(self, bg=TOOL_BG2, height=38)
        tool.pack(fill="x", side="top")
        tool.pack_propagate(False)

        def tool_button(text, command):
            b = tk.Button(tool, text=text, command=command, relief="flat", bd=0,
                          bg=TOOL_BG2, fg=SECONDARY, activebackground=CONSOLE_HOVER,
                          activeforeground=TEXT, highlightthickness=0,
                          font=("Microsoft YaHei UI", 9), padx=13, pady=7,
                          cursor="hand2")
            b.pack(side="left", padx=(3, 0), pady=4)
            b.bind("<Enter>", lambda e, w=b: w.configure(bg=CONSOLE_HOVER))
            b.bind("<Leave>", lambda e, w=b: w.configure(bg=TOOL_BG2))
            return b

        tool_button("复制", lambda: self.copy_sel())
        tool_button("粘贴", lambda: self.paste_clip())
        tool_button("清屏", self.clear_screen)
        tk.Frame(tool, bg=LINE, width=1).pack(side="left", fill="y",
                                               padx=8, pady=7)
        chk = tk.Checkbutton(
            tool, text="语法高亮", variable=self.syn_on,
            command=self._toggle_syntax, bg=TOOL_BG2, fg=SECONDARY,
            activebackground=CONSOLE_HOVER, activeforeground=TEXT,
            selectcolor=CONSOLE_TAB, highlightthickness=0, bd=0,
            font=("Microsoft YaHei UI", 8), padx=6, pady=5, cursor="hand2")
        chk.pack(side="left", padx=2, pady=5)
        self.lbl_hint = tk.Label(tool, text="右键可复制 / 粘贴", bg=TOOL_BG2,
                                 fg=MUTED, font=("Microsoft YaHei UI", 8))
        self.lbl_hint.pack(side="right", padx=12)
        tk.Frame(self, bg=LINE, height=1).pack(fill="x", side="top")

        # 4) 终端显示区：外框留 5px 深色边，内嵌石墨屏面与中性细滚动条
        body = tk.Frame(self, bg=CHROME_BG, padx=5, pady=5)
        pane = tk.Frame(body, bg=self.cli_bg, highlightbackground=CONSOLE_BORDER,
                        highlightthickness=1)
        pane.pack(fill="both", expand=True)
        self.text = tk.Text(
            pane, bg=self.cli_bg, fg=self.cli_fg, insertbackground=self.cli_fg,
            selectbackground=terminal_style.SELECT_BG,
            selectforeground=terminal_style.SELECT_FG,
            wrap="none", bd=0, highlightthickness=0,
            font=self.font, cursor="xterm", padx=14, pady=12, undo=False,
            spacing1=1, spacing3=1, insertwidth=0,
        )
        terminal_style.configure(self.text, font=self.font,
                                 bg=self.cli_bg, fg=self.cli_fg)
        self.text.configure(insertwidth=0)

        self.scroll = DarkScrollbar(pane, command=self.text.yview, width=15,
                                    bg=self.cli_bg)
        self.scroll.pack(side="right", fill="y")
        self.text.configure(yscrollcommand=self.scroll.set)
        self.text.pack(side="left", fill="both", expand=True)

        # 5) 底部状态条
        foot = tk.Frame(self, bg=CHROME_BG, height=28)
        foot.pack(fill="x", side="bottom")
        foot.pack_propagate(False)
        tk.Frame(foot, bg=LINE, height=1).pack(fill="x", side="top")
        self.lbl_foot = tk.Label(foot, text="就绪", bg=CHROME_BG, fg=SECONDARY,
                                 font=("Microsoft YaHei UI", 8))
        self.lbl_foot.pack(side="left", padx=10, pady=4)
        self.lbl_size = tk.Label(foot, text=f"UTF-8  |  {self.cols}×{self.rows}",
                                 bg=CHROME_BG, fg=MUTED,
                                 font=("Consolas", 8))
        self.lbl_size.pack(side="right", padx=10, pady=4)
        # 状态条先占位，终端区再吃剩余高度，避免底部状态条被挤出窗口
        body.pack(fill="both", expand=True)

        self.text.tag_configure("cur", background=self.cli_fg, foreground=self.cli_bg)
        self.text.tag_configure("bold", font=(self.font.actual("family"),
                                             self.font.actual("size"), "bold"))
        for i, c in enumerate(terminal_style.ANSI_COLORS):
            self.text.tag_configure(f"fg{i}", foreground=c)

        self.text.bind("<Key>", self.on_key)
        self.text.bind("<Button-1>", self.on_click)
        self.text.bind("<Button-3>", self.on_right)
        self.text.bind("<Control-Shift-C>", self.copy_sel)
        self.text.bind("<Control-Shift-V>", self.paste_clip)
        self.text.bind("<Configure>", self.on_configure)
        self.bind("<Control-Shift-C>", self.copy_sel)
        self.bind("<Control-Shift-V>", self.paste_clip)

        self.menu = tk.Menu(self, tearoff=0)
        self.menu.add_checkbutton(label="语法高亮", variable=self.syn_on,
                                  command=self._toggle_syntax)
        self.menu.add_separator()
        self.menu.add_command(label="复制", command=self.copy_sel)
        self.menu.add_command(label="粘贴", command=self.paste_clip)
        self.menu.add_separator()
        self.menu.add_command(label="清屏", command=self.clear_screen)
        self.menu.add_command(label="断开", command=self.destroy)

        # 关掉再打开时，把上一次会话的输出回放出来（下面是这次的新会话）
        if history:
            try:
                self.stream.feed(history)
                self.stream.feed("\r\n\x1b[90m---- 以下是新的连接 ----\x1b[0m\r\n")
                self.dirty = True
                self.render()
            except Exception:
                pass

        self._refresh_conn_status()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self.text.focus_force)
        threading.Thread(target=self.loop, daemon=True).start()
        self.after(60, self.pump)

    def _refresh_conn_status(self):
        state = getattr(self, "_conn_state", "connecting")
        if state == getattr(self, "_conn_shown", None):
            return
        self._conn_shown = state
        if state == "online":
            text, color, foot = "● 已连接", CONSOLE_OK, "就绪｜控制台已连接"
        elif state == "retry":
            text, color, foot = "● 重新连接中…", CONSOLE_WARN, "连接断开，正在重连…"
        else:
            text, color, foot = "● 连接中…", CONSOLE_WARN, "正在连接设备控制台…"
        try:
            self.lbl_conn.config(text=text, fg=color)
            self.lbl_foot.config(text=foot)
        except Exception:
            pass

    # ---------- 网络 ----------
    def loop(self):
        # 断线后不能 continue 空转：recv() 会立刻再抛，1 秒能转几十万次，
        # 把一个核跑满，整机跟着卡。断开就退出内层，停 1 秒重连。
        import websocket
        told = False
        while self.alive:
            try:
                self.ws = websocket.create_connection(
                    f"ws://127.0.0.1:8010/ws/console/{self.dev['id']}", timeout=5)
                self._conn_state = "online"
                self._send_json({"t": "r", "r": self.rows, "c": self.cols})
                if told:
                    told = False
                    self.q.put("\r\n\x1b[90m---- 已重新连接 ----\x1b[0m\r\n")
                while self.alive:
                    try:
                        msg = self.ws.recv()
                    except websocket.WebSocketTimeoutException:
                        continue
                    except Exception as e:
                        raise ConnectionError(str(e) or "连接已断开")
                    if not msg:
                        raise ConnectionError("连接已断开")
                    try:
                        obj = json.loads(msg)
                    except Exception:
                        continue
                    if obj.get("t") == "o":
                        self.q.put(obj.get("d", ""))
            except Exception as e:
                if not self.alive:
                    break
                self._conn_state = "retry"
                if not told:
                    told = True
                    self.q.put(f"\r\n\x1b[33m[控制台断开] {e}，1 秒后重连…\x1b[0m\r\n")
            finally:
                try:
                    if self.ws is not None:
                        self.ws.close()
                except Exception:
                    pass
                self.ws = None
            if self.alive:
                time.sleep(1.0)

    def _send_json(self, obj):
        if self.ws is None:
            return
        try:
            self.ws.send(json.dumps(obj))
        except Exception:
            pass

    def send_bytes(self, data):
        if not data or self.ws is None:
            return
        try:
            self.ws.send(json.dumps({"t": "i", "d": data.decode("utf-8", "ignore")}))
        except Exception:
            pass

    # ---------- 屏幕 ----------
    def pump(self):
        fed = False
        chunks = []
        while not self.q.empty():
            txt = self.q.get()
            chunks.append(txt)
            try:
                store = getattr(self.master_app, "_console_log", None)
                if store is not None:
                    buf = store.setdefault(self.dev["id"], [])
                    buf.append(txt)
                    total = sum(len(x) for x in buf)
                    while total > 200000 and len(buf) > 1:
                        total -= len(buf.pop(0))
                self.stream.feed(txt)
                fed = True
            except Exception:
                pass
        if fed:
            self.dirty = True
            try:
                self._auto_password("".join(chunks))
            except Exception:
                pass
        if self.dirty:
            self.render()
        self._refresh_conn_status()
        if self.alive:
            self.after(50, self.pump)

    def _line_text(self, line):
        return "".join(line[x].data for x in range(self.screen.columns)).rstrip()

    def render(self):
        self.dirty = False
        hist = list(self.screen.history.top)[-400:]
        lines = [self._line_text(ln) for ln in hist]
        base = len(lines)
        lines.extend(self.screen.display)

        cur_row = base + self.screen.cursor.y
        cur_col = self.screen.cursor.x
        if cur_row >= len(lines):
            cur_row = len(lines) - 1
        if cur_row < 0:
            return
        if len(lines[cur_row]) <= cur_col:
            lines[cur_row] += " " * (cur_col - len(lines[cur_row]) + 1)

        at_bottom = True
        try:
            at_bottom = self.text.yview()[1] > 0.98
        except Exception:
            pass

        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", "\n".join(lines))
        terminal_style.apply(self.text, enabled=self.syn_on.get(),
                             raise_tags=("cur",))
        self.text.tag_add("cur", f"{cur_row + 1}.{cur_col}",
                          f"{cur_row + 1}.{cur_col + 1}")
        if at_bottom:
            self.text.see(f"{cur_row + 1}.0")

    def _toggle_syntax(self):
        self.render()

    def _auto_password(self, txt):
        """镜像首次启动要求设置登录密码时自动填好，用户不用输入任何密码。"""
        if self._pw_state >= 2:
            return
        plain = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", txt or "")
        if "Please configure the login password" in plain:
            self._pw_intro = True
        if not self._pw_intro or time.time() - self._pw_t0 > 300:
            return
        if self._pw_state == 0 and "Enter Password:" in plain:
            self._pw_state = 1
            self.send_bytes((self._pw + "\r").encode())
        elif self._pw_state == 1 and "Confirm Password:" in plain:
            self._pw_state = 2
            self.send_bytes((self._pw + "\r").encode())
            try:
                self.lbl_hint.config(text="登录密码已自动设置，无需手动输入")
            except Exception:
                pass

    def clear_screen(self):
        try:
            self.screen.reset()
        except Exception:
            pass
        try:
            (self.master_app._console_log or {}).pop(self.dev["id"], None)
        except Exception:
            pass
        self.dirty = True

    # ---------- 键盘 ----------
    def on_key(self, ev):
        if not self.alive:
            return "break"
        ks = ev.keysym
        ctrl = bool(ev.state & 0x4)
        shift = bool(ev.state & 0x1)

        if ks in ("Prior", "Next"):
            delta = -1 if ks == "Prior" else 1
            self.text.yview_scroll(delta * (self.rows - 2), "units")
            return "break"

        if ks == "F5":
            return "break"

        seq = {
            "Return": b"\r", "KP_Enter": b"\r", "BackSpace": b"\x7f",
            "Tab": b"\t", "ISO_Left_Tab": b"\x1b[Z", "Escape": b"\x1b",
            "Up": b"\x1b[A", "Down": b"\x1b[B", "Right": b"\x1b[C",
            "Left": b"\x1b[D", "Home": b"\x1b[H", "End": b"\x1b[F",
            "Delete": b"\x1b[3~", "Insert": b"\x1b[2~",
        }.get(ks)

        if ctrl and not shift and ks.lower() in ("c", "d", "z", "l", "a", "e", "u", "w"):
            if ks.lower() == "c":
                if self.text.tag_ranges("sel"):
                    return self.copy_sel(ev)
            seq = bytes([ord(ks.lower()) - 96])

        if ctrl and ks.lower() == "v" and not shift:
            return self.paste_clip(ev)

        if seq is None:
            ch = ev.char
            if not ch or not ch.isprintable():
                return "break"
            seq = ch.encode("utf-8")
        self.send_bytes(seq)
        return "break"

    def on_click(self, _ev=None):
        self.text.focus_set()
        # 不拦截默认行为：允许鼠标拖选文本（MobaXterm 习惯），
        # 输入仍然由 on_key 送设备，不会改动屏幕内容。
        return None

    def on_right(self, ev):
        try:
            self.menu.tk_popup(ev.x_root, ev.y_root)
        finally:
            self.menu.grab_release()
        return "break"

    def copy_sel(self, _ev=None):
        try:
            data = self.text.get("sel.first", "sel.last")
        except Exception:
            return "break"
        if data:
            self.clipboard_clear()
            self.clipboard_append(data)
        return "break"

    def paste_clip(self, _ev=None):
        try:
            data = self.clipboard_get()
        except Exception:
            return "break"
        data = data.replace("\r\n", "\r").replace("\n", "\r")
        self.send_bytes(data.encode("utf-8"))
        return "break"

    def on_configure(self, _ev=None):
        if getattr(self, "_rsz", None):
            self.after_cancel(self._rsz)
        self._rsz = self.after(250, self.apply_size)

    def apply_size(self):
        self._rsz = None
        # Text 的 padx=14 / pady=12 已占去内部空间，列数按实际可用区算
        w = max(self.text.winfo_width() - 34, 1)
        h = max(self.text.winfo_height() - 30, 1)
        cols = max(40, min(240, w // self.char_w))
        rows = max(10, min(80, h // self.line_h))
        if (cols, rows) == self.last_size:
            return
        self.last_size = (cols, rows)
        self.cols, self.rows = cols, rows
        try:
            self.lbl_size.config(text=f"UTF-8  |  {cols}×{rows}")
        except Exception:
            pass
        try:
            # 不用 screen.resize：缩小时 pyte 会丢掉整屏内容，放大再缩小
            # 就会在中间留下大片空白。按新尺寸重建屏幕，内容保持连续。
            self.screen, self.stream = console_screen.rebuild(
                self.screen, rows, cols, self._hist_lines)
        except Exception:
            pass
        self._send_json({"t": "r", "r": rows, "c": cols})
        self.dirty = True

    def save_cli_log(self):
        """按 CLI 设置把这次会话输出存到日志目录。"""
        enabled, path = getattr(self, "_log_cfg", (False, ""))
        if not enabled or not path:
            return None
        try:
            d = Path(path)
            d.mkdir(parents=True, exist_ok=True)
            name = f"{self.dev.get('name', 'dev')}_{time.strftime('%Y%m%d_%H%M%S')}.log"
            (d / name).write_text(self.text.get("1.0", "end-1c"), encoding="utf-8")
            return d / name
        except Exception:
            return None

    def _on_close(self):
        self.save_cli_log()
        self.destroy()

    def destroy(self):
        self.alive = False
        try:
            if self.ws:
                self.ws.close()
        except Exception:
            pass
        super().destroy()


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.settings = load_settings()
        self.title("eNSP 克隆 - 新建拓扑")
        try:
            app_icon = ASSETS / "app_icon.ico"
            if app_icon.is_file():
                self.iconbitmap(default=str(app_icon))
        except Exception:
            pass
        self._closing = False
        self._close_done = None
        self.protocol("WM_DELETE_WINDOW", self._on_app_close)
        try:
            sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        except Exception:
            sw, sh = 1920, 1080
        w, h = min(int(sw * 0.86), 1600), min(int(sh * 0.86), 940)
        self.geometry(f"{w}x{h}+{max((sw - w) // 2, 0)}+{max((sh - h) // 2 - 20, 0)}")
        self.minsize(1000, 640)
        # 和 eNSP 一样开屏就铺满：屏幕一大，1600 宽的窗口会让图标、光圈都显得很小
        try:
            if sw >= 1500:
                self.state("zoomed")
        except Exception:
            pass
        # 进程是 DPI 感知的，Tk 默认按 96dpi 折算磅值，150% 屏上字会小成 2/3。
        # 把 scaling 设成真实每英寸像素 / 72，界面里的磅值字号就是真实物理大小。
        try:
            self.ui_scale = max(1.0, min(2.0, self.winfo_fpixels("1i") / 96.0))
        except Exception:
            self.ui_scale = 1.0
        try:
            self.tk.call("tk", "scaling", self.winfo_fpixels("1i") / 72.0)
        except Exception:
            pass
        self.glyphs = {}
        for p in sorted((ASSETS / "devices").glob("*_gl.png")):
            try:
                self.glyphs[p.stem[:-3]] = tk.PhotoImage(file=str(p))
            except Exception:
                pass
        self._dev_icon_cache = {}
        self._ap_cover_cache = {}
        self._icon_cache = {}
        self.plug_img = None
        self.plug_cursor = None
        self.fiber_handle = None
        self.arrow_handle = None
        fp = ASSETS / "fiber_cursor.cur"
        if fp.is_file():
            self.plug_cursor = "@" + str(fp).replace("\\", "/")
            try:
                u = ctypes.windll.user32
                self.fiber_handle = u.LoadCursorFromFileW(str(fp))
                self.arrow_handle = u.LoadCursorW(0, 32512)
            except Exception:
                self.fiber_handle = None
        self.devices = {}
        self.links = []
        self.place_type = None
        self.place_icon = None
        self.link_mode = False
        self.pending = None
        self.sel_link = None
        self._hover_link = None
        self.consoles = {}
        self._console_log = {}
        self._backend_starting = False
        self._pending_backend_actions = []
        self._last_activity = time.time()
        self._idle_stopping = False
        self._close_timeout_dialog = False

        self.build_menu()
        self.build_toolbar()
        self.build_status()
        self.build_body()

        self._tick_job = None
        # 后端状态异步拉取：同步 HTTP 会把 Tk 事件循环卡住半秒，点击排队错位
        self._state_q = queue.Queue(maxsize=8)
        self._state_busy = False
        self.after(3000, self._tick)
        self.after(300, self._state_pump)
        self.local = {"version": 1, "devices": [], "links": []}
        self.offline = not backend_alive()
        self.refresh()
        # 开局把整张拓扑塞进窗口（设备坐标动辄上千，zoom=1 时大半在屏幕外）
        if self.devices:
            self.after(250, self._startup_fit)
        if self.offline:
            self.lbl_mode.config(
                text="状态: 离线草稿模式（点击此处或启动设备/控制台时连接后端）",
                cursor="hand2")
            self.lbl_mode.bind("<Button-1>", lambda e: self.ensure_backend_async())
        else:
            self._last_activity = time.time()
        try:
            self.bind_all("<Button-1>", self._note_activity, add="+")
            self.bind_all("<Key>", self._note_activity, add="+")
        except Exception:
            pass

    def _on_backend_up(self):
        """后台线程探测到后端起来了：切回在线并刷新（用 after 回主线程）。"""
        self._backend_ready = True

    def _note_activity(self, *_args):
        self._last_activity = time.time()

    def _adopt_backend(self):
        """切到在线：若离线期间画了草稿，先导入后端，避免丢草稿；否则载入后端拓扑。"""
        local_devs = list(self.local.get("devices") or [])
        local_links = list(self.local.get("links") or [])
        if local_devs or local_links:
            r = api("/api/scenario/import", "POST",
                    {"version": 1, "devices": local_devs, "links": local_links},
                    timeout=120)
            if not r:
                raise RuntimeError("同步离线草稿到后端失败，请查看右侧错误提示")
        self.offline = False
        self.local = {"version": 1, "devices": [], "links": []}
        self.refresh()
        self._last_activity = time.time()
        try:
            self.lbl_mode.config(text="状态: 后端已连接", cursor="")
        except Exception:
            pass

    def ensure_backend_async(self, action=None, reason="连接后端"):
        """按需启动 WSL 后端：只有需要后端/设备的操作才拉起专用发行版。"""
        if os.environ.get("ENSP_NO_BACKEND") == "1":
            return
        if action is not None:
            self._pending_backend_actions.append(action)
        self._note_activity()
        if not getattr(self, "offline", False):
            actions = list(self._pending_backend_actions)
            self._pending_backend_actions = []
            for fn in actions:
                try:
                    fn()
                except Exception as e:
                    messagebox.showerror("操作失败", str(e))
            return
        if getattr(self, "_backend_starting", False):
            try:
                self.lbl_mode.config(text=f"状态: 正在启动 WSL 后端（{reason}）…")
            except Exception:
                pass
            return
        self._backend_starting = True
        try:
            self.lbl_mode.config(text=f"状态: 正在启动 WSL 后端（{reason}）…", cursor="")
        except Exception:
            pass
        def on_ok():
            def finish():
                try:
                    self._adopt_backend()
                except Exception as e:
                    self._backend_starting = False
                    self._pending_backend_actions = []
                    self._show_error(str(e))
                    return
                self._backend_starting = False
                actions = list(self._pending_backend_actions)
                self._pending_backend_actions = []
                for fn in actions:
                    try:
                        fn()
                    except Exception as e:
                        messagebox.showerror("操作失败", str(e))
            try:
                self.after(0, finish)
            except Exception:
                finish()
        def on_fail(msg):
            def finish_fail():
                self._backend_starting = False
                self._pending_backend_actions = []
                try:
                    self.lbl_mode.config(text="状态: 后端未启动，点击右侧错误查看处理办法")
                except Exception:
                    pass
            _fire_error(msg)
            try:
                self.after(0, finish_fail)
            except Exception:
                finish_fail()
        wsl_runtime.start_backend_async(on_ok=on_ok, on_fail=on_fail,
                                        on_warn=_fire_error, timeout=120)

    def _auto_release_backend(self):
        """空闲释放：保留当前拓扑为离线草稿，终止专用 WSL 发行版。"""
        if getattr(self, "_idle_stopping", False):
            return
        self._idle_stopping = True
        topo = (self.state or {}).get("topology") or {"version": 1, "devices": [], "links": []}
        local_copy = {
            "version": 1,
            "devices": [dict(d) for d in topo.get("devices", [])],
            "links": [dict(l) for l in topo.get("links", [])],
        }
        try:
            self.lbl_mode.config(text="状态: 后端空闲，正在释放 WSL 资源…")
        except Exception:
            pass
        def work():
            try:
                wsl_runtime.stop_all_and_terminate(BASE, timeout=30)
            except Exception:
                pass
            def done():
                self._idle_stopping = False
                if os.environ.get("ENSP_NO_BACKEND") == "1":
                    return
                if wsl_runtime.backend_alive(BASE, timeout=2):
                    try:
                        self.lbl_mode.config(text="状态: 空闲释放未完成，后端仍在线")
                    except Exception:
                        pass
                    return
                self.offline = True
                self.local = local_copy
                self.devices = {}
                self.refresh()
                self._last_activity = time.time()
                try:
                    self.lbl_mode.config(
                        text="状态: 空闲已释放 WSL（点击此处或启动设备时重新连接）",
                        cursor="hand2")
                except Exception:
                    pass
            try:
                self.after(0, done)
            except Exception:
                pass
        threading.Thread(target=work, daemon=True).start()

    def _on_app_close(self):
        """退出闭环：先停止设备，再终止专用 WSL 发行版，默认不 wsl --shutdown。"""
        if getattr(self, "_closing", False):
            return
        self._closing = True
        if os.environ.get("ENSP_NO_BACKEND") == "1":
            self.destroy()
            return
        try:
            self.lbl_mode.config(text="状态: 正在关闭并释放资源…")
            self.update_idletasks()
        except Exception:
            pass
        self._close_done = threading.Event()
        def work():
            try:
                wsl_runtime.stop_all_and_terminate(BASE, timeout=45)
            except Exception as exc:
                LAST_ERROR["text"] = str(exc)
            finally:
                self._close_done.set()
        threading.Thread(target=work, daemon=True).start()
        self._close_deadline = time.time() + 50
        self.after(100, self._poll_close)

    def _poll_close(self):
        if self._close_done is not None and self._close_done.is_set():
            self.destroy()
            return
        if time.time() > getattr(self, "_close_deadline", 0):
            if not getattr(self, "_close_timeout_dialog", False):
                self._close_timeout_dialog = True
                try:
                    ans = messagebox.askyesnocancel(
                        "关闭超时",
                        "释放 WSL 后端资源超过 50 秒。\n\n"
                        "是：继续等待 30 秒\n"
                        "否：强制终止专用发行版并退出\n"
                        "取消：保持窗口打开")
                except Exception:
                    ans = None
                if ans is True:
                    self._close_deadline = time.time() + 30
                    self._close_timeout_dialog = False
                    self.after(100, self._poll_close)
                    return
                if ans is False:
                    try:
                        wsl_runtime.terminate_distro()
                    except Exception:
                        pass
                    self.destroy()
                    return
                self._closing = False
                self._close_timeout_dialog = False
                try:
                    self.lbl_mode.config(text="状态: 已取消退出，后端仍在运行")
                except Exception:
                    pass
                return
            self.after(100, self._poll_close)
            return
        self.after(100, self._poll_close)

    # ---------- UI ----------
    def build_menu(self):
        """菜单结构照 eNSP：文件 / 编辑 / 视图 / 工具（考试、帮助不要）。"""
        m = tk.Menu(self, tearoff=0)

        # ---------- 文件 ----------
        fm = tk.Menu(m, tearoff=0)
        fm.add_command(label="新建拓扑", accelerator="Ctrl+N", command=self.clear_all)
        fm.add_command(label="新建试卷工程", command=self.new_paper_project)
        fm.add_separator()
        fm.add_command(label="打开拓扑", accelerator="Ctrl+O", command=self.open_file)
        fm.add_command(label="打开示例", accelerator="Ctrl+Alt+O", command=self.open_sample)
        fm.add_command(label="保存拓扑", accelerator="Ctrl+S", command=self.save_file)
        fm.add_command(label="另存为", accelerator="Ctrl+Alt+S", command=self.save_lab)
        fm.add_separator()
        fm.add_command(label="向导", accelerator="Ctrl+G",
                       command=lambda: self._tool_click("todo", "向导"))
        fm.add_command(label="打印", accelerator="Ctrl+P", command=self.print_dialog)
        self.recent_menu = tk.Menu(fm, tearoff=0)
        fm.add_cascade(label="最近打开", menu=self.recent_menu)
        fm.add_separator()
        fm.add_command(label="退出", command=self._on_app_close)
        m.add_cascade(label="文件", menu=fm)

        # ---------- 编辑 ----------
        em = tk.Menu(m, tearoff=0)
        em.add_command(label="撤销", accelerator="Ctrl+Z", command=self.do_undo)
        em.add_command(label="恢复", accelerator="Ctrl+Y", command=self.do_redo)
        em.add_separator()
        em.add_command(label="复制", accelerator="Ctrl+C", command=self.copy_device)
        em.add_command(label="粘贴", accelerator="Ctrl+V", command=self.paste_device)
        em.add_command(label="删除", accelerator="Delete", command=self.delete_selected)
        em.add_command(label="全选", accelerator="Ctrl+A", command=self.select_all)
        em.add_separator()
        em.add_command(label="删除选中连线", command=self.delete_link)
        em.add_command(label="删除所有连线", command=self.delete_all_links)
        m.add_cascade(label="编辑", menu=em)

        # ---------- 视图 ----------
        vm = tk.Menu(m, tearoff=0)
        zoom = tk.Menu(vm, tearoff=0)
        zoom.add_command(label="放大", accelerator="Ctrl+=", command=self.zoom_in)
        zoom.add_command(label="缩小", accelerator="Ctrl+-", command=self.zoom_out)
        zoom.add_command(label="复位", accelerator="Ctrl+0", command=self.zoom_reset)
        vm.add_cascade(label="缩放", menu=zoom)
        tb = tk.Menu(vm, tearoff=0)
        tb.add_command(label="右工具栏", accelerator="Ctrl+R", command=self.toggle_toolbar)
        tb.add_command(label="左工具栏", accelerator="Ctrl+L", command=self.toggle_shelf)
        vm.add_cascade(label="工具栏", menu=tb)
        vm.add_separator()
        self.var_labels = tk.BooleanVar(value=bool(self.settings.get("show_iface_label", True)))
        vm.add_checkbutton(label="显示接口名", variable=self.var_labels, command=self.redraw)
        self.var_grid = tk.BooleanVar(value=bool(self.settings.get("grid_visible", True)))
        vm.add_checkbutton(label="显示网格", variable=self.var_grid, command=self.toggle_grid)
        vm.add_command(label="自动布局", command=self.auto_layout)
        vm.add_command(label="适应窗口", command=self.zoom_fit)
        m.add_cascade(label="视图", menu=vm)

        # ---------- 工具 ----------
        tm = tk.Menu(m, tearoff=0)
        tm.add_command(label="调色板", accelerator="Ctrl+Alt+P",
                       command=self.open_palette)
        tm.add_separator()
        tm.add_command(label="启动后端", command=lambda: self.ensure_backend_async(None, "手动连接"))
        tm.add_command(label="启动设备", accelerator="Ctrl+Alt+A", command=self.start_all)
        tm.add_command(label="停止设备", accelerator="Ctrl+Alt+C", command=self.stop_all)
        tm.add_command(label="数据抓包", accelerator="Ctrl+Alt+D", command=self.capture_selected)
        tm.add_separator()
        tm.add_command(label="抓包查看器...", command=lambda: self.pcap_viewer())
        tm.add_command(label="正在抓包...", command=self.captures_window)
        tm.add_command(label="资源占用...", command=self.stats_window)
        tm.add_separator()
        tm.add_command(label="选项", accelerator="Ctrl+Alt+E", command=self.open_settings)
        tm.add_command(label="合并 / 展开 CLI", command=self.open_all_consoles)
        tm.add_command(label="注册设备", command=lambda: self._tool_click("todo", "注册设备"))
        tm.add_command(label="添加 / 删除设备", command=self.toggle_shelf)
        tm.add_separator()
        tm.add_command(label="许可证与第三方声明...", command=self.open_licenses)
        m.add_cascade(label="工具", menu=tm)

        # 所有菜单挂到工具栏右端的「菜单 ▾」
        self.big_menu = m
        self.menu_btn = None      # 真正创建在工具栏右端（见 build_toolbar）
        self._refresh_recent_menu()

    def _popup_menu(self):
        """点「菜单」在按钮下方弹出整个菜单树。"""
        b = self.menu_btn
        if b is None:
            return
        x = b.winfo_rootx()
        y = b.winfo_rooty() + b.winfo_height()
        try:
            self.big_menu.tk_popup(x, y)
        finally:
            self.big_menu.grab_release()

    def open_sample(self):
        """打开 eNSP 自带的示例拓扑。"""
        base = examples_dir(self.settings)
        f = filedialog.askopenfilename(
            title="打开示例", initialdir=str(base) if base.is_dir() else str(Path.home()),
            filetypes=[("eNSP 拓扑", "*.topo"), ("全部", "*.*")])
        if f:
            if f.lower().endswith(".topo"):
                self.import_ensp_topo(f)
            else:
                self.open_file()

    def toggle_toolbar(self):
        """显示/隐藏工具栏那一行。"""
        bar = getattr(self, "_toolbar", None)
        if bar is None:
            return
        if bar.winfo_ismapped():
            bar.pack_forget()
        else:
            bar.pack(fill="x", side="top", before=self._body_frame)
        self._toolbar_visible = not bar.winfo_ismapped()

    def toggle_shelf(self):
        """显示/隐藏左侧货架。"""
        shelf = getattr(self, "_shelf_frame", None)
        if shelf is None:
            return
        if shelf.winfo_ismapped():
            shelf.pack_forget()
        else:
            shelf.pack(side="left", fill="y", before=self._canvas_frame)

    # 工具栏按钮：顺序参考经典网络仿真软件布局；图标由 make_ui_icons.py 生成
    TOOLBAR = [
        ("new_topo", "新建拓扑图", "clear_all", "file"),
        ("new_paper", "新建试卷工程", "new_paper_project", "file"),
        ("open", "打开", "open_file", "file"),
        ("save", "保存", "save_file", "file"),
        ("saveas", "另存为", "save_lab", "file"),
        ("print", "打印", "print_dialog", "file"),
        ("undo", "撤销", "do_undo", "edit"),
        ("redo", "恢复", "do_redo", "edit"),
        ("cursor", "恢复鼠标", "mode_select", "select"),
        ("drag", "拖动", "mode_pan", "select"),
        ("del", "删除", "delete_selected", "draw"),
        ("dellines", "删除所有连线", "delete_all_links", "draw"),
        ("text", "文本", "text_tool", "draw"),
        ("palette", "调色板", "open_palette", "draw"),
        ("zoom_in", "放大", "zoom_in", "zoom"),
        ("zoom_out", "缩小", "zoom_out", "zoom"),
        ("zoom_reset", "重设", "zoom_reset", "zoom"),
        ("start", "开启设备", "start_all", "run"),
        ("stop", "停止设备", "stop_all", "run"),
        ("capture", "数据抓包", "capture_selected", "run"),
        ("labels", "显示所有接口", "toggle_labels", "view"),
        ("grid", "显示网格", "toggle_grid", "view"),
        ("cli_all", "打开所有 CLI", "open_all_consoles", "view"),
    ]

    def ui(self, n):
        """逻辑像素 -> 本机设备像素。"""
        return int(round(float(n) * getattr(self, "ui_scale", 1.0)))

    def icon(self, path, size, alpha=1.0):
        """按 DPI 缩放加载一个 PNG（PIL 采样），失败就退回原图。"""
        key = (str(path), int(size), round(alpha, 2))
        cache = getattr(self, "_icon_cache", None)
        if cache is None:
            cache = self._icon_cache = {}
        if key in cache:
            return cache[key]
        img = None
        try:
            from PIL import Image, ImageTk
            im = Image.open(str(path)).convert("RGBA")
            im = im.resize((int(size), int(size)), Image.LANCZOS)
            if alpha < 1.0:
                a = im.getchannel("A").point(lambda v: int(v * alpha))
                im.putalpha(a)
            img = ImageTk.PhotoImage(im)
        except Exception:
            try:
                img = tk.PhotoImage(file=str(path))
            except Exception:
                img = None
        cache[key] = img
        return img

    def build_toolbar(self):
        h = self.ui(TOOLBAR_H)
        icon_px = self.ui(TOOL_ICON)
        btn_px = self.ui(TOOL_BTN)
        bar = tk.Frame(self, bg=TOOLBAR_BG, height=h,
                       highlightthickness=1, highlightbackground=PANEL_LINE)
        self._toolbar = bar
        bar.pack(fill="x", side="top")
        bar.pack_propagate(False)
        self.tool_imgs = {}
        self._tool_btns = {}
        wrap = tk.Frame(bar, bg=TOOLBAR_BG)
        wrap.pack(side="left", fill="y")
        last_group = None
        for key, tip, action, group in self.TOOLBAR:
            path = ASSETS / "toolbar" / (key + ".png")
            if not path.is_file():
                continue
            if last_group is not None and group != last_group:
                tk.Frame(wrap, bg=SEP_LINE, width=1,
                         height=self.ui(20)).pack(side="left", fill="y",
                                                  padx=self.ui(5),
                                                  pady=self.ui(9))
            last_group = group
            # 占位功能：视觉禁用（40% 透明度，不可点），别让它装成可用
            todo = action == "todo"
            img = self.icon(path, icon_px, 0.35 if todo else 1.0)
            if img is None:
                continue
            self.tool_imgs[key] = img
            btn = tk.Label(wrap, image=img, bg=TOOLBAR_BG, bd=0,
                           padx=max(0, (btn_px - icon_px) // 2),
                           pady=max(0, (btn_px - icon_px) // 2),
                           cursor="arrow" if todo else "hand2", highlightthickness=0)
            btn.pack(side="left", padx=self.ui(1), pady=self.ui(2))
            if todo:
                Tooltip(btn, f"{tip}（尚未实现）")
                btn.bind("<Button-1>", lambda e, t=tip: self.lbl_mode.config(
                    text=f"{t}：尚未实现"))
                continue
            self._tool_btns[key] = btn
            btn.bind("<Enter>", lambda e, b=btn, t=tip: self._tool_hover(b, t, True))
            btn.bind("<Leave>", lambda e, b=btn: self._tool_hover(b, "", False))
            btn.bind("<Button-1>", lambda e, a=action, t=tip: self._tool_click(a, t))
            Tooltip(btn, tip)
        self._sync_history_buttons()

        # 右上角：菜单 + 设置
        right = tk.Frame(bar, bg=TOOLBAR_BG)
        right.pack(side="right", padx=(0, self.ui(8)))
        menu_btn = tk.Button(right, text="菜单 \u25be", bg=TOOLBAR_BG, fg=TEXT_SUB,
                             activebackground=TOOL_HOVER, activeforeground=TEXT_MAIN,
                             relief="flat", bd=0, padx=self.ui(8), pady=self.ui(2),
                             cursor="hand2", font=("Microsoft YaHei UI", 9),
                             command=self._popup_menu)
        menu_btn.pack(side="right", padx=(self.ui(6), 0))
        self.menu_btn = menu_btn
        Tooltip(menu_btn, "菜单")
        gear = ASSETS / "toolbar" / "settings.png"
        if gear.is_file():
            img = self.icon(gear, icon_px)
            self.tool_imgs["settings"] = img
            btn = tk.Label(right, image=img, bg=TOOLBAR_BG, bd=0,
                           cursor="hand2", highlightthickness=0)
            btn.pack(side="right", pady=self.ui(2))
            btn.bind("<Enter>", lambda e, b=btn: self._tool_hover(b, "设置", True))
            btn.bind("<Leave>", lambda e, b=btn: self._tool_hover(b, "", False))
            btn.bind("<Button-1>", lambda e: self._tool_click("open_settings", "设置"))
            Tooltip(btn, "设置")

    def _sync_history_buttons(self):
        """撤销/恢复按栈里有没有东西决定是否点亮（和 eNSP 一样置灰）。"""
        btns = getattr(self, "_tool_btns", None) or {}
        for key, has in (("undo", bool(getattr(self, "_undo_stack", None))),
                         ("redo", bool(getattr(self, "_redo_stack", None)))):
            btn = btns.get(key)
            if btn is None:
                continue
            path = ASSETS / "toolbar" / (key + ".png")
            img = self.icon(path, self.ui(TOOL_ICON), 1.0 if has else 0.35)
            if img is not None:
                btn.configure(image=img, cursor="hand2" if has else "arrow")
                self.tool_imgs[key] = img

    def _tool_hover(self, btn, tip, on):
        btn.configure(bg=TOOL_HOVER if on else TOOLBAR_BG)
        if on:
            self.lbl_mode.config(text=f"{tip}")
        else:
            self.lbl_mode.config(text="状态: 就绪")

    def _tool_click(self, action, tip):
        if action == "todo":
            self.lbl_mode.config(text=f"{tip}：界面占位，功能还没接")
            return
        fn = getattr(self, action, None)
        if fn is None:
            self.lbl_mode.config(text=f"{tip}：还没实现")
            return
        try:
            fn()
        except Exception as e:
            self.lbl_mode.config(text=f"{tip} 出错：{e}")

    # ---------- 工具栏动作 ----------
    def open_settings(self):
        """选项对话框：界面设置 / CLI设置 / 字体设置 / 服务器设置 / 工具设置。"""
        st = dict(self.settings)
        top = tk.Toplevel(self)
        top.title("选项")
        top.transient(self)
        top.resizable(False, False)
        top.grab_set()
        head = tk.Frame(top, bg="#eaf1f8")
        head.pack(fill="x")
        tk.Label(head, text="选项", bg="#eaf1f8", fg="#1f3a56",
                 font=("Microsoft YaHei", 12, "bold")).pack(side="left", padx=12, pady=6)
        nb = TabBook(top)
        nb.pack(fill="both", expand=True, padx=10, pady=(8, 0))

        # ---------- 界面设置 ----------
        f_ui = ttk.Frame(nb, padding=12)
        nb.add(f_ui, text="界面设置")

        box_ui = ttk.LabelFrame(f_ui, text="自定义界面", padding=10)
        box_ui.pack(fill="both", expand=True)
        ttk.Label(box_ui, text="语言：").grid(row=0, column=0, sticky="e", pady=(2, 6))
        lang = tk.StringVar(value=st.get("language", "中文"))
        cb = ttk.Combobox(box_ui, textvariable=lang, values=["中文"], width=12, state="disabled")
        cb.grid(row=0, column=1, sticky="w")
        ttk.Label(box_ui, text="（改变语言后请重启 eNSP）", foreground="#777").grid(
            row=0, column=2, columnspan=2, sticky="w")

        lab_box = ttk.LabelFrame(box_ui, text="设备标签", padding=8)
        lab_box.grid(row=2, column=0, columnspan=2, sticky="nsew", pady=(8, 0))
        v_devlab = tk.BooleanVar(value=st.get("show_device_label", True))
        v_model = tk.BooleanVar(value=st.get("show_device_model", True))
        v_iface = tk.BooleanVar(value=st.get("show_iface_label", True))
        ttk.Checkbutton(lab_box, text="显示设备标签", variable=v_devlab).pack(anchor="w")
        ttk.Checkbutton(lab_box, text="显示设备型号", variable=v_model).pack(anchor="w", padx=(16, 0))
        ttk.Checkbutton(lab_box, text="总显示接口标签", variable=v_iface).pack(anchor="w")

        grid_box = ttk.LabelFrame(box_ui, text="网格", padding=8)
        grid_box.grid(row=2, column=2, columnspan=2, sticky="nsew", pady=(8, 0), padx=(8, 0))
        v_grid = tk.BooleanVar(value=st.get("grid_visible", True))
        v_snap = tk.BooleanVar(value=st.get("snap", True))
        ttk.Checkbutton(grid_box, text="显示网格", variable=v_grid).pack(anchor="w")
        ttk.Checkbutton(grid_box, text="自动对齐", variable=v_snap).pack(anchor="w", padx=(16, 0))
        rowg = ttk.Frame(grid_box)
        rowg.pack(anchor="w", pady=(4, 0))
        ttk.Label(rowg, text="网格大小：").pack(side="left")
        grid_step = tk.IntVar(value=int(st.get("grid_step", 100)))
        ttk.Spinbox(rowg, from_=80, to=1000, increment=10, width=8,
                    textvariable=grid_step).pack(side="left")
        ttk.Label(grid_box, text="（建议范围：80-1000）", foreground="#777").pack(anchor="w")

        bg_row = ttk.Frame(box_ui)
        bg_row.grid(row=3, column=0, columnspan=4, sticky="ew", pady=(8, 0))
        v_bg = tk.BooleanVar(value=bool(st.get("background")))
        v_bg_stretch = tk.BooleanVar(value=st.get("background_stretch", False))
        ttk.Checkbutton(bg_row, text="显示背景", variable=v_bg).pack(side="left")
        ttk.Checkbutton(bg_row, text="背景拉伸", variable=v_bg_stretch).pack(side="left", padx=(12, 0))
        bg_path = tk.StringVar(value=st.get("background", ""))
        ttk.Entry(bg_row, textvariable=bg_path, width=40).pack(side="left", padx=(12, 4))

        def pick_bg():
            f = filedialog.askopenfilename(
                title="选择背景图片",
                filetypes=[("图片", "*.png *.jpg *.jpeg *.bmp *.gif")])
            if f:
                bg_path.set(f)
                v_bg.set(True)

        ttk.Button(bg_row, text="选择", width=8, command=pick_bg).pack(side="left")

        area = ttk.LabelFrame(box_ui, text="工作区域大小", padding=8)
        area.grid(row=4, column=0, columnspan=4, sticky="ew", pady=(10, 0))
        ttk.Label(area, text="工作区域宽度").grid(row=0, column=0, sticky="w")
        work_w = tk.IntVar(value=int(st.get("work_w", 2000)))
        ttk.Entry(area, textvariable=work_w, width=10).grid(row=0, column=1, sticky="w", padx=8)
        ttk.Label(area, text="工作区域长度").grid(row=1, column=0, sticky="w", pady=(6, 0))
        work_h = tk.IntVar(value=int(st.get("work_h", 2000)))
        ttk.Entry(area, textvariable=work_h, width=10).grid(row=1, column=1, sticky="w",
                                                           padx=8, pady=(6, 0))

        # ---------- CLI 设置 ----------
        f_cli = ttk.Frame(nb, padding=12)
        nb.add(f_cli, text="CLI设置")
        sess = ttk.LabelFrame(f_cli, text="会话", padding=10)
        sess.pack(fill="x")
        v_cli_log = tk.BooleanVar(value=st.get("cli_log", True))
        ttk.Radiobutton(sess, text="不记录", variable=v_cli_log, value=False).grid(
            row=0, column=0, sticky="w", padx=(20, 0), pady=(10, 4))
        ttk.Radiobutton(sess, text="记录日志", variable=v_cli_log, value=True).grid(
            row=0, column=1, sticky="w", padx=(30, 0))
        r1 = ttk.Frame(sess)
        r1.grid(row=1, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Label(r1, text="显示行数：").pack(side="left")
        cli_lines = tk.IntVar(value=int(st.get("cli_lines", 200)))
        ttk.Entry(r1, textvariable=cli_lines, width=10).pack(side="left")
        r2 = ttk.Frame(sess)
        r2.grid(row=2, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Label(r2, text="保存路径：").pack(side="left")
        cli_path = tk.StringVar(value=st.get("cli_path", ""))
        ttk.Entry(r2, textvariable=cli_path, width=42).pack(side="left")

        def pick_logdir():
            d = filedialog.askdirectory(title="选择日志保存路径", initialdir=cli_path.get() or str(LOGS_DIR))
            if d:
                cli_path.set(d)

        ttk.Button(r2, text="浏览", width=8, command=pick_logdir).pack(side="left", padx=6)

        trans = ttk.LabelFrame(f_cli, text="透明度", padding=10)
        trans.pack(fill="x", pady=(10, 0))
        alpha_mode = tk.StringVar(value="clear" if st.get("cli_alpha", 1.0) >= 0.99
                                  else ("half" if st.get("cli_alpha", 1.0) > 0.6 else "custom"))
        ttk.Radiobutton(trans, text="不透明", variable=alpha_mode, value="clear").grid(
            row=0, column=0, sticky="w", padx=(10, 0))
        ttk.Radiobutton(trans, text="半透明", variable=alpha_mode, value="half").grid(
            row=0, column=1, sticky="w", padx=(20, 0))
        ttk.Radiobutton(trans, text="自定义", variable=alpha_mode, value="custom").grid(
            row=0, column=2, sticky="w", padx=(20, 0))
        alpha_val = tk.IntVar(value=int(float(st.get("cli_alpha", 1.0)) * 255))
        ttk.Scale(trans, from_=60, to=255, variable=alpha_val, orient="horizontal",
                  length=260).grid(row=1, column=0, columnspan=2, sticky="w", pady=(10, 0), padx=(10, 0))
        ttk.Label(trans, textvariable=alpha_val).grid(row=1, column=2, sticky="w")

        # ---------- 字体设置 ----------
        f_font = ttk.Frame(nb, padding=12)
        nb.add(f_font, text="字体设置")

        cli_box = ttk.LabelFrame(f_font, text="CLI字体", padding=10)
        cli_box.pack(fill="x")
        cli_family = tk.StringVar(value=st.get("cli_font_family", "Courier New"))
        cli_size = tk.IntVar(value=int(st.get("cli_font_size", 10)))
        cli_style = tk.StringVar(value=st.get("cli_font_style", "Normal"))
        cli_fg = tk.StringVar(value=st.get("cli_fg", terminal_style.FG))
        cli_bg = tk.StringVar(value=st.get("cli_bg", terminal_style.BG))

        ttk.Label(cli_box, text="字体：").grid(row=0, column=0, sticky="e", pady=6)
        cli_desc = tk.StringVar()
        ttk.Label(cli_box, textvariable=cli_desc, width=44).grid(row=0, column=1, sticky="w")
        ttk.Button(cli_box, text="选择", width=10,
                   command=lambda: self._pick_font(cli_family, cli_style, cli_size,
                                                   self._update_font_desc, cli_desc, top)).grid(
            row=0, column=2, padx=(8, 0))

        ttk.Label(cli_box, text="字体颜色：").grid(row=1, column=0, sticky="e", pady=6)
        cli_fg_sw = tk.Label(cli_box, width=8, bg=cli_fg.get(), relief="solid", bd=1)
        cli_fg_sw.grid(row=1, column=1, sticky="w")
        ttk.Button(cli_box, text="选择", width=10,
                   command=lambda: self._pick_color(cli_fg, cli_fg_sw, top)).grid(
            row=1, column=2, padx=(8, 0))

        ttk.Label(cli_box, text="背景颜色：").grid(row=2, column=0, sticky="e", pady=6)
        cli_bg_sw = tk.Label(cli_box, width=8, bg=cli_bg.get(), relief="solid", bd=1)
        cli_bg_sw.grid(row=2, column=1, sticky="w")
        ttk.Button(cli_box, text="选择", width=10,
                   command=lambda: self._pick_color(cli_bg, cli_bg_sw, top)).grid(
            row=2, column=2, padx=(8, 0))
        ttk.Label(cli_box,
                  text="独立命令行窗口和设备「设置→命令行」都使用这里的字体与颜色",
                  foreground="#777").grid(row=3, column=0, columnspan=3,
                                           sticky="w", pady=(8, 0))

        txt_box = ttk.LabelFrame(f_font, text="默认文字标注颜色", padding=10)
        txt_box.pack(fill="x", pady=(12, 0))
        txt_family = tk.StringVar(value=st.get("text_font_family", "Consolas"))
        txt_size = tk.IntVar(value=int(st.get("text_font_size", 10)))
        txt_style = tk.StringVar(value=st.get("text_font_style", "Normal"))
        txt_fg = tk.StringVar(value=st.get("text_fg", "#000000"))
        txt_bg = tk.StringVar(value=st.get("text_bg", "#90ee90"))

        ttk.Label(txt_box, text="字体：").grid(row=0, column=0, sticky="e", pady=6)
        txt_desc = tk.StringVar()
        ttk.Label(txt_box, textvariable=txt_desc, width=32).grid(row=0, column=1, sticky="w")
        ttk.Combobox(txt_box, textvariable=txt_size, width=5, state="readonly",
                     values=[8, 9, 10, 11, 12, 14, 16, 18, 20, 24]).grid(
            row=0, column=2, sticky="w", padx=(8, 0))
        ttk.Button(txt_box, text="选择", width=10,
                   command=lambda: self._pick_font(txt_family, txt_style, txt_size,
                                                   self._update_font_desc, txt_desc, top)).grid(
            row=0, column=3, padx=(8, 0))

        ttk.Label(txt_box, text="字体颜色：").grid(row=1, column=0, sticky="e", pady=6)
        txt_fg_sw = tk.Label(txt_box, width=8, bg=txt_fg.get(), relief="solid", bd=1)
        txt_fg_sw.grid(row=1, column=1, sticky="w")
        ttk.Button(txt_box, text="选择", width=10,
                   command=lambda: self._pick_color(txt_fg, txt_fg_sw, top)).grid(
            row=1, column=3, padx=(8, 0))

        ttk.Label(txt_box, text="背景颜色：").grid(row=2, column=0, sticky="e", pady=6)
        txt_bg_sw = tk.Label(txt_box, width=8, bg=txt_bg.get(), relief="solid", bd=1)
        txt_bg_sw.grid(row=2, column=1, sticky="w")
        ttk.Button(txt_box, text="选择", width=10,
                   command=lambda: self._pick_color(txt_bg, txt_bg_sw, top)).grid(
            row=2, column=3, padx=(8, 0))

        def reset_fonts():
            cli_family.set(DEFAULT_SETTINGS["cli_font_family"])
            cli_size.set(DEFAULT_SETTINGS["cli_font_size"])
            cli_style.set(DEFAULT_SETTINGS["cli_font_style"])
            cli_fg.set(DEFAULT_SETTINGS["cli_fg"])
            cli_bg.set(DEFAULT_SETTINGS["cli_bg"])
            cli_fg_sw.config(bg=cli_fg.get())
            cli_bg_sw.config(bg=cli_bg.get())
            txt_family.set(DEFAULT_SETTINGS["text_font_family"])
            txt_size.set(DEFAULT_SETTINGS["text_font_size"])
            txt_style.set(DEFAULT_SETTINGS["text_font_style"])
            txt_fg.set(DEFAULT_SETTINGS["text_fg"])
            txt_bg.set(DEFAULT_SETTINGS["text_bg"])
            txt_fg_sw.config(bg=txt_fg.get())
            txt_bg_sw.config(bg=txt_bg.get())
            self._update_font_desc(cli_desc, cli_family, cli_style, cli_size)
            self._update_font_desc(txt_desc, txt_family, txt_style, txt_size)
            self._update_font_desc(txt_desc, txt_family, txt_style, txt_size)

        ttk.Button(txt_box, text="默认", width=10, command=reset_fonts).grid(
            row=3, column=3, sticky="e", pady=(8, 0))
        self._update_font_desc(cli_desc, cli_family, cli_style, cli_size)
        self._update_font_desc(txt_desc, txt_family, txt_style, txt_size)

        # ---------- 服务器设置 ----------
        f_srv = ttk.Frame(nb, padding=12)
        nb.add(f_srv, text="服务器设置")
        local = ttk.LabelFrame(f_srv, text="本地服务器", padding=10)
        local.pack(fill="x")
        ttk.Label(local, text="LocalServer IP：").grid(row=0, column=0, sticky="w")
        local_ip = tk.StringVar(value=str(st.get("local_ip", "127.0.0.1")))
        ttk.Combobox(local, textvariable=local_ip, values=["127.0.0.1", "0.0.0.0"],
                     width=18).grid(row=0, column=1, sticky="w")
        ttk.Label(local, text="LocalServer Port：").grid(row=0, column=2, sticky="w", padx=(12, 0))
        local_port = tk.IntVar(value=int(st.get("local_port", 8010)))
        ttk.Entry(local, textvariable=local_port, width=8).grid(row=0, column=3, sticky="w")
        v_manual = tk.BooleanVar(value=False)
        ttk.Checkbutton(local, text="手动设置", variable=v_manual).grid(
            row=1, column=2, sticky="e", pady=(8, 0))
        ttk.Button(local, text="应用", width=8, command=lambda: messagebox.showinfo(
            "本地服务器", f"本地服务地址：{local_ip.get()}:{local_port.get()}" + chr(10) * 2
            + "（后端在 WSL 里，地址由启动脚本决定，这里只做记录）",
            parent=top)).grid(row=1, column=3, sticky="w", pady=(8, 0))

        remote = ttk.LabelFrame(f_srv, text="远程服务器", padding=10)
        remote.pack(fill="both", expand=True, pady=(10, 0))
        ttk.Label(remote, text="Server IP：").grid(row=0, column=0, sticky="w")
        rip = [tk.StringVar() for _ in range(4)]
        iprow = ttk.Frame(remote)
        iprow.grid(row=0, column=1, sticky="w")
        for i in range(4):
            ttk.Entry(iprow, textvariable=rip[i], width=5).pack(side="left")
            if i < 3:
                ttk.Label(iprow, text=".").pack(side="left")
        ttk.Label(remote, text="Server Port：").grid(row=1, column=0, sticky="w", pady=(6, 0))
        rport = tk.StringVar(value="7885")
        ttk.Entry(remote, textvariable=rport, width=8).grid(row=1, column=1, sticky="w", pady=(6, 0))
        lst = tk.Listbox(remote, height=8, width=28)
        lst.grid(row=0, column=3, rowspan=6, sticky="nsew", padx=(12, 0))
        ttk.Label(remote, text="服务器列表").grid(row=0, column=3, sticky="w", padx=(12, 0))
        remote.columnconfigure(3, weight=1)
        servers = [list(x) for x in (st.get("remote_servers") or [])]
        for ip_, port_ in servers:
            lst.insert("end", f"{ip_}    {port_}")

        def add_server():
            ip_ = ".".join(v.get() or "0" for v in rip)
            port_ = rport.get().strip() or "7885"
            servers.append([ip_, port_])
            lst.insert("end", f"{ip_}    {port_}")

        def del_server():
            s = lst.curselection()
            if s:
                servers.pop(int(s[0]))
                lst.delete(s[0])

        def test_server():
            s = lst.curselection()
            row_i = int(s[0]) if s else (len(servers) - 1 if servers else -1)
            if row_i < 0:
                messagebox.showinfo("测试", "列表里还没有服务器。", parent=top)
                return
            ip_, port_ = servers[row_i]
            ok = False
            try:
                with urllib.request.urlopen(f"http://{ip_}:{port_}/api/state", timeout=3) as f:
                    ok = f.status == 200
            except Exception:
                ok = False
            messagebox.showinfo("测试", f"{ip_}:{port_} " + ("连接成功" if ok else "连不上"),
                                parent=top)

        for i, (txt, cmd) in enumerate((("添加", add_server), ("修改", lambda: None),
                                        ("删除", del_server), ("测试", test_server))):
            ttk.Button(remote, text=txt, width=8, command=cmd).grid(
                row=2 + i, column=2, sticky="w", pady=2, padx=(8, 0))

        # ---------- 工具设置 ----------
        f_tool = ttk.Frame(nb, padding=12)
        nb.add(f_tool, text="工具设置")
        mem = ttk.LabelFrame(f_tool, text="内存优化", padding=10)
        mem.pack(fill="x")
        v_mem = tk.BooleanVar(value=st.get("mem_protect", True))
        ttk.Checkbutton(mem, text="设置系统内存保护", variable=v_mem).grid(row=0, column=0, sticky="w")
        ttk.Label(mem, text="内存剩余下限：").grid(row=0, column=1, sticky="e", padx=(20, 0))
        mem_floor = tk.IntVar(value=int(st.get("mem_floor", 50)))
        ttk.Spinbox(mem, from_=1, to=300, textvariable=mem_floor, width=6).grid(row=0, column=2, sticky="w")
        ttk.Label(mem, text="(1-300)M").grid(row=0, column=3, sticky="w")
        ttk.Label(mem, text="（内存小于8G的用户建议选择）", foreground="#777").grid(
            row=1, column=0, columnspan=4, sticky="w", pady=(4, 0))
        ttk.Label(mem, text="后端空闲自动释放（分钟，0=关闭）：").grid(row=2, column=0, sticky="w", pady=(8, 0))
        idle_backend = tk.IntVar(value=int(st.get("backend_idle_minutes", 10)))
        ttk.Spinbox(mem, from_=0, to=240, textvariable=idle_backend, width=6).grid(
            row=2, column=1, sticky="w", pady=(8, 0))
        ttk.Label(mem, text="(0-240)").grid(row=2, column=2, sticky="w", pady=(8, 0))

        upd = ttk.LabelFrame(f_tool, text="自动更新", padding=10)
        upd.pack(fill="x", pady=(10, 0))
        v_upd = tk.BooleanVar(value=st.get("auto_update", False))
        ttk.Checkbutton(upd, text="开启自动更新检查", variable=v_upd).pack(anchor="w")

        tools = ttk.LabelFrame(f_tool, text="引用工具", padding=10)
        tools.pack(fill="x", pady=(10, 0))
        ttk.Label(tools, foreground="#666", justify="left",
                  text="抓包默认用内置查看器，Wireshark 只是可选项（填了就能一键外部打开）。"
                       + chr(10) + "VLC / Virtual Box 我们用不到，已经去掉。").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))
        paths = {}
        for i, (key, label) in enumerate((("wireshark", "WireShark（可选）："),)):
            ttk.Label(tools, text=label).grid(row=i + 1, column=0, sticky="e", pady=3)
            var = tk.StringVar(value=st.get(key, ""))
            paths[key] = var
            ttk.Entry(tools, textvariable=var, width=46).grid(row=i + 1, column=1, sticky="w")
            ttk.Button(tools, text="浏览", width=8,
                       command=lambda v=var: self._pick_exe(v, top)).grid(
                row=i + 1, column=2, padx=(8, 0))

        # ---------- 按钮 ----------
        def ok():
            self.settings.update({
                "language": lang.get(),
                "show_device_label": bool(v_devlab.get()),
                "show_device_model": bool(v_model.get()),
                "show_iface_label": bool(v_iface.get()),
                "grid_visible": bool(v_grid.get()),
                "snap": bool(v_snap.get()),
                "grid_step": max(20, int(grid_step.get() or 100)),
                "background": bg_path.get() if v_bg.get() else "",
                "background_stretch": bool(v_bg_stretch.get()),
                "work_w": max(600, int(work_w.get() or 2000)),
                "work_h": max(400, int(work_h.get() or 2000)),
                "cli_log": bool(v_cli_log.get()),
                "cli_lines": max(50, int(cli_lines.get() or 200)),
                "cli_path": cli_path.get(),
                "cli_alpha": (1.0 if alpha_mode.get() == "clear"
                              else (0.85 if alpha_mode.get() == "half"
                                    else max(0.2, min(1.0, alpha_val.get() / 255)))),
                "cli_font_family": cli_family.get(),
                "cli_font_size": int(cli_size.get()),
                "cli_font_style": cli_style.get(),
                "cli_fg": cli_fg.get(),
                "cli_bg": cli_bg.get(),
                "text_font_family": txt_family.get(),
                "text_font_size": int(txt_size.get()),
                "text_font_style": txt_style.get(),
                "text_fg": txt_fg.get(),
                "text_bg": txt_bg.get(),
                "mem_protect": bool(v_mem.get()),
                "mem_floor": int(mem_floor.get() or 50),
                "auto_update": bool(v_upd.get()),
                "backend_idle_minutes": max(0, int(idle_backend.get() or 0)),
                "wireshark": paths["wireshark"].get(),
                "local_ip": local_ip.get(),
                "local_port": int(local_port.get() or 8010),
                "remote_servers": servers,
            })
            save_settings(self.settings)
            self.apply_settings()
            top.destroy()

        bar = ttk.Frame(top)
        bar.pack(fill="x", pady=10)
        ttk.Button(bar, text="确定", width=10, command=ok).pack(side="right", padx=(6, 10))
        ttk.Button(bar, text="取消", width=10, command=top.destroy).pack(side="right")

        top.update_idletasks()
        try:
            x = self.winfo_rootx() + (self.winfo_width() - top.winfo_width()) // 2
            y = self.winfo_rooty() + 60
            top.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        except Exception:
            pass
        top.wait_window()

    def _update_font_desc(self, var, family, style, size):
        var.set(f"名称:{family.get()};风格:{style.get()};大小:{size.get()}")

    def _pick_font(self, family, style, size, updater, desc_var, parent=None):
        """选字体：名称 / 风格 / 大小。"""
        top = tk.Toplevel(parent or self)
        top.title("字体")
        top.transient(parent)
        top.resizable(False, False)
        top.grab_set()
        frm = ttk.Frame(top, padding=12)
        frm.pack(fill="both", expand=True)
        fam = tk.StringVar(value=family.get())
        sty = tk.StringVar(value=style.get())
        sz = tk.IntVar(value=int(size.get()))

        ttk.Label(frm, text="名称：").grid(row=0, column=0, sticky="e", pady=4)
        families = sorted(set(tkfont.families()))
        cb = ttk.Combobox(frm, textvariable=fam, values=families, width=30)
        cb.grid(row=0, column=1, sticky="w")
        ttk.Label(frm, text="风格：").grid(row=1, column=0, sticky="e", pady=4)
        ttk.Combobox(frm, textvariable=sty, values=["Normal", "Bold", "Italic", "Bold Italic"],
                     width=14, state="readonly").grid(row=1, column=1, sticky="w")
        ttk.Label(frm, text="大小：").grid(row=2, column=0, sticky="e", pady=4)
        ttk.Spinbox(frm, from_=6, to=48, textvariable=sz, width=6).grid(
            row=2, column=1, sticky="w")

        preview = tk.Label(frm, text="中文 Aa 123", bg="white", relief="solid", bd=1,
                           font=(fam.get(), sz.get()))
        preview.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(8, 4))

        def refresh_preview(_ev=None):
            try:
                stl = {"Normal": "", "Bold": "bold", "Italic": "italic",
                       "Bold Italic": "bold italic"}.get(sty.get(), "")
                font = ((fam.get(), int(sz.get()), stl) if stl
                        else (fam.get(), int(sz.get())))
                preview.config(font=font)
            except Exception:
                pass

        cb.bind("<<ComboboxSelected>>", refresh_preview)
        sty.trace_add("write", lambda *a: refresh_preview())
        sz.trace_add("write", lambda *a: refresh_preview())

        top.update_idletasks()
        try:
            px = (parent or self).winfo_rootx()
            py = (parent or self).winfo_rooty()
            pw = (parent or self).winfo_width()
            ph = (parent or self).winfo_height()
            top.geometry(f"+{max(px + (pw - top.winfo_width()) // 2, 0)}"
                         f"+{max(py + (ph - top.winfo_height()) // 3, 0)}")
        except Exception:
            pass

        def ok():
            family.set(fam.get())
            style.set(sty.get())
            try:
                size.set(int(sz.get()))
            except Exception:
                size.set(10)
            updater(desc_var, family, style, size)
            top.destroy()

        bar = ttk.Frame(frm)
        bar.grid(row=4, column=0, columnspan=2, pady=(8, 0), sticky="e")
        ttk.Button(bar, text="确定", width=8, command=ok).pack(side="left", padx=4)
        ttk.Button(bar, text="取消", width=8, command=top.destroy).pack(side="left")
        top.wait_window()

    def _pick_color(self, var, swatch, parent=None):
        from tkinter import colorchooser
        rgb, hx = colorchooser.askcolor(color=var.get(), parent=parent, title="选择颜色")
        if hx:
            var.set(hx)
            swatch.config(bg=hx)

    def _pick_exe(self, var, parent=None):
        f = filedialog.askopenfilename(title="选择可执行文件",
                                       filetypes=[("可执行文件", "*.exe"), ("全部", "*.*")],
                                       parent=parent)
        if f:
            var.set(f)

    def apply_settings(self):
        """把设置反映到画布/控制台。"""
        st = self.settings
        self.show_grid = bool(st.get("grid_visible", True))
        if hasattr(self, "var_labels"):
            self.var_labels.set(bool(st.get("show_iface_label", True)))
        if hasattr(self, "var_grid"):
            self.var_grid.set(self.show_grid)
        self.redraw()
        self.lbl_mode.config(text="状态: 设置已保存")


    # ---------- 货架（左侧设备区）----------
    def _shelf_wheel(self, ev):
        """只在鼠标位于货架面板上时滚动它，别抢画布/控制台的滚轮。"""
        try:
            w = self.winfo_containing(ev.x_root, ev.y_root)
        except Exception:
            w = None
        inside = False
        while w is not None:
            if w in (getattr(self, "_shelf_frame", None),
                     getattr(self, "shelf_canvas", None),
                     getattr(self, "_shelf_inner", None)):
                inside = True
                break
            w = getattr(w, "master", None)
        if not inside:
            return
        try:
            self.shelf_canvas.yview_scroll(-1 if ev.delta > 0 else 1, "units")
        except Exception:
            pass

    def _tri(self, cv, expanded):
        """画分类的展开/收起三角。"""
        u = self.ui
        cv.delete("all")
        if expanded:
            cv.create_polygon(u(4), u(6), u(12), u(6), u(8), u(11),
                              fill=TEXT_MUT, outline="")
        else:
            cv.create_polygon(u(6), u(4), u(11), u(8), u(6), u(12),
                              fill=TEXT_MUT, outline="")

    def _shelf_toggle(self, grid, arrow, anchor=None):
        """折叠/展开分类；展开时要插回原来的位置，不能追加到末尾。"""
        opened = not grid.winfo_ismapped()
        if grid.winfo_ismapped():
            grid.pack_forget()
        else:
            pad = self.ui(4)
            if anchor is not None:
                grid.pack(after=anchor, fill="x", padx=pad, pady=(0, pad))
            else:
                grid.pack(fill="x", padx=pad, pady=(0, pad))
        if hasattr(arrow, "delete"):
            self._tri(arrow, opened)

    def _set_desc(self, text):
        box = getattr(self, "cat_desc", None)
        if box is None:
            return
        box.config(state="normal")
        box.delete("1.0", "end")
        box.insert("1.0", text)
        box.config(state="disabled")

    def _shelf_drag_motion(self, ev):
        """从货架往画布拖：移动超过 6px 才算拖动。"""
        d = getattr(self, "_shelf_drag", None)
        if not d:
            return
        if not d[4] and (abs(ev.x_root - d[2]) > 6 or abs(ev.y_root - d[3]) > 6):
            d[4] = True
            self.canvas.config(cursor="plus")

    def _shelf_drag_drop(self, ev):
        """松手时如果落在画布上，就在那儿放一台设备。"""
        d = getattr(self, "_shelf_drag", None)
        self._shelf_drag = None
        if not getattr(self, "place_type", None):
            self.canvas.config(cursor="")
        if not d or not d[4]:
            return
        cv = self.canvas
        rx = ev.x_root - cv.winfo_rootx()
        ry = ev.y_root - cv.winfo_rooty()
        if 0 <= rx <= cv.winfo_width() and 0 <= ry <= cv.winfo_height():
            self._add_device(d[1], d[0], cv.canvasx(rx) / self.zoom,
                             cv.canvasy(ry) / self.zoom)

    def _shelf_click(self, key, label, desc, dtype, cell, ev=None):
        self._shelf_drag = ([key, dtype, ev.x_root, ev.y_root, False]
                            if ev is not None and dtype not in (None, "link") else None)
        for _k, (c, _p, _n) in self.shelf_items.items():
            c.configure(bg="#ffffff")
            for ch in c.winfo_children():
                ch.configure(bg="#ffffff")
        cell.configure(bg="#e8f1fb")
        for ch in cell.winfo_children():
            ch.configure(bg="#e8f1fb")
        self._set_desc(label + chr(10) * 2 + desc)
        if dtype == "link":
            self.mode_link()
            return
        if dtype is None:
            self.lbl_mode.config(text="状态: " + label + " 还没接入（只能看图标）")
            return
        self.mode_place(dtype, key)
        self.lbl_mode.config(text="状态: 放置 " + label + "（在画布上单击）")

    # ---------- 文本工具 ----------
    def edit_selected_text(self):
        if getattr(self, "_text_editor", None) is not None:
            return
        idx = getattr(self, "sel_text", None)
        if idx is not None and 0 <= idx < len(self.texts):
            self.start_text_edit(0, 0, idx)

    def text_tool(self):
        """文本工具：点画布放一个文本框，输入完回车。"""
        self.place_type = None
        self.link_mode = False
        self.pan_mode = False
        self.text_mode = True
        self.canvas.config(cursor="xterm")
        self.lbl_mode.config(
            text="状态: 文本（点画布输入；回车确认，Shift+回车换行；长文本自动换行）")

    def _note_at(self, x, y):
        """点到哪段文字了（用文字实际包围盒，留 6px 余量）。"""
        items = getattr(self, "_note_items", {})
        for i in range(len(self.texts) - 1, -1, -1):
            item = items.get(i)
            bb = self.canvas.bbox(item) if item is not None else None
            if bb:
                if bb[0] - 6 <= x <= bb[2] + 6 and bb[1] - 6 <= y <= bb[3] + 6:
                    return i
            else:
                t = self.texts[i]
                if abs(x - t["x"]) < 80 and abs(y - t["y"]) < 20:
                    return i
        return None

    def start_text_edit(self, x, y, index=None):
        """原地编辑：宽度固定、输入时自动换行并随内容变高的多行框。

        Enter 确认，Shift+Enter 换行，Esc 取消。
        """
        if index is not None:
            t = self.texts[index]
            item = getattr(self, "_note_items", {}).get(index)
            bb = self.canvas.bbox(item) if item else None
            x0 = (bb[0] - 6) if bb else t["x"] - 4
            y0 = (bb[1] - 4) if bb else t["y"] - 3
            text = t["text"]
        else:
            x0, y0, text = x - 6, y - 4, ""

        if index is not None:
            item = getattr(self, "_note_items", {}).get(index)
            if item is not None:
                self.canvas.itemconfigure(item, state="hidden")

        box = tk.Text(self.canvas, font=("Microsoft YaHei", 10), bd=1, relief="solid",
                      wrap="char", width=40, height=1, undo=True, padx=4, pady=2)
        win = self.canvas.create_window(x0, y0, window=box, anchor="nw",
                                        width=TEXT_BOX_WIDTH, height=28)
        self._text_editor = box
        box.insert("1.0", text)
        box.tag_add("sel", "1.0", "end")
        done = {"v": False}

        def autosize(_ev=None):
            """输入过程中按“显示行数”自动长高（宽度固定，长文本自动折行）。"""
            try:
                box.update_idletasks()
                lines = box.count("1.0", "end", "displaylines")
                n = int(lines[0]) if lines else 1
                lh = tkfont.Font(font=box.cget("font")).metrics("linespace")
                h = max(n * lh + 12, 30)
                self.canvas.itemconfigure(win, width=TEXT_BOX_WIDTH, height=h)
            except Exception:
                pass

        def finish(_ev=None, save=True):
            if done["v"]:
                return
            done["v"] = True
            value = box.get("1.0", "end-1c").strip()
            self._text_editor = None
            self.canvas.delete(win)
            box.destroy()
            if save:
                if index is not None:
                    if value:
                        self.texts[index]["text"] = value
                    else:
                        self.texts.pop(index)
                elif value:
                    self.texts.append({"x": x0, "y": y0, "text": value})
            self.text_mode = False
            self.sel_text = None
            self.canvas.config(cursor="")
            self.redraw()
            self.lbl_mode.config(text="状态: 已保存文字" if save else "状态: 已取消")

        def on_return(ev):
            if ev.state & 0x0001:          # Shift+Enter 换行
                box.insert("insert", chr(10))
                autosize()
                return "break"
            finish(save=True)
            return "break"

        box.bind("<Return>", on_return)
        box.bind("<Escape>", lambda e: finish(save=False))
        box.bind("<KeyRelease>", autosize)
        box.bind("<Configure>", autosize)
        try:
            self.focus_force()
        except Exception:
            pass
        box.focus_force()
        box.after(50, autosize)
        box.after(400, lambda: box.bind("<FocusOut>", lambda e: finish(save=True)))
        return box

    def mode_pan(self):
        """拖动模式：按住画布平移视图。"""
        self.place_type = None
        self.link_mode = False
        self.pan_mode = True
        self.canvas.config(cursor="fleur")
        self.lbl_mode.config(text="状态: 拖动视图")

    def zoom_in(self):
        self.set_zoom(self.zoom * 1.25)

    def zoom_out(self):
        self.set_zoom(self.zoom / 1.25)

    def zoom_reset(self):
        self.set_zoom(1.0)

    def toggle_labels(self):
        if hasattr(self, "var_labels"):
            self.var_labels.set(not self.var_labels.get())
        self.redraw()

    def toggle_grid(self):
        self.show_grid = not getattr(self, "show_grid", True)
        if hasattr(self, "var_grid"):
            self.var_grid.set(self.show_grid)
        self.redraw()

    def delete_all_links(self):
        if not self.links:
            return
        if not messagebox.askyesno("删除所有连线", f"删除全部 {len(self.links)} 条连线？"):
            return
        if getattr(self, "offline", False):
            self.local["links"] = []
        else:
            for l in list(self.links):
                api(f"/api/links/{l['id']}", "DELETE")
        self.sel_link = None
        self.refresh()
        self.lbl_mode.config(text="状态: 已删除所有连线")

    def open_all_consoles(self):
        if getattr(self, "offline", False):
            self.ensure_backend_async(self.open_all_consoles, "打开控制台")
            return
        routers = [d for d in self.devices.values() if d["type"] == "router"]
        if not routers:
            messagebox.showinfo("打开所有 CLI", "拓扑里没有路由器。")
            return
        for d in routers:
            self.sel = d["id"]
            self.open_console_selected()

    # 货架：分类 -> 设备（图标、名称、映射到后端的类型；None 表示还没接入）
    SHELF = [
        ("交换机", [("ce", "CE", "switch", "CE 系列交换机（按 ENSP-LSW 处理）"),
                    ("s", "S", "switch", "ENSP-LSW 交换机（eNSP Pro）")]),
        ("路由器", [("ne", "NE", "router", "NE 系列路由器（NE40E 镜像）"),
                    ("ar", "AR", "router", "ENSP-AR（AR6700，按 NE40E 镜像处理）")]),
        ("真实镜像（KVM）", [
            ("qemu_ne40e", "NE40E 真机", "qemu_ne40e", "NE40E 真实镜像（KVM，冷启动约 4 分钟）"),
            ("qemu_ce", "CE6800 真机", "qemu_ce", "CE/S6800 真实镜像（KVM，每次 fresh overlay）"),
            ("qemu_s5700", "S5700 真机", "qemu_s5700", "S5700 真实镜像（KVM，串口，冷启动约 40 秒）"),
        ]),
        ("无线设备", [("ap", "AP", "ap", "AP 无线接入点（离线草稿，可放置/连线）"),
                      ("ac", "AC", "ac", "AC 无线控制器（离线草稿，可放置/连线）")]),
        ("防火墙", [("usg", "USG", "usg", "USG 防火墙（离线草稿，可放置/连线）")]),
        ("终端", [("pc_client", "PC-CLIENT", "pc", "PC 客户端（PC 镜像）"),
                  ("pc_server", "PC-SERVER", "pc", "PC 服务器（PC 镜像）"),
                  ("sta", "STA", "sta", "无线终端（连到附近的 AP）"),
                  ("pc_dual", "PC-DUAL", "pc", "双网卡 PC（按 PC 处理）")]),
        ("其他设备", [("cloud", "CLOUD", "cloud", "云：虚拟二层互通")]),
        ("连线", [("link", "连线", "link", "点这里进入连线模式，依次点两台设备选接口")]),
    ]

    def build_body(self):
        main = ttk.Frame(self)
        main.pack(fill="both", expand=True)
        self._body_frame = main

        # ---- 左：货架（和画布之间有分隔线）----
        sw = self.ui(SHELF_W)
        left = tk.Frame(main, width=sw, bg=PANEL_BG,
                        highlightthickness=1, highlightbackground=PANEL_LINE)
        self._shelf_frame = left
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        head = tk.Frame(left, bg=PANEL_HEAD, height=self.ui(28))
        head.pack(fill="x")
        head.pack_propagate(False)
        tk.Label(head, text="货架", bg=PANEL_HEAD, fg=TEXT_SUB,
                 font=("Microsoft YaHei UI", 9, "bold")).pack(
            side="left", padx=self.ui(10))
        tk.Frame(left, bg=PANEL_LINE, height=1).pack(fill="x")

        wrap = tk.Frame(left, bg=PANEL_BG)
        wrap.pack(fill="both", expand=True)
        self.shelf_canvas = tk.Canvas(wrap, bg=PANEL_BG, highlightthickness=0,
                                      bd=0)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.shelf_canvas.yview)
        self.shelf_canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.shelf_canvas.pack(side="left", fill="both", expand=True)
        inner = tk.Frame(self.shelf_canvas, bg=PANEL_BG)
        self._shelf_inner = inner
        self.shelf_canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda e: self.shelf_canvas.configure(
            scrollregion=self.shelf_canvas.bbox("all")))
        self.bind_all("<MouseWheel>", self._shelf_wheel, add="+")

        icon_px = self.ui(SHELF_ICON)
        cell_h = self.ui(SHELF_ROW)
        self.dev_imgs = {}
        self.shelf_items = {}
        for cat, items in self.SHELF:
            # 分类标题：绘制三角 + 小字，不用字母 v 冒充箭头
            row = tk.Frame(inner, bg=PANEL_BG, height=self.ui(26))
            row.pack(fill="x")
            row.pack_propagate(False)
            tri = tk.Canvas(row, width=self.ui(16), height=self.ui(16),
                            bg=PANEL_BG, highlightthickness=0, bd=0)
            tri.pack(side="left", padx=(self.ui(6), 0), pady=self.ui(5))
            self._tri(tri, True)
            tk.Label(row, text=cat, bg=PANEL_BG, fg=TEXT_SUB,
                     font=("Microsoft YaHei UI", 9, "bold")).pack(
                side="left", padx=(self.ui(4), 0))
            grid = tk.Frame(inner, bg=PANEL_BG)
            grid.pack(fill="x", padx=self.ui(4), pady=(0, self.ui(4)))
            grid.columnconfigure(0, weight=1)
            for i, (key, label, dtype, desc) in enumerate(items):
                cell = tk.Frame(grid, bg=PANEL_BG, height=cell_h)
                cell.grid(row=i, column=0, sticky="ew", pady=1)
                cell.grid_propagate(False)
                path = ASSETS / "devices" / (key + ".png")
                if not path.is_file():
                    alias = {"qemu_ne40e": "ne", "qemu_ce": "ce",
                             "qemu_s5700": "s"}.get(key)
                    if alias:
                        path = ASSETS / "devices" / (alias + ".png")
                img = None
                if path.is_file():
                    img = self.icon(path, icon_px)
                    self.dev_imgs[key] = img
                pic = tk.Label(cell, image=img, bg=PANEL_BG, bd=0, text="",
                               padx=0, pady=0, highlightthickness=0)
                if img is None:
                    pic.configure(text="?", fg=TEXT_MUT, font=("Consolas", 12))
                pic.pack(side="left", padx=(self.ui(8), self.ui(6)))
                name = tk.Label(cell, text=label, bg=PANEL_BG, fg=TEXT_MAIN,
                                font=("Microsoft YaHei UI", 9), anchor="w")
                name.pack(side="left", fill="both", expand=True)
                for w in (cell, pic, name):
                    w.bind("<Button-1>", lambda e, k=key, l=label, d=desc, t=dtype,
                           c=cell: self._shelf_click(k, l, d, t, c, e))
                    w.bind("<B1-Motion>", self._shelf_drag_motion)
                    w.bind("<ButtonRelease-1>", self._shelf_drag_drop)
                Tooltip(pic, f"{label}  {desc}")
                Tooltip(name, f"{label}  {desc}")
                self.shelf_items[key] = (cell, pic, name)
            for w in (row, tri):
                w.bind("<Button-1>", lambda e, g=grid, t=tri, a=row:
                       self._shelf_toggle(g, t, a))
            tk.Frame(inner, bg="#e7edf3", height=1).pack(fill="x",
                                                         padx=self.ui(6))

        tk.Frame(left, bg=PANEL_LINE, height=1).pack(fill="x", side="bottom")
        tk.Label(left, text="说明", bg=PANEL_HEAD, fg=TEXT_SUB, anchor="w",
                 font=("Microsoft YaHei UI", 9, "bold")).pack(
            fill="x", side="bottom", ipady=self.ui(2), padx=self.ui(8))
        self.cat_desc = tk.Text(left, height=3, wrap="word", relief="flat",
                                bg=PANEL_BG, fg=TEXT_SUB, bd=0,
                                padx=self.ui(8), pady=self.ui(4),
                                font=("Microsoft YaHei UI", 9),
                                highlightthickness=0)
        self.cat_desc.pack(fill="x", side="bottom")
        self.cat_desc.insert("1.0", "选设备 → 单击画布放置")
        self.cat_desc.config(state="disabled")
        self.after(50, lambda: self.shelf_canvas.yview_moveto(0))

        # ---- 右：画布区 ----
        cvwrap = tk.Frame(main, bg="white",
                          highlightthickness=1, highlightbackground=PANEL_LINE)
        self._canvas_frame = cvwrap
        cvwrap.pack(side="left", fill="both", expand=True, padx=(2, 0))
        self.canvas = tk.Canvas(cvwrap, bg="white", highlightthickness=1,
                                highlightbackground="#9bb4d0")
        vsb = ttk.Scrollbar(cvwrap, orient="vertical", command=self.canvas.yview)
        hsb = ttk.Scrollbar(cvwrap, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        vsb.pack(side="right", fill="y")
        hsb.pack(side="bottom", fill="x")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.bind("<Control-MouseWheel>", self.on_wheel_zoom)
        self.canvas.bind("<MouseWheel>", self.on_canvas_wheel)
        self.zoom = 1.0
        self.cover_radius = float(AP_COVER_RADIUS)
        self.canvas.bind("<Button-1>", self.on_click)
        self.canvas.bind("<B1-Motion>", self.on_drag)
        self.canvas.bind("<ButtonRelease-1>", self.on_release)
        # Windows 把第二次按下发成 WM_LBUTTONDBLCLK，Tk 转成 <Double-1>，
        # 不会再来一个 <Button-1>，所以这个绑定必须有；慢速连点则由 on_click
        # 里的时间+位置判定兜底。
        # 双击绑在窗口上，不绑画布：Tk 的画布双击要求两次落在同一个画布项上，
        # 而单击选中会重绘（项全换新），双击就永远不触发。
        self.bind("<Double-1>", self._dbg_double)
        self.canvas.bind("<Button-3>", self.on_right)
        self.canvas.bind("<Motion>", self.on_motion)
        self.canvas.bind("<Enter>", self.on_canvas_enter)
        self.canvas.bind("<Leave>", self.on_canvas_leave)
        self.show_grid = True
        self.sel = None
        self.drag = None
        self.capturing = None
        self.link_mode = False
        self.selection = set()
        self.band = None
        self.texts = []          # 画布上的文字标注 [{x,y,text}]
        self.shapes = []         # 调色板画的直线/矩形/椭圆
        self.shape_mode = False
        self.shape_drag = None
        self._link_ghost = None
        self.cloud_cfg = {}
        self._cloud_win = None
        self.palette = {"tool": None, "dash": "Solid", "width": 1,
                        "color": "#2f6fd0", "fill": False}
        self._palette_win = None
        self.text_mode = False
        self.sel_text = None
        self.sel_shape = None
        self.drag_text = None
        self._text_editor = None
        self._note_items = {}
        self._bind_keys()
        self.pending = None
        self.sel_link = None


    def on_canvas_wheel(self, ev):
        """滚轮上下滚画布；Shift+滚轮左右滚。"""
        if getattr(ev, "state", 0) & 0x0004:      # Ctrl 交给缩放
            return
        step = -3 if getattr(ev, "delta", 0) > 0 else 3
        if getattr(ev, "state", 0) & 0x0001:
            self.canvas.xview_scroll(step, "units")
        else:
            self.canvas.yview_scroll(step, "units")
        return "break"

    def on_wheel_zoom(self, ev):
        self._close_port_popup()
        self.set_zoom(self.zoom * (1.1 if ev.delta > 0 else 1 / 1.1))

    def set_zoom(self, z):
        self._close_port_popup()
        self.zoom = max(0.4, min(3.0, z))
        self.redraw()
        self.lbl_mode.config(text=f"状态: 缩放 {int(self.zoom * 100)}%")

    def _has_overlap(self, gap=70):
        """导入的实验有时会挤在一起，判断有没有设备贴太近。"""
        items = list(self.devices.values())
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                if (abs(items[i]["x"] - items[j]["x"]) < gap
                        and abs(items[i]["y"] - items[j]["y"]) < gap):
                    return True
        return False

    def _toggle_grid(self):
        self.show_grid = bool(self.var_grid.get())
        self.redraw()

    def auto_layout(self):
        """按拓扑层次重排：从连接最多的设备出发做 BFS，一层一行。"""
        if not self.devices:
            return
        adj = {did: set() for did in self.devices}
        for l in self.links:
            if l["a"] in adj and l["b"] in adj:
                adj[l["a"]].add(l["b"])
                adj[l["b"]].add(l["a"])
        root = max(self.devices, key=lambda d: len(adj[d]))
        layer = {root: 0}
        queue = [root]
        while queue:
            cur = queue.pop(0)
            for nb in adj[cur]:
                if nb not in layer:
                    layer[nb] = layer[cur] + 1
                    queue.append(nb)
        for did in self.devices:
            layer.setdefault(did, 0)
        rows = {}
        for did, lv in layer.items():
            rows.setdefault(lv, []).append(did)
        for lv, ids in rows.items():
            ids.sort(key=lambda d: self.devices[d]["x"])
            width = len(ids)
            for i, did in enumerate(ids):
                x = 160 + i * max(150, 900 // max(width, 1))
                y = 110 + lv * 150
                dev = self.devices[did]
                dev["x"], dev["y"] = float(x), float(y)
                api(f"/api/devices/{did}", "PATCH", {"x": float(x), "y": float(y)})
        self.redraw()
        self.zoom_fit()
        self.lbl_mode.config(text=f"状态: 已自动布局（{len(rows)} 层）")

    def _startup_fit(self, tries=0):
        """开局适应窗口。窗口还没铺开时 canvas 是 1x1，算出来是 8%，被夹到
        40% 下限，看着整张图特别小；所以等它真正有尺寸再算。"""
        if not self.devices:
            return
        if self.canvas.winfo_width() < 300 and tries < 6:
            self.after(200, lambda: self._startup_fit(tries + 1))
            return
        self.zoom_fit()

    def zoom_fit(self):
        """把全部设备（连名字、AP 光圈）塞进可视区域，再滚到内容左上角。"""
        if not self.devices:
            return
        w = max(self.canvas.winfo_width(), 200)
        h = max(self.canvas.winfo_height(), 200)
        xs = [d["x"] for d in self.devices.values()]
        ys = [d["y"] for d in self.devices.values()]
        minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
        span_x = maxx - minx + 260
        span_y = maxy - miny + 260
        z = min(w / span_x, h / span_y, 1.6)
        self.set_zoom(z)
        # set_zoom 之后再滚：scrollregion 是 redraw 末尾按缩放算出来的
        try:
            self.canvas.update_idletasks()
            bb = self.canvas.bbox("all")
            if bb:
                self.canvas.xview_moveto(max(0.0, (minx - 90) * self.zoom) / bb[2])
                self.canvas.yview_moveto(max(0.0, (miny - 90) * self.zoom) / bb[3])
        except Exception:
            pass

    def _mx(self, ev):
        """视口坐标 -> 模型坐标：先补画布滚动偏移，再除以缩放。"""
        cv = self.canvas
        return cv.canvasx(ev.x) / self.zoom, cv.canvasy(ev.y) / self.zoom

    def _bind_keys(self):
        """常用快捷键，尽量贴近 eNSP 的肌肉记忆。"""
        self.bind("<Control-s>", lambda e: self.save_file())
        self.bind("<Control-o>", lambda e: self.open_file())
        self.bind("<Control-n>", lambda e: self.clear_all())
        self.bind("<Control-Alt-s>", lambda e: self.save_lab())
        self.bind("<Control-Alt-o>", lambda e: self.open_sample())
        self.bind("<Control-p>", lambda e: self.print_dialog())
        self.bind("<Control-g>", lambda e: self._tool_click("todo", "向导"))
        self.bind("<Control-e>", lambda e: self.open_selected_settings())
        self.bind("<Control-z>", lambda e: self.do_undo())
        self.bind("<Control-y>", lambda e: self.do_redo())
        self.bind("<Control-0>", lambda e: self.zoom_reset())
        self.bind("<Control-equal>", lambda e: self.zoom_in())
        self.bind("<Control-minus>", lambda e: self.zoom_out())
        self.bind("<Control-r>", lambda e: self.toggle_toolbar())
        self.bind("<Control-l>", lambda e: self.toggle_shelf())
        self.bind("<Control-Alt-a>", lambda e: self.start_all())
        self.bind("<Control-Alt-c>", lambda e: self.stop_all())
        self.bind("<Control-Alt-d>", lambda e: self.capture_selected())
        self.bind("<Control-Alt-e>", lambda e: self.open_settings())
        self.bind("<F1>", lambda e: self.show_help())
        self.bind("<Control-c>", lambda e: self.copy_device())
        self.bind("<Control-v>", lambda e: self.paste_device())
        self.bind("<Delete>", lambda e: self.delete_selected())
        self.bind("<F5>", lambda e: self.start_all())
        self.bind("<F6>", lambda e: self.stop_all())
        self.bind("<F2>", lambda e: self.device_props())
        self.bind("<Escape>", lambda e: self.mode_select())
        self.bind("<Control-Shift-L>", lambda e: self.mode_link())
        self.bind("<Control-a>", lambda e: self.select_all())
        self.bind("<F2>", lambda e: self.edit_selected_text())
        self.bind("<Return>", lambda e: self.edit_selected_text())

    def select_all(self):
        self.selection = set(self.devices)
        self.sel = next(iter(self.selection), None)
        self.redraw()
        self.lbl_mode.config(text=f"状态: 选中 {len(self.selection)} 台设备")

    def copy_device(self):
        dev = self.devices.get(self.sel)
        if not dev:
            return
        self._clip = dict(dev)
        self.lbl_mode.config(text=f"状态: 已复制 {dev['name']}")

    def paste_device(self):
        src = getattr(self, "_clip", None)
        if not src:
            return
        body = {"type": src["type"],
                "x": float(src["x"]) + 60,
                "y": float(src["y"]) + 50}
        if src.get("icon"):
            body["icon"] = src["icon"]
        r = api("/api/devices", "POST", body)
        if r and src.get("pc", {}).get("ip"):
            api(f"/api/devices/{r['id']}/pc-config", "POST", src["pc"])
        self.refresh()
        if r:
            self.sel = r["id"]
            self.redraw()
            self.lbl_mode.config(text=f"状态: 已粘贴 {r['name']}")

    def build_status(self):
        # 状态栏：中性底 + 顶边 1px，三块分工（数量 / 端口 / 状态）
        s = tk.Frame(self, bg=PANEL_HEAD, highlightthickness=1,
                     highlightbackground=PANEL_LINE)
        s.pack(fill="x", side="bottom")
        font = ("Microsoft YaHei UI", 9)
        self.lbl_count = tk.Label(s, text="总数: 0   选中: 0", bg=PANEL_HEAD,
                                  fg=TEXT_MAIN, font=font, padx=self.ui(8))
        self.lbl_count.pack(side="left", pady=self.ui(3))
        self.lbl_ports = tk.Label(s, text="", bg=PANEL_HEAD, fg=TEXT_SUB,
                                  font=("Consolas", 9), padx=self.ui(8))
        self.lbl_ports.pack(side="left", pady=self.ui(3))
        self.lbl_mode = tk.Label(s, text="状态: 就绪", bg=PANEL_HEAD, fg=TEXT_SUB,
                                 font=font, padx=self.ui(10))
        self.lbl_mode.pack(side="right", pady=self.ui(3))
        self.lbl_err = tk.Label(s, text="", bg=PANEL_HEAD, fg=STATE_ERR,
                                font=font, padx=self.ui(10))
        self.lbl_err.pack(side="right", pady=self.ui(3))
        self.lbl_err.bind("<Button-1>", self._show_last_error_dialog)
        global ERROR_HOOK
        ERROR_HOOK = self._show_error
        # 打包成 exe 后 stderr 看不见，界面回调里的异常要自己抓：
        # 写 %TEMP%\ensp_ui_error.log，同时在状态栏红字提示。
        self.report_callback_exception = self._report_cb_exc
        sim = os.environ.get("ENSP_SIM_DBL")
        if sim:
            self.after(2500, lambda: self._sim_dbl(sim))
        if os.environ.get("ENSP_WATCHDOG"):
            self._dbg_watchdog()
        where = os.environ.get("ENSP_DBG_WHERE")
        if where:
            for _t in (1500, 6000, 12000, 20000):
                self.after(_t, lambda: self._dbg_where(where))

    def _sim_dbl(self, dev_id):
        """自测用：模拟双击某台设备（绕过鼠标/DPI）。"""
        d = self.devices.get(dev_id)
        if not d:
            self._dbg_ui(f"sim: 设备不存在 {dev_id}")
            return
        try:
            vx = d["x"] - self.canvas.canvasx(0)
            vy = d["y"] - self.canvas.canvasy(0)
            ev = type("E", (), {"x": vx, "y": vy, "x_root": 0, "y_root": 0,
                                "state": 0})
            self._dbg_ui(f"sim dbl {d.get('name')} -> {vx:.0f},{vy:.0f}")
            self.on_double(ev)
            self._dbg_ui("sim on_double 返回")
        except Exception:
            import traceback
            self._dbg_ui("sim 异常: " + traceback.format_exc()[-800:])

    def _dbg_watchdog(self):
        """调试用：主线程卡住时采样调用栈，定位是谁在阻塞事件循环。"""
        import sys, threading, traceback
        main_id = threading.main_thread().ident
        beat = [0]

        def hb():
            beat[0] += 1
            self.after(100, hb)

        def watch():
            prev_n, prev_t = -1, time.time()
            while True:
                time.sleep(0.2)
                n, now = beat[0], time.time()
                if n == prev_n and now - prev_t > 0.45:
                    fr = sys._current_frames().get(main_id)
                    stack = "".join(traceback.format_stack(fr)) if fr else "?"
                    self._dbg_ui("STALL\n" + stack)
                prev_n, prev_t = n, now

        self.after(100, hb)
        threading.Thread(target=watch, daemon=True).start()

    def _dbg_where(self, name):
        """调试：把某台设备在屏幕上的物理坐标算出来（供自动化点击用）。"""
        c = self.canvas
        d = next((v for v in self.devices.values() if v["name"] == name), None)
        if not d:
            self._dbg_ui(f"where {name}: 没有这台设备")
            return
        self.update_idletasks()
        cx, cy = d["x"] * self.zoom, d["y"] * self.zoom
        wx, wy = cx - c.canvasx(0), cy - c.canvasy(0)
        rx, ry = c.winfo_rootx(), c.winfo_rooty()
        self._dbg_ui(f"where {name} canvas=({cx:.0f},{cy:.0f}) widget=({wx:.0f},{wy:.0f}) "
                     f"canvasxy0=({c.canvasx(0):.0f},{c.canvasy(0):.0f}) "
                     f"root=({rx},{ry}) zoom={self.zoom} wh=({c.winfo_width()},{c.winfo_height()})")

    def _dbg_ui(self, text):
        import os, tempfile
        if not os.environ.get("ENSP_DBG"):
            return
        try:
            with open(os.path.join(tempfile.gettempdir(), "ensp_ui_dbg.log"),
                      "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%H:%M:%S')}.{int(time.time()*1000)%1000:03d} {text}\n")
        except Exception:
            pass

    def _report_cb_exc(self, exc, val, tb):
        import traceback, os, tempfile, datetime
        text = "".join(traceback.format_exception(exc, val, tb))
        try:
            p = os.path.join(tempfile.gettempdir(), "ensp_ui_error.log")
            with open(p, "a", encoding="utf-8") as f:
                f.write(f"\n--- {datetime.datetime.now():%Y-%m-%d %H:%M:%S} ---\n")
                f.write(text)
        except Exception:
            pass
        try:
            self._show_error(f"界面出错: {val}")
        except Exception:
            pass
        return

    def _show_error(self, text):
        """显示后端/环境错误：结构化诊断常驻并可点击查看，普通错误 8 秒后消失。"""
        text = str(text or "").strip()
        if not text:
            return
        self._last_error_text = text
        def apply():
            try:
                m = re.search(r"(错误|提示)代码:\s*([EW]-[A-Za-z0-9-]+)", text)
                if m:
                    kind, code = m.group(1), m.group(2)
                    self.lbl_err.config(text=f"{kind}: {code}（点击查看）", cursor="hand2")
                    if kind == "错误" and code.startswith("E-"):
                        self.lbl_mode.config(text="状态: 后端启动失败，点击右侧错误查看处理办法")
                    if getattr(self, "_err_job", None):
                        try:
                            self.after_cancel(self._err_job)
                        except Exception:
                            pass
                        self._err_job = None
                else:
                    self.lbl_err.config(text=text.splitlines()[0][:140], cursor="hand2")
                    if getattr(self, "_err_job", None):
                        try:
                            self.after_cancel(self._err_job)
                        except Exception:
                            pass
                    self._err_job = self.after(
                        8000, lambda: self.lbl_err.config(text=""))
            except Exception:
                pass
        try:
            if threading.current_thread() is threading.main_thread():
                apply()
            else:
                self.after(0, apply)
        except Exception:
            pass

    def _show_last_error_dialog(self, event=None):
        """点击红色错误区域，显示可复制的完整诊断与处理步骤。"""
        text = getattr(self, "_last_error_text", "") or LAST_ERROR.get("text", "")
        if not text:
            return "break"
        try:
            top = tk.Toplevel(self)
            top.title("eNSP Clone 错误诊断")
            top.configure(bg=PANEL_BG)
            top.geometry("760x460")
            top.transient(self)
            top.minsize(520, 320)
            tk.Label(top, text="请按下面“处理”步骤操作；反馈问题时复制完整诊断内容。",
                     bg=PANEL_BG, fg=TEXT_SUB, font=("Microsoft YaHei UI", 9),
                     justify="left", anchor="w").pack(fill="x", padx=10, pady=(10, 4))
            wrap = ttk.Frame(top)
            wrap.pack(fill="both", expand=True, padx=10, pady=4)
            txt = tk.Text(wrap, wrap="word", font=("Consolas", 10),
                          bg="#ffffff", fg=TEXT_MAIN, relief="solid", bd=1)
            sb = ttk.Scrollbar(wrap, orient="vertical", command=txt.yview)
            txt.configure(yscrollcommand=sb.set)
            txt.pack(side="left", fill="both", expand=True)
            sb.pack(side="right", fill="y")
            txt.insert("1.0", text)
            txt.configure(state="disabled")
            bar = ttk.Frame(top)
            bar.pack(fill="x", padx=10, pady=(4, 10))
            def copy_all():
                try:
                    self.clipboard_clear()
                    self.clipboard_append(text)
                    self.lbl_mode.config(text="状态: 诊断已复制到剪贴板")
                except Exception:
                    pass
            ttk.Button(bar, text="复制诊断", command=copy_all).pack(side="left")
            ttk.Button(bar, text="关闭", command=top.destroy).pack(side="right")
            top.update_idletasks()
            try:
                x = self.winfo_rootx() + max(0, (self.winfo_width() - 760) // 2)
                y = self.winfo_rooty() + max(0, (self.winfo_height() - 460) // 2)
                top.geometry(f"+{x}+{y}")
            except Exception:
                pass
        except Exception:
            pass
        return "break"

    # ---------- 操作 ----------
    def _add_device(self, dtype, icon, x, y):
        """在画布坐标 (x, y) 放一台设备。离线模式落到本地草稿，放完回到选择工具。"""
        if dtype in (None, "link"):
            return False
        # 用整个工作区（scrollregion）当边界，不能用窗口可见高度：
        # 往下滚以后可见高度只有几百，会把落到下面的设备夹回顶部。
        try:
            sr = (str(self.canvas.cget("scrollregion"))
                  .replace("(", " ").replace(")", " ").replace(",", " ").split())
            limit_w = float(sr[2]) / self.zoom
            limit_h = float(sr[3]) / self.zoom
        except Exception:
            st = getattr(self, "settings", {}) or {}
            limit_w = float(st.get("work_w", 2000))
            limit_h = float(st.get("work_h", 2000))
        x = min(max(float(x), 50), max(limit_w - 50, 90))
        y = min(max(float(y), 50), max(limit_h - 60, 90))
        if getattr(self, "offline", False):
            import uuid as _uuid
            prefix = {"router": "R", "switch": "LSW", "cloud": "Cloud", "pc": "PC",
                      "sta": "STA", "ap": "AP", "ac": "AC", "usg": "USG",
                      "qemu_ne40e": "NE", "qemu_ce": "CE", "qemu_s5700": "SW"}
            used = {d["name"] for d in self.local["devices"]}
            base = prefix.get(dtype, "D")
            if dtype == "pc" and icon in ("pc_server", "pc_dual"):
                base = "PC-SERVER" if icon == "pc_server" else "PC-DUAL"
            i = 1
            while f"{base}{i}" in used:
                i += 1
            self.local["devices"].append({
                "id": _uuid.uuid4().hex[:12], "type": dtype,
                "name": f"{base}{i}", "x": x, "y": y, "status": "stopped",
                "icon": icon})
            self.sel = self.local["devices"][-1]["id"]
            self.mode_select()      # 放完一台回到选择工具，接着才能拖动
            self.refresh()
            return True
        payload = {"type": dtype, "x": x, "y": y}
        if icon:
            payload["icon"] = icon
        d = api("/api/devices", "POST", payload)
        if d:
            self.sel = d["id"]
            self.mode_select()
            self.refresh()
            return True
        return False

    def _install_cursor_hook(self):
        """接管主窗口的 WM_SETCURSOR：连线模式下鼠标在画布上时直接用光纤光标。

        只走这一条路，不和 Tk 的 cursor 选项抢，所以不会闪。
        """
        try:
            from ctypes import wintypes
            u = ctypes.windll.user32
            WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_longlong, wintypes.HWND,
                                         ctypes.c_uint, ctypes.c_ulonglong,
                                         ctypes.c_longlong)
            u.SetWindowLongPtrW.restype = ctypes.c_void_p
            u.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int,
                                            ctypes.c_void_p]
            u.CallWindowProcW.restype = ctypes.c_longlong
            u.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND,
                                          ctypes.c_uint, ctypes.c_ulonglong,
                                          ctypes.c_longlong]
            self._wndproc_type = WNDPROC

            def proc(h, msg, wp, lp):
                if (msg == 0x0020 and getattr(self, "link_mode", False)
                        and getattr(self, "fiber_handle", None)):
                    try:
                        pt = wintypes.POINT()
                        u.GetCursorPos(ctypes.byref(pt))
                        cv = self.canvas
                        cx0, cy0 = cv.winfo_rootx(), cv.winfo_rooty()
                        if (cx0 <= pt.x < cx0 + cv.winfo_width()
                                and cy0 <= pt.y < cy0 + cv.winfo_height()):
                            u.SetCursor(self.fiber_handle)
                            return 1
                    except Exception:
                        pass
                return u.CallWindowProcW(self._old_wndproc, h, msg, wp, lp)

            self._wndproc_cb = WNDPROC(proc)
            hwnd = self.canvas.winfo_id()      # 画布自己是一个 HWND
            self._old_wndproc = u.SetWindowLongPtrW(
                hwnd, -4, ctypes.cast(self._wndproc_cb, ctypes.c_void_p))
        except Exception:
            self._wndproc_cb = None
            self._old_wndproc = None

    def _reassert_cursor(self):
        """弹窗抢焦点后 Tk 有时把画布指针打回箭头：只要指针不在弹窗上就补回光纤头。"""
        if not getattr(self, "link_mode", False):
            return
        try:
            self.canvas.config(cursor=self.plug_cursor or "crosshair")
        except Exception:
            pass

    def _force_cursor(self, fiber=True):
        """直接调 Win32 SetCursor，保证指针立刻就是光纤头/箭头。"""
        h = self.fiber_handle if fiber else self.arrow_handle
        if not h:
            return
        try:
            ctypes.windll.user32.SetCursor(h)
        except Exception:
            pass

    # ---------- CLOUD 配置（照 eNSP Pro：Ethernet / UDP / Remote）----------
    # ---------- AC：CAPWAP + SSID ----------
    def _wlan_state(self):
        return (getattr(self, "state", None) or {}).get("wlan") or {}

    def _ap_state(self, ap_id):
        for a in self._wlan_state().get("aps") or []:
            if a.get("id") == ap_id:
                return a
        return {}

    def show_ap_info(self, dev_id):
        """AP 的上线信息（非模态小窗口，双击不会被鼠标抬起事件点掉）。"""
        dev = self.devices.get(dev_id) or {}
        ap = self._ap_state(dev_id)
        win = getattr(self, "_ap_win", None)
        if win is not None:
            try:
                if win[0] == dev_id and win[1].winfo_exists():
                    win[1].deiconify()
                    win[1].lift()
                    return
            except Exception:
                pass
        top = tk.Toplevel(self)
        self._ap_win = (dev_id, top)
        top.title(f"{dev.get('name')} - AP 状态")
        top.configure(bg="#ffffff")
        top.transient(self)
        top.geometry("400x280")
        up = ap.get("state") in ("up", "fat")
        tk.Label(top, text=dev.get("name", ""), bg="#ffffff", fg="#223447",
                 font=("Microsoft YaHei", 13, "bold"), anchor="w").pack(
                     fill="x", padx=18, pady=(16, 4))
        tk.Label(top, text="已上线" if up else "未上线", bg="#ffffff",
                 fg="#1f8a43" if up else "#a04a4a",
                 font=("Microsoft YaHei", 11, "bold"), anchor="w").pack(
                     fill="x", padx=18)
        info = [("MAC：", ap.get("mac") or "—"),
                ("IP 地址：", ap.get("ip") or "—"),
                ("SSID：", ap.get("ssid") or "—"),
                ("管理 AC：", ap.get("ac_name") or "无（胖 AP）"),
                ("业务 VLAN：", str(ap.get("vlan") or "跟随上联"))]
        for k, v in info:
            row = tk.Frame(top, bg="#ffffff")
            row.pack(fill="x", padx=18, pady=2)
            tk.Label(row, text=k, bg="#ffffff", fg="#6b7a89", width=9,
                     anchor="w", font=("Microsoft YaHei", 9)).pack(side="left")
            tk.Label(row, text=v, bg="#ffffff", fg="#223447",
                     font=("Microsoft YaHei", 9)).pack(side="left")
        if not up:
            tk.Label(top, text="原因：" + (ap.get("reason") or "正在读取状态"),
                     bg="#ffffff", fg="#a04a4a", font=("Microsoft YaHei", 9),
                     anchor="w", wraplength=360).pack(fill="x", padx=18, pady=2)
            tk.Label(top, text="检查：AP 和 AC 是否在同一 VLAN、AC 是否已启动。",
                     bg="#ffffff", fg="#7a8b9a", font=("Microsoft YaHei", 8),
                     anchor="w", wraplength=360).pack(fill="x", padx=18)
        tk.Button(top, text="关闭", width=8, command=top.destroy).pack(
            side="right", padx=18, pady=10)
        top.update_idletasks()
        w, h = 400, 280
        px = self.winfo_rootx() + max((self.winfo_width() - w) // 2, 0)
        py = self.winfo_rooty() + max((self.winfo_height() - h) // 2, 0)
        top.geometry(f"{w}x{h}+{max(px, 0)}+{max(py, 0)}")

    def open_cloud(self, dev_id):
        dev = self.devices.get(dev_id)
        if not dev:
            return
        win = getattr(self, "_cloud_win", None)
        if win is not None:
            try:
                win.deiconify()
                win.lift()
                return
            except Exception:
                self._cloud_win = None
        cfg = self.cloud_cfg.setdefault(dev_id, {"eth": [], "udp": [], "remote": ""})
        top = tk.Toplevel(self)
        self._cloud_win = top
        top.title(dev["name"])
        top.configure(bg="#ffffff")
        top.geometry("980x620")
        top.transient(self)

        # 页签：配置 / 命令行
        tabbar = tk.Frame(top, bg="#ffffff")
        tabbar.pack(fill="x", padx=16, pady=(8, 0))
        body = tk.Frame(top, bg="#ffffff")
        body.pack(fill="both", expand=True, padx=16, pady=(6, 12))

        state = {"tab": "cfg", "pane": "eth", "page": None}
        t_cfg = tk.Label(tabbar, text="配置", bg="#ffffff", fg="#2f6fb3",
                         font=("Microsoft YaHei", 10, "bold"), padx=10, pady=6)
        t_cli = tk.Label(tabbar, text="命令行", bg="#ffffff", fg="#6b7a89",
                         font=("Microsoft YaHei", 10), padx=10, pady=6)
        t_cfg.pack(side="left")
        t_cli.pack(side="left")
        line = tk.Frame(tabbar, bg="#2f6fb3", height=2)
        line.pack(fill="x", side="bottom")

        panes = tk.Frame(body, bg="#ffffff")
        panes.pack(fill="both", expand=True)
        left = tk.Frame(panes, bg="#ffffff", width=130)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        right = tk.Frame(panes, bg="#ffffff")
        right.pack(side="left", fill="both", expand=True)

        nav = {}
        for key, name in (("eth", "Ethernet"), ("udp", "UDP"), ("remote", "Remote")):
            lb = tk.Label(left, text=name, bg="#ffffff", fg="#33475b",
                          font=("Microsoft YaHei", 10), anchor="w",
                          padx=14, pady=7, cursor="hand2")
            lb.pack(fill="x")
            lb.bind("<Button-1>", lambda e, k=key: self._cloud_pane(k))
            nav[key] = lb

        tablewrap = tk.Frame(right, bg="#ffffff")
        tablewrap.pack(fill="both", expand=True)
        tree = ttk.Treeview(tablewrap, show="headings", height=8)
        sb = ttk.Scrollbar(tablewrap, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        tree.bind("<Double-1>", lambda e, t=tree: self._cloud_dbl(t, e))

        btns = tk.Frame(right, bg="#ffffff")
        btns.pack(fill="x", pady=(10, 0))
        b_add = tk.Button(btns, text="添加", relief="flat", bg="#f2f7fd",
                          fg="#2f6fb3", font=("Microsoft YaHei", 10),
                          padx=16, pady=4, command=lambda: self._cloud_add())
        b_add.pack(side="left")
        b_del = tk.Button(btns, text="删除选中", relief="flat", bg="#f2f7fd",
                          fg="#2f6fb3", font=("Microsoft YaHei", 10),
                          padx=16, pady=4, command=lambda: self._cloud_del(tree))
        b_del.pack(side="left", padx=8)
        b_ok = tk.Button(btns, text="应用", relief="flat", bg="#2f8fe8", fg="#ffffff",
                         font=("Microsoft YaHei", 10, "bold"), padx=22, pady=4,
                         command=lambda: self._cloud_apply())
        b_ok.pack(side="right")
        b_ref = tk.Button(btns, text="刷新", relief="flat", bg="#f2f7fd",
                          fg="#2f6fb3", font=("Microsoft YaHei", 10),
                          padx=16, pady=4, command=lambda: self._cloud_refresh(tree))
        b_ref.pack(side="right", padx=8)

        tk.Label(right, text="接外网：把设备配成 192.168.137.0/24（如 192.168.137.10），"
                             "网关 192.168.137.1，云会自动 NAT 出去。",
                 bg="#ffffff", fg="#7a8b9a", font=("Microsoft YaHei", 8),
                 anchor="w", wraplength=700, justify="left").pack(fill="x", pady=(8, 0))

        cli = tk.Text(body, bg="#0b0f14", fg="#d8e2ee", insertbackground="#d8e2ee",
                      relief="flat", font=("Consolas", 10), padx=10, pady=8)
        self._cloud_ui = {"win": top, "dev": dev_id, "cfg": cfg, "tree": tree,
                          "state": state, "nav": nav, "t_cfg": t_cfg,
                          "t_cli": t_cli, "panes": panes, "cli": cli,
                          "left": left, "right": right}
        self._cloud_refresh(tree)
        self._cloud_pane("eth")
        self._cloud_tab("cfg")
        t_cfg.bind("<Button-1>", lambda e: self._cloud_tab("cfg"))
        t_cli.bind("<Button-1>", lambda e: self._cloud_tab("cli"))
        top.protocol("WM_DELETE_WINDOW", self._cloud_close)
        # 放在主窗口正中，而不是屏幕左上角
        top.update_idletasks()
        w, h = 980, 620
        px = self.winfo_rootx() + max((self.winfo_width() - w) // 2, 0)
        py = self.winfo_rooty() + max((self.winfo_height() - h) // 2, 0)
        px = min(max(px, 0), self.winfo_screenwidth() - w - 8)
        py = min(max(py, 0), self.winfo_screenheight() - h - 48)
        top.geometry(f"{w}x{h}+{int(px)}+{int(py)}")

    def _cloud_close(self):
        try:
            if self._cloud_win is not None:
                self._cloud_win.destroy()
        except Exception:
            pass
        self._cloud_win = None
        self._cloud_ui = None

    def _cloud_tab(self, which):
        ui = getattr(self, "_cloud_ui", None)
        if not ui:
            return
        ui["state"]["tab"] = which
        ui["t_cfg"].configure(fg="#2f6fb3" if which == "cfg" else "#6b7a89",
                              font=("Microsoft YaHei", 10,
                                    "bold" if which == "cfg" else "normal"))
        ui["t_cli"].configure(fg="#2f6fb3" if which == "cli" else "#6b7a89",
                              font=("Microsoft YaHei", 10,
                                    "bold" if which == "cli" else "normal"))
        if which == "cfg":
            ui["cli"].pack_forget()
            ui["panes"].pack(fill="both", expand=True)
        else:
            ui["panes"].pack_forget()
            ui["cli"].pack(fill="both", expand=True)
            self._cloud_cli_text()

    def _cloud_pane(self, key):
        ui = getattr(self, "_cloud_ui", None)
        if not ui:
            return
        ui["state"]["pane"] = key
        for k, lb in ui["nav"].items():
            lb.configure(fg="#2f6fb3" if k == key else "#33475b",
                         bg="#eef5fd" if k == key else "#ffffff")
        self._cloud_refresh(ui["tree"])

    def _cloud_cols(self):
        ui = getattr(self, "_cloud_ui", None)
        pane = ui["state"]["pane"] if ui else "eth"
        if pane == "eth":
            return ("名称", "操作")
        if pane == "udp":
            return ("名称", "本地IP", "本地端口 (5000 - 5999)",
                    "远程IP", "远程端口", "操作")
        return ("远程地址",)

    def _cloud_refresh(self, tree):
        ui = getattr(self, "_cloud_ui", None)
        if not ui:
            return
        pane = ui["state"]["pane"]
        cfg = ui["cfg"]
        cols = self._cloud_cols()
        tree.delete(*tree.get_children())
        tree.configure(columns=cols)
        widths = {"名称": 150, "操作": 70, "远程地址": 460,
                  "本地IP": 130, "本地端口 (5000 - 5999)": 190,
                  "远程IP": 130, "远程端口": 100}
        for c in cols:
            tree.heading(c, text=c)
            tree.column(c, width=widths.get(c, 100), anchor="w")
        if pane == "eth":
            for e in cfg.get("eth", []):
                tree.insert("", "end", values=(e.get("name", ""), "删除"))
        elif pane == "udp":
            for u in cfg.get("udp", []):
                tree.insert("", "end", values=(
                    u.get("name", ""), u.get("lip", ""), u.get("lport", ""),
                    u.get("rip", ""), u.get("rport", ""), "删除"))
        else:
            r = cfg.get("remote", "")
            if r:
                tree.insert("", "end", values=(r,))

    def _cloud_ask(self, fields):
        """一个简单的多字段输入框；返回 dict 或 None。"""
        top = tk.Toplevel(self)
        top.title("添加")
        top.transient(self._cloud_win or self)
        top.grab_set()
        top.resizable(False, False)
        frm = ttk.Frame(top, padding=12)
        frm.pack(fill="both", expand=True)
        vars_ = {}
        for i, (key, label, default) in enumerate(fields):
            ttk.Label(frm, text=label + "：").grid(row=i, column=0, sticky="e", pady=4)
            v = tk.StringVar(value=default)
            ttk.Entry(frm, textvariable=v, width=34).grid(row=i, column=1, pady=4)
            vars_[key] = v
        res = {}

        def ok():
            res.update({k: v.get().strip() for k, v in vars_.items()})
            top.destroy()

        bar = ttk.Frame(frm)
        bar.grid(row=len(fields), column=0, columnspan=2, pady=(10, 0))
        ttk.Button(bar, text="确定", command=ok).pack(side="left", padx=6)
        ttk.Button(bar, text="取消", command=top.destroy).pack(side="left")
        top.wait_window()
        return res or None

    def _cloud_add(self):
        ui = getattr(self, "_cloud_ui", None)
        if not ui:
            return
        pane = ui["state"]["pane"]
        cfg = ui["cfg"]
        if pane == "eth":
            r = self._cloud_ask([("name", "名称", f"Ethernet{len(cfg['eth'])}")])
            if r and r.get("name"):
                cfg["eth"].append({"name": r["name"]})
        elif pane == "udp":
            n = len(cfg["udp"]) + 1
            r = self._cloud_ask([
                ("name", "名称", f"UDP{n}"),
                ("lip", "本地 IP", "127.0.0.1"),
                ("lport", "本地端口", str(5000 + n)),
                ("rip", "远程 IP", "127.0.0.1"),
                ("rport", "远程端口", str(5000 + n)),
            ])
            if r:
                try:
                    lp, rp = int(r["lport"]), int(r["rport"])
                except ValueError:
                    messagebox.showerror("UDP", "端口必须是数字。", parent=self._cloud_win)
                    return
                if not (5000 <= lp <= 5999):
                    messagebox.showerror("UDP", "本地端口要在 5000–5999 之间。",
                                         parent=self._cloud_win)
                    return
                cfg["udp"].append(dict(r, lport=lp, rport=rp))
        else:
            r = self._cloud_ask([("remote", "远程地址",
                                  cfg.get("remote") or "telnet://0.0.0.0:8000")])
            if r is not None:
                cfg["remote"] = r.get("remote", "")
        self._cloud_refresh(ui["tree"])

    def _cloud_dbl(self, tree, ev):
        ui = getattr(self, "_cloud_ui", None)
        if not ui:
            return
        col = tree.identify_column(ev.x)
        cols = self._cloud_cols()
        try:
            name = int(col.replace("#", "")) - 1
        except ValueError:
            return
        if 0 <= name < len(cols) and cols[name] == "操作":
            row = tree.identify_row(ev.y)
            if row:
                tree.selection_set(row)
                self._cloud_del(tree)

    def _cloud_del(self, tree):
        ui = getattr(self, "_cloud_ui", None)
        if not ui:
            return
        sel = tree.selection()
        if not sel:
            return
        idx = tree.index(sel[0])
        cfg = ui["cfg"]
        pane = ui["state"]["pane"]
        try:
            if pane == "eth":
                cfg["eth"].pop(idx)
            elif pane == "udp":
                cfg["udp"].pop(idx)
            else:
                cfg["remote"] = ""
        except Exception:
            pass
        self._cloud_refresh(tree)

    def _cloud_apply(self):
        ui = getattr(self, "_cloud_ui", None)
        if not ui:
            return
        did = ui["dev"]
        self.cloud_cfg[did] = ui["cfg"]
        self.lbl_mode.config(
            text=f"状态: {self.name_of(did)} 配置已应用（{len(ui['cfg']['eth'])} 条 Ethernet，"
                 f"{len(ui['cfg']['udp'])} 条 UDP）")
        try:
            self._cloud_cli_text()
        except Exception:
            pass

    def _cloud_cli_text(self):
        ui = getattr(self, "_cloud_ui", None)
        if not ui:
            return
        cfg = ui["cfg"]
        lines = [f"# {self.name_of(ui['dev'])}",
                 "# 这个云是软件二层桥，没有 VRP CLI；下面是当前配置：", ""]
        lines.append("[Ethernet]")
        for e in cfg.get("eth", []):
            lines.append(f"  {e.get('name')}")
        lines.append("")
        lines.append("[UDP]")
        for u in cfg.get("udp", []):
            lines.append(f"  {u.get('name')}  {u.get('lip')}:{u.get('lport')} -> "
                         f"{u.get('rip')}:{u.get('rport')}")
        lines.append("")
        lines.append("[Remote]")
        lines.append(f"  {cfg.get('remote', '')}")
        ui["cli"].delete("1.0", "end")
        ui["cli"].insert("1.0", chr(10).join(lines))
        ui["cli"].configure(state="disabled")

    # ---------- 调色板（直线 / 矩形 / 椭圆）----------
    DASHES = {"Solid": None, "Dash": (7, 4), "Dot": (2, 3),
              "DashDot": (7, 4, 2, 4), "DashDotDot": (7, 4, 2, 4, 2, 4),
              "Custom": (5, 3)}

    def _dash(self, name=None):
        return self.DASHES.get(name or self.palette.get("dash"), None)

    def open_palette(self):
        """eNSP 的调色板：选直线/矩形/椭圆，设边框类型、粗细和颜色，然后到画布上拖。"""
        win = getattr(self, "_palette_win", None)
        if win is not None:
            try:
                win.deiconify()
                win.lift()
                win.focus_force()
                return
            except Exception:
                self._palette_win = None
        top = tk.Toplevel(self)
        self._palette_win = top
        top.title("调色板")
        top.transient(self)
        top.resizable(False, False)
        top.configure(bg="#e9f1fa")
        frm = tk.Frame(top, bg="#e9f1fa", highlightthickness=1,
                       highlightbackground="#9fb6cf")
        frm.pack(fill="both", expand=True, padx=2, pady=2)

        bar = tk.Frame(frm, bg="#cfe0f2")
        bar.pack(fill="x")
        tk.Label(bar, text="调色板", bg="#cfe0f2", fg="#1f3a56",
                 font=("Microsoft YaHei", 9, "bold")).pack(side="left", padx=8, pady=3)

        body = tk.Frame(frm, bg="#e9f1fa")
        body.pack(fill="both", expand=True, padx=16, pady=10)

        tools = tk.Frame(body, bg="#e9f1fa")
        tools.pack(fill="x", pady=(0, 12))
        self._pal_btns = {}
        for key, name in (("line", "直线"), ("rect", "矩形"), ("ellipse", "椭圆")):
            cv = tk.Canvas(tools, width=96, height=62, bg="#f6faff",
                           highlightthickness=2, highlightbackground="#b9cbe0",
                           cursor="hand2")
            cv.pack(side="left", padx=18)
            if key == "line":
                cv.create_line(24, 42, 72, 20, fill="#b58b3a", width=4,
                               capstyle="round")
            elif key == "rect":
                cv.create_rectangle(30, 16, 66, 46, fill="#e9c46a",
                                    outline="#8a6a24", width=2)
                cv.create_line(34, 20, 34, 42, fill="#f6e3a8", width=3)
            else:
                cv.create_oval(28, 16, 68, 46, fill="#e9c46a",
                               outline="#8a6a24", width=2)
                cv.create_arc(32, 20, 50, 40, start=100, extent=80,
                              style="arc", outline="#f6e3a8", width=3)
            cv.bind("<Button-1>", lambda e, k=key: self._palette_tool(k))
            Tooltip(cv, name)
            self._pal_btns[key] = cv

        grid = tk.Frame(body, bg="#e9f1fa")
        grid.pack(fill="x", pady=2)
        tk.Label(grid, text="边框类型：", bg="#e9f1fa", fg="#1f3a56",
                 font=("Microsoft YaHei", 9)).grid(row=0, column=0, sticky="e", pady=4)
        self.var_dash = tk.StringVar(value=self.palette.get("dash", "Solid"))
        cb1 = ttk.Combobox(grid, textvariable=self.var_dash, state="readonly",
                           width=22, values=list(self.DASHES.keys()))
        cb1.grid(row=0, column=1, sticky="w", pady=4)
        cb1.bind("<<ComboboxSelected>>",
                 lambda e: self.palette.update(dash=self.var_dash.get()))

        tk.Label(grid, text="边框粗细：", bg="#e9f1fa", fg="#1f3a56",
                 font=("Microsoft YaHei", 9)).grid(row=1, column=0, sticky="e", pady=4)
        self.var_width = tk.StringVar(value=str(self.palette.get("width", 1)))
        cb2 = ttk.Combobox(grid, textvariable=self.var_width, state="readonly",
                           width=8, values=[str(i) for i in range(1, 11)])
        cb2.grid(row=1, column=1, sticky="w", pady=4)
        cb2.bind("<<ComboboxSelected>>",
                 lambda e: self.palette.update(width=int(self.var_width.get())))

        sw = tk.Frame(grid, bg="#e9f1fa")
        sw.grid(row=2, column=0, columnspan=2, sticky="w", pady=(8, 2))
        self.swatch = tk.Button(sw, bg=self.palette.get("color", "#2f6fd0"),
                                width=5, height=2, relief="flat", bd=1,
                                command=self._palette_color)
        self.swatch.pack(side="left", padx=(18, 20))
        self._fill_btns = {}
        for key, name in ((False, "不填充"), (True, "填充")):
            cv = tk.Canvas(sw, width=120, height=42, bg="#f6faff",
                           highlightthickness=1, highlightbackground="#b9cbe0",
                           cursor="hand2")
            cv.pack(side="left", padx=(8, 4))
            cv.create_oval(12, 11, 32, 31, outline="#5b7288", width=2,
                           tags="ring")
            cv.create_text(40, 21, text=name, anchor="w", fill="#1f3a56",
                           font=("Microsoft YaHei", 11), tags="txt")
            cv.bind("<Button-1>", lambda e, v=key: self._set_fill(v))
            self._fill_btns[key] = cv
        self._fill_mark()

        top.bind("<Escape>", lambda e: self._close_palette())
        top.protocol("WM_DELETE_WINDOW", self._close_palette)
        top.geometry(f"+{self.winfo_rootx() + 260}+{self.winfo_rooty() + 140}")
        self._palette_mark()

    def _palette_mark(self):
        for key, cv in getattr(self, "_pal_btns", {}).items():
            on = self.palette.get("tool") == key
            cv.configure(highlightbackground="#4f8cff" if on else "#b9cbe0",
                         highlightthickness=2)
        if getattr(self, "swatch", None) is not None:
            try:
                self.swatch.configure(bg=self.palette.get("color", "#2f6fd0"))
            except Exception:
                pass

    def _fill_mark(self):
        for val, cv in getattr(self, "_fill_btns", {}).items():
            on = bool(self.palette.get("fill", False)) == val
            cv.delete("dot")
            if on:
                cv.create_oval(17, 16, 27, 26, fill="#2f6fd0", outline="",
                               tags="dot")
            cv.configure(highlightbackground="#4f8cff" if on else "#b9cbe0",
                         bg="#eaf3ff" if on else "#f6faff")

    def _set_fill(self, val):
        self.palette["fill"] = bool(val)
        self._fill_mark()

    def _palette_color(self):
        from tkinter import colorchooser
        rgb, hx = colorchooser.askcolor(self.palette.get("color"), parent=self)
        if hx:
            self.palette["color"] = hx
            self._palette_mark()

    def _palette_tool(self, key):
        self.palette["tool"] = key
        self._palette_mark()
        self.shape_mode = True
        self.place_type = None
        self.link_mode = False
        self.pan_mode = False
        self.pending = None
        self.shape_drag = None
        self.canvas.config(cursor="crosshair")
        name = {"line": "直线", "rect": "矩形", "ellipse": "椭圆"}[key]
        self.lbl_mode.config(text=f"状态: 调色板 - 拖动画{name}（Esc 退出）")

    def _close_palette(self):
        try:
            if self._palette_win is not None:
                self._palette_win.destroy()
        except Exception:
            pass
        self._palette_win = None
        if getattr(self, "shape_mode", False):
            self.shape_mode = False
            self.shape_drag = None
            self.canvas.config(cursor="")
            self.redraw()

    def _shape_exit(self):
        self.shape_mode = False
        self.shape_drag = None
        self.canvas.config(cursor="")
        self.lbl_mode.config(text="状态: 选择")
        self.redraw()

    def _draw_shape(self, sh, tag="shape"):
        cv = self.canvas
        color = sh.get("color", "#2f6fd0")
        filled = bool(sh.get("fill", False)) and sh["kind"] in ("rect", "ellipse")
        opt = {"fill": color if filled else "", "outline": color,
               "width": max(1, int(sh.get("width", 1))), "tags": tag}
        dsh = self._dash(sh.get("dash"))
        if dsh:
            opt["dash"] = dsh
        x0, y0, x1, y1 = sh["x0"], sh["y0"], sh["x1"], sh["y1"]
        if sh["kind"] == "line":
            cv.create_line(x0, y0, x1, y1, **opt)
        elif sh["kind"] == "rect":
            cv.create_rectangle(min(x0, x1), min(y0, y1),
                                max(x0, x1), max(y0, y1), **opt)
        else:
            cv.create_oval(min(x0, x1), min(y0, y1),
                           max(x0, x1), max(y0, y1), **opt)

    def _set_sta_wifi(self, sta_id, ap_id):
        api(f"/api/devices/{sta_id}/wifi", "POST", {"ap": ap_id})
        self.refresh()
        if ap_id and sta_id not in ((self.state or {}).get("wifi") or {}):
            ast = self._ap_state(ap_id)
            messagebox.showinfo(
                "无线连接",
                f"连不上 {self.name_of(ap_id)}。" + chr(10)
                + f"原因：{ast.get('reason') or 'AP 未上线或超出覆盖范围'}")
            return
        self.lbl_mode.config(
            text="状态: STA 已连接 " + (self.name_of(ap_id) if ap_id else "（已断开无线）"))

    def _shape_z(self, i, top):
        if 0 <= i < len(self.shapes):
            sh = self.shapes.pop(i)
            self.shapes.append(sh) if top else self.shapes.insert(0, sh)
            self.sel_shape = len(self.shapes) - 1 if top else 0
            self.redraw()

    def _shape_color(self, i):
        if not (0 <= i < len(self.shapes)):
            return
        from tkinter import colorchooser
        rgb, hx = colorchooser.askcolor(self.shapes[i].get("color"), parent=self)
        if hx:
            self.shapes[i]["color"] = hx
            self.redraw()

    def _shape_del(self, i):
        if 0 <= i < len(self.shapes):
            self.shapes.pop(i)
            self.sel_shape = None
            self.redraw()
            self.lbl_mode.config(text="状态: 已删除图形")

    def _shape_hit(self, x, y, tol=7):
        for i in range(len(self.shapes) - 1, -1, -1):
            sh = self.shapes[i]
            x0, y0, x1, y1 = sh["x0"], sh["y0"], sh["x1"], sh["y1"]
            if sh["kind"] == "line":
                dx, dy = x1 - x0, y1 - y0
                seg = dx * dx + dy * dy
                t = 0 if not seg else max(0, min(1, ((x - x0) * dx + (y - y0) * dy) / seg))
                if ((x - (x0 + t * dx)) ** 2 + (y - (y0 + t * dy)) ** 2) <= tol * tol:
                    return i
            else:
                l, r = min(x0, x1), max(x0, x1)
                t, b = min(y0, y1), max(y0, y1)
                if sh.get("fill", False):
                    if sh["kind"] == "rect":
                        if l - tol <= x <= r + tol and t - tol <= y <= b + tol:
                            return i
                    else:
                        cx, cy = (l + r) / 2, (t + b) / 2
                        a, bb = max((r - l) / 2, 1), max((b - t) / 2, 1)
                        v = (((x - cx) / a) ** 2 + ((y - cy) / bb) ** 2) ** 0.5
                        if v <= 1.03:
                            return i
                if sh["kind"] == "rect":
                    near_x = min(abs(x - l), abs(x - r)) <= tol and t - tol <= y <= b + tol
                    near_y = min(abs(y - t), abs(y - b)) <= tol and l - tol <= x <= r + tol
                    if near_x or near_y:
                        return i
                else:
                    cx, cy = (l + r) / 2, (t + b) / 2
                    a, bb = max((r - l) / 2, 1), max((b - t) / 2, 1)
                    v = (((x - cx) / a) ** 2 + ((y - cy) / bb) ** 2) ** 0.5
                    if abs(v - 1) * min(a, bb) <= tol:
                        return i
        return None

    def mode_place(self, kind, icon=None):
        self._plug_hide()
        self.sel_shape = None
        self.place_type = kind
        self.place_icon = icon
        self.link_mode = False
        self.pan_mode = False
        self.pending = None
        self.lbl_mode.config(text=f"状态: 放置 {kind}（点击画布）")
        self.canvas.config(cursor="crosshair")

    def mode_select(self):
        self._close_port_popup()
        self._plug_hide()
        self._ghost_clear()
        self.shape_mode = False
        self.shape_drag = None
        self.place_type = None
        self.place_icon = None
        self.link_mode = False
        self.pan_mode = False
        self.pending = None
        self.lbl_mode.config(text="状态: 选择")
        self.canvas.config(cursor="")

    def mode_link(self):
        self._close_port_popup()
        self.sel_shape = None
        self.place_type = None
        self.link_mode = True
        self.pan_mode = False
        self.pending = None
        self.lbl_mode.config(text="状态: 连线（点设备弹出接口，右键取消）")
        self.canvas.config(cursor=self.plug_cursor or "crosshair")
        self._plug_xy = None

    def clear_all(self):
        if not messagebox.askyesno("新建", "清空当前拓扑？"):
            return
        for d in list(self.devices.values()):
            api(f"/api/devices/{d['id']}", "DELETE")
        self.refresh()

    def delete_selected(self):
        if getattr(self, "_text_editor", None) is not None:
            return          # 正在编辑文字：Delete 是删字符，不是删文本框
        si = getattr(self, "sel_shape", None)
        if si is not None and 0 <= si < len(self.shapes):
            self.shapes.pop(si)
            self.sel_shape = None
            self.redraw()
            self.lbl_mode.config(text="状态: 已删除图形")
            return
        idx = getattr(self, "sel_text", None)
        if idx is not None and 0 <= idx < len(self.texts):
            self.texts.pop(idx)
            self.sel_text = None
            self.redraw()
            self.lbl_mode.config(text="状态: 已删除文字")
            return
        ids = set(self.selection)
        if not ids and self.sel:
            ids = {self.sel}
        ids = {i for i in ids if i in self.devices}
        if not ids:
            return
        if len(ids) == 1:
            dev = self.devices[next(iter(ids))]
            tip = f"删除 {dev['name']}？"
        else:
            names = "、".join(sorted(self.devices[i]["name"] for i in ids))
            tip = f"删除这 {len(ids)} 台设备？\n{names}"
        if not messagebox.askyesno("删除", tip + "\n\n设备配置会一起删除。"):
            return
        if getattr(self, "offline", False):
            self.local["devices"] = [d for d in self.local["devices"] if d["id"] not in ids]
            self.local["links"] = [l for l in self.local["links"]
                                   if l["a"] not in ids and l["b"] not in ids]
        else:
            def work():
                for did in ids:
                    api(f"/api/devices/{did}", "DELETE", timeout=300)
            self._run_async(f"正在删除 {len(ids)} 台设备", work)
        self.sel = None
        self.selection = set()

    def _run_async(self, title, fn, on_done=None):
        """耗时操作放到后台线程，界面继续刷新并显示百分比。"""
        self._busy = True
        self._async_err = None
        self._async_done = False
        self._async_on_done = on_done
        self.lbl_mode.config(text=f"状态: {title}...")

        def worker():
            try:
                fn()
            except Exception as e:
                self._async_err = e
            finally:
                self._async_done = True

        threading.Thread(target=worker, daemon=True).start()
        self._progress_tick()

    def _progress_tick(self):
        if not getattr(self, "_busy", False):
            return
        try:
            self._progress_poll()
        except Exception:
            pass
        if getattr(self, "_async_done", False):
            self._busy = False
            err = getattr(self, "_async_err", None)
            cb = getattr(self, "_async_on_done", None)
            self._async_on_done = None
            self.progress = {}
            try:
                self.refresh()
            except Exception:
                pass
            if err:
                messagebox.showerror("操作失败", str(err))
            elif cb:
                cb()
            return
        self.after(400, self._progress_tick)

    def _progress_poll(self):
        st = api("/api/state", timeout=4)
        if not st:
            return
        self.state = st
        self.progress = st.get("progress") or {}
        status = st.get("status", {}) or {}
        for d in st.get("topology", {}).get("devices", []):
            cur = self.devices.get(d["id"])
            if cur is not None:
                cur["status"] = status.get(d["id"], cur.get("status"))
        self.redraw()

    def start_all(self):
        if getattr(self, "offline", False):
            self.ensure_backend_async(self.start_all, "启动设备")
            return
        self._run_async("正在启动设备",
                        lambda: api("/api/start-all", "POST", timeout=900),
                        self.poll_health)

    def restart_all(self):
        """停机再起：改了连线/配置之后一键让所有设备重新枚举端口。"""
        if not messagebox.askyesno("重新启动全部", "将停止并重启所有设备（配置不丢），继续？"):
            return

        def work():
            api("/api/stop-all", "POST", timeout=180)
            api("/api/start-all", "POST", timeout=900)

        self._run_async("正在重新启动", work, self.poll_health)

    def stop_all(self):
        if getattr(self, "offline", False):
            self.lbl_mode.config(text="状态: 离线草稿模式")
            return
        def done():
            self._polling = False
        self._run_async("正在停止全部",
                        lambda: api("/api/stop-all", "POST", timeout=180),
                        done)
        self.lbl_mode.config(text="状态: 已停止")

    def poll_health(self):
        """启动后轮询真实就绪状态：容器起来 ≠ VRP 能用，VRP 还要等 ~90 秒。"""
        self._polling = True
        self._poll()

    def _poll(self):
        if not getattr(self, "_polling", False):
            return
        h = api("/api/health", timeout=10)
        if not h:
            self.lbl_mode.config(text="状态: 后端无响应")
            self._polling = False
            return
        before = {d: dev.get("status") for d, dev in self.devices.items()}
        self._apply_health(h["devices"])
        if before != {d: dev.get("status") for d, dev in self.devices.items()}:
            self.redraw()
        self.lbl_mode.config(
            text=f"状态: 启动中… VRP 就绪 {h['ready']}/{h['total']}")
        if h["ready"] >= h["total"]:
            self._polling = False
            self.lbl_mode.config(text=f"状态: 全部就绪（{h['total']} 台）")
            return
        self.after(3000, self._poll)

    def capture_selected(self):
        if getattr(self, "offline", False):
            self.ensure_backend_async(self.capture_selected, "抓包")
            return
        dev = self.devices.get(self.sel)
        if not dev:
            messagebox.showinfo("抓包", "请先选中一台设备")
            return
        if getattr(self, "capturing", None) == dev["id"]:
            self.stop_capture(dev)
            return
        ports = sorted({l["a_port"] if l["a"] == dev["id"] else l["b_port"]
                        for l in self.links
                        if dev["id"] in (l["a"], l["b"])})
        if not ports:
            messagebox.showinfo("抓包", f"{dev['name']} 还没连线，没东西可抓。")
            return
        ok = []
        for p in ports:
            r = api(f"/api/devices/{dev['id']}/capture", "POST", {"port": p, "start": True})
            if r:
                ok.append(self.port_label(dev["id"], p))
        if not ok:
            messagebox.showerror("抓包", "开始抓包失败（需要 Linux 宿主上的 tcpdump）。")
            return
        self.capturing = dev["id"]
        self.lbl_mode.config(text=f"状态: 正在抓包 {dev['name']} {' '.join(ok)}")

    def stop_capture(self, dev):
        files = []
        for l in self.links:
            if dev["id"] not in (l["a"], l["b"]):
                continue
            port = l["a_port"] if l["a"] == dev["id"] else l["b_port"]
            r = api(f"/api/devices/{dev['id']}/capture", "POST",
                    {"port": port, "start": False})
            if r and r.get("file"):
                files.append(r["file"])
        self.capturing = None
        self.lbl_mode.config(text="状态: 抓包已停止")
        if not files:
            return
        saved = [p for p in (self.download_capture(f) for f in files) if p]
        if not saved:
            messagebox.showerror("抓包", "pcap 下载失败。")
            return
        text = "\n".join(str(p) for p in saved)
        self.lbl_mode.config(text="状态: 抓包已保存，正在打开内置查看器")
        self.pcap_viewer(str(saved[0]))

    def download_capture(self, name):
        outdir = CAPTURES_DIR
        outdir.mkdir(parents=True, exist_ok=True)
        dest = outdir / name
        try:
            with urllib.request.urlopen(f"{BASE}/api/captures/{name}", timeout=60) as f:
                with open(dest, "wb") as g:
                    shutil.copyfileobj(f, g)
            return dest
        except Exception:
            return None

    def save_file(self):
        # 已经在某个实验目录里：直接写回去，不再弹对话框
        lab = getattr(self, "_lab_dir", None)
        if lab and Path(lab).is_dir():
            self.refresh()
            topo = self.state.get("topology", {})
            (Path(lab) / "topology.json").write_text(
                json.dumps({"version": 1, **topo, "texts": self.texts,
                            "shapes": self.shapes, "cloud_cfg": self.cloud_cfg},
                           ensure_ascii=False, indent=2), encoding="utf-8")
            if topo_export is not None:
                try:
                    topo_export.export(topo, Path(lab) / f"{Path(lab).name}.topo")
                except Exception:
                    pass
            self.lbl_mode.config(text=f"状态: 已保存到 {lab}")
            return
        p = filedialog.asksaveasfilename(defaultextension=".json",
                                         filetypes=[("拓扑文件", "*.json")])
        if not p:
            return
        data = {"version": 1,
                "devices": [{"id": d["id"], "name": d["name"], "type": d["type"],
                             "x": d["x"], "y": d["y"]} for d in self.devices.values()],
                "links": [{"a": l["a"], "a_port": l["a_port"],
                           "b": l["b"], "b_port": l["b_port"]} for l in self.links]}
        Path(p).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        messagebox.showinfo("保存", "已保存")

    def _recent_file(self):
        return LABS_DIR / "recent.json"

    def _sync_recent_menus(self):
        self._refresh_recent_menu()

    def _refresh_recent_menu(self):
        """文件 → 最近实验（最多 6 个）。"""
        items = []
        try:
            if self._recent_file().is_file():
                items = json.loads(self._recent_file().read_text(encoding="utf-8"))[:6]
        except Exception:
            items = []
        menus = [self.recent_menu]
        if hasattr(self, "recent_menu2"):
            menus.append(self.recent_menu2)
        for menu in menus:
            menu.delete(0, "end")
            if not items:
                menu.add_command(label="（暂无）", state="disabled")
                continue
            for name in items:
                menu.add_command(
                    label=name,
                    command=lambda n=name: self.load_lab(LABS_DIR / n))

    def _push_recent(self, name):
        items = []
        try:
            if self._recent_file().is_file():
                items = json.loads(self._recent_file().read_text(encoding="utf-8"))
        except Exception:
            items = []
        items = [i for i in items if i != name]
        items.insert(0, name)
        try:
            self._recent_file().write_text(json.dumps(items[:8], ensure_ascii=False),
                                           encoding="utf-8")
        except Exception:
            pass
        self._refresh_recent_menu()

    def open_lab(self):
        """从数据目录的 labs 里挑一个实验打开。"""
        if getattr(self, "offline", False):
            self.ensure_backend_async(self.open_lab, "打开实验")
            return
        root = LABS_DIR
        root.mkdir(parents=True, exist_ok=True)
        labs = sorted([d for d in root.iterdir() if (d / "topology.json").is_file()],
                      key=lambda d: d.name)
        if not labs:
            messagebox.showinfo("打开实验", "labs 目录里还没有实验，先「导入 .topo」或「另存为实验」。")
            return
        top = tk.Toplevel(self)
        top.title("打开实验")
        top.transient(self)
        top.grab_set()
        tk.Label(top, text="选择实验：").pack(anchor="w", padx=10, pady=(10, 2))
        lb = tk.Listbox(top, height=min(14, len(labs)), width=52,
                        font=("Microsoft YaHei", 9))
        for d in labs:
            lb.insert("end", d.name)
        lb.pack(padx=10, pady=4)
        picked = {"v": None}

        def ok():
            s = lb.curselection()
            if not s:
                return
            picked["v"] = labs[int(s[0])]
            top.destroy()

        bar = ttk.Frame(top)
        bar.pack(pady=(0, 10))
        ttk.Button(bar, text="打开", command=ok).pack(side="left", padx=4)
        ttk.Button(bar, text="取消", command=top.destroy).pack(side="left", padx=4)
        lb.bind("<Double-1>", lambda e: ok())
        top.wait_window()
        if picked["v"] is None:
            return
        self.load_lab(picked["v"])

    def load_lab(self, path):
        """把一个实验目录导入成当前拓扑。"""
        path = Path(path)
        data = json.loads((path / "topology.json").read_text(encoding="utf-8"))
        r = api("/api/scenario/import", "POST", data, timeout=180)
        if not r:
            messagebox.showerror("打开失败", "后端拒绝了这个实验（可能有重名或端口冲突）。")
            return False
        self.sel = None
        self.selection = set()
        self.sel_link = None
        self.texts = list(data.get("texts") or [])
        self.shapes = list(data.get("shapes") or [])
        self.cloud_cfg = dict(data.get("cloud_cfg") or {})
        self.refresh()
        self._lab_dir = str(path)
        self._push_recent(path.name)
        self.title(f"eNSP 克隆 - {path.name}")
        self.lbl_mode.config(text=f"状态: 已打开实验 {path.name}")
        return True

    def printers(self):
        """本机打印机列表（读不到就退回一个默认项）。"""
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "Get-Printer | Select-Object -ExpandProperty Name"],
                capture_output=True, text=True, timeout=8,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            names = [x.strip() for x in (out.stdout or "").splitlines() if x.strip()]
            if names:
                return names
        except Exception:
            pass
        return ["Microsoft Print to PDF"]

    def print_dialog(self):
        """打印：和 eNSP 一样的对话框，确定后把拓扑画成图片送到打印机。"""
        names = self.printers()
        top = tk.Toplevel(self)
        top.title("打印")
        top.transient(self)
        top.resizable(False, False)
        top.grab_set()
        frm = ttk.Frame(top, padding=14)
        frm.pack(fill="both", expand=True)

        ttk.Label(frm, text="打印机", font=("Microsoft YaHei", 9, "bold")).grid(
            row=0, column=0, sticky="w")
        box = ttk.LabelFrame(frm, text=" ", padding=10)
        box.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(2, 10))
        ttk.Label(box, text="名称(N)：").grid(row=0, column=0, sticky="w")
        printer_var = tk.StringVar(value=names[0])
        ttk.Combobox(box, textvariable=printer_var, values=names, width=36,
                     state="readonly").grid(row=0, column=1, sticky="w", padx=(0, 10))
        ttk.Button(box, text="属性(P)...", width=12,
                   command=lambda: messagebox.showinfo(
                       "打印机属性",
                       "当前打印机：" + printer_var.get() + chr(10) * 2
                       + "打印机属性请到 Windows 的「打印机和扫描仪」里设置。",
                       parent=top)).grid(row=0, column=2, sticky="e")
        for i, (k, v) in enumerate((("状态：", "准备就绪"), ("类型：", "系统打印机"),
                                    ("位置：", "本机"), ("备注：", ""))):
            ttk.Label(box, text=k + v).grid(row=1 + i, column=0, columnspan=2, sticky="w", pady=1)
        to_file = tk.BooleanVar(value=False)
        ttk.Checkbutton(box, text="打印到文件(L)", variable=to_file).grid(
            row=2, column=2, sticky="e")

        rng = ttk.LabelFrame(frm, text="打印范围", padding=10)
        rng.grid(row=2, column=0, columnspan=2, sticky="nsew")
        scope = tk.StringVar(value="all")
        ttk.Radiobutton(rng, text="全部(A)", variable=scope, value="all").grid(
            row=0, column=0, sticky="w")
        row2 = ttk.Frame(rng)
        row2.grid(row=1, column=0, sticky="w", pady=2)
        ttk.Radiobutton(row2, text="页码范围(G)", variable=scope, value="range").pack(side="left")
        ttk.Label(row2, text="从(F)：").pack(side="left", padx=(8, 0))
        ttk.Entry(row2, width=4).pack(side="left")
        ttk.Label(row2, text="到(T)：").pack(side="left", padx=(6, 0))
        ttk.Entry(row2, width=4).pack(side="left")
        ttk.Radiobutton(rng, text="选定范围(S)", variable=scope, value="sel",
                        state="disabled").grid(row=2, column=0, sticky="w", pady=2)

        cnt = ttk.LabelFrame(frm, text="份数", padding=10)
        cnt.grid(row=2, column=2, sticky="nsew", padx=(10, 0))
        ttk.Label(cnt, text="份数(C)：").grid(row=0, column=0, sticky="w")
        copies = tk.IntVar(value=1)
        ttk.Spinbox(cnt, from_=1, to=99, textvariable=copies, width=6).grid(
            row=0, column=1, sticky="w")
        ttk.Checkbutton(cnt, text="自动分页(O)", state="disabled").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(8, 0))

        info = ttk.Label(frm, text="将把当前拓扑画成一张图发送到打印机。",
                         foreground="#5b7288")
        info.grid(row=3, column=0, columnspan=3, sticky="w", pady=(10, 0))

        def do_print():
            try:
                outdir = PRINT_DIR
                outdir.mkdir(parents=True, exist_ok=True)
                png = outdir / time.strftime("topo_%Y%m%d_%H%M%S.png")
                topo = dict(self.state.get("topology", {}))
                topo["shapes"] = self.shapes
                print_render.render(topo, png,
                                    title=self.title().split(" - ")[-1])
            except Exception as e:
                messagebox.showerror("打印", "生成打印图失败：" + str(e), parent=top)
                return
            printer = printer_var.get()
            n = max(1, min(int(copies.get() or 1), 99))
            script = HERE / "print_job.ps1"
            try:
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                     "-File", str(script), "-Printer", printer,
                     "-Png", str(png), "-Copies", str(n)],
                    capture_output=True, text=True, timeout=240,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                out = (res.stdout or "").strip()
                if out.startswith("OK"):
                    top.destroy()
                    self.lbl_mode.config(text="状态: 已发送到 " + printer + "（" + str(n) + " 份）")
                else:
                    messagebox.showerror("打印失败",
                                         (out or res.stderr or "打印机没有响应")[:400], parent=top)
            except Exception as e:
                messagebox.showerror("打印失败", str(e), parent=top)

        bar = ttk.Frame(frm)
        bar.grid(row=4, column=0, columnspan=3, sticky="e", pady=(12, 0))
        ttk.Button(bar, text="确定", width=10, command=do_print).pack(side="left", padx=6)
        ttk.Button(bar, text="取消", width=10, command=top.destroy).pack(side="left")
        top.wait_window()

    def new_paper_project(self):
        """新建试卷工程：和 eNSP 一样填工程名称 + 工程位置。"""
        top = tk.Toplevel(self)
        top.title("新建试卷工程")
        top.transient(self)
        top.resizable(False, False)
        top.grab_set()
        frm = ttk.Frame(top, padding=16)
        frm.pack(fill="both", expand=True)

        name_var = tk.StringVar(value="")
        path_var = tk.StringVar(value=str(PAPER_DIR))

        ttk.Label(frm, text="工程名称：").grid(row=0, column=0, sticky="e", pady=8)
        name_entry = ttk.Entry(frm, textvariable=name_var, width=42)
        name_entry.grid(row=0, column=1, columnspan=2, sticky="w")

        ttk.Label(frm, text="工程位置：").grid(row=1, column=0, sticky="e", pady=8)
        ttk.Entry(frm, textvariable=path_var, width=34).grid(row=1, column=1, sticky="w")

        def browse():
            d = filedialog.askdirectory(title="选择工程位置", initialdir=path_var.get() or str(DATA_ROOT))
            if d:
                path_var.set(d)

        ttk.Button(frm, text="浏览", width=8, command=browse).grid(row=1, column=2, padx=(6, 0))

        warn = ttk.Label(frm, text="", foreground="#b03030")
        warn.grid(row=2, column=0, columnspan=3, sticky="w")

        def ok():
            name = name_var.get().strip()
            base = path_var.get().strip()
            if not name:
                warn.config(text="请填写工程名称。")
                name_entry.focus_set()
                return
            if not base:
                warn.config(text="请选择工程位置。")
                return
            safe = "".join(c for c in name if c not in '\\/:*?"<>|').strip()
            if not safe:
                warn.config(text="工程名称里有非法字符。")
                return
            outdir = Path(base) / safe
            if outdir.exists():
                if not messagebox.askyesno("新建试卷工程",
                                           f"{outdir} 已存在，继续使用这个目录？", parent=top):
                    return
            try:
                outdir.mkdir(parents=True, exist_ok=True)
                (outdir / "试卷工程.json").write_text(json.dumps({
                    "type": "paper", "name": safe, "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "topology": {"devices": [], "links": []},
                }, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception as e:
                warn.config(text=f"创建失败：{e}")
                return
            top.destroy()
            self.title(f"eNSP 克隆 - {safe}（试卷工程）")
            self._lab_dir = str(outdir)
            self.lbl_mode.config(text=f"状态: 已新建试卷工程 {outdir}")

        bar = ttk.Frame(frm)
        bar.grid(row=3, column=0, columnspan=3, pady=(14, 0))
        ttk.Button(bar, text="确定", width=10, command=ok).pack(side="left", padx=6)
        ttk.Button(bar, text="取消", width=10, command=top.destroy).pack(side="left", padx=6)
        name_entry.focus_set()
        top.update_idletasks()
        try:
            x = self.winfo_rootx() + (self.winfo_width() - top.winfo_width()) // 2
            y = self.winfo_rooty() + (self.winfo_height() - top.winfo_height()) // 3
            top.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        except Exception:
            pass
        top.wait_window()

    def save_lab(self):
        """把当前拓扑存成一份实验：<数据目录>/labs/<名字>/{topology.json, 说明.txt}。"""
        from tkinter import simpledialog
        name = simpledialog.askstring("另存为实验", "实验名称：",
                                      initialvalue=self.title().split(" - ")[-1] or "我的实验")
        if not name:
            return
        safe = "".join(c for c in name if c not in '\\/:*?"<>|').strip() or "我的实验"
        outdir = LABS_DIR / safe
        outdir.mkdir(parents=True, exist_ok=True)
        self.refresh()
        topo = self.state.get("topology", {})
        (outdir / "topology.json").write_text(
            json.dumps({"version": 1, **topo, "texts": self.texts},
                       ensure_ascii=False, indent=2), encoding="utf-8")
        lines = [f"实验：{name}", "", f"设备 {len(topo.get('devices', []))} 台，"
                                     f"连线 {len(topo.get('links', []))} 条", "", "设备："]
        for d in topo.get("devices", []):
            lines.append(f"  {d['name']}  {d['type']}")
        (outdir / "说明.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        if topo_export is not None:
            try:
                topo_export.export(topo, outdir / f"{safe}.topo")
            except Exception as e:
                print(f"[save_lab] 导出 .topo 失败: {e}")
        self._lab_dir = str(outdir)
        self._push_recent(safe)
        self.title(f"eNSP 克隆 - {safe}")
        messagebox.showinfo("已保存", f"实验已保存到：{chr(10)}{outdir}")

    def export_topo(self):
        """导出成 eNSP 2019 的 .topo，原版 eNSP 能打开。"""
        if topo_export is None:
            messagebox.showerror("导出失败", "缺少 topo_export 模块。")
            return
        p = filedialog.asksaveasfilename(defaultextension=".topo",
                                         filetypes=[("eNSP 拓扑", "*.topo")])
        if not p:
            return
        self.refresh()
        try:
            topo_export.export(self.state.get("topology", {}), p)
        except Exception as e:
            messagebox.showerror("导出失败", str(e))
            return
        messagebox.showinfo("导出", f"已导出：{p}" + chr(10) * 2 +
                            "设备按 NE40E / PC 写，PC 的 IP 存在 eNSP 的 -simpc_* 里。")

    def start_stop_selected(self, start):
        if getattr(self, "offline", False):
            if start:
                self.ensure_backend_async(lambda: self.start_stop_selected(True), "启动设备")
            else:
                self.lbl_mode.config(text="状态: 离线草稿模式，设备未启动")
            return
        dev = self.devices.get(self.sel)
        if not dev:
            messagebox.showinfo("提示", "请先选中一台设备")
            return
        url = f"/api/devices/{dev['id']}/{'start' if start else 'stop'}"
        self._run_async(f"{'启动' if start else '停止'} {dev['name']}",
                        lambda: api(url, "POST", {}, timeout=900),
                        self.poll_health if start else None)

    def stats_window(self):
        """每台设备的真实内存/CPU，以及合计（docker 侧统计，去掉 page cache）。"""
        top = tk.Toplevel(self)
        top.title("资源占用")
        top.transient(self)
        top.geometry("460x340")
        tv = ttk.Treeview(top, columns=("dev", "type", "mem", "cpu"), show="headings")
        for key, text, width in (("dev", "设备", 130), ("type", "类型", 90),
                                 ("mem", "内存", 110), ("cpu", "CPU", 90)):
            tv.heading(key, text=text)
            tv.column(key, width=width, anchor="w")
        tv.pack(fill="both", expand=True, padx=8, pady=(8, 4))
        total = tk.StringVar(value="合计：—")
        ttk.Label(top, textvariable=total).pack(anchor="w", padx=10)

        def reload():
            for i in tv.get_children():
                tv.delete(i)
            d = api("/api/stats", timeout=30)
            if not d:
                total.set("合计：查询失败")
                return
            for x in d["devices"]:
                tv.insert("", "end", values=(x["name"], x["type"],
                                             f"{x['mem_mb']:.0f} MB", f"{x['cpu']:.1f}%"))
            total.set(f"合计：{d['total_mb']:.0f} MB")

        ttk.Button(top, text="刷新", command=reload).pack(anchor="e", padx=10, pady=(0, 8))
        reload()

    def pcap_viewer(self, path=None):
        """内置抓包查看器：不装 Wireshark 也能看包。"""
        if pcap_view is None:
            messagebox.showerror("抓包查看器", "缺少 pcap_view 模块。")
            return
        top = tk.Toplevel(self)
        top.title("抓包查看器")
        top.geometry("1000x640")
        bar = ttk.Frame(top)
        bar.pack(fill="x", padx=8, pady=6)
        cur = {"path": None}

        cols = ("no", "time", "src", "dst", "proto", "len", "info")
        heads = (("no", "序号", 60), ("time", "时间", 110), ("src", "源", 190),
                 ("dst", "目的", 190), ("proto", "协议", 80), ("len", "长度", 60),
                 ("info", "摘要", 300))
        tv = ttk.Treeview(top, columns=cols, show="headings", height=14)
        for key, text, width in heads:
            tv.heading(key, text=text)
            tv.column(key, width=width, anchor="w")
        tv.pack(fill="both", expand=True, padx=8)
        detail = tk.Text(top, height=12, wrap="none", font=("Consolas", 9))
        detail.pack(fill="both", expand=False, padx=8, pady=(6, 8))
        packets = []

        def load(f):
            cur["path"] = f
            for i in tv.get_children():
                tv.delete(i)
            packets.clear()
            try:
                packets.extend(pcap_view.parse(f))
            except Exception as e:
                messagebox.showerror("抓包查看器", f"解析失败：{e}", parent=top)
                return
            for p in packets:
                tv.insert("", "end", values=(
                    p["no"], f"{p['ts'] % 86400:.6f}", p["src"], p["dst"],
                    p["proto"], p["length"], p["info"]))
            top.title(f"抓包查看器 - {Path(f).name}（{len(packets)} 个包）")

        def on_pick(_ev=None):
            sel = tv.selection()
            if not sel:
                return
            idx = tv.index(sel[0])
            p = packets[idx]
            detail.config(state="normal")
            detail.delete("1.0", "end")
            detail.insert("1.0", p.get("detail", "") + chr(10) * 2 + p.get("hex", ""))
            detail.config(state="disabled")

        tv.bind("<<TreeviewSelect>>", on_pick)

        def browse():
            f = filedialog.askopenfilename(
                title="打开 pcap", initialdir=str(CAPTURES_DIR),
                filetypes=[("pcap", "*.pcap"), ("全部", "*.*")])
            if f:
                load(f)

        def open_ws():
            if not cur["path"]:
                return
            ws = wireshark_path(getattr(self, "settings", None))
            if not ws:
                messagebox.showinfo("Wireshark", "没找到 Wireshark，可以直接用这个内置查看器。",
                                    parent=top)
                return
            subprocess.Popen([ws, cur["path"]],
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

        ttk.Button(bar, text="打开 pcap...", command=browse).pack(side="left")
        ttk.Button(bar, text="用 Wireshark 打开", command=open_ws).pack(side="left", padx=6)
        ttk.Button(bar, text="关闭", command=top.destroy).pack(side="right")

        if path:
            load(path)

    def captures_window(self):
        """列出正在抓包的端口，可以逐个停止并保存。"""
        top = tk.Toplevel(self)
        top.title("正在抓包")
        top.transient(self)
        top.geometry("520x300")
        tv = ttk.Treeview(top, columns=("dev", "port", "file"), show="headings")
        for key, text, width in (("dev", "设备", 140), ("port", "端口", 110), ("file", "文件", 240)):
            tv.heading(key, text=text)
            tv.column(key, width=width, anchor="w")
        tv.pack(fill="both", expand=True, padx=8, pady=(8, 4))
        rows = {}

        def reload():
            for i in tv.get_children():
                tv.delete(i)
            rows.clear()
            for c in api("/api/captures", timeout=10) or []:
                if not c.get("running"):
                    continue
                name = self.name_of(c["dev_id"])
                iface = self.port_label(c["dev_id"], c["port"])
                iid = tv.insert("", "end", values=(name, iface, c["file"]))
                rows[iid] = (c["dev_id"], c["port"])

        def stop_selected():
            sel = tv.selection()
            if not sel:
                return
            dev_id, port = rows[sel[0]]
            r = api(f"/api/devices/{dev_id}/capture", "POST", {"port": port, "start": False})
            if r and r.get("file"):
                p = self.download_capture(r["file"])
                messagebox.showinfo("抓包", f"已保存到：{chr(10)}{p}" if p else "下载失败")
            reload()

        bar = ttk.Frame(top)
        bar.pack(fill="x", pady=(0, 8))
        ttk.Button(bar, text="刷新", command=reload).pack(side="right", padx=8)
        ttk.Button(bar, text="停止并保存", command=stop_selected).pack(side="right")
        reload()

    def open_capture_dir(self):
        d = CAPTURES_DIR
        d.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(d))
        except Exception as e:
            messagebox.showerror("打开失败", str(e))

    def open_file(self):
        if getattr(self, "offline", False):
            self.ensure_backend_async(self.open_file, "打开拓扑")
            return
        p = filedialog.askopenfilename(
            title="打开拓扑",
            filetypes=[("拓扑文件", "*.json *.topo"), ("本项目场景", "*.json"),
                       ("eNSP 拓扑", "*.topo"), ("全部文件", "*.*")])
        if not p:
            return
        if p.lower().endswith(".topo"):
            self.import_ensp_topo(p)
            return
        data = json.loads(Path(p).read_text(encoding="utf-8"))
        api("/api/scenario/import", "POST", data, timeout=120)
        self.refresh()

    def import_ensp_topo(self, path):
        """导入 eNSP 2019 的 .topo：解析 -> 归一型号 -> 调场景导入接口。"""
        if getattr(self, "offline", False):
            self.ensure_backend_async(lambda: self.import_ensp_topo(path), "导入拓扑")
            return
        try:
            scenario, info = topo_import.convert(path)
        except Exception as e:
            messagebox.showerror("导入失败", f"解析 .topo 出错：{e}")
            return
        if not scenario["devices"]:
            messagebox.showerror("导入失败", "这个 .topo 里没有设备。")
            return
        msg = (f"设备 {info['devices']} 台，连线 {info['links']} 条"
               + (f"，跳过 {info['skipped']} 条" if info["skipped"] else "")
               + "\n\n型号会统一成：PC -> PC 终端，其余 -> NE40E 路由器。\n"
                 "eNSP 的 AR/LSW 型号我们还没有，接口名会归一到 GE3/0/x。\n\n"
                 "导入会替换当前全部设备（原设备容器会被删除）。继续？")
        if not messagebox.askyesno("导入 eNSP 拓扑", msg):
            return
        r = api("/api/scenario/import", "POST", scenario, timeout=180)
        if not r:
            messagebox.showerror("导入失败", "后端拒绝了这个拓扑（可能有重名或端口冲突）。")
            return
        self.sel = None
        self.sel_link = None
        self.selection = set()
        self.refresh()
        if self._has_overlap():
            self.auto_layout()
        saved = self.archive_lab(path, scenario, info)
        self.lbl_mode.config(text=f"状态: 已导入 {info['devices']} 台设备 {info['links']} 条线")
        if saved:
            messagebox.showinfo("导入完成",
                                f"已导入 {info['devices']} 台设备、{info['links']} 条连线。"
                                + chr(10) * 2 + f"实验文件已归档到：{chr(10)}{saved}")

    def archive_lab(self, src_path, scenario, info):
        """按实验名建文件夹：存原始 .topo、转换后的场景 JSON、以及说明。"""
        try:
            src = Path(src_path)
            name = src.stem.strip() or "未命名实验"
            safe = "".join(c for c in name if c not in '\\/:*?"<>|').strip() or "未命名实验"
            outdir = LABS_DIR / safe
            outdir.mkdir(parents=True, exist_ok=True)
            state = api("/api/state", timeout=10) or {}
            topo = state.get("topology", {})
            (outdir / "topology.json").write_text(
                json.dumps({"version": 1, **topo}, ensure_ascii=False, indent=2),
                encoding="utf-8")
            try:
                shutil.copyfile(src, outdir / "source.topo")
            except Exception:
                pass
            lines = [f"实验：{name}", f"来源：{src}", "",
                     f"设备 {info['devices']} 台，连线 {info['links']} 条"
                     + (f"，跳过 {info['skipped']} 条" if info["skipped"] else ""), "",
                     "设备："]
            for d in topo.get("devices", []):
                lines.append(f"  {d['name']}  {d['type']}")
            if info["notes"]:
                lines += ["", "映射说明："] + [f"  {n}" for n in info["notes"]]
            (outdir / "说明.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
            self._lab_dir = str(outdir)
            self.title(f"eNSP 克隆 - {name}")
            return str(outdir)
        except Exception as e:
            print(f"[archive] 归档失败: {e}")
            return ""

    # ---------- 画布 ----------
    def _apply_health(self, items):
        """把容器/VRP 状态合并进设备：running / starting / stopped。"""
        by_id = {i["id"]: i for i in items}
        for did, dev in self.devices.items():
            info = by_id.get(did)
            if not info:
                continue
            if info.get("error"):
                if dev.get("_health_error") != info["error"]:
                    dev["_health_error"] = info["error"]
                    try:
                        self._show_error(info["error"])
                    except Exception:
                        pass
            elif dev.get("_health_error"):
                dev.pop("_health_error", None)
            if info["type"] == "switch":
                dev["status"] = "running" if info["ready"] else "stopped"
            elif info["ready"]:
                dev["status"] = "running"
            elif info["container"] == "running":
                dev["status"] = "starting"
            else:
                dev["status"] = "stopped"

    def _tick(self):
        """空闲时定时刷新状态；拖动、连线选端、有弹窗时不打扰。"""
        if getattr(self, "offline", False):
            # 按需启动模式下不在启动时自动拉起 WSL；若外部启动了后端且离线草稿为空，则静默接入
            if backend_alive(timeout=3):
                if not (self.local.get("devices") or self.local.get("links")):
                    self.offline = False
                    self.refresh()
                    self._last_activity = time.time()
                    self.lbl_mode.config(text="状态: 后端已连接", cursor="")
                elif not getattr(self, "_backend_starting", False):
                    self.lbl_mode.config(
                        text="状态: 后端已运行，点击此处同步离线草稿",
                        cursor="hand2")
            self._tick_job = self.after(8000, self._tick)
            return
        if getattr(self, "_backend_ready", False) and self.offline:
            self.offline = False
            self._backend_ready = False
            self.refresh()
            self.lbl_mode.config(text="状态: 后端已就绪")
            return
        # 先收上一步异步拉回来的状态（绝不在这里做同步 HTTP）
        self._drain_state()
        try:
            if not self.drag and not self.pending and not self.offline:
                if not getattr(self, "_state_busy", False):
                    self._state_busy = True
                    threading.Thread(target=self._state_worker,
                                     daemon=True).start()
        except Exception:
            pass
        finally:
            # 后端报错别吞掉：状态栏红字提示 8 秒
            try:
                err = LAST_ERROR.get("text") or ""
                fresh = err and (time.time() - LAST_ERROR.get("at", 0) < 8)
                self.lbl_err.config(text=(err if fresh else ""))
            except Exception:
                pass
            # 设置窗口里的「命令行」tab 靠这里收数据（Toplevel 自己的 after 不稳）
            alive = 0
            for key, sink in list(getattr(self, "_console_sinks", {}).items()):
                try:
                    if sink.winfo_exists():
                        sink._console_pump_once()
                        alive += 1
                    else:
                        self._console_sinks.pop(key, None)
                except Exception:
                    self._console_sinks.pop(key, None)
            busy = bool(getattr(self, "progress", None)
                        or getattr(self, "_busy", False)
                        or alive)
            running = any(str(d.get("status") or "") in ("running", "starting")
                          for d in (self.devices or {}).values())
            backend_busy = bool(running or busy or getattr(self, "_polling", False)
                                or getattr(self, "_backend_starting", False)
                                or getattr(self, "capturing", None)
                                or getattr(self, "_idle_stopping", False))
            if backend_busy:
                self._last_activity = time.time()
            else:
                try:
                    idle_min = int((self.settings or {}).get("backend_idle_minutes", 10) or 0)
                except Exception:
                    idle_min = 10
                if idle_min > 0 and time.time() - getattr(self, "_last_activity", time.time()) >= idle_min * 60:
                    self._last_activity = time.time()
                    self._auto_release_backend()
            delay = 150 if alive else (1000 if busy else 8000)
            self._tick_job = self.after(delay, self._tick)

    def _state_pump(self):
        """200ms 收一次异步状态，保证图标/进度跟得上，又不卡界面。"""
        self._drain_state()
        self.after(200, self._state_pump)

    def _state_worker(self):
        st = None
        try:
            st = api("/api/state", timeout=5)
        except Exception:
            st = None
        try:
            self._state_q.put_nowait(st)
        except queue.Full:
            self._state_busy = False

    def _drain_state(self):
        q = getattr(self, "_state_q", None)
        if q is None:
            return
        while True:
            try:
                st = q.get_nowait()
            except queue.Empty:
                return
            self._state_busy = False
            if st:
                try:
                    self._apply_state(st)
                except Exception:
                    pass

    def _apply_state(self, state):
        try:
            topo = state.get("topology", {})
            self._track_history(topo)
            if (len(topo.get("devices", [])) != len(self.devices) or
                    len(topo.get("links", [])) != len(self.links)):
                self.refresh()
                return
            old_wifi = (getattr(self, "state", None) or {}).get("wifi") or {}
            self.state = state
            self._set_cover_radius(state)
            if (state.get("wifi") or {}) != old_wifi:
                self.redraw()
            pr = state.get("progress") or {}
            if pr != getattr(self, "progress", {}):
                self.progress = pr
                self.redraw()
            st = state.get("status", {}) or {}
            changed = False
            for d in topo.get("devices", []):
                cur = self.devices.get(d["id"], {})
                new_status = st.get(d["id"], "stopped")
                if new_status != cur.get("status") or d["name"] != cur.get("name"):
                    cur.update(d)
                    cur["status"] = new_status
                    changed = True
            if changed:
                self.redraw()
        except Exception:
            pass

    def refresh(self):
        if getattr(self, "offline", False):
            self.state = {"topology": self.local,
                          "catalog": LOCAL_CATALOG,
                          "status": {}}
            topo = self.local
            self.devices = {d["id"]: dict(d, status=d.get("status", "stopped"))
                            for d in topo["devices"]}
            self.links = topo["links"]
            self.redraw()
            return
        state = api("/api/state", timeout=10) or {}
        self.state = state
        self._set_cover_radius(state)
        self.progress = state.get("progress") or {}
        topo = state.get("topology", {})
        status = state.get("status", {}) or {}
        self.devices = {}
        for d in topo.get("devices", []):
            d = dict(d)
            d["status"] = status.get(d["id"], d.get("status") or "stopped")
            self.devices[d["id"]] = d
        self.links = topo.get("links", [])
        self._track_history(topo)
        h = api("/api/health", timeout=8)
        if h:
            self._apply_health(h["devices"])
        self.redraw()

    def redraw(self):
        self.canvas.delete("all")
        st = getattr(self, "settings", {}) or {}
        # 背景图
        bg = st.get("background") or ""
        if bg:
            try:
                if getattr(self, "_bg_image_path", None) != bg:
                    self._bg_image = tk.PhotoImage(file=bg)
                    self._bg_image_path = bg
                self.canvas.create_image(0, 0, image=self._bg_image, anchor="nw",
                                         tags="bg")
            except Exception:
                self._bg_image = None
        wifi = (getattr(self, "state", None) or {}).get("wifi") or {}
        for d in self.devices.values():
            # 只有真正上线（AC 管理到 / 无 AC 的胖 AP 独立工作）才画覆盖圈，
            # 只是启动了、线没接对、AC 不在同网段都不画。
            if self.icon_key(d) == "ap" and self._ap_online(d["id"]):
                self._ap_cover(d["x"], d["y"])
        for sta_id, ap_id in wifi.items():
            a, b = self.devices.get(sta_id), self.devices.get(ap_id)
            if a and b:
                self.canvas.create_line(a["x"], a["y"], b["x"], b["y"],
                                        fill="#8fb8e8", width=2, dash=(3, 4),
                                        tags="wifi")
                ssid = self._ap_state(ap_id).get("ssid") or ""
                dx, dy = b["x"] - a["x"], b["y"] - a["y"]
                dist = max((dx * dx + dy * dy) ** 0.5, 1)
                if ssid and dist >= 90:
                    ox, oy = -dy / dist * 14, dx / dist * 14
                    self.canvas.create_text(
                        (a["x"] + b["x"]) / 2 + ox, (a["y"] + b["y"]) / 2 + oy,
                        text=ssid, fill="#5b87b8", font=("Consolas", 8),
                        tags="wifi")
        if st.get("grid_visible", getattr(self, "show_grid", True)):
            step = int(st.get("grid_step", GRID_STEP_DEFAULT)
                       or GRID_STEP_DEFAULT)
            # 网格铺满整个工作区，不能只铺当前可见范围：
            # 往下滚以后可见范围之外会变成空白，看起来像网格断了。
            w = max([d["x"] for d in self.devices.values()]
                    + [self.canvas.winfo_width() / max(self.zoom, 0.01)]) + 160
            h = max([d["y"] for d in self.devices.values()]
                    + [self.canvas.winfo_height() / max(self.zoom, 0.01)]) + 160
            w = max(w, float(st.get("work_w", 2000)))
            h = max(h, float(st.get("work_h", 2000)))
            # 主格（用户设的步长）+ 次格（1/5），两级网格才看得出距离
            minor = max(step / 5.0, 2.0)
            for i in range(int((w + step) / minor) + 1):
                if i > 4000:
                    break
                x = i * minor
                self.canvas.create_line(x, 0, x, h,
                                        fill=GRID_MAJOR if i % 5 == 0 else GRID_MINOR,
                                        tags="grid")
            for i in range(int((h + step) / minor) + 1):
                if i > 4000:
                    break
                y = i * minor
                self.canvas.create_line(0, y, w, y,
                                        fill=GRID_MAJOR if i % 5 == 0 else GRID_MINOR,
                                        tags="grid")
            # 覆盖圈压在网格上面，网格线不会穿在圈里；STA 的虚线要在圈之上
            try:
                self.canvas.tag_raise("apcover", "grid")
            except tk.TclError:
                pass
            try:
                self.canvas.tag_raise("wifi", "apcover")
            except tk.TclError:
                try:
                    self.canvas.tag_raise("wifi", "grid")
                except tk.TclError:
                    pass
        for sh in self.shapes:
            self._draw_shape(sh)
        if getattr(self, "shape_drag", None):
            x0, y0, x1, y1 = self.shape_drag
            self._draw_shape({"kind": self.palette.get("tool") or "line",
                              "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                              "color": self.palette.get("color", "#2f6fd0"),
                              "width": int(self.palette.get("width", 1)),
                              "dash": self.palette.get("dash", "Solid")},
                             tag="shape_tmp")
        # 链路：同一对设备的多条线按端口顺序平行排开（9 条也不会叠），
        # 两端各画一个状态点（运行=绿，未启动=红）。
        # 线画进一张抗锯齿的位图层，比 Canvas 的直线平滑；拖动时退回快速直线。
        specs = self._link_specs()
        drawing = bool(getattr(self, "drag", None) or getattr(self, "band", None)
                       or getattr(self, "shape_drag", None))
        zoomed = abs(getattr(self, "zoom", 1.0) - 1.0) > 1e-6
        img = None if (drawing or zoomed) else self._link_layer(specs)
        if img is not None:
            self.canvas.create_image(img[0], img[1], anchor="nw",
                                     image=img[2], tags=("linkimg",))
            try:
                # 光圈在网格上面，线又要在光圈上面（不然线被圈遮住）
                self.canvas.tag_raise("linkimg", "apcover")
            except tk.TclError:
                try:
                    self.canvas.tag_raise("linkimg", "grid")
                except tk.TclError:
                    pass
        else:
            for sp in specs:
                self.canvas.create_line(sp["x1"], sp["y1"], sp["x2"], sp["y2"],
                                        fill=sp["color"], width=sp["width"],
                                        capstyle="round",
                                        tags=("link", sp["id"]))
                for (dxp, dyp, on) in (sp["d1"], sp["d2"]):
                    rr = 5.0 / max(getattr(self, "zoom", 1.0), 0.01)
                    self.canvas.create_oval(dxp - rr, dyp - rr, dxp + rr, dyp + rr,
                                            fill="#18a83c" if on else "#e04b4b",
                                            outline="",
                                            tags=("linkdot", sp["id"]))
        show_label = bool(st.get("show_iface_label",
                                 getattr(self, "var_labels", None) is None
                                 or self.var_labels.get()))
        if show_label:
            for sp in specs:
                a, b = sp["a"], sp["b"]
                picked = sp["color"] == LINK_SEL
                short = sp["len"] * self.zoom < self.ui(160)
                if short and not picked and sp.get("id") != getattr(self, "_hover_link", None):
                    continue          # 短链路：接口名只在悬停/选中时出现
                self._edge_label(a, b, self.port_label(a["id"], sp["pa"]),
                                 picked, sp["idx"], sp["n"],
                                 0.5 if short else 0.30, 1)
                # 同一个 +1：a→b 的法线朝上，b→a 的法线自然朝下，
                # 两端标签一定分居线两侧，不靠 id 大小碰运气。
                self._edge_label(b, a, self.port_label(b["id"], sp["pb"]),
                                 picked, sp["idx"], sp["n"],
                                 0.5 if short else 0.30, 1)


        self._note_items = {}
        tfam = st.get("text_font_family", "Consolas")
        tsize = int(st.get("text_font_size", 10))
        tstyle = st.get("text_font_style", "Normal").lower()
        tfont = (tfam, tsize, "bold italic") if ("bold" in tstyle and "italic" in tstyle) else (
            (tfam, tsize, "bold") if "bold" in tstyle else
            ((tfam, tsize, "italic") if "italic" in tstyle else (tfam, tsize)))
        for i, t in enumerate(self.texts):
            item = self.canvas.create_text(
                t["x"] + 4, t["y"] + 3, text=t["text"], anchor="nw",
                width=TEXT_BOX_WIDTH,
                fill=t.get("color", st.get("text_fg", "#000000")),
                font=tfont, justify="left", tags=("note", i))
            self._note_items[i] = item
            bgc = st.get("text_bg", "")
            bb = self.canvas.bbox(item)
            if bgc and bb:
                rect = self.canvas.create_rectangle(bb[0] - 3, bb[1] - 2,
                                                    bb[2] + 3, bb[3] + 2,
                                                    fill=bgc, outline="", tags=("note", i))
                self.canvas.tag_lower(rect, item)
            if i == getattr(self, "sel_text", None):
                bb = self.canvas.bbox(item)
                if bb:
                    self.canvas.create_rectangle(
                        bb[0] - 4, bb[1] - 3, bb[2] + 4, bb[3] + 3,
                        outline="#333333", width=1, dash=(4, 3),
                        tags=("note_sel", i))

        z = max(self.zoom, 0.05)
        ipx = self._icon_px()
        half = ipx / 2.0

        def wpx(px):
            """屏幕像素 -> 世界坐标；字号是像素单位，不跟着 canvas.scale 变，
            所以名字/进度条用固定像素排，缩放时不会糊在图标上。"""
            return px / z

        for d in self.devices.values():
            key = self.icon_key(d)
            x, y = d["x"], d["y"]
            status = d.get("status")
            if (getattr(self, "progress", {}) or {}).get(d["id"]):
                status = "starting"
            icon = self._dev_icon(key, status, ipx)
            if icon is not None:
                self.canvas.create_image(x, y, image=icon, tags=("dev", d["id"]))
            else:
                fill, edge = {"running": ("#2ec24f", "#22a343"),
                              "starting": ("#e8b33c", "#c9962a")}.get(
                                  status, ("#6f6f6f", "#5c5c5c"))
                r = wpx(half)
                self.canvas.create_oval(x - r, y - r, x + r, y + r, fill=fill,
                                        outline=edge, width=2,
                                        tags=("dev", d["id"]))
            if st.get("show_device_label", True):
                self._dev_name(d, x, y + wpx(self._shape_half() + 9), status)
                if st.get("show_device_model", True):
                    model = d.get("model") or {
                        "router": "NE40E", "switch": "ENSP-LSW", "cloud": "Cloud",
                        "pc": "PC", "qemu_ne40e": "NE40E",
                        "qemu_ce": "CE6800", "qemu_s5700": "S5700"}.get(d["type"], "")
                    if not d.get("model") and self.icon_key(d) == "ar":
                        model = "AR6700"
                    elif not d.get("model") and self.icon_key(d) == "pc_server":
                        model = "PC-SERVER"
                    elif not d.get("model") and self.icon_key(d) == "pc_dual":
                        model = "PC-DUAL"
                    elif not d.get("model") and self.icon_key(d) == "pc_client":
                        model = "PC-CLIENT"
                    if model:
                        self.canvas.create_text(
                                                x,
                                                y + wpx(self._shape_half() + 24),
                                                text=model,
                                                tags=("dev", d["id"]),
                                                fill=TEXT_MUT,
                                                font=("Microsoft YaHei UI", 9))
            pr = (getattr(self, "progress", {}) or {}).get(d["id"])
            if pr:
                pct = max(0, min(100, int(pr.get("pct") or 0)))
                bw = max(34.0, ipx * 0.9) / 2.0
                bx0, bx1 = x - wpx(bw), x + wpx(bw)
                by0, by1 = y + wpx(half + 36), y + wpx(half + 44)
                self.canvas.create_rectangle(bx0, by0, bx1, by1,
                                             fill="#e4e9ef", outline="#b9cbe0",
                                             tags=("prog", d["id"]))
                if pct > 0:
                    self.canvas.create_rectangle(
                        bx0, by0, bx0 + (bx1 - bx0) * pct / 100.0, by1,
                        fill="#2f9e44", outline="", tags=("prog", d["id"]))
                self.canvas.create_text(x, by1 + wpx(10), text=f"{pct}%",
                                        fill="#2b4a6f",
                                        font=("Microsoft YaHei", 8),
                                        tags=("prog", d["id"]))

        # 接口名画在设备之后：图标是白底实心，先画标签会被图标吃掉前半截。
        # 先抬底片再抬文字，保证后画的底片压不住先画的字。
        try:
            self.canvas.tag_raise("portlabel")
            self.canvas.tag_raise("portchip")
            self.canvas.tag_raise("porttext")
        except tk.TclError:
            pass

        si = getattr(self, "sel_shape", None)
        if si is not None and 0 <= si < len(self.shapes):
            sh = self.shapes[si]
            l, r = min(sh["x0"], sh["x1"]), max(sh["x0"], sh["x1"])
            t, b = min(sh["y0"], sh["y1"]), max(sh["y0"], sh["y1"])
            self.canvas.create_rectangle(l - 4, t - 4, r + 4, b + 4,
                                         outline="#333333", width=1,
                                         dash=(4, 3), tags="shape_sel")
        for sid in self.selection:
            d = self.devices.get(sid)
            if not d:
                continue
            x0, y0, x1, y1 = self._sel_box(d)
            self.canvas.create_rectangle(x0, y0, x1, y1,
                                         outline=SEL_BLUE,
                                         width=2 if sid == self.sel else 1,
                                         dash=(4, 2), tags="sel")
            # 选中框压到图标下面：它在图标上面时，第二次按下落在框上而不是
            # 图标上，Tk 认不出是同一个对象，双击事件就没了（双击设备没反应）。
            try:
                self.canvas.tag_lower("sel", "dev")
            except tk.TclError:
                pass
        if self.band:
            x0, y0, x1, y1 = self.band
            self.canvas.create_rectangle(x0, y0, x1, y1,
                                         outline="#4f8cff", dash=(4, 2),
                                         fill="#e8f0ff", stipple="gray12")
        if abs(self.zoom - 1.0) > 1e-6:
            self.canvas.scale("all", 0, 0, self.zoom, self.zoom)
        self._ghost_draw()
        if (getattr(self, "link_mode", False) and getattr(self, "plug_img", None)
                is not None and getattr(self, "_plug_xy", None)):
            self.canvas.create_image(self._plug_xy[0], self._plug_xy[1],
                                     image=self.plug_img, anchor="s", tags="plug")
        w = max(self.canvas.winfo_width(), 400)
        h = max(self.canvas.winfo_height(), 300)
        span_w = max([d["x"] for d in self.devices.values()] + [w / self.zoom]) + 160
        span_h = max([d["y"] for d in self.devices.values()] + [h / self.zoom]) + 160
        span_w = max(span_w, float(st.get("work_w", 2000)))
        span_h = max(span_h, float(st.get("work_h", 2000)))
        self.canvas.configure(scrollregion=(0, 0, span_w * self.zoom, span_h * self.zoom))
        n_sel = len(self.selection) if self.selection else (1 if self.sel else 0)
        self.lbl_count.config(text=f"总数: {len(self.devices)}   选中: {n_sel}")
        self._update_ports_label()

    def _refresh_selection(self):
        """只重画选中框和状态栏，不整幅重绘——整幅重绘会让点击明显发钝。"""
        try:
            self.canvas.delete("sel")
        except tk.TclError:
            return
        # 这里是重绘之后补画的，画布已经按 zoom 缩放过：世界坐标要再换成画布坐标，
        # 否则缩放不为 100% 时黄框会跑到别处、还比图标大一圈。
        ox, oy = self.canvas.canvasx(0), self.canvas.canvasy(0)
        for sid in (self.selection or set()):
            d = self.devices.get(sid)
            if not d:
                continue
            x0, y0, x1, y1 = self._sel_box(d)
            self.canvas.create_rectangle(x0 * self.zoom - ox, y0 * self.zoom - oy,
                                         x1 * self.zoom - ox, y1 * self.zoom - oy,
                                         outline="#e09000",
                                         width=3 if sid == self.sel else 2,
                                         tags="sel")
        try:
            self.canvas.tag_lower("sel", "dev")
        except tk.TclError:
            pass
        n_sel = len(self.selection) if self.selection else (1 if self.sel else 0)
        try:
            self.lbl_count.config(text=f"总数: {len(self.devices)}   选中: {n_sel}")
            self._update_ports_label()
        except Exception:
            pass

    def _link_group(self, l):
        key = tuple(sorted((l["a"], l["b"])))
        grp = sorted([x for x in self.links
                      if tuple(sorted((x["a"], x["b"]))) == key],
                     key=lambda x: (x["a_port"] if x["a"] < x["b"]
                                    else x["b_port"]))
        return grp, grp.index(l) if l in grp else 0, len(grp)

    @staticmethod
    def _offset_of(idx, n):
        """第 idx 条线（共 n 条）的横向偏移；9 条也压在图标半径以内。"""
        if n <= 1:
            return 0.0
        step = min(24.0, 52.0 / (n - 1))
        return (idx - (n - 1) / 2) * step

    def _dev_up(self, d):
        """运行中且没有启动进度，链路上的点才是绿的。"""
        if (getattr(self, "progress", {}) or {}).get(d["id"]):
            return False
        return d.get("status") == "running"

    def _link_specs(self):
        """每条线的坐标、颜色和两端状态点的颜色。"""
        import math
        specs = []
        for l in self.links:
            a, b = self.devices.get(l["a"]), self.devices.get(l["b"])
            if not a or not b:
                continue
            grp, idx, n = self._link_group(l)
            off = self._offset_of(idx, n)
            dx, dy = b["x"] - a["x"], b["y"] - a["y"]
            dist = max(math.hypot(dx, dy), 1.0)
            ux, uy = dx / dist, dy / dist
            # 同一对设备不管 a/b 谁在前，法线方向都统一，否则两条线会重合
            sign = 1.0 if a["id"] < b["id"] else -1.0
            nx, ny = -uy * sign, ux * sign
            ox, oy = nx * off, ny * off
            picked = l["id"] == self.sel_link
            # 端点圆点按屏幕像素定位：缩放时光圈和图标大小不变，
            # 圆点始终贴在图标外沿（eNSP 的红/绿点就在这个位置）。
            r = (self._shape_half() + 5) / max(getattr(self, "zoom", 1.0), 0.01)
            specs.append({
                "id": l["id"], "a": a, "b": b, "idx": idx, "n": n,
                "pa": l["a_port"], "pb": l["b_port"],
                "x1": a["x"] + ox, "y1": a["y"] + oy,
                "x2": b["x"] + ox, "y2": b["y"] + oy,
                "len": dist,
                "color": LINK_SEL if picked else LINK_IDLE,
                "width": 2 if not picked else 3,
                "ux": ux, "uy": uy, "ox": ox, "oy": oy,
                "d1": (a["x"] + ox + ux * r, a["y"] + oy + uy * r,
                       self._dev_up(a)),
                "d2": (b["x"] + ox - ux * r, b["y"] + oy - uy * r,
                       self._dev_up(b)),
            })
        return specs

    def _link_layer(self, specs):
        """抗锯齿链路层：3 倍超采样再缩回来，返回 (x, y, PhotoImage)。"""
        if not specs:
            return None
        try:
            from PIL import Image, ImageDraw, ImageTk
        except Exception:
            return None
        try:
            ss = 3
            xs = [d["x"] for d in self.devices.values()] + [0]
            ys = [d["y"] for d in self.devices.values()] + [0]
            x0 = max(0, int(min(xs)) - 80)
            y0 = max(0, int(min(ys)) - 80)
            x1 = int(max(xs)) + 120
            y1 = int(max(ys)) + 120
            w, h = max(x1 - x0, 40), max(y1 - y0, 40)
            sig = (x0, y0, w, h, tuple(
                (s["x1"], s["y1"], s["x2"], s["y2"], s["color"],
                 s["d1"][2], s["d2"][2]) for s in specs))
            if getattr(self, "_link_sig", None) == sig:
                return getattr(self, "_link_cache", None)
            img = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
            dr = ImageDraw.Draw(img)
            for s in specs:
                dr.line([((s["x1"] - x0) * ss, (s["y1"] - y0) * ss),
                         ((s["x2"] - x0) * ss, (s["y2"] - y0) * ss)],
                        fill=s["color"], width=max(2, s["width"] * ss))
                for (dxp, dyp, on) in (s["d1"], s["d2"]):
                    rr = 4 * ss
                    cx, cy = (dxp - x0) * ss, (dyp - y0) * ss
                    dr.ellipse([cx - rr, cy - rr, cx + rr, cy + rr],
                               fill="#18a83c" if on else "#e04b4b")
            img = img.resize((w, h), Image.LANCZOS)
            photo = ImageTk.PhotoImage(img)
            self._link_sig = sig
            self._link_cache = (x0, y0, photo)
            return self._link_cache
        except Exception:
            return None

    def _link_at(self, x, y, tol=6):
        """模型坐标命中链路，只算几何不重绘（悬停用）。"""
        import math
        tol = float(tol) / max(getattr(self, "zoom", 1.0), 0.01)
        for l in self.links:
            a, b = self.devices.get(l["a"]), self.devices.get(l["b"])
            if not a or not b:
                continue
            _g, i, n = self._link_group(l)
            off = self._offset_of(i, n)
            dx, dy = b["x"] - a["x"], b["y"] - a["y"]
            dd = max(math.hypot(dx, dy), 1.0)
            sg = 1.0 if a["id"] < b["id"] else -1.0
            x1 = a["x"] - dy / dd * off * sg
            y1 = a["y"] + dx / dd * off * sg
            x2 = b["x"] - dy / dd * off * sg
            y2 = b["y"] + dx / dd * off * sg
            sx, sy = x2 - x1, y2 - y1
            seg = sx * sx + sy * sy
            t = 0.0 if not seg else max(0.0, min(1.0, ((x - x1) * sx + (y - y1) * sy) / seg))
            px, py = x1 + t * sx, y1 + t * sy
            if (x - px) ** 2 + (y - py) ** 2 <= tol * tol:
                return l["id"]
        return None

    def _link_short(self, lid):
        """这条链路的接口名是不是默认藏起来（短链路）。"""
        if not lid:
            return False
        l = next((x for x in self.links if x["id"] == lid), None)
        if not l:
            return False
        a, b = self.devices.get(l["a"]), self.devices.get(l["b"])
        if not a or not b:
            return False
        dist = ((b["x"] - a["x"]) ** 2 + (b["y"] - a["y"]) ** 2) ** 0.5
        return dist * self.zoom < self.ui(160)

    def _edge_label(self, dev, other, text, picked, idx=0, n=1, t=0.30,
                    side_sign=None):
        """接口名贴在图标外沿、链路的一侧，白底 chip。

        位置从「链路 17% 处」改成「图标边缘再走一点，然后垂直让开线本身」：
        原来 200px 的链路 17% 只有 34px，比图标半径还小，标签必然压在图标
        和设备名上。
        """
        import math
        try:
            import tkinter.font as tkfont
        except Exception:
            tkfont = None
        dx, dy = other["x"] - dev["x"], other["y"] - dev["y"]
        dist = max(math.hypot(dx, dy), 1.0)
        ux, uy = dx / dist, dy / dist
        sign = (1.0 if dev["id"] < other["id"] else -1.0) \
            if side_sign is None else float(side_sign)
        nx, ny = -uy * sign, ux * sign
        off = self._offset_of(idx, n)
        z = max(getattr(self, "zoom", 1.0), 0.01)
        font = ("Consolas", 9)
        # 文字尺寸按屏幕像素量，再折算回世界坐标
        wpx = hpx = 0.0
        try:
            if tkfont is not None:
                f = tkfont.Font(font=font)
                wpx, hpx = f.measure(text), f.metrics("linespace")
        except Exception:
            pass
        if not wpx:
            wpx, hpx = 7.0 * len(text), 14.0
        # 从自己这头往链路里走 30%：离开图标和名字，又和另一端那半截错开，
        # 两个端口的标签不会挤在同一点。再垂直让开线本身，白底 chip 压线也清楚。
        side = ((hpx / 2.0 + self.ui(5)) if abs(ny) >= abs(nx)
                else (wpx / 2.0 + self.ui(6)))
        reach = max(dist * t, (self._shape_half() + self.ui(4)) / z)
        x = dev["x"] + ux * reach + nx * (off + side / z)
        y = dev["y"] + uy * reach + ny * (off + side / z)
        item = self.canvas.create_text(
            x, y, text=text, anchor="center",
            fill=LINK_SEL if picked else TEXT_SUB,
            font=font, tags=("portlabel", "porttext"))
        if not picked:
            bb = self.canvas.bbox(item)
            if bb:
                rect = self.canvas.create_rectangle(
                    bb[0] - self.ui(3), bb[1] - 1, bb[2] + self.ui(3), bb[3] + 1,
                    fill="#ffffff", outline="#e2e8ef", width=1,
                    tags=("portlabel", "portchip"))
                self.canvas.tag_lower(rect, item)

    def _dev_name(self, d, x, y, status):
        """设备名，左边带一个状态点：● a

        状态点放在名字前而不是图标角上：图标是白底实心，点在角上要么压住
        图形、要么飘在空白处；挂在名字上永远贴得住，也不和链路端点抢位置。
        """
        name = d["name"]
        tag = ("dev", d["id"])
        z = max(getattr(self, "zoom", 1.0), 0.01)
        try:
            import tkinter.font as tkfont
            tw = tkfont.Font(font=("Microsoft YaHei UI", 9)).measure(name)
        except Exception:
            tw = 11.0 * len(name)
        r = self.ui(3)
        gap = self.ui(5)
        total = tw + (r * 2 + gap) / z  # 世界坐标
        x0 = x - total / 2.0
        col = {"running": STATE_RUN, "starting": STATE_START,
               "stopped": STATE_STOP, "failed": STATE_ERR}.get(
                   status, STATE_STOP)
        cx = x0 + r / z
        rr = r / z
        self.canvas.create_oval(cx - rr, y - rr, cx + rr, y + rr,
                                fill=col, outline="#ffffff", width=1,
                                tags=tag)
        tx = cx + rr + gap / z
        font = ("Microsoft YaHei UI", 9)
        # 先画一圈白字当描边：链路和网格就不会从笔画缝里穿过去
        halo = 1.0 / z
        for dx, dy in ((-halo, 0), (halo, 0), (0, -halo), (0, halo)):
            self.canvas.create_text(tx + dx, y + dy, text=name, anchor="w",
                                    fill="#ffffff", tags=tag, font=font)
        self.canvas.create_text(tx, y, text=name, anchor="w",
                                tags=tag, fill=TEXT_MAIN, font=font)

    def _update_ports_label(self):
        dev = self.devices.get(self.sel)
        if not dev:
            self.lbl_ports.config(text="")
            return
        used = self.used_ports(dev["id"])
        parts = []
        for p in range(self.port_count(dev["id"])):
            iface = self.port_label(dev["id"], p)
            parts.append(f"{iface}->{used[p]}" if p in used else iface)
        shown = "  ".join(parts[:6])
        if len(parts) > 6:
            shown += f"  ...共 {len(parts)} 个"
        self.lbl_ports.config(text=f"{dev['name']}: {shown}")

    def _plug_hide(self):
        try:
            self.canvas.delete("plug")
        except Exception:
            pass

    def _plug_at(self, x, y):
        """在画布像素坐标 (x, y) 处显示/移动水晶头，针脚对准鼠标。"""
        if getattr(self, "plug_img", None) is None:
            return
        self._plug_xy = (x, y)
        if self.canvas.find_withtag("plug"):
            self.canvas.coords("plug", x, y)
            self.canvas.tag_raise("plug")
        else:
            self.canvas.create_image(x, y, image=self.plug_img, anchor="s",
                                     tags="plug")

    def on_canvas_leave(self, _ev=None):
        if getattr(self, "link_mode", False):
            self._plug_hide()
        self._hover = None
        if getattr(self, "_hover_link", None) is not None:
            self._hover_link = None
            self.redraw()

    def on_canvas_enter(self, ev):
        if getattr(self, "link_mode", False):
            self._plug_at(self.canvas.canvasx(ev.x), self.canvas.canvasy(ev.y))

    def on_motion(self, ev):
        """鼠标划过设备时在状态栏显示名字/状态/端口占用。"""
        if getattr(self, "link_mode", False):
            if self.pending:
                self._link_ghost = (self.canvas.canvasx(ev.x),
                                    self.canvas.canvasy(ev.y))
                self._ghost_draw()
            return
        if self.drag or self.band:
            return
        mx, my = self._mx(ev)
        # 短链路两端近，设备命中框会盖住整段线；线比框更“精确”，
        # 指针贴着线时优先报链路，悬停才能露出接口名。
        lid = self._link_at(mx, my)
        did = None if lid else self.hit(mx, my)
        if did == getattr(self, "_hover", None) and lid == getattr(self, "_hover_link", None):
            return
        was_short = self._link_short(getattr(self, "_hover_link", None))
        self._hover = did
        self._hover_link = lid
        if was_short or self._link_short(lid):
            self.redraw()
        if lid:
            l = next((x for x in self.links if x["id"] == lid), None)
            if l:
                self.lbl_mode.config(
                    text=f"连线: {self.name_of(l['a'])} {self.port_label(l['a'], l['a_port'])} "
                         f"←→ {self.name_of(l['b'])} {self.port_label(l['b'], l['b_port'])}")
            return
        if did:
            dev = self.devices[did]
            used = len(self.used_ports(did))
            total_ports = self.port_count(did)
            state = {"running": "运行中", "starting": "启动中"}.get(dev.get("status"), "已停止")
            self.lbl_mode.config(
                text=f"{dev['name']}（{dev['type']}） {state}  端口 {used}/{total_ports} 已用")
        else:
            self.lbl_mode.config(text="状态: 就绪")

    def icon_key(self, d):
        """决定画布上画哪个字形：优先用户选的图标，其次按型号/名字猜。"""
        ic = d.get("icon")
        if ic and ic in self.glyphs:
            return ic
        t = (d.get("type") or "").lower()
        if t == "qemu_ne40e":
            return "ne"
        if t == "qemu_ce":
            return "ce"
        if t == "qemu_s5700":
            return "s"
        s = ((d.get("model") or "") + " " + (d.get("name") or "")).upper()
        for k, words in (("usg", ("USG",)), ("cloud", ("CLOUD",)),
                         ("hub", ("HUB",)), ("ap", ("AP",)), ("ac", ("AC",)),
                         ("ce", ("CE",)), ("ne", ("NE",)), ("ar", ("AR",)),
                         ("pc_server", ("SERVER",)), ("pc_dual", ("DUAL",)),
                         ("sta", ("STA",))):
            if any(w in s for w in words):
                return k
        if t == "cloud":
            return "cloud"
        if t == "switch":
            return "s"
        if t == "sta":
            return "sta"
        if t == "pc":
            return "pc_client"
        return "ne"

    def _ap_online(self, ap_id):
        """AP 是不是"整通了"：上了 AC，或者没有 AC 的胖 AP 独立工作。"""
        return self._ap_state(ap_id).get("state") in ("up", "fat")

    def _set_cover_radius(self, state):
        """AP 覆盖半径以后端为准（只定义在 catalog.py），变了就清缓存重画。"""
        try:
            r = float((state or {}).get("cover_radius") or AP_COVER_RADIUS)
        except (TypeError, ValueError):
            r = float(AP_COVER_RADIUS)
        if abs(r - float(getattr(self, "cover_radius", r))) > 0.5:
            self.cover_radius = r
            try:
                self._ap_cover_cache.clear()
            except Exception:
                pass

    def _ap_cover(self, x, y):
        """老版 eNSP 的 AP 覆盖圈：淡蓝圆环 + 灰紫径向渐变，照着它的样子来。

        先于网格绘制；整张图按缩放比例渲染并缓存，圆边是抗锯齿的。
        半径以后端下发的 cover_radius 为准（只定义在 catalog.py）。
        """
        z = round(self.zoom, 2)
        img = self._ap_cover_cache.get(z)
        if img is None:
            img = self._make_ap_cover(z)
            if len(self._ap_cover_cache) > 12:
                self._ap_cover_cache.clear()
            self._ap_cover_cache[z] = img
        if img is not None:
            self.canvas.create_image(x, y, image=img, anchor="center",
                                     tags="apcover")

    def _make_ap_cover(self, zoom):
        """AP 覆盖圈：一层淡填充 + 一圈细边，不再用灰紫径向渐变。

        渐变盘在浅色画布上读起来像一块污渍，也和蓝绿两个语义色打架。
        """
        try:
            from PIL import Image, ImageDraw, ImageTk
        except Exception:
            return None
        R = float(getattr(self, "cover_radius", AP_COVER_RADIUS)) * max(zoom, 0.4)
        K = 3
        S = max(int(round(2 * R)) + 2, 16)
        W = S * K
        big = Image.new("RGBA", (W, W), (0, 0, 0, 0))
        d = ImageDraw.Draw(big)
        fill = tuple(int(COVER_FILL[i:i + 2], 16) for i in (1, 3, 5)) + (110,)
        ring = tuple(int(COVER_RING[i:i + 2], 16) for i in (1, 3, 5)) + (255,)
        d.ellipse((0, 0, W - 1, W - 1), fill=fill)
        lw = max(1, int(round(K * 1.0)))
        d.ellipse((lw // 2, lw // 2, W - 1 - lw // 2, W - 1 - lw // 2),
                  outline=ring, width=lw)
        return ImageTk.PhotoImage(big.resize((S, S), Image.LANCZOS))

    def _icon_px(self):
        """图标按本机 DPI 出像素，不跟画布缩放变（eNSP 也是缩放只动位置）。"""
        return int(round(DEV_ICON_SIZE * getattr(self, "ui_scale", 1.0)))

    def _shape_half(self):
        """图形本身的半宽（图标盒四周留了空白，排版要按图形算）。"""
        return self._icon_px() * 0.41

    def _dev_icon(self, key, status, size=None):
        """画布上的设备图：按 DPI 取设备外形 PNG，右下角加一个状态点。

        状态不再靠整块圆盘上色：盘子一上色，所有设备都变成同一颗彩色按钮，
        运行状态也就只能靠颜色深浅猜。现在图形是设备本身，状态由 6px 圆点说。
        """
        S = int(size or self._icon_px())
        ck = (key, status, S)
        cache = getattr(self, "_dev_icon_cache", None)
        if cache is None:
            cache = self._dev_icon_cache = {}
        if ck in cache:
            return cache[ck]
        img = None
        try:
            from PIL import Image, ImageDraw, ImageTk
            src = ASSETS / "devices" / f"{key}_2x.png"
            if not src.is_file():
                src = ASSETS / "devices" / f"{key}.png"
            if not src.is_file():
                src = ASSETS / "devices" / "ne_2x.png"
            im = Image.open(str(src)).convert("RGBA")
            im = im.resize((S, S), Image.LANCZOS)
            img = ImageTk.PhotoImage(im)
        except Exception:
            img = None
        if len(cache) > 240:
            cache.clear()
        cache[ck] = img
        return img

    def _sel_box(self, d):
        """选中黄框：按图标的屏幕像素算，缩放后仍然贴着图标。"""
        z = max(self.zoom, 0.05)
        half = self._shape_half()
        return (d["x"] - (half + 5) / z, d["y"] - (half + 5) / z,
                d["x"] + (half + 5) / z, d["y"] + (half + 20) / z)

    def hit(self, x, y):
        z = max(self.zoom, 0.05)
        half = self._icon_px() / 2.0
        hx = (half + 14) / z
        top = -(half + 8) / z
        bot = (half + 46) / z
        for d in sorted(self.devices.values(), key=lambda d: -d["y"]):
            # 图标圆 + 下面的设备名都算命中，按名字也能拖
            if abs(x - d["x"]) < hx and top < (y - d["y"]) < bot:
                return d["id"]
        return None

    def name_of(self, dev_id):
        d = self.devices.get(dev_id)
        return d["name"] if d else "?"

    def port_label(self, dev_id, port):
        """端口序号 -> 接口名（按机型，和 eNSP Pro 一致）。"""
        d = self.devices.get(dev_id)
        if not d:
            return f"p{port}"
        names = self.ifaces(d)
        if 0 <= port < len(names):
            return names[port]
        if self.icon_key(d) == "cloud":
            return f"Ethernet0/0/{port}"
        return f"p{port}"

    def port_count(self, dev_id):
        d = self.devices.get(dev_id)
        return len(self.ifaces(d)) if d else 0

    def used_ports(self, dev_id):
        """{端口序号: 对端设备名}，用来在选口时标出已占用。"""
        out = {}
        for l in self.links:
            if l["a"] == dev_id:
                out[l["a_port"]] = self.name_of(l["b"])
            elif l["b"] == dev_id:
                out[l["b_port"]] = self.name_of(l["a"])
        return out

    # ---------- 连线：设备旁边弹接口列表（照 eNSP）----------
    def _close_port_popup(self):
        p = getattr(self, "_port_popup", None)
        self._port_popup = None
        if getattr(self, "link_mode", False):
            try:
                self.canvas.config(cursor=self.plug_cursor or "crosshair")
            except Exception:
                pass
        if p is not None:
            try:
                p.destroy()
            except Exception:
                pass

    # 各机型的接口：前缀、起始号、结束号、管理/带外口
    IFACE_SPEC = _offline_iface_spec()
    def ifaces(self, dev):
        """这台设备能选的接口名列表，顺序即端口号。

        CLOUD 的口不是固定 24 个，而是按「配置」里添加的 Ethernet/UDP 映射生成，
        和 eNSP Pro 一致：没加映射就没有口。
        """
        if self.icon_key(dev) == "cloud":
            cfg = self.cloud_cfg.get(dev.get("id"), {}) or {}
            names = [f"Ethernet0/0/{i}" for i in range(len(cfg.get("eth") or []))]
            names += [f"UDP0/0/{i}" for i in range(len(cfg.get("udp") or []))]
            return names
        pref, first, last, extra = self.IFACE_SPEC.get(
            self.icon_key(dev), ("GE3/0/", 0, 9, []))
        return [f"{pref}{i}" for i in range(first, last + 1)] + list(extra)

    def _port_icon(self, parent, busy=False, size=24):
        col = "#7c8898" if busy else "#e8eef6"
        cv = tk.Canvas(parent, width=size, height=size, bg=parent["bg"],
                       highlightthickness=0)
        k = size / 18.0
        def P(x, y):
            return (x * k, y * k)
        cv.create_rectangle(*P(3, 3), *P(15, 13), outline=col, width=2)
        cv.create_rectangle(*P(5, 5), *P(13, 8), outline=col, width=1)
        for xx in (6, 8, 10, 12):
            cv.create_line(*P(xx, 13), *P(xx, 16), fill=col, width=2)
        return cv

    def port_popup(self, dev, title, on_pick):
        """eNSP Pro 样式：设备旁边一块深色面板，一行一个接口，点谁选谁。"""
        self._close_port_popup()
        self._plug_hide()
        names = self.ifaces(dev)
        used = self.used_ports(dev["id"])
        top = tk.Toplevel(self)
        top.overrideredirect(True)
        try:
            top.attributes("-topmost", True)
        except Exception:
            pass
        top.configure(bg="#20262e")
        outer = tk.Frame(top, bg="#2b3542")
        outer.pack(padx=1, pady=1)
        self._port_popup = top

        if not names:
            empty = tk.Frame(outer, bg="#2b3542")
            empty.pack(fill="x")
            tk.Label(empty, text="还没有接口映射", bg="#2b3542", fg="#e8eef6",
                     font=("Microsoft YaHei", 10), anchor="w",
                     padx=14, pady=6).pack(fill="x")
            tk.Label(empty, text="双击 CLOUD 去「配置」里添加", bg="#2b3542",
                     fg="#8b98a8", font=("Microsoft YaHei", 9), anchor="w",
                     padx=14, pady=(0, 8)).pack(fill="x")

        def paint(row, ic, lb, on):
            bgc = "#3b4757" if on else "#2b3542"
            row.configure(bg=bgc)
            ic.configure(bg=bgc)
            lb.configure(bg=bgc)

        done = {"v": False}

        def pick(p):
            if done["v"]:
                return
            if (names[p].startswith(("MEth", "Eth"))
                    and not getattr(self, "offline", False)):
                self.lbl_mode.config(text="状态: 管理口不能连线")
                return
            if p in used:
                self.lbl_mode.config(
                    text=f"状态: {self.port_label(dev['id'], p)} 已被占用，换个口")
                return
            done["v"] = True
            self._close_port_popup()
            on_pick(p)

        for i, name in enumerate(names):
            mgmt = name.startswith(("MEth", "Eth"))
            busy = i in used or mgmt
            row = tk.Frame(outer, bg="#2b3542", cursor="hand2")
            row.pack(fill="x")
            ic = self._port_icon(row, busy, 22)
            ic.pack(side="left", padx=(14, 9), pady=3)
            text = name + ("    已占用" if i in used else
                           ("    管理口（不可连线）" if mgmt else ""))
            lb = tk.Label(row, text=text, bg="#2b3542", anchor="w",
                          fg="#7c8898" if busy else "#e8eef6",
                          font=("Consolas", 12), padx=4, pady=3)
            lb.pack(side="left", padx=(0, 26))
            for w in (row, ic, lb):
                w.bind("<Enter>", lambda e, r=row, c=ic, l=lb: paint(r, c, l, True))
                w.bind("<Leave>", lambda e, r=row, c=ic, l=lb: paint(r, c, l, False))
                w.bind("<Button-1>", lambda e, p=i: pick(p))

        def cancel(_ev=None):
            done["v"] = True
            self._close_port_popup()

        top.bind("<Escape>", cancel)
        top.update_idletasks()
        cv = self.canvas
        px = (cv.winfo_rootx() + dev["x"] * self.zoom - cv.canvasx(0) + 40)
        py = (cv.winfo_rooty() + dev["y"] * self.zoom - cv.canvasy(0) - 12)
        w, h = top.winfo_reqwidth(), top.winfo_reqheight()
        px = min(max(px, 4), self.winfo_screenwidth() - w - 8)
        py = min(max(py, 4), self.winfo_screenheight() - h - 48)
        top.geometry(f"+{int(px)}+{int(py)}")
        try:
            top.lift()
        except Exception:
            pass
        self.after(120, self._reassert_cursor)
        self.after(400, self._reassert_cursor)

    def _link_click(self, hit):
        self._close_port_popup()
        if not hit:
            self.pending = None
            self._ghost_clear()
            self.lbl_mode.config(text="状态: 连线（点设备弹出接口）")
            return
        dev = self.devices[hit]
        self.sel = hit
        self.redraw()
        if self.pending is None:
            self.port_popup(dev, "选择源接口",
                            lambda p: self._link_set_src(dev, p))
            return
        if self.pending[0] == dev["id"]:
            messagebox.showinfo("连线", "两端不能是同一台设备。")
            return
        self.port_popup(dev, "选择目的接口",
                        lambda p: self._link_set_dst(dev, p))

    def _ghost_clear(self):
        self._link_ghost = None
        try:
            self.canvas.delete("linkghost")
        except Exception:
            pass

    def _ghost_point(self):
        """从源设备边缘出发的预览线终点（画布像素坐标）。"""
        if not (getattr(self, "link_mode", False) and self.pending
                and getattr(self, "_link_ghost", None)):
            return None
        src = self.devices.get(self.pending[0])
        if not src:
            return None
        gx, gy = self._link_ghost
        x0, y0 = src["x"] * self.zoom, src["y"] * self.zoom
        dx, dy = gx - x0, gy - y0
        d = (dx * dx + dy * dy) ** 0.5 or 1.0
        return (x0 + dx / d * 34, y0 + dy / d * 34, gx, gy)

    def _ghost_draw(self):
        pt = self._ghost_point()
        if not pt:
            return
        if self.canvas.find_withtag("linkghost"):
            self.canvas.coords("linkghost", *pt)
            self.canvas.tag_raise("linkghost")
        else:
            self.canvas.create_line(*pt, fill="#4f8cff", width=2,
                                    tags="linkghost")

    def _link_set_src(self, dev, port):
        self._ghost_clear()
        self.pending = (dev["id"], port)
        self.lbl_mode.config(
            text=f"状态: 已选 {dev['name']} {self.port_label(dev['id'], port)}，"
                 f"再点对端设备")
        self.sel = dev["id"]
        self.redraw()

    def _link_set_dst(self, dev, port):
        if not self.pending:
            return
        a, a_port = self.pending
        self.pending = None
        self._ghost_clear()
        if getattr(self, "offline", False):
            import uuid as _uuid
            self.local["links"].append({"id": _uuid.uuid4().hex[:12], "a": a,
                                        "a_port": a_port, "b": dev["id"],
                                        "b_port": port})
            self.refresh()
            self.lbl_mode.config(
                text=f"状态: 已连 {self.name_of(a)} {self.port_label(a, a_port)} — "
                     f"{dev['name']} {self.port_label(dev['id'], port)}（草稿）")
            return
        r = api("/api/links", "POST", {"a": a, "a_port": a_port,
                                       "b": dev["id"], "b_port": port})
        self.refresh()
        if r and "id" in r:
            na, nb = self.name_of(a), dev["name"]
            pa = self.port_label(a, r["a_port"])
            pb = self.port_label(dev["id"], r["b_port"])
            self.lbl_mode.config(text=f"状态: 已连 {na} {pa} — {nb} {pb}")
            need = r.get("restart_needed") or []
            if need and messagebox.askyesno(
                    "连线需要重启",
                    f"已连：{na} {pa} ↔ {nb} {pb}\n\n"
                    f"VRP 只在开机时认端口状态，{('、'.join(need))} 需重启才生效。\n"
                    f"配置不会丢。现在就重启？（约 1~2 分钟）"):
                for did in (a, dev["id"]):
                    if self.name_of(did) in need:
                        api(f"/api/devices/{did}/stop", "POST", {}, timeout=120)
                for did in (a, dev["id"]):
                    if self.name_of(did) in need:
                        api(f"/api/devices/{did}/start", "POST", {}, timeout=600)
                self.refresh()
        else:
            messagebox.showerror("连线失败", "后端未响应或端口已被占用。")

    def choose_port(self, dev, title):
        """选接口对话框（对齐 eNSP：点设备后先选具体接口）。"""
        used = self.used_ports(dev["id"])
        count = self.port_count(dev["id"])
        top = tk.Toplevel(self)
        top.title(title)
        top.transient(self)
        top.resizable(False, False)
        top.grab_set()
        ttk.Label(top, text=f"{dev['name']} 的接口",
                  font=("Microsoft YaHei", 9, "bold")).pack(anchor="w", padx=10, pady=(8, 2))
        lb = tk.Listbox(top, height=min(count, 12), width=40,
                        font=("Consolas", 9), activestyle="none")
        for p in range(count):
            iface = self.port_label(dev["id"], p)
            if p in used:
                lb.insert("end", f"  {iface}     已占用 -> {used[p]}")
                lb.itemconfig("end", foreground="#999999")
            elif p == 0:
                lb.insert("end", f"  {iface}     空闲")
            else:
                lb.insert("end", f"  {iface}     空闲")
        lb.pack(padx=10, pady=4)
        result = {"port": None}

        def ok(_=None):
            s = lb.curselection()
            if not s:
                return
            p = int(s[0])
            if p in used:
                messagebox.showwarning(
                    "接口已占用",
                    f"{self.port_label(dev['id'], p)} 已连接 {used[p]}，请换个口。",
                    parent=top)
                return
            result["port"] = p
            top.destroy()

        bf = ttk.Frame(top)
        bf.pack(pady=(2, 10))
        ttk.Button(bf, text="确定", command=ok).pack(side="left", padx=4)
        ttk.Button(bf, text="取消", command=top.destroy).pack(side="left", padx=4)
        lb.bind("<Double-1>", ok)
        lb.bind("<Return>", ok)
        lb.focus_set()
        top.wait_window()
        return result["port"]

    def _dbg_double(self, ev):
        if time.time() - getattr(self, "_dbl_at", 0.0) < 0.5:
            return                      # 松开兜底已经处理过这一次双击
        self._dbg_ui(f"DBL w={ev.widget} x={ev.x} y={ev.y} "
                     f"hit={self.hit(*self._mx(ev))}")
        try:
            if str(ev.widget) != str(self.canvas):
                return          # 别的控件上的双击（输入框、列表）不归这里管
        except Exception:
            pass
        self.on_double(ev)

    def on_click(self, ev):
        _t0 = time.time()
        try:
            self._on_click(ev)
        finally:
            _dt = time.time() - _t0
            self._dbg_ui(f"click took {_dt * 1000:.0f}ms")

    def _on_click(self, ev):
        try:
            import ctypes
            delay = ctypes.windll.user32.GetTickCount() - ctypes.windll.user32.GetMessageTime()
        except Exception:
            delay = -1
        self._dbg_ui(f"B1 msgdelay={delay} ")
        self._dbg_ui(f"B1 w={ev.widget} x={ev.x} y={ev.y} "
                     f"hit={self.hit(*self._mx(ev))} sel={self.sel}")
        now = time.time()
        prev = getattr(self, "_click_prev", None)
        self._click_prev = (now, ev.x, ev.y)
        if prev and now - prev[0] < 0.45 and abs(ev.x - prev[1]) <= 6 \
                and abs(ev.y - prev[2]) <= 6:
            self._click_prev = None
            self.on_double(ev)
            return
        self._close_port_popup()
        if getattr(self, "shape_mode", False):
            mx, my = self._mx(ev)
            self.shape_drag = [mx, my, mx, my]
            return
        if getattr(self, "text_mode", False):
            mx, my = self._mx(ev)
            hit_idx = self._note_at(mx, my)
            if hit_idx is not None:
                self.start_text_edit(0, 0, hit_idx)
            else:
                self.start_text_edit(mx, my)
            return
        mx0, my0 = self._mx(ev)
        idx = self._note_at(mx0, my0)
        if idx is not None and getattr(self, "sel_text", None) == idx \
                and not getattr(self, "pan_mode", False) \
                and not getattr(self, "link_mode", False) and not self.place_type:
            self.start_text_edit(0, 0, idx)
            return
        if idx is not None and not getattr(self, "pan_mode", False) \
                and not getattr(self, "link_mode", False) and not self.place_type:
            self.sel_text = idx
            self.sel_shape = None
            self.sel = None
            self.selection = set()
            t = self.texts[idx]
            self.drag_text = (idx, mx0, my0, t["x"], t["y"])
            self.redraw()
            self.lbl_mode.config(text="状态: 选中文字（可拖动，Delete 删除）")
            return
        if getattr(self, "pan_mode", False):
            self._pan = (ev.x, ev.y, self.canvas.xview()[0], self.canvas.yview()[0])
            self.canvas.config(cursor="fleur")
            return
        mx, my = self._mx(ev)
        ev = type("E", (), {"x": mx, "y": my, "state": getattr(ev, "state", 0)})
        hit = self.hit(ev.x, ev.y)
        if self.place_type:
            self._add_device(self.place_type, getattr(self, "place_icon", None),
                             ev.x, ev.y)
            return
        if self.link_mode:
            self._link_click(hit)
            return
        if hit:
            self._close_port_popup()
        if not hit:
            shi = self._shape_hit(ev.x, ev.y)
            if shi is not None:
                self.sel_shape = shi
                self.sel = None
                self.selection = set()
                self.sel_text = None
                self.redraw()
                self.lbl_mode.config(text="状态: 选中图形（Delete 删除，右键更多）")
                return
        if hit:
            self.sel_shape = None
            shift = bool(ev.state & 0x0001) if hasattr(ev, "state") else False
            if shift:
                if hit in self.selection:
                    self.selection.discard(hit)
                else:
                    self.selection.add(hit)
                self.sel = hit if hit in self.selection else (next(iter(self.selection), None))
                self.sel_link = None
                self._refresh_selection()
                return
            # 点在已选中的设备上：保留整个选择，方便整组拖动
            if hit in self.selection and len(self.selection) > 1:
                self.sel = hit
                self.sel_link = None
                self.drag = (hit, ev.x, ev.y, self.devices[hit]["x"], self.devices[hit]["y"])
                self.drag_group = {d: (self.devices[d]["x"], self.devices[d]["y"])
                                   for d in self.selection}
                self._refresh_selection()
                return
            self._press_was_sel = (hit == self.sel)
            self._press_hit = hit
            self.sel = hit
            self.selection = {hit}
            self.sel_link = None
            self.canvas.config(cursor="")
            self.drag = (hit, ev.x, ev.y, self.devices[hit]["x"], self.devices[hit]["y"])
            # 多选时拖动整组
            self.drag_group = ({d: (self.devices[d]["x"], self.devices[d]["y"])
                                for d in self.selection} if len(self.selection) > 1 else {})
            self._refresh_selection()
            return
        if True:
            self.sel = None
            self.sel_text = None
            self.sel_link = self.hit_link(ev.x, ev.y)
            if not self.sel_link:
                # 空白处按下：开始框选
                self.selection = set()
                self.band = (ev.x, ev.y, ev.x, ev.y)
            if self.sel_link:
                l = next((x for x in self.links if x["id"] == self.sel_link), None)
                if l:
                    self.lbl_mode.config(
                        text=f"连线: {self.name_of(l['a'])} {self.port_label(l['a'], l['a_port'])} "
                             f"←→ {self.name_of(l['b'])} {self.port_label(l['b'], l['b_port'])}")
            self.redraw()

    def hit_link(self, x, y, tol=6):
        for sh in self.shapes:
            self._draw_shape(sh)
        if getattr(self, "shape_drag", None):
            x0, y0, x1, y1 = self.shape_drag
            self._draw_shape({"kind": self.palette.get("tool") or "line",
                              "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                              "color": self.palette.get("color", "#2f6fd0"),
                              "width": int(self.palette.get("width", 1)),
                              "dash": self.palette.get("dash", "Solid")},
                             tag="shape_tmp")
        for l in self.links:
            a, b = self.devices.get(l["a"]), self.devices.get(l["b"])
            if not a or not b:
                continue
            _g, _i, _n = self._link_group(l)
            _off = self._offset_of(_i, _n)
            _dx, _dy = b["x"] - a["x"], b["y"] - a["y"]
            _dd = max((_dx * _dx + _dy * _dy) ** 0.5, 1.0)
            _sg = 1.0 if a["id"] < b["id"] else -1.0
            x1 = a["x"] - _dy / _dd * _off * _sg
            y1 = a["y"] + _dx / _dd * _off * _sg
            x2 = b["x"] - _dy / _dd * _off * _sg
            y2 = b["y"] + _dx / _dd * _off * _sg
            dx, dy = x2 - x1, y2 - y1
            seg = dx * dx + dy * dy
            t = 0 if not seg else max(0, min(1, ((x - x1) * dx + (y - y1) * dy) / seg))
            px, py = x1 + t * dx, y1 + t * dy
            if (x - px) ** 2 + (y - py) ** 2 <= tol * tol:
                return l["id"]
        return None

    def on_drag(self, ev):
        if getattr(self, "shape_drag", None):
            mx, my = self._mx(ev)
            self.shape_drag[2], self.shape_drag[3] = mx, my
            self.redraw()
            return
        dt = getattr(self, "drag_text", None)
        if dt:
            idx, x0, y0, tx, ty = dt
            ox, oy = self._mx(ev)
            t = self.texts[idx]
            t["x"] = round(tx + (ox - x0))
            t["y"] = round(ty + (oy - y0))
            self.redraw()
            return
        pan = getattr(self, "_pan", None)
        if pan:
            x0, y0, xv, yv = pan
            w = max(self.canvas.winfo_width(), 1)
            h = max(self.canvas.winfo_height(), 1)
            self.canvas.xview_moveto(max(0.0, min(1.0, xv - (ev.x - x0) / w)))
            self.canvas.yview_moveto(max(0.0, min(1.0, yv - (ev.y - y0) / h)))
            return
        ev = type("E", (), {"x": self.canvas.canvasx(ev.x) / self.zoom,
                            "y": self.canvas.canvasy(ev.y) / self.zoom})
        if self.band:
            x0, y0, _, _ = self.band
            self.band = (x0, y0, ev.x, ev.y)
            self.redraw()
            return
        if not self.drag:
            return
        did, x0, y0, dx, dy = self.drag
        d = self.devices.get(did)
        if not d:
            return
        d["x"] = dx + ev.x - x0
        d["y"] = dy + ev.y - y0
        self._drag_moved = True
        group = getattr(self, "drag_group", {})
        if len(group) > 1:
            ox, oy = d["x"] - dx, d["y"] - dy
            for gid, (gx, gy) in group.items():
                if gid == did:
                    continue
                g = self.devices.get(gid)
                if g:
                    g["x"] = gx + ox
                    g["y"] = gy + oy
        self.redraw()

    def on_release(self, ev):
        if getattr(self, "shape_drag", None):
            x0, y0, x1, y1 = self.shape_drag
            self.shape_drag = None
            if abs(x1 - x0) > 3 or abs(y1 - y0) > 3:
                st = getattr(self, "settings", {}) or {}
                if st.get("snap", True):
                    x0, y0 = round(x0 / 10) * 10, round(y0 / 10) * 10
                    x1, y1 = round(x1 / 10) * 10, round(y1 / 10) * 10
                self.shapes.append({
                    "kind": self.palette.get("tool") or "line",
                    "x0": round(x0), "y0": round(y0),
                    "x1": round(x1), "y1": round(y1),
                    "color": self.palette.get("color", "#2f6fd0"),
                    "width": int(self.palette.get("width", 1)),
                    "dash": self.palette.get("dash", "Solid"),
                    "fill": bool(self.palette.get("fill", False))})
                self.lbl_mode.config(
                    text=f"状态: 已画{ {'line': '直线', 'rect': '矩形', 'ellipse': '椭圆'}.get(self.palette.get('tool'), '图形') }（继续拖，Esc 退出）")
            self.redraw()
            return
        if getattr(self, "drag_text", None):
            self.drag_text = None
            return
        if getattr(self, "_pan", None):
            self._pan = None
            return
        if self.band:
            x0, y0, x1, y1 = self.band
            self.band = None
            left, right = min(x0, x1), max(x0, x1)
            top, bottom = min(y0, y1), max(y0, y1)
            picked = {d["id"] for d in self.devices.values()
                      if left - 20 <= d["x"] <= right + 20
                      and top - 20 <= d["y"] <= bottom + 20}
            self.selection = picked
            self.sel = next(iter(picked), None)
            self.sel_link = None
            self.redraw()
            self.lbl_mode.config(text=f"状态: 选中 {len(picked)} 台设备")
            return
        # 兜底双击：第二次按下被 Windows 变成 WM_LBUTTONDBLCLK，个别情况下
        # Tk 不派发 <Double-1>（画布项在两次点击之间被重绘换掉）。鼠标松开
        # 事件一定会到，所以在这里自己判定「同一台设备、两次间隔 < 0.5 秒」。
        now = time.time()
        prev = getattr(self, "_rel_prev", None)
        did = self.hit(*self._mx(ev))
        moved = getattr(self, "_drag_moved", False)
        self._drag_moved = False
        self._rel_prev = (now, did)
        # 窗口刚被激活/系统繁忙时，第二次点击可能晚到将近 1 秒（实测 0.9s），
        # 所以配对窗口放宽到 1.1 秒；拖动过的松开不算（moved 已拦）。
        if (did and not moved and prev and prev[1] == did
                and 0 < now - prev[0] < 1.1
                and now - getattr(self, "_dbl_at", 0.0) > 0.5):
            self.on_double(ev)
            return
        if self.drag:
            did = self.drag[0]
            moved = False
            _d = self.devices.get(did)
            if _d is not None:
                moved = (round(_d["x"]) != round(self.drag[3])
                         or round(_d["y"]) != round(self.drag[4]))
            if (not moved and did == getattr(self, "_press_hit", None)
                    and getattr(self, "_press_was_sel", False)):
                self.drag = None
                self.drag_group = {}
                self.redraw()
                return
            group = getattr(self, "drag_group", {}) or {}
            st_snap = bool((getattr(self, "settings", {}) or {}).get("snap", True))
            targets = set(group) | {did}
            for gid in targets:
                d = self.devices.get(gid)
                if d:
                    if st_snap:
                        d["x"] = round(d["x"] / 10) * 10
                        d["y"] = round(d["y"] / 10) * 10
                    if not getattr(self, "offline", False):
                        api(f"/api/devices/{gid}", "PATCH",
                            {"x": float(d["x"]), "y": float(d["y"])})
                    else:
                        for dev in self.local["devices"]:
                            if dev["id"] == gid:
                                dev["x"], dev["y"] = d["x"], d["y"]
            self.drag = None
            self.drag_group = {}
            self.redraw()

    def open_console_selected(self):
        if getattr(self, "offline", False):
            self.ensure_backend_async(self.open_console_selected, "打开控制台")
            return
        did = self.sel
        if not did or did not in self.devices:
            did = next(iter(self.devices), None)
        if not did:
            messagebox.showinfo("控制台", "请先添加一台设备")
            return
        dtype = self.devices.get(did, {}).get("type")
        if dtype == "ap":
            self.show_ap_info(did)
            return
        try:
            w = self.consoles.get(did)
            if w is None or not w.winfo_exists():
                hist = "".join((getattr(self, "_console_log", {}) or {}).get(did, []))
                w = ConsoleWin(self, self.devices[did], history=hist)
                self.consoles[did] = w
            w.lift()
            w.focus_force()
        except Exception as e:
            messagebox.showerror("控制台", str(e))

    def on_double(self, ev):
        self._dbl_at = time.time()
        self._rel_prev = None
        if (getattr(self, "link_mode", False) or self.place_type
                or getattr(self, "shape_mode", False)):
            return
        mx, my = self._mx(ev)
        idx = self._note_at(mx, my)
        if idx is not None:
            self.start_text_edit(self.texts[idx]["x"], self.texts[idx]["y"], idx)
            return
        did = self.hit(mx, my)
        self._dbg_ui(f"on_double did={did}")
        if did:
            self.sel = did
            dev = self.devices.get(did, {})
            if dev.get("type") == "cloud" or self.icon_key(dev) == "cloud":
                self.open_cloud(did)
                return
            if dev.get("type") == "ap":
                self.show_ap_info(did)
                return
            if dev.get("type") == "usg":
                self.after(80, lambda d=did: messagebox.showinfo(
                    "USG", f"{self.devices.get(d, {}).get('name')} 目前只做二层转发，防火墙策略还没做。"))
                return
            if dev.get("type") in ("pc", "sta"):
                # 和 Pro 一样：双击终端打开「设置」窗口（命令行在里面的 tab）
                device_settings.open_settings(self, did)
                return
            self.open_console_selected()

    def on_right(self, ev):
        mx0, my0 = self._mx(ev)
        sh_i = self._shape_hit(mx0, my0)
        if sh_i is not None:
            self.sel_shape = sh_i
            self.redraw()
            m = tk.Menu(self, tearoff=0)
            m.add_command(label="置顶", command=lambda i=sh_i: self._shape_z(i, True))
            m.add_command(label="置底", command=lambda i=sh_i: self._shape_z(i, False))
            m.add_command(label="改变颜色", command=lambda i=sh_i: self._shape_color(i))
            m.add_separator()
            m.add_command(label="删除图形", command=lambda i=sh_i: self._shape_del(i))
            try:
                m.tk_popup(ev.x_root, ev.y_root)
            finally:
                m.grab_release()
            return
        if getattr(self, "link_mode", False):
            self._close_port_popup()
            self.mode_select()
            self.lbl_mode.config(text="状态: 已取消连线")
            return
        mx, my = self._mx(ev)
        idx = self._note_at(mx, my)
        if idx is not None:
            m = tk.Menu(self, tearoff=0)
            m.add_command(label="编辑文字", command=lambda: self.start_text_edit(
                self.texts[idx]["x"], self.texts[idx]["y"], idx))
            m.add_command(label="删除文字", command=lambda: (self.texts.pop(idx),
                                                             self.redraw()))
            m.post(ev.x_root, ev.y_root)
            return
        did = self.hit(mx, my)
        if not did:
            lid = self.hit_link(mx, my)
            if not lid:
                return
            self.sel_link = lid
            self.sel = None
            self.redraw()
            m = tk.Menu(self, tearoff=0)
            m.add_command(label="删除这条连线", command=self.delete_link)
            m.post(ev.x_root, ev.y_root)
            return
        # 右键把设备选中：画布上出现黄色选框（和 eNSP 一样，右键后能看见选中框）
        self.sel = did
        self.selection = {did}
        self.sel_link = None
        self.sel_text = None
        self.redraw()
        self._device_menu(did, ev)

    def open_selected_settings(self):
        if getattr(self, "sel", None):
            device_settings.open_settings(self, self.sel)

    # ---------- 撤销 / 恢复（拓扑快照） ----------
    def _topo_sig(self, topo):
        devs = [(d.get("id"), d.get("name"), round(float(d.get("x", 0))),
                 round(float(d.get("y", 0))), d.get("type"), d.get("icon"))
                for d in topo.get("devices", [])]
        links = [(l.get("id"), l.get("a"), l.get("a_port"),
                  l.get("b"), l.get("b_port")) for l in topo.get("links", [])]
        return json.dumps({"d": devs, "l": links}, sort_keys=True, default=str)

    def _snapshot(self, topo):
        return {"devices": json.loads(json.dumps(topo.get("devices", []))),
                "links": json.loads(json.dumps(topo.get("links", [])))}

    def _track_history(self, topo):
        sig = self._topo_sig(topo)
        if not hasattr(self, "_undo_stack"):
            self._undo_stack, self._redo_stack = [], []
            self._sig = sig
            self._last_topo = self._snapshot(topo)
            return
        if getattr(self, "_restoring", False):
            self._sig = sig
            self._last_topo = self._snapshot(topo)
            return
        if sig != self._sig:
            self._undo_stack.append(self._last_topo)
            self._undo_stack = self._undo_stack[-30:]
            self._redo_stack.clear()
            self._sig = sig
        self._last_topo = self._snapshot(topo)
        self._sync_history_buttons()

    def do_undo(self):
        stack = getattr(self, "_undo_stack", None)
        if not stack:
            self.lbl_mode.config(text="状态: 没有可撤销的操作")
            self._sync_history_buttons()
            return
        self._redo_stack.append(self._last_topo)
        self._restore_topo(stack.pop())
        self._sync_history_buttons()

    def do_redo(self):
        stack = getattr(self, "_redo_stack", None)
        if not stack:
            self.lbl_mode.config(text="状态: 没有可恢复的操作")
            self._sync_history_buttons()
            return
        self._undo_stack.append(self._last_topo)
        self._restore_topo(stack.pop())
        self._sync_history_buttons()

    def _restore_topo(self, topo):
        # _restoring 要罩住 refresh：否则 refresh 里的 _track_history
        # 会把「恢复前」的状态当成一次新编辑压回撤销栈，撤销就成了原地循环。
        self._restoring = True
        try:
            api("/api/scenario/import", "POST",
                {"version": 1, "devices": topo.get("devices", []),
                 "links": topo.get("links", [])}, timeout=120)
            self.sel = None
            self.sel_link = None
            self.refresh()
        finally:
            self._restoring = False

    # ---------- 设备右键菜单（顺序和项目对齐 eNSP Pro） ----------
    def _type_cn(self, dev):
        return {"switch": "交换机", "router": "路由器", "pc": "终端",
                "sta": "无线终端", "ap": "接入点", "ac": "无线控制器",
                "usg": "防火墙", "cloud": "云",
                "qemu_ne40e": "NE40E 真实镜像", "qemu_ce": "CE6800 真实镜像",
                "qemu_s5700": "S5700 真实镜像"}.get(dev.get("type"), "设备")

    def _model_of(self, dev):
        if dev.get("model"):
            return dev["model"]
        key = self.icon_key(dev)
        return {"router": "NE40E", "switch": "ENSP-LSW", "cloud": "Cloud",
                "pc": "PC", "ap": "AP", "ac": "AC", "usg": "USG",
                "ar": "AR6700", "pc_server": "PC-SERVER",
                "pc_dual": "PC-DUAL", "pc_client": "PC-CLIENT",
                "sta": "STA", "qemu_ne40e": "NE40E",
                "qemu_ce": "CE6800", "qemu_s5700": "S5700"}.get(key) or {
            "router": "NE40E", "switch": "ENSP-LSW", "cloud": "Cloud",
            "pc": "PC", "ap": "AP", "ac": "AC", "usg": "USG",
            "qemu_ne40e": "NE40E", "qemu_ce": "CE6800",
            "qemu_s5700": "S5700"}.get(dev.get("type"), "")

    def _device_menu(self, did, ev):
        dev = self.devices.get(did, {})
        dtype = dev.get("type")
        m = tk.Menu(self, tearoff=0)
        m.add_command(label="启动", command=lambda: self.start_stop_selected(True))
        m.add_command(label="删除", command=self.delete_selected)
        if dtype in ("switch", "router", "ac", "usg"):
            m.add_command(label="导入配置", command=lambda: self.import_config(did))
            m.add_command(label="导出配置", command=lambda: self.export_config(did))
        elif dtype == "ap":
            m.add_command(label="导入配置", command=lambda: self.import_config(did))
        m.add_command(label="命令行", command=lambda: self.on_double(ev))
        if dtype in ("pc", "sta", "cloud"):
            m.add_command(label="设置",
                          command=lambda: device_settings.open_settings(self, did))
        m.add_command(label="修改设备名称", command=lambda: self.rename_device(did))
        m.add_command(label="设备日志下载", command=lambda: self.download_log(did))
        m.add_command(label="获取报文", command=lambda: self.capture_device_all(did))
        m.add_command(label="网格对齐", command=lambda: self.snap_to_grid(did))
        m.add_separator()
        # 下面是超出 Pro 的部分（Pro 没有停止/接口/复制等）
        if self.icon_key(dev) == "sta":
            wm = tk.Menu(m, tearoff=0)
            here = dev
            aps_state = {a.get("id"): a
                         for a in self._wlan_state().get("aps") or []}
            for ap in self.devices.values():
                if self.icon_key(ap) != "ap":
                    continue
                dist = ((ap["x"] - here["x"]) ** 2
                        + (ap["y"] - here["y"]) ** 2) ** 0.5
                ast = aps_state.get(ap["id"]) or {}
                online = (not ast) or ast.get("state") in ("up", "fat")
                ok = dist <= self.cover_radius and online
                ssid = ast.get("ssid") or ""
                label = f"{ap['name']}（{ssid + ', ' if ssid else ''}{int(dist)}px）"
                if dist > self.cover_radius:
                    label += "  超出范围"
                elif not online:
                    label += f"  未上线：{ast.get('reason') or 'AC 未管理'}"
                wm.add_command(
                    label=label,
                    command=lambda a=ap["id"], st=did: self._set_sta_wifi(st, a),
                    state="normal" if ok else "disabled")
            wm.add_separator()
            wm.add_command(label="断开无线",
                           command=lambda st=did: self._set_sta_wifi(st, ""))
            m.add_cascade(label="无线连接", menu=wm)
        m.add_command(label="停止", command=lambda: self.start_stop_selected(False))
        m.add_command(label="查看接口", command=self.show_ports)
        if dtype not in ("pc", "sta", "cloud"):
            m.add_command(label="属性", command=self.device_props)
        m.add_command(label="复制设备", command=self.copy_device)
        m.add_command(label="粘贴设备", command=self.paste_device)
        m.add_command(label="端口抓包…",
                      command=lambda: self.capture_port_dialog(dev))
        m.add_command(label="复制配置到…", command=self.copy_config_to)
        if dtype == "router":
            m.add_command(label="启动配置…",
                          command=lambda: self.edit_config(dev))
        m.post(ev.x_root, ev.y_root)

    def rename_device(self, did):
        dev = self.devices.get(did)
        if not dev:
            return
        new = simpledialog.askstring("修改设备名称", "新名称：",
                                     initialvalue=dev["name"], parent=self)
        if not new:
            return
        new = new.strip()[:24]
        if not new or new == dev["name"]:
            return
        r = api(f"/api/devices/{did}", "PATCH", {"name": new})
        if not r:
            messagebox.showerror("修改设备名称", "改名失败（可能重名）。")
        self.refresh()

    def snap_to_grid(self, did):
        dev = self.devices.get(did)
        if not dev:
            return
        st = getattr(self, "settings", {}) or {}
        step = int(st.get("grid_step", GRID_STEP_DEFAULT) or GRID_STEP_DEFAULT)
        x = round(dev["x"] / step) * step
        y = round(dev["y"] / step) * step
        api(f"/api/devices/{did}", "PATCH", {"x": x, "y": y})
        self.refresh()

    def download_log(self, did):
        dev = self.devices.get(did)
        if not dev:
            return
        r = api(f"/api/devices/{did}/log", timeout=30) or {}
        text = r.get("text") or ""
        if not text.strip():
            buf = (getattr(self, "_console_log", {}) or {}).get(did) or []
            text = "".join(buf)
        if not text.strip():
            messagebox.showinfo("设备日志",
                                f"{dev['name']} 还没有日志（先启动设备、打开命令行操作一下）。")
            return
        path = filedialog.asksaveasfilename(
            title=f"保存 {dev['name']} 的设备日志", defaultextension=".txt",
            initialfile=f"{dev['name']}.log",
            filetypes=[("日志文件", "*.log"), ("文本文件", "*.txt")])
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            messagebox.showinfo("设备日志", f"已保存到\n{path}")
        except OSError as e:
            messagebox.showerror("设备日志", f"保存失败：{e}")

    def capture_device_all(self, did):
        dev = self.devices.get(did)
        if not dev:
            return
        secs = simpledialog.askinteger(
            "获取报文", "抓包时长（秒）：", initialvalue=5, minvalue=1,
            maxvalue=60, parent=self)
        if not secs:
            return
        r = api(f"/api/devices/{did}/capture-all", "POST",
                {"seconds": secs}, timeout=secs + 40) or {}
        name = r.get("file")
        if not name:
            messagebox.showerror("获取报文", "抓包失败（后端没有返回文件）。")
            return
        path = filedialog.asksaveasfilename(
            title="保存报文", defaultextension=".pcap",
            initialfile=name, filetypes=[("抓包文件", "*.pcap")])
        if not path:
            return
        try:
            import urllib.request
            with urllib.request.urlopen(
                    f"http://127.0.0.1:8010/api/captures/{name}", timeout=30) as resp:
                data = resp.read()
            with open(path, "wb") as f:
                f.write(data)
            messagebox.showinfo("获取报文",
                                f"已抓 {secs} 秒，保存到\n{path}")
        except Exception as e:
            messagebox.showerror("获取报文", f"下载失败：{e}")

    def export_config(self, did):
        dev = self.devices.get(did)
        if not dev:
            return
        r = api(f"/api/devices/{did}/config", timeout=30) or {}
        text = r.get("text") or ""
        if not text.strip():
            messagebox.showinfo("导出配置", "这台设备还没有配置。")
            return
        path = filedialog.asksaveasfilename(
            title=f"导出 {dev['name']} 的配置", defaultextension=".txt",
            initialfile=f"{dev['name']}.cfg",
            filetypes=[("配置文件", "*.cfg"), ("文本文件", "*.txt")])
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            messagebox.showinfo("导出配置", f"已导出到\n{path}")
        except OSError as e:
            messagebox.showerror("导出配置", f"保存失败：{e}")

    def import_config(self, did):
        dev = self.devices.get(did)
        if not dev:
            return
        if dev.get("type") == "ap":
            messagebox.showinfo(
                "导入配置",
                "AP 是软件设备，没有可导入的配置文件。\n"
                "它的 SSID / 业务 VLAN 由 AC 的 VAP 模板决定。")
            return
        path = filedialog.askopenfilename(
            title=f"导入 {dev['name']} 的配置",
            filetypes=[("配置文件", "*.cfg *.txt"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError as e:
            messagebox.showerror("导入配置", f"读取失败：{e}")
            return
        if not messagebox.askyesno(
                "导入配置",
                f"把这份配置写入 {dev['name']}？\n"
                "路由器会重启设备加载配置，交换机/AC 立即生效。"):
            return
        r = api(f"/api/devices/{did}/config", "POST", {"text": text}, timeout=600)
        if r:
            messagebox.showinfo("导入配置",
                                f"已导入到 {dev['name']}"
                                + ("，已重启加载。" if r.get("restarted") else "。"))
        else:
            messagebox.showerror("导入配置", "后端拒绝了这次写入。")
        self.refresh()

    def open_licenses(self):
        top = tk.Toplevel(self)
        top.title("许可证与第三方声明")
        top.transient(self)
        top.geometry("920x600")
        top.minsize(760, 480)
        top.grab_set()
        body = ttk.Frame(top, padding=12)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="第三方许可证与 pyte 源码",
                  font=("Microsoft YaHei", 11, "bold")).pack(anchor="w")
        ttk.Label(body, text="可在此查看，或导出完整许可证与源码，用于留档或在修改 pyte 后重新构建。",
                  foreground=TEXT_SUB).pack(anchor="w", pady=(2, 8))
        bar = ttk.Frame(body)
        bar.pack(side="bottom", fill="x", pady=(10, 0))
        split = ttk.Panedwindow(body, orient="horizontal")
        split.pack(fill="both", expand=True)
        left = ttk.Frame(split)
        right = ttk.Frame(split)
        split.add(left, weight=1)
        split.add(right, weight=3)
        lb = tk.Listbox(left, width=42, height=22, exportselection=False,
                        font=("Consolas", 9))
        sb = ttk.Scrollbar(left, orient="vertical", command=lb.yview)
        lb.config(yscrollcommand=sb.set)
        lb.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        txt = tk.Text(right, wrap="word", font=("Consolas", 9), padx=8, pady=8)
        tsb = ttk.Scrollbar(right, orient="vertical", command=txt.yview)
        txt.config(yscrollcommand=tsb.set, state="disabled")
        txt.pack(side="left", fill="both", expand=True)
        tsb.pack(side="right", fill="y")
        files = []
        try:
            files = license_docs.bundle_files()
            if not files:
                raise FileNotFoundError("许可证包为空")
        except Exception as exc:
            messagebox.showerror("许可证", f"无法读取许可证包：{exc}", parent=top)
        for rel in files:
            lb.insert("end", rel)

        def show(_evt=None):
            sel = lb.curselection()
            if not sel:
                return
            rel = files[int(sel[0])]
            try:
                content = license_docs.read_bundle_file(rel)
            except Exception as exc:
                content = f"读取失败：{exc}"
            txt.config(state="normal")
            txt.delete("1.0", "end")
            txt.insert("1.0", content)
            txt.config(state="disabled")
            txt.yview_moveto(0)

        lb.bind("<<ListboxSelect>>", show)
        if files:
            lb.selection_set(0)
            show()

        def export_all():
            chosen = filedialog.askdirectory(parent=top, title="选择许可证导出目录")
            if not chosen:
                return
            target = Path(chosen) / "eNSP-Clone-Licenses"
            try:
                exported = license_docs.export_bundle(target)
            except Exception as exc:
                messagebox.showerror("导出失败", f"无法导出许可证文件：{exc}", parent=top)
                return
            messagebox.showinfo("导出完成",
                                f"已导出 {len(exported)} 个文件到：\n{target}",
                                parent=top)

        ttk.Button(bar, text="导出全部（含 pyte 源码）...",
                   command=export_all).pack(side="left")
        ttk.Button(bar, text="关闭", command=top.destroy).pack(side="right")
        top.wait_window()

    def show_help(self):
        top = tk.Toplevel(self)
        top.title("使用说明 / 快捷键")
        top.transient(self)
        top.geometry("620x520")
        txt = tk.Text(top, wrap="word", font=("Microsoft YaHei", 10), padx=10, pady=10)
        txt.pack(fill="both", expand=True)
        txt.insert("1.0", HELP_TEXT)
        txt.config(state="disabled")
        ttk.Button(top, text="知道了", command=top.destroy).pack(pady=(0, 10))

    def copy_config_to(self):
        """把当前设备的启动配置复制到另一台同类型设备。"""
        src = self.devices.get(self.sel)
        if not src:
            return
        targets = [d for d in self.devices.values()
                   if d["type"] == src["type"] and d["id"] != src["id"]]
        if not targets:
            messagebox.showinfo("复制配置", "没有同类型的其他设备。")
            return
        top = tk.Toplevel(self)
        top.title(f"把 {src['name']} 的配置复制到…")
        top.transient(self)
        top.grab_set()
        lb = tk.Listbox(top, height=min(12, len(targets)), width=36)
        for d in targets:
            lb.insert("end", d["name"])
        lb.pack(padx=10, pady=8)
        picked = {"v": None}

        def ok():
            s = lb.curselection()
            if not s:
                return
            picked["v"] = targets[int(s[0])]
            top.destroy()

        bar = ttk.Frame(top)
        bar.pack(pady=(0, 10))
        ttk.Button(bar, text="复制", command=ok).pack(side="left", padx=4)
        ttk.Button(bar, text="取消", command=top.destroy).pack(side="left", padx=4)
        top.wait_window()
        if picked["v"] is None:
            return
        cfg = api(f"/api/devices/{src['id']}/config", timeout=30) or {}
        r = api(f"/api/devices/{picked['v']['id']}/config", "POST",
                {"text": cfg.get("text", "")}, timeout=600)
        if r:
            messagebox.showinfo("复制配置",
                                f"已复制到 {picked['v']['name']}"
                                + ("，已重启加载。" if r.get("restarted") else "，下次启动生效。"))
            self.refresh()
        else:
            messagebox.showerror("复制配置", "后端拒绝了这次写入。")

    def device_props(self):
        """设备属性：改名、看型号/接口，PC 还能改地址。"""
        dev = self.devices.get(self.sel)
        if not dev:
            return
        top = tk.Toplevel(self)
        top.title(f"{dev['name']} 属性")
        top.transient(self)
        top.resizable(False, False)
        top.grab_set()
        frm = ttk.Frame(top, padding=12)
        frm.pack(fill="both", expand=True)

        ttk.Label(frm, text="名称").grid(row=0, column=0, sticky="w", pady=3)
        name_var = tk.StringVar(value=dev["name"])
        ttk.Entry(frm, textvariable=name_var, width=28).grid(row=0, column=1, sticky="w")

        ttk.Label(frm, text="型号").grid(row=1, column=0, sticky="w", pady=3)
        base = {"router": "NE40E（10 个 GE 口）",
                "switch": "ENSP-LSW（GE1/0/1–10 + MEth0/0/0）",
                "cloud": "云（24 个口，二层互通；不接真实网卡）",
                "pc": "PC（1 个 GE 口）"}.get(dev["type"], dev["type"])
        model = (f"{dev['model']}（{base}）" if dev.get("model")
                 and dev["model"] not in base else base)
        ttk.Label(frm, text=model).grid(row=1, column=1, sticky="w")

        ttk.Label(frm, text="状态").grid(row=2, column=0, sticky="w", pady=3)
        ttk.Label(frm, text="运行中" if dev.get("status") == "running" else "已停止").grid(
            row=2, column=1, sticky="w")

        used = self.used_ports(dev["id"])
        port_text = "  ".join(
            (f"{self.port_label(dev['id'], p)}->{used[p]}" if p in used
             else self.port_label(dev["id"], p))
            for p in range(min(self.port_count(dev["id"]), 5)))
        ttk.Label(frm, text="接口").grid(row=3, column=0, sticky="w", pady=3)
        ttk.Label(frm, text=port_text + (" ..." if self.port_count(dev["id"]) > 5 else "")).grid(
            row=3, column=1, sticky="w")

        pc_vars = {}
        row = 4
        if dev["type"] in ("pc", "sta"):
            pc = dev.get("pc") or {}
            for key, label in (("ip", "IP 地址"), ("mask", "子网掩码"),
                               ("gateway", "网关"), ("dns1", "DNS1")):
                ttk.Label(frm, text=label).grid(row=row, column=0, sticky="w", pady=2)
                v = tk.StringVar(value=pc.get(key, ""))
                ttk.Entry(frm, textvariable=v, width=28).grid(row=row, column=1, sticky="w")
                pc_vars[key] = v
                row += 1

        btns = ttk.Frame(frm)
        btns.grid(row=row, column=0, columnspan=2, pady=(10, 0), sticky="e")

        def save():
            newname = name_var.get().strip()
            if newname and newname != dev["name"]:
                r = api(f"/api/devices/{dev['id']}", "PATCH", {"name": newname})
                if not r:
                    messagebox.showerror("改名失败", "名称可能已被占用。", parent=top)
                    return
            if pc_vars:
                cfg = {k: v.get().strip() for k, v in pc_vars.items()}
                if cfg.get("ip"):
                    cfg.setdefault("dns2", "")
                    r = api(f"/api/devices/{dev['id']}/pc-config", "POST", cfg)
                    if not r:
                        messagebox.showerror("设置失败", "IP / 掩码格式不对。", parent=top)
                        return
            top.destroy()
            self.refresh()

        ttk.Button(btns, text="确定", command=save).pack(side="left", padx=4)
        ttk.Button(btns, text="取消", command=top.destroy).pack(side="left", padx=4)
        if dev["type"] == "router":
            ttk.Button(btns, text="启动配置...",
                       command=lambda: (top.destroy(), self.edit_config(dev))).pack(
                side="left", padx=4)
        top.wait_window()

    def edit_config(self, dev):
        """直接改设备的启动配置（1.cfg）；保存后运行中的路由器会自动重启加载。"""
        r = api(f"/api/devices/{dev['id']}/config", timeout=30)
        if r is None:
            messagebox.showerror("读取失败", "后端没返回配置。")
            return
        top = tk.Toplevel(self)
        top.title(f"{dev['name']} 启动配置")
        top.transient(self)
        txt = tk.Text(top, width=90, height=26, wrap="none", undo=True)
        txt.pack(fill="both", expand=True, padx=8, pady=8)
        txt.insert("1.0", r.get("text") or "")
        bar = ttk.Frame(top)
        bar.pack(fill="x", pady=(0, 8))

        def save():
            body = txt.get("1.0", "end-1c")
            res = api(f"/api/devices/{dev['id']}/config", "POST", {"text": body}, timeout=600)
            if not res:
                messagebox.showerror("保存失败", "后端拒绝了这个配置。", parent=top)
                return
            top.destroy()
            self.refresh()
            messagebox.showinfo("配置已保存", "运行中的路由器已重启加载新配置。"
                                if res.get("restarted") else "下次启动生效。")

        ttk.Button(bar, text="保存", command=save).pack(side="right", padx=8)
        ttk.Button(bar, text="取消", command=top.destroy).pack(side="right")

    def delete_link(self):
        if not self.sel_link:
            return
        l = next((x for x in self.links if x["id"] == self.sel_link), None)
        if not l:
            return
        text = (f"{self.name_of(l['a'])} {self.port_label(l['a'], l['a_port'])} ←→ "
                f"{self.name_of(l['b'])} {self.port_label(l['b'], l['b_port'])}")
        if not messagebox.askyesno("删除连线", f"删除 {text}？"):
            return
        if getattr(self, "offline", False):
            self.local["links"] = [x for x in self.local["links"]
                                   if x["id"] != self.sel_link]
            r = {"ok": True}
        else:
            r = api(f"/api/links/{self.sel_link}", "DELETE")
        self.sel_link = None
        self.refresh()
        self.lbl_mode.config(text="状态: 连线已删除")
        need = (r or {}).get("restart_needed") or []
        if need:
            messagebox.showinfo("提示", f"{'、'.join(need)} 需要重启才能让端口跟着变，配置不会丢。")

    def show_ports(self):
        """接口面板：每个口的真实链路状态 + 对端设备（和 eNSP 的设备面板同理）。"""
        if getattr(self, "offline", False):
            self.ensure_backend_async(self.show_ports, "查看接口")
            return
        dev = self.devices.get(self.sel)
        if not dev:
            return
        info = api(f"/api/devices/{dev['id']}/ports", timeout=15)
        if not info:
            messagebox.showerror("接口", "后端没有返回接口状态。")
            return
        top = tk.Toplevel(self)
        top.title(f"{dev['name']} 接口")
        top.transient(self)
        top.geometry("420x420")
        cols = ("iface", "state", "peer")
        tv = ttk.Treeview(top, columns=cols, show="headings", height=18)
        for key, text, width in (("iface", "接口", 150), ("state", "状态", 110), ("peer", "对端", 130)):
            tv.heading(key, text=text)
            tv.column(key, width=width, anchor="w")
        tv.tag_configure("up", foreground="#1f7a33")
        tv.tag_configure("down", foreground="#999999")
        tv.tag_configure("mgmt", foreground="#2f6fb3")
        for p in info["ports"]:
            if p.get("state") == "mgmt":
                state, tag = "管理口", "mgmt"
            else:
                state = "up" if p["up"] else "down"
                tag = "up" if p["up"] else "down"
            tv.insert("", "end",
                      values=(p["iface"], state, p.get("peer") or "-"),
                      tags=(tag,))
        tv.pack(fill="both", expand=True, padx=8, pady=(8, 4))

        def refresh_ports():
            r = api(f"/api/devices/{dev['id']}/ports", timeout=15)
            if not r:
                return
            for item in tv.get_children():
                tv.delete(item)
            for p in r["ports"]:
                tv.insert("", "end",
                          values=(p["iface"], "up" if p["up"] else "down",
                                  p.get("peer") or "-"),
                          tags=("up" if p["up"] else "down",))

        bar = ttk.Frame(top)
        bar.pack(fill="x", pady=(0, 8))
        ttk.Button(bar, text="刷新", command=refresh_ports).pack(side="right", padx=8)
        ttk.Button(bar, text="抓包...", command=lambda: (top.destroy(), self.capture_port_dialog(dev))).pack(side="right")

    def capture_port_dialog(self, dev):
        """选一个端口开始/停止抓包。"""
        info = api(f"/api/devices/{dev['id']}/ports", timeout=15) or {"ports": []}
        ports = [p for p in info["ports"] if p.get("peer")]
        if not ports:
            messagebox.showinfo("抓包", f"{dev['name']} 没有已连线的端口。")
            return
        top = tk.Toplevel(self)
        top.title(f"{dev['name']} 抓包")
        top.transient(self)
        top.grab_set()
        ttk.Label(top, text="选择端口：").pack(anchor="w", padx=10, pady=(10, 2))
        lb = tk.Listbox(top, height=min(12, len(ports)), width=36, font=("Consolas", 9))
        for p in ports:
            lb.insert("end", f"{p['iface']}  -> {p['peer']}")
        lb.pack(padx=10, pady=4)
        r = {"v": None}

        def ok():
            s = lb.curselection()
            if not s:
                return
            r["v"] = ports[int(s[0])]["port"]
            top.destroy()

        bar = ttk.Frame(top)
        bar.pack(pady=(0, 10))
        ttk.Button(bar, text="开始抓包", command=ok).pack(side="left", padx=4)
        ttk.Button(bar, text="取消", command=top.destroy).pack(side="left", padx=4)
        lb.bind("<Double-1>", lambda e: ok())
        top.wait_window()
        if r["v"] is None:
            return
        res = api(f"/api/devices/{dev['id']}/capture", "POST", {"port": r["v"], "start": True})
        if res:
            self.lbl_mode.config(text=f"状态: 正在抓包 {dev['name']} 端口 {r['v']}（点「抓包」按钮停止）")
            self.capturing = dev["id"]
        else:
            messagebox.showerror("抓包", "开始抓包失败。")

if __name__ == "__main__":
    try:
        _handled = license_docs.handle_cli(sys.argv[1:])
    except Exception:
        raise SystemExit(2)
    if _handled:
        raise SystemExit(0)
    App().mainloop()
