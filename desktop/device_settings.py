"""设备「设置」窗口（对齐 eNSP Pro 的配置/命令行/浏览器/WLAN）。

PC/STA 的配置页按 Pro 的字段来，写进容器的 1.cfg 后由镜像里的
apply_settings.py 真正生效（DNS/DHCP/FTP/HTTP/组播都用镜像自带的脚本）。
"""
from __future__ import annotations

import json
import queue
import threading
import time
import tkinter as tk
import urllib.request
from tkinter import font as tkfont
from tkinter import messagebox, ttk

import terminal_style

BASE = "http://127.0.0.1:8010"
FONT = ("Microsoft YaHei", 9)
FONT_B = ("Microsoft YaHei", 9, "bold")


def api(path, method="GET", data=None, timeout=30):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(BASE + path, data=body, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as f:
            raw = f.read().decode("utf-8", "replace")
            return json.loads(raw) if raw else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 小控件
# ---------------------------------------------------------------------------
class IpBox(ttk.Frame):
    """四段 IP 输入框（和 Pro 一样四个格子）。"""

    def __init__(self, master, width=5):
        super().__init__(master)
        self.vars = []
        self.entries = []
        vcmd = (self.register(self._ok_char), "%P")
        for i in range(4):
            v = tk.StringVar()
            e = tk.Entry(self, textvariable=v, width=width, justify="center",
                         font=FONT, relief="solid", bd=1,
                         highlightthickness=0,
                         validate="key", validatecommand=vcmd)
            e.grid(row=0, column=i * 2, sticky="w")
            e.bind("<KeyPress>", lambda ev, i=i: self._on_key(i, ev))
            e.bind("<KeyRelease>", lambda ev, i=i: self._auto_next(i))
            e.bind("<BackSpace>", lambda ev, i=i: self._on_back(i))
            e.bind("<Left>", lambda ev, i=i: self._hop(i, -1, ev))
            e.bind("<Right>", lambda ev, i=i: self._hop(i, 1, ev))
            e.bind("<<Paste>>", self._on_paste)
            # 点进哪一格就全选，直接打字即覆盖旧值
            e.bind("<FocusIn>", lambda ev, e=e: e.selection_range(0, "end"))
            self.vars.append(v)
            self.entries.append(e)
            if i < 3:
                tk.Label(self, text=".", font=FONT).grid(row=0, column=i * 2 + 1)

    @staticmethod
    def _ok_char(new):
        return new == "" or (new.isdigit() and len(new) <= 3)

    def _on_key(self, i, ev):
        """输入点号就跳到下一格（Pro 里四个格子是连着打的）。"""
        if ev.char in (".", "。", "·") or ev.keysym in ("KP_Decimal",):
            # 已经自动跳过去（当前格是空的）时点号不再跳，否则会跳掉一格
            if self.vars[i].get():
                self._jump(i)
            return "break"
        return None

    def _auto_next(self, i):
        """一格填满三位就自动跳到下一格；两位的（如 10、25）等点号再跳。"""
        if len(self.vars[i].get()) >= 3:
            self._jump(i)

    def _jump(self, i):
        if i >= 3:
            return
        nxt = self.entries[i + 1]
        nxt.focus_set()
        nxt.selection_range(0, "end")

    def _hop(self, i, step, ev):
        j = i + step
        if 0 <= j < 4:
            self.entries[j].focus_set()
            self.entries[j].icursor("end")
            return "break"
        return None

    def _on_back(self, i):
        e = self.entries[i]
        if not e.get() and i > 0:
            prev = self.entries[i - 1]
            prev.focus_set()
            prev.delete(max(0, len(prev.get()) - 1), "end")
            return "break"
        return None

    def _on_paste(self, ev):
        """整个 192.168.1.10 粘进来时自动分到四格。"""
        try:
            text = self.clipboard_get()
        except Exception:
            return None
        parts = [x.strip() for x in str(text).replace("。", ".").split(".")]
        if len(parts) != 4 or not all(x.isdigit() for x in parts):
            return None
        for v, part in zip(self.vars, parts):
            v.set(part[:3])
        return "break"

    def get(self):
        parts = [v.get().strip() for v in self.vars]
        return ".".join(parts) if any(parts) else ""

    def set(self, text):
        parts = (text or "").split(".")
        for i, v in enumerate(self.vars):
            v.set(parts[i] if i < len(parts) else "")


class Switch(ttk.Frame):
    """「启动」开关（用 Checkbutton 表示，文案和 Pro 一致）。"""

    def __init__(self, master, label="启动"):
        super().__init__(master)
        self.var = tk.BooleanVar(value=False)
        ttk.Checkbutton(self, text=label, variable=self.var).pack(side="left")

    def get(self):
        return bool(self.var.get())

    def set(self, value):
        self.var.set(bool(value))


def _field(page, row, label, widget, pady=6):
    ttk.Label(page, text=label, font=FONT).grid(row=row, column=0, sticky="e",
                                                padx=(10, 10), pady=pady)
    widget.grid(row=row, column=1, sticky="w", pady=pady)
    return widget


def _group(page, title, row, colspan=4):
    box = ttk.LabelFrame(page, text=title, padding=10)
    box.grid(row=row, column=0, columnspan=colspan, sticky="ew",
             padx=10, pady=(6, 4))
    box.columnconfigure(1, weight=1)
    return box


# ---------------------------------------------------------------------------
# 主窗口
# ---------------------------------------------------------------------------
class DeviceSettings(tk.Toplevel):
    def __init__(self, app, dev):
        super().__init__(app)
        self.app = app
        self.dev = dev
        self.title(dev["name"])
        self.configure(bg="#ffffff")
        self.geometry("980x680")
        self.transient(app)
        self.after(150, lambda: (self.lift(), self.focus_force()))
        self.cfg = api(f"/api/devices/{dev['id']}/settings", timeout=20) or {}
        self.keys = dict(self.cfg.get("keys") or {})
        self.mac = self.cfg.get("mac") or ""
        self.pages = {}
        self.cur_page = None

        top = ttk.Frame(self)
        top.pack(fill="x", padx=10, pady=(8, 0))
        self.tabs = {}
        names = ["配置", "命令行"]
        if dev.get("type") == "sta":
            names.append("WLAN")
        names.append("浏览器")
        for i, name in enumerate(names):
            b = tk.Label(top, text=name, font=("Microsoft YaHei", 10),
                         padx=14, pady=6, bg="#ffffff", fg="#48606f")
            b.grid(row=0, column=i, sticky="w")
            b.bind("<Button-1>", lambda e, n=name: self._show_tab(n))
            self.tabs[name] = b
        ttk.Separator(self).pack(fill="x", pady=(0, 4))

        self.body = ttk.Frame(self)
        self.body.pack(fill="both", expand=True, padx=10, pady=(0, 6))
        self.body.columnconfigure(1, weight=1)
        self.body.rowconfigure(0, weight=1)

        self.menu_box = tk.Frame(self.body, bg="#f7f9fb", width=170)
        self.menu_box.grid(row=0, column=0, sticky="ns")
        self.menu_box.grid_propagate(False)
        self.page_box = ttk.Frame(self.body)
        self.page_box.grid(row=0, column=1, sticky="nsew")

        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(0, 8))
        self.status = ttk.Label(bar, text="", foreground="#1f8a43")
        self.status.pack(side="left", padx=12)
        ttk.Button(bar, text="应用", command=self.apply).pack(side="right", padx=6)
        ttk.Button(bar, text="刷新", command=self.refresh).pack(side="right", padx=6)

        self._ws = None
        self._ws_q = queue.Queue()
        # 终端屏幕在窗口创建时就准备好：欢迎屏可能在用户还没切到
        # 「命令行」tab 之前就到了，晚建会把那几行丢掉（连接状态也会看起来不对）。
        self._vt_ready = False
        self._vt_cols, self._vt_rows = 100, 30
        try:
            import pyte
            self.screen = pyte.HistoryScreen(self._vt_cols, self._vt_rows,
                                             history=2000)
            self.stream = pyte.Stream(self.screen)
            self._vt_ready = True
        except Exception:
            self._vt_ready = False
        self._build_pages()
        self._show_tab("配置")
        if self._kind() in ("client", "server", "dual", "sta"):
            threading.Thread(target=self._console_loop, daemon=True).start()
            sinks = getattr(self.app, "_console_sinks", None)
            if sinks is None:
                sinks = {}
                try:
                    self.app._console_sinks = sinks
                except Exception:
                    pass
            sinks[id(self)] = self
            self.bind("<Destroy>", self._unregister_sink, add="+")
        self.update_idletasks()
        w, h = 980, 680
        try:
            px = app.winfo_rootx() + max((app.winfo_width() - w) // 2, 0)
            py = app.winfo_rooty() + max((app.winfo_height() - h) // 2, 0)
            px = max(0, min(px, self.winfo_screenwidth() - w - 8))
            py = max(0, min(py, self.winfo_screenheight() - h - 40))
            self.geometry(f"{w}x{h}+{px}+{py}")
        except Exception:
            self.geometry(f"{w}x{h}")

    # ---------- tab ----------
    def _show_tab(self, name):
        for n, b in self.tabs.items():
            b.configure(fg="#1a7fd4" if n == name else "#48606f",
                        font=("Microsoft YaHei", 10, "bold" if n == name else "normal"))
        for w in self.body.winfo_children():
            pass
        self.menu_box.grid() if name == "配置" else self.menu_box.grid_remove()
        self.page_box.grid()
        for w in self.page_box.winfo_children():
            # 命令行页藏着不销毁：切到「配置」再切回来，终端上的历史必须还在
            if w is getattr(self, "_console_box", None):
                w.pack_forget()
            else:
                w.destroy()
        for target in (self, self.app):
            try:
                target.unbind_all("<Key>")
            except Exception:
                pass
            try:
                target.unbind("<Key>")
            except Exception:
                pass
        if name == "配置":
            self._show_page(self.cur_page or self.first_page)
        elif name == "命令行":
            # 整个窗口接管按键：不管焦点落在哪个控件，都能往设备里敲
            self.bind("<Key>", self._console_key)
            self._build_console(self.page_box)
        elif name == "WLAN":
            self._build_wlan(self.page_box)
        else:
            self._build_browser(self.page_box)

    # ---------- 配置页 ----------
    def _kind(self):
        key = self.app.icon_key(self.dev)
        if self.dev.get("type") == "sta" or key == "sta":
            return "sta"
        return {"pc_server": "server", "pc_dual": "dual"}.get(key, "client")

    def _build_pages(self):
        kind = self._kind()
        pages = ["基础配置", "IPv4地址配置", "IPv6地址配置"]
        if kind == "client":
            pages += ["IPv4组播接收", "IPv6组播接收"]
        elif kind in ("server", "dual"):
            pages += ["DNS", "DHCP", "DHCPv6", "FTP", "HTTP",
                      "IPv4组播源", "IPv6组播源"]
        self.first_page = pages[0]
        for i, name in enumerate(pages):
            b = tk.Label(self.menu_box, text=name, anchor="w", padx=16, pady=8,
                         bg="#f7f9fb", fg="#40505c", font=FONT)
            b.pack(fill="x")
            b.bind("<Button-1>", lambda e, n=name: self._show_page(n))
            self.pages[name] = b
        self._page_names = pages

    def _show_page(self, name):
        self.cur_page = name
        for n, b in self.pages.items():
            b.configure(fg="#1a7fd4" if n == name else "#40505c",
                        bg="#eef5fc" if n == name else "#f7f9fb",
                        font=(FONT[0], 9, "bold" if n == name else "normal"))
        for w in self.page_box.winfo_children():
            if w is getattr(self, "_console_box", None):
                w.pack_forget()      # 终端留着，切回「命令行」还要用
            else:
                w.destroy()
        page = ttk.Frame(self.page_box)
        page.pack(fill="both", expand=True)
        build = getattr(self, "_page_" + {
            "基础配置": "base", "IPv4地址配置": "ipv4", "IPv6地址配置": "ipv6",
            "IPv4组播接收": "mcast_rx4", "IPv6组播接收": "mcast_rx6",
            "DNS": "dns", "DHCP": "dhcp", "DHCPv6": "dhcp6",
            "FTP": "ftp", "HTTP": "http",
            "IPv4组播源": "mcast_src4", "IPv6组播源": "mcast_src6",
        }[name], None)
        if build:
            build(page)

    # ---------- 各页 ----------
    def _page_base(self, page):
        box = _group(page, "配置", 0)
        ttk.Label(box, text="MAC地址", font=FONT).grid(row=0, column=0, sticky="e",
                                                      padx=(10, 10), pady=6)
        e = ttk.Entry(box, width=34, font=FONT)
        e.insert(0, self.mac or "（未启动时没有 MAC）")
        e.configure(state="readonly")
        e.grid(row=0, column=1, sticky="w", pady=6)
        if self._kind() == "dual":
            ttk.Label(box, text="Bond模式", font=FONT).grid(
                row=1, column=0, sticky="e", padx=(10, 10), pady=6)
            self.bond = ttk.Combobox(box, values=["", "mode-1", "mode-4"],
                                     width=12, font=FONT)
            self.bond.set(self.keys.get("bond.mode", ""))
            self.bond.grid(row=1, column=1, sticky="w")

    def _mode_row(self, page, key, row=0):
        f = ttk.Frame(page)
        f.grid(row=row, column=0, columnspan=2, sticky="w", padx=12, pady=(10, 0))
        ttk.Label(f, text="模式", font=FONT).pack(side="left", padx=(0, 8))
        var = tk.StringVar(value=self.keys.get(key) or "static")
        for label, val in (("静态", "static"), ("DHCP", "dhcp")):
            ttk.Radiobutton(f, text=label, value=val, variable=var).pack(
                side="left", padx=4)
        self.keys[key] = var.get()
        var.trace_add("write", lambda *_: self.keys.__setitem__(key, var.get()))
        return row + 1

    def _page_ipv4(self, page):
        row = self._mode_row(page, "ipv4.type")
        box = _group(page, "配置", row)
        self.ip4 = IpBox(box)
        _field(box, 0, "IP", self.ip4)
        self.mask4 = IpBox(box)
        _field(box, 1, "子网掩码", self.mask4)
        self.gw4 = IpBox(box)
        _field(box, 2, "网关", self.gw4)
        self.dns1 = IpBox(box)
        _field(box, 3, "DNS1", self.dns1)
        self.dns2 = IpBox(box)
        _field(box, 4, "DNS2", self.dns2)
        self.ip4.set(self.keys.get("ipv4.config.ip", ""))
        self.mask4.set(self.keys.get("ipv4.config.ipmask", ""))
        self.gw4.set(self.keys.get("ipv4.config.gateway", ""))
        self.dns1.set(self.keys.get("ipv4.config.dns1", ""))
        self.dns2.set(self.keys.get("ipv4.config.dns2", ""))

    def _page_ipv6(self, page):
        row = self._mode_row(page, "ipv6.type")
        box = _group(page, "配置", row)
        self.ip6 = ttk.Entry(box, width=40, font=FONT)
        _field(box, 0, "IPv6地址", self.ip6)
        self.pfx6 = ttk.Entry(box, width=12, font=FONT)
        _field(box, 1, "前缀长度", self.pfx6)
        self.gw6 = ttk.Entry(box, width=40, font=FONT)
        _field(box, 2, "IPv6网关", self.gw6)
        self.dns6 = ttk.Entry(box, width=40, font=FONT)
        _field(box, 3, "DNS", self.dns6)
        self.ip6.insert(0, self.keys.get("ipv6.config.addr", ""))
        self.pfx6.insert(0, self.keys.get("ipv6.config.prefixlen", ""))
        self.gw6.insert(0, self.keys.get("ipv6.config.gateway", ""))
        self.dns6.insert(0, self.keys.get("ipv6.config.dns", ""))

    def _page_dns(self, page):
        box = _group(page, "服务", 0)
        self.dns_port = ttk.Entry(box, width=10, font=FONT)
        _field(box, 0, "端口", self.dns_port)
        self.dns_port.insert(0, self.keys.get("dns.server.port", "53"))
        self.dns_on = Switch(box)
        _field(box, 1, "", self.dns_on)
        self.dns_on.set(self.keys.get("dns.server.start", "false") == "true")
        box2 = _group(page, "主机配置", 1)
        cols = ("host", "ip")
        tv = ttk.Treeview(box2, columns=cols, show="headings", height=5)
        tv.heading("host", text="主机域名")
        tv.heading("ip", text="IP地址")
        tv.column("host", width=220)
        tv.column("ip", width=160)
        tv.grid(row=0, column=0, columnspan=3, sticky="ew", pady=4)
        self.dns_hosts = tv
        for h, i in zip((self.keys.get("dns.config.hosts.hostname") or "").split(","),
                        (self.keys.get("dns.config.hosts.ip") or "").split(",")):
            if h.strip() or i.strip():
                tv.insert("", "end", values=(h.strip(), i.strip()))
        ttk.Button(box2, text="添加",
                   command=self._dns_add).grid(row=1, column=0, sticky="w", pady=4)
        ttk.Button(box2, text="删除选中",
                   command=lambda: [tv.delete(i) for i in tv.selection()]).grid(
            row=1, column=1, sticky="w", pady=4)

    def _dns_add(self):
        top = tk.Toplevel(self)
        top.title("添加主机")
        top.transient(self)
        ttk.Label(top, text="主机域名").grid(row=0, column=0, padx=8, pady=6)
        h = ttk.Entry(top, width=24)
        h.grid(row=0, column=1, padx=8, pady=6)
        ttk.Label(top, text="IP地址").grid(row=1, column=0, padx=8, pady=6)
        i = ttk.Entry(top, width=24)
        i.grid(row=1, column=1, padx=8, pady=6)

        def ok():
            if h.get().strip() or i.get().strip():
                self.dns_hosts.insert("", "end", values=(h.get().strip(), i.get().strip()))
            top.destroy()
        ttk.Button(top, text="确定", command=ok).grid(row=2, column=1, sticky="e",
                                                     padx=8, pady=8)

    def _dhcp_common(self, page, v6=False):
        box = _group(page, "服务", 0)
        ttk.Label(box, text="网口", font=FONT).grid(row=0, column=0, sticky="e",
                                                   padx=(10, 10), pady=6)
        e = ttk.Entry(box, width=26, font=FONT)
        e.insert(0, "GE1/0/0")
        e.configure(state="readonly")
        e.grid(row=0, column=1, sticky="w")
        sw = Switch(box)
        _field(box, 1, "", sw)
        cfg = _group(page, "配置", 1)
        start = ttk.Entry(cfg, width=26, font=FONT)
        _field(cfg, 0, "起始IP地址", start)
        pfx = ttk.Entry(cfg, width=26, font=FONT)
        _field(cfg, 1, "前缀长度" if v6 else "子网掩码", pfx)
        num = ttk.Entry(cfg, width=12, font=FONT)
        _field(cfg, 2, "IP最大数量", num)
        gw = ttk.Entry(cfg, width=26, font=FONT)
        _field(cfg, 3, "网关", gw)
        dns = ttk.Entry(cfg, width=26, font=FONT)
        _field(cfg, 4, "DNS服务器", dns)
        return start, pfx, num, gw, dns, sw

    def _page_dhcp(self, page):
        s, m, n, g, d, sw = self._dhcp_common(page, v6=False)
        s.insert(0, self.keys.get("dhcp.config.startip", ""))
        m.insert(0, self.keys.get("dhcp.config.ipmask", ""))
        n.insert(0, self.keys.get("dhcp.config.ipnumber", "65535"))
        g.insert(0, self.keys.get("dhcp.config.gateway", ""))
        d.insert(0, self.keys.get("dhcp.config.dns", ""))
        sw.set(self.keys.get("dhcp.server.start", "false") == "true")
        self.dhcp = (s, m, n, g, d, sw)

    def _page_dhcp6(self, page):
        s, p, n, g, d, sw = self._dhcp_common(page, v6=True)
        s.insert(0, self.keys.get("dhcpv6.config.startip", ""))
        p.insert(0, self.keys.get("dhcpv6.config.prefixlen", ""))
        n.insert(0, self.keys.get("dhcpv6.config.ipnumber", "65535"))
        g.insert(0, self.keys.get("dhcpv6.config.gateway", ""))
        d.insert(0, self.keys.get("dhcpv6.config.dns", ""))
        sw.set(self.keys.get("dhcpv6.server.start", "false") == "true")
        self.dhcp6 = (s, p, n, g, d, sw)

    def _page_ftp(self, page):
        box = _group(page, "服务", 0)
        self.ftp_port = ttk.Entry(box, width=10, font=FONT)
        _field(box, 0, "端口", self.ftp_port)
        self.ftp_port.insert(0, self.keys.get("ftp.server.port", "21"))
        self.ftp_on = Switch(box)
        _field(box, 1, "", self.ftp_on)
        self.ftp_on.set(self.keys.get("ftp.server.start", "false") == "true")
        ttk.Label(page, text="提示：本应用支持IPv4及IPv6协议。",
                  foreground="#d9534f", font=FONT).grid(row=1, column=0,
                                                        sticky="w", padx=12, pady=10)

    def _page_http(self, page):
        box = _group(page, "服务", 0)
        self.http_port = ttk.Entry(box, width=10, font=FONT)
        _field(box, 0, "端口", self.http_port)
        self.http_port.insert(0, self.keys.get("http.server.port", "80"))
        self.http_on = Switch(box)
        _field(box, 1, "", self.http_on)
        self.http_on.set(self.keys.get("http.server.start", "false") == "true")
        ttk.Label(page, text="提示：本应用支持IPv4及IPv6协议。",
                  foreground="#d9534f", font=FONT).grid(row=1, column=0,
                                                        sticky="w", padx=12, pady=10)

    def _mcast_rx(self, page, v6=False):
        suffix = "6" if v6 else ""
        box = _group(page, "配置", 0)
        grp = ttk.Entry(box, width=26, font=FONT)
        _field(box, 0, "组播组", grp)
        itv = ttk.Entry(box, width=10, font=FONT)
        _field(box, 1, "间隔(s)", itv)
        sw = Switch(box)
        _field(box, 2, "", sw)
        k = "multicastrcvv6.config" if v6 else "multicastrcv.config"
        grp.insert(0, self.keys.get(f"{k}.group", ""))
        itv.insert(0, self.keys.get(f"{k}.interval", ""))
        sw.set(self.keys.get(f"{k}.enable", "false") == "true")
        ttk.Label(page, text="组播接收：应用后按上面参数启动/停止接收。",
                  foreground="#6b7a89", font=FONT).grid(row=1, column=0,
                                                        sticky="w", padx=12, pady=10)
        if v6:
            self.mrx6 = (grp, itv, sw)
        else:
            self.mrx4 = (grp, itv, sw)

    def _mcast_src(self, page, v6=False):
        suffix = "6" if v6 else ""
        box = _group(page, "配置", 0)
        grp = ttk.Entry(box, width=26, font=FONT)
        _field(box, 0, "组播组", grp)
        bind = ttk.Entry(box, width=26, font=FONT)
        _field(box, 1, "绑定的IP地址", bind)
        bw = ttk.Entry(box, width=26, font=FONT)
        _field(box, 2, "带宽(K/M/G)", bw)
        itv = ttk.Entry(box, width=26, font=FONT)
        _field(box, 3, "间隔(s)", itv)
        ttime = ttk.Entry(box, width=26, font=FONT)
        _field(box, 4, "传输时间(s)", ttime)
        ttl = ttk.Entry(box, width=26, font=FONT)
        _field(box, 5, "TTL", ttl)
        k = "multicastsrcv6.config" if v6 else "multicastsrc.config"
        grp.insert(0, self.keys.get(f"{k}.group", ""))
        bind.insert(0, self.keys.get(f"{k}.bondip", ""))
        bw.insert(0, self.keys.get(f"{k}.bandwidth", ""))
        itv.insert(0, self.keys.get(f"{k}.interval", ""))
        ttime.insert(0, self.keys.get(f"{k}.txtime", ""))
        ttl.insert(0, self.keys.get(f"{k}.ttl", ""))
        ttk.Label(page, text="组播源：应用后按上面参数发送。",
                  foreground="#6b7a89", font=FONT).grid(row=1, column=0,
                                                        sticky="w", padx=12, pady=10)
        if v6:
            self.msrc6 = (grp, bind, bw, itv, ttime, ttl)
        else:
            self.msrc4 = (grp, bind, bw, itv, ttime, ttl)

    def _page_mcast_src4(self, page):
        self._mcast_src(page, False)

    def _page_mcast_src6(self, page):
        self._mcast_src(page, True)

    def _page_mcast_rx4(self, page):
        self._mcast_rx(page, False)

    def _page_mcast_rx6(self, page):
        self._mcast_rx(page, True)

    # ---------- 命令行 / 浏览器 / WLAN ----------
    def _build_console(self, parent):
        """命令行 tab：直接接设备的控制台（和独立窗口同一个 websocket 协议）。
        只建一次：切标签时把同一个终端挪回来，不重建，历史和滚动位置都不丢。"""
        box = getattr(self, "_console_box", None)
        if box is not None:
            box.pack(fill="both", expand=True)
            try:
                self.console.focus_set()
            except Exception:
                pass
            try:
                self.app.bind_all("<Key>", self._console_key)
            except Exception:
                pass
            self._update_conn_label()
            return
        box = ttk.Frame(parent)
        box.pack(fill="both", expand=True)
        bar = ttk.Frame(box)
        bar.pack(fill="x", side="bottom", pady=(4, 0))
        self._conn_lbl = ttk.Label(bar, text="连接中…", foreground="#c0833a",
                                   font=FONT)
        self._conn_lbl.pack(side="left", padx=(0, 10))
        ttk.Label(bar, text="直接在这里敲命令；输入会送到设备控制台。",
                  foreground="#6b7a89", font=FONT).pack(side="left")
        ttk.Button(bar, text="打开独立命令行窗口",
                   command=lambda: self.app.open_console(self.dev["id"])).pack(
            side="right")
        self.syn_on = tk.BooleanVar(self, value=True)
        ttk.Checkbutton(bar, text="语法高亮", variable=self.syn_on,
                        command=self._render_screen).pack(side="right", padx=8)
        st = getattr(self.app, "settings", {}) or {}
        fam = st.get("cli_font_family", terminal_style.FONT_FAMILY)
        size = int(st.get("cli_font_size", terminal_style.FONT_SIZE) or 10)
        style = str(st.get("cli_font_style", "Normal")).lower()
        self._cli_font = tkfont.Font(
            family=fam, size=size,
            weight="bold" if "bold" in style else "normal",
            slant="italic" if "italic" in style else "roman")
        self._char_w = max(1, self._cli_font.measure("W"))
        self._line_h = max(1, self._cli_font.metrics("linespace"))
        self._cli_bg = st.get("cli_bg", terminal_style.BG)
        self._cli_fg = st.get("cli_fg", terminal_style.FG)
        wrap = tk.Frame(box, bg=self._cli_bg)
        wrap.pack(fill="both", expand=True)
        txt = tk.Text(wrap, relief="flat", wrap="char", undo=False,
                      padx=8, pady=6)
        terminal_style.configure(txt, font=self._cli_font,
                                 bg=self._cli_bg, fg=self._cli_fg)
        txt.pack(side="left", fill="both", expand=True)
        sb = tk.Scrollbar(
            wrap, orient="vertical", command=txt.yview, width=12,
            bg="#1e1e1e", troughcolor="#0a0a0a", activebackground="#3a3a3a",
            bd=0, highlightthickness=0, relief="flat")
        sb.pack(side="right", fill="y")
        txt.configure(yscrollcommand=sb.set)
        txt.focus_set()
        self.console = txt
        txt.bind("<Configure>", self._console_resize)
        if getattr(self, "_vt_ready", False):
            self._render_screen()
        buf = "".join((getattr(self.app, "_console_log", {}) or {}).get(
            self.dev["id"], []) or [])
        screen_empty = not any(ln.strip() for ln in self.screen.display)
        if buf and screen_empty:
            txt.insert("end", buf[-20000:] + "\r\n---- 以下是新的连接 ----\r\n")
            terminal_style.apply(txt, enabled=self.syn_on.get())
        txt.bind("<Key>", self._console_key)
        txt.bind("<<Paste>>", lambda e: "break")   # 粘贴走按键处理，别让 Text 自己塞字
        txt.focus_force()
        self._console_box = box
        try:
            self.app.bind_all("<Key>", self._console_key)
        except Exception:
            pass
        self._update_conn_label()

    def _console_resize(self, _ev=None):
        """文本框大小变了：等 250ms 稳定再改行列。布局过渡时会闪一下
        1x1 或矮 28px 的尺寸，立刻改 resize 会把顶部几行挤进历史，
        切个标签回来就像少了内容。"""
        if getattr(self, "_size_job", None):
            try:
                self.after_cancel(self._size_job)
            except Exception:
                pass
        self._size_job = self.after(250, self._apply_size)

    def _apply_size(self):
        self._size_job = None
        txt = getattr(self, "console", None)
        if txt is None or not getattr(self, "_vt_ready", False):
            return
        try:
            if not txt.winfo_ismapped():
                return
            if txt.winfo_width() < 200 or txt.winfo_height() < 120:
                return
        except Exception:
            return
        try:
            w = max(txt.winfo_width() - 12, 40)
            h = max(txt.winfo_height() - 8, 6)
            cols = max(int(w / max(getattr(self, "_char_w", 7), 1)), 40)
            rows = max(int(h / max(getattr(self, "_line_h", 14), 1)), 6)
        except Exception:
            return
        if (cols, rows) == (self._vt_cols, self._vt_rows):
            return
        self._vt_cols, self._vt_rows = cols, rows
        try:
            # 直接改尺寸，别新建屏幕：新建等于把已经滚上去的输出全扔掉
            self.screen.resize(rows, cols)
        except Exception:
            try:
                import pyte
                self.screen = pyte.HistoryScreen(cols, rows, history=2000)
                self.stream = pyte.Stream(self.screen)
            except Exception:
                return
        self._render_screen()
        ws = getattr(self, "_ws", None)
        if ws is not None:
            try:
                ws.send(json.dumps({"t": "r", "r": rows, "c": cols}))
            except Exception:
                pass

    def _render_screen(self):
        """把 pyte 屏幕刷到 Text 上（整屏重绘，几十行很快）。"""
        txt = getattr(self, "console", None)
        if txt is None:
            return
        lines = [ln.rstrip() for ln in self.screen.display]
        while lines and not lines[-1]:
            lines.pop()
        body = "\n".join(lines)
        txt.delete("1.0", "end")
        if body:
            txt.insert("1.0", body)
        syn = getattr(self, "syn_on", None)
        terminal_style.apply(txt, enabled=True if syn is None else syn.get())
        y = min(self.screen.cursor.y, max(len(lines) - 1, 0))
        x = self.screen.cursor.x
        try:
            txt.mark_set("insert", f"{y + 1}.{x}")
        except Exception:
            pass
        txt.see("insert")

    def _console_key(self, ev):
        """按键原样送给设备，回显由设备返回（和独立控制台一致）。"""
        seq = {
            "Return": "\r", "KP_Enter": "\r", "BackSpace": "\x7f",
            "Tab": "\t", "Up": "\x1b[A", "Down": "\x1b[B",
            "Right": "\x1b[C", "Left": "\x1b[D",
            "Home": "\x1b[H", "End": "\x1b[F", "Delete": "\x1b[3~",
            "Prior": "\x1b[5~", "Next": "\x1b[6~",
        }.get(ev.keysym)
        if seq:
            self._console_send(seq)
            return "break"
        if ev.char and ev.char.isprintable():
            self._console_send(ev.char)
            return "break"
        if ev.keysym in ("Control_L", "Control_R", "Shift_L", "Shift_R",
                         "Alt_L", "Alt_R", "Caps_Lock"):
            return None
        return "break"

    def _console_send(self, text):
        ws = getattr(self, "_ws", None)
        if ws is None:
            if not getattr(self, "_ws_hint", False):
                self._ws_hint = True
                txt = getattr(self, "console", None)
                if txt is not None:
                    txt.insert("end", "\r\n（控制台正在连接，稍等一下再输入）\r\n")
                    txt.see("end")
            return
        try:
            ws.send(json.dumps({"t": "i", "d": text}))
        except Exception:
            pass

    def _dbg(self, msg):
        try:
            import os
            path = os.path.join(os.environ.get("TEMP", "."), "ensp_console_dbg.log")
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
        except Exception:
            pass

    def _console_loop(self):
        try:
            import websocket
            ws = None
            for attempt in range(20):
                try:
                    ws = websocket.create_connection(
                        f"ws://127.0.0.1:8010/ws/console/{self.dev['id']}",
                        timeout=8)
                    break
                except Exception:
                    if attempt == 0:
                        self._ws_q.put("\r\n[控制台正在连接…]\r\n")
                    time.sleep(1.0)
            if ws is None:
                raise RuntimeError("连接超时（设备可能还在启动）")
            self._ws = ws
            self._ws_failed = None
            ws.settimeout(30)
            ws.send(json.dumps({"t": "r",
                                "r": getattr(self, "_vt_rows", 30),
                                "c": getattr(self, "_vt_cols", 100)}))
            while True:
                try:
                    msg = ws.recv()
                except websocket.WebSocketTimeoutException:
                    continue          # 空闲不是断线，接着等
                if not msg:
                    break
                try:
                    obj = json.loads(msg)
                except Exception:
                    continue
                if obj.get("t") == "o":
                    self._ws_q.put(obj.get("d", ""))
        except Exception as e:
            self._ws = None
            self._ws_failed = str(e)
            self._ws_q.put(f"\r\n[控制台连接失败] {e}\r\n")

    def _update_conn_label(self):
        lbl = getattr(self, "_conn_lbl", None)
        if lbl is None:
            return
        ws = getattr(self, "_ws", None)
        try:
            if ws is not None:
                lbl.configure(text="已连接", foreground="#3f8f4f")
            elif getattr(self, "_ws_failed", None):
                lbl.configure(text=f"连接失败：{self._ws_failed}",
                              foreground="#b04a4a")
            else:
                lbl.configure(text="连接中…", foreground="#c0833a")
        except Exception:
            pass

    def _unregister_sink(self, _ev=None):
        try:
            if _ev is not None and _ev.widget is not self:
                return
            getattr(self.app, "_console_sinks", {}).pop(id(self), None)
        except Exception:
            pass

    def _console_pump_once(self):
        txt = getattr(self, "console", None)
        self._update_conn_label()
        chunks = []
        while not self._ws_q.empty():
            chunks.append(self._ws_q.get())
        if not chunks:
            return
        data = "".join(chunks)
        if ">" in data:
            self._saw_prompt = True
        if getattr(self, "_vt_ready", False):
            try:
                self.stream.feed(data)
            except Exception:
                if txt is not None:
                    txt.insert("end", data)
                    terminal_style.apply(
                        txt, enabled=getattr(self, "syn_on", None) is None
                        or self.syn_on.get())
                    txt.see("end")
                return
        if txt is None:
            return          # tab 还没打开，内容留在 screen 里，打开时再画
        if getattr(self, "_vt_ready", False):
            self._render_screen()
        else:
            txt.insert("end", data)
            terminal_style.apply(
                txt, enabled=getattr(self, "syn_on", None) is None
                or self.syn_on.get())
            txt.see("end")

    def _build_browser(self, parent):
        box = ttk.Frame(parent)
        box.pack(fill="both", expand=True, padx=10, pady=10)
        row = ttk.Frame(box)
        row.pack(fill="x")
        ttk.Label(row, text="网址", font=FONT).pack(side="left", padx=(0, 8))
        self.scheme = ttk.Combobox(row, values=["https://", "http://"],
                                   width=9, font=FONT)
        self.scheme.set("https://")
        self.scheme.pack(side="left")
        self.url = ttk.Entry(row, width=52, font=FONT)
        self.url.pack(side="left", padx=6)
        ttk.Button(row, text="访问", command=self._visit).pack(side="left")
        row2 = ttk.Frame(box)
        row2.pack(fill="x", pady=12)
        ttk.Label(row2, text="web server网元类型：", font=FONT).pack(side="left")
        self.net_type = ttk.Combobox(row2, values=["AP", "USG"], width=8,
                                     font=FONT, state="readonly")
        self.net_type.set("AP")
        self.net_type.pack(side="left")

    def _visit(self):
        url = (self.scheme.get() + self.url.get().strip()).strip()
        if len(url) <= len(self.scheme.get()):
            return
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception as e:
            messagebox.showerror("浏览器", f"打开失败：{e}", parent=self)

    def _build_wlan(self, parent):
        box = ttk.Frame(parent)
        box.pack(fill="both", expand=True, padx=10, pady=8)
        bar = ttk.Frame(box)
        bar.pack(fill="x")
        ttk.Button(bar, text="扫描", command=self._scan).pack(side="left")
        ttk.Button(bar, text="刷新", command=self._scan).pack(side="left", padx=8)
        cols = ("sig", "ssid", "state")
        self.wlan_tv = ttk.Treeview(box, columns=cols, show="headings", height=10)
        for c, t, w in (("sig", "信号强度", 120), ("ssid", "SSID", 260),
                        ("state", "状态", 160)):
            self.wlan_tv.heading(c, text=t)
            self.wlan_tv.column(c, width=w, anchor="w")
        self.wlan_tv.pack(fill="both", expand=True, pady=8)
        self.wlan_tv.bind("<Double-1>", lambda e: self._connect_selected())
        ttk.Button(box, text="连接选中的 SSID",
                   command=self._connect_selected).pack(anchor="e")
        self._scan()

    def _scan(self):
        if not hasattr(self, "wlan_tv"):
            return
        for i in self.wlan_tv.get_children():
            self.wlan_tv.delete(i)
        state = api("/api/state", timeout=15) or {}
        aps = {a.get("id"): a for a in (state.get("wlan") or {}).get("aps") or []}
        cur = (state.get("wifi") or {}).get(self.dev["id"])
        here = self.app.devices.get(self.dev["id"]) or {}
        rows = []
        for ap in self.app.devices.values():
            if self.app.icon_key(ap) != "ap":
                continue
            ast = aps.get(ap["id"]) or {}
            dist = ((ap["x"] - here.get("x", 0)) ** 2
                    + (ap["y"] - here.get("y", 0)) ** 2) ** 0.5
            if dist > float(getattr(self.app, "cover_radius", 380)):
                continue                      # 和后端 / 光圈同一个半径
            sig = max(1, int(100 - dist / 4))
            online = ast.get("state") in ("up", "fat")
            if not online:
                status = "未上线"
            elif cur == ap["id"]:
                status = "已连接"
            else:
                status = "可连接"
            rows.append((sig, ast.get("ssid") or "—", status, ap["id"]))
        for sig, ssid, status, apid in sorted(rows, reverse=True):
            self.wlan_tv.insert("", "end", iid=apid,
                                values=(f"{sig}%", ssid, status))

    def _connect_selected(self):
        sel = self.wlan_tv.selection() if hasattr(self, "wlan_tv") else ()
        if not sel:
            return
        apid = sel[0]
        r = api(f"/api/devices/{self.dev['id']}/wifi", "POST", {"ap": apid})
        if not r:
            messagebox.showerror("WLAN", "连接失败（AP 未上线或超出覆盖范围）。",
                                 parent=self)
            return
        self.status.config(text=f"已连接 {r.get('wifi_ssid') or ''}")
        self._scan()

    def refresh(self):
        data = api(f"/api/devices/{self.dev['id']}/settings", timeout=20) or {}
        self.keys = dict(data.get("keys") or {})
        self.mac = data.get("mac") or ""
        self.status.config(text="已刷新")
        if self.cur_page:
            self._show_page(self.cur_page)

    # ---------- 应用 ----------
    def apply(self):
        k = dict(self.keys)
        name = self.cur_page or ""
        try:
            if hasattr(self, "ip4"):
                k["ipv4.config.ip"] = self.ip4.get()
                k["ipv4.config.ipmask"] = self.mask4.get()
                k["ipv4.config.gateway"] = self.gw4.get()
                k["ipv4.config.dns1"] = self.dns1.get()
                k["ipv4.config.dns2"] = self.dns2.get()
            if hasattr(self, "ip6"):
                k["ipv6.config.addr"] = self.ip6.get().strip()
                k["ipv6.config.prefixlen"] = self.pfx6.get().strip()
                k["ipv6.config.gateway"] = self.gw6.get().strip()
                k["ipv6.config.dns"] = self.dns6.get().strip()
            if hasattr(self, "bond"):
                k["bond.mode"] = self.bond.get()
            if hasattr(self, "dns_port"):
                k["dns.server.port"] = self.dns_port.get().strip() or "53"
                k["dns.server.start"] = "true" if self.dns_on.get() else "false"
                hosts, ips = [], []
                for iid in self.dns_hosts.get_children():
                    h, i = self.dns_hosts.item(iid, "values")[:2]
                    hosts.append(h)
                    ips.append(i)
                k["dns.config.hosts.hostname"] = ",".join(hosts)
                k["dns.config.hosts.ip"] = ",".join(ips)
            if hasattr(self, "dhcp"):
                s, m, n, g, d, sw = self.dhcp
                k["dhcp.config.startip"] = s.get().strip()
                k["dhcp.config.ipmask"] = m.get().strip()
                k["dhcp.config.ipnumber"] = n.get().strip() or "65535"
                k["dhcp.config.gateway"] = g.get().strip()
                k["dhcp.config.dns"] = d.get().strip()
                k["dhcp.server.start"] = "true" if sw.get() else "false"
            if hasattr(self, "dhcp6"):
                s, p, n, g, d, sw = self.dhcp6
                k["dhcpv6.config.startip"] = s.get().strip()
                k["dhcpv6.config.prefixlen"] = p.get().strip()
                k["dhcpv6.config.ipnumber"] = n.get().strip() or "65535"
                k["dhcpv6.config.gateway"] = g.get().strip()
                k["dhcpv6.config.dns"] = d.get().strip()
                k["dhcpv6.server.start"] = "true" if sw.get() else "false"
            if hasattr(self, "ftp_port"):
                k["ftp.server.port"] = self.ftp_port.get().strip() or "21"
                k["ftp.server.start"] = "true" if self.ftp_on.get() else "false"
            if hasattr(self, "http_port"):
                k["http.server.port"] = self.http_port.get().strip() or "80"
                k["http.server.start"] = "true" if self.http_on.get() else "false"
            for attr, key in (("mrx4", "multicastrcv.config"),
                              ("mrx6", "multicastrcvv6.config")):
                if hasattr(self, attr):
                    grp, itv, sw = getattr(self, attr)
                    k[f"{key}.group"] = grp.get().strip()
                    k[f"{key}.interval"] = itv.get().strip()
                    k[f"{key}.enable"] = "true" if sw.get() else "false"
            for attr, key in (("msrc4", "multicastsrc.config"),
                              ("msrc6", "multicastsrcv6.config")):
                if hasattr(self, attr):
                    grp, bind, bw, itv, tt, ttl = getattr(self, attr)
                    k[f"{key}.group"] = grp.get().strip()
                    k[f"{key}.bondip"] = bind.get().strip()
                    k[f"{key}.bandwidth"] = bw.get().strip()
                    k[f"{key}.interval"] = itv.get().strip()
                    k[f"{key}.txtime"] = tt.get().strip()
                    k[f"{key}.ttl"] = ttl.get().strip()
        except Exception as e:
            messagebox.showerror("应用", f"读取输入失败：{e}", parent=self)
            return
        r = api(f"/api/devices/{self.dev['id']}/settings", "POST",
                {"keys": k}, timeout=120)
        if not r:
            messagebox.showerror("应用", "后端拒绝了这次设置。", parent=self)
            return
        self.keys = k
        msg = "已应用"
        if not r.get("applied"):
            msg = "已保存（设备未启动，启动后生效）"
        self.status.config(text=msg)


def open_settings(app, did):
    try:
        app._tooltip_hide()
    except Exception:
        pass
    dev = app.devices.get(did)
    if not dev:
        return
    kind = app.icon_key(dev)
    if dev.get("type") == "cloud":
        app.open_cloud(did)
        return
    if dev.get("type") not in ("pc", "sta"):
        app.device_props()
        return
    win = getattr(app, "_settings_win", None)
    if win is not None:
        try:
            if win.dev.get("id") == did and win.winfo_exists():
                win.deiconify()
                win.lift()
                return
        except Exception:
            pass
    app._settings_win = DeviceSettings(app, dev if "name" in dev
                                       else dict(dev, name=dev["id"]))
