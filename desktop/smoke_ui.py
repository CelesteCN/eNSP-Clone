# -*- coding: utf-8 -*-
"""界面冒烟：放置、命中、拖动、框选、选中、删除、缩放、连线、重绘都不报错。"""
import os, sys, traceback
from types import SimpleNamespace


def ev(x, y, state=0, widget=None):
    return SimpleNamespace(x=x, y=y, x_root=x, y_root=y, state=state,
                           widget=widget)
os.environ.setdefault("ENSP_NO_BACKEND", "1")
import ensp_app

# 测试里不弹模态框
ensp_app.messagebox.askyesno = lambda *a, **k: True
ensp_app.messagebox.showinfo = lambda *a, **k: None
ensp_app.messagebox.showwarning = lambda *a, **k: None
ensp_app.messagebox.showerror = lambda *a, **k: None

app = ensp_app.App()
app.offline = True
# 清空本地草稿：测试只动内存，不碰后端和磁盘上的拓扑
app.devices.clear()
app.links.clear()
app.local = {"version": 1, "devices": [], "links": []}
app.sel = None
app.selection = set()
app.redraw()
fails = []

def check(name, fn):
    try:
        fn()
        print("ok  ", name)
    except Exception as e:
        fails.append((name, e))
        print("FAIL", name, "->", e)
        traceback.print_exc()

def place(kind, x, y):
    app.place_type = kind
    app.place_icon = None
    app.on_click(ev(x, y))

def step_place():
    n = len(app.devices)
    place("s", 300, 300)
    place("ar", 700, 300)
    assert len(app.devices) == n + 2, app.devices

def step_shelf():
    # 点货架里的 S，再在画布上单击放置
    cell, pic, name = app.shelf_items["s"]
    before = len(app.devices)
    app._shelf_click("s", "S", "交换机", "switch", cell, ev(5, 5))
    app.on_click(ev(400, 480))
    assert len(app.devices) == before + 1, len(app.devices)

def step_hit():
    d = list(app.devices.values())[0]
    got = app.hit(d["x"], d["y"])
    assert got == d["id"], (got, d["id"])
    got2 = app.hit(d["x"], d["y"] + 20)      # 名字区域也算命中
    assert got2 == d["id"], got2

def step_drag():
    d = list(app.devices.values())[0]
    app.on_click(ev(d["x"], d["y"]))
    app.on_drag(ev(d["x"] + 40, d["y"] + 30))
    app.on_release(ev(d["x"] + 40, d["y"] + 30))
    moved = app.devices[d["id"]]
    assert (moved["x"], moved["y"]) != (300, 300), moved

def step_sel():
    d = list(app.devices.values())[0]
    app.on_click(ev(d["x"], d["y"]))
    assert app.sel == d["id"], app.sel
    assert app.canvas.find_withtag("sel"), "没有选中框"

def step_zoom():
    z0 = app.zoom
    app.zoom_in(); assert app.zoom > z0
    app.zoom_out(); app.zoom_reset(); assert abs(app.zoom - 1.0) < 0.2

def step_delete():
    # 只在本地草稿里删，别真去动后端
    d = next(iter(app.devices.values()))
    app.sel = d["id"]
    app.selection = {d["id"]}
    app.offline = True
    app.delete_selected()
    # 离线草稿删的是 local，下一次 refresh 才落到 devices；这里只查没抛错、选中已清
    assert app.sel is None and not app.selection, (app.sel, app.selection)
    left = [x["id"] for x in app.local.get("devices", [])]
    assert d["id"] not in left or app.devices.get(d["id"]) is None, "设备没删掉"

def step_link_mode():
    app.mode_select()
    app.redraw()

def step_hover_short_link():
    app.devices.clear(); app.links.clear()
    app.local = {"version": 1, "devices": [], "links": []}
    app.offline = True
    place("s", 300, 300); place("s", 420, 300)
    a, b = list(app.devices)
    app.links = [{"id": "L-hover", "a": a, "a_port": 0, "b": b, "b_port": 0}]
    app.sel_link = None; app._hover_link = None
    app.redraw()
    assert not app.canvas.find_withtag("portlabel"), "短链路默认不该显示接口名"
    mx = (app.devices[a]["x"] + app.devices[b]["x"]) / 2
    my = (app.devices[a]["y"] + app.devices[b]["y"]) / 2
    app.drag = None; app.band = None
    app.on_motion(ev(mx, my))
    assert app._hover_link == "L-hover", app._hover_link
    assert app.canvas.find_withtag("portlabel"), "悬停后接口名没出现"
    app.on_motion(ev(900, 900))
    assert app._hover_link is None, app._hover_link
    assert not app.canvas.find_withtag("portlabel"), "移开后接口名没消失"

def step_history_buttons():
    acts = {k: a for k, _t, a, _g in app.TOOLBAR}
    assert acts["undo"] == "do_undo" and acts["redo"] == "do_redo", acts
    app._undo_stack = []; app._redo_stack = []
    app._sync_history_buttons()
    assert app._tool_btns["undo"].cget("cursor") == "arrow"
    assert app._tool_btns["redo"].cget("cursor") == "arrow"
    app._undo_stack.append({"devices": [], "links": []})
    app._sync_history_buttons()
    assert app._tool_btns["undo"].cget("cursor") == "hand2"
    assert app._tool_btns["redo"].cget("cursor") == "arrow"
    app.do_redo()
    assert "没有可恢复" in app.lbl_mode.cget("text"), app.lbl_mode.cget("text")

def step_history_undo():
    # 用假后端跑完整的「编辑 -> 撤销 -> 恢复」，查栈和导入内容
    import ensp_app as m
    calls = []
    orig_api, orig_refresh = m.api, app.refresh
    m.api = lambda path, method="GET", data=None, **kw: (
        calls.append((path, data)) or {})
    app.refresh = lambda: None
    try:
        dev = {"id": "h1", "name": "H1", "x": 10, "y": 10,
               "type": "switch", "status": "stopped"}
        for attr in ("_undo_stack", "_redo_stack"):
            if hasattr(app, attr):
                delattr(app, attr)
        app._restoring = False
        app._track_history({"devices": [], "links": []})
        assert not app._undo_stack, app._undo_stack
        app._track_history({"devices": [dev], "links": []})
        assert len(app._undo_stack) == 1, app._undo_stack
        app.do_undo()
        assert not app._undo_stack, app._undo_stack
        assert len(app._redo_stack) == 1, app._redo_stack
        assert calls[-1][0] == "/api/scenario/import", calls
        assert calls[-1][1]["devices"] == [], calls[-1]
        app.do_redo()
        assert len(app._undo_stack) == 1, app._undo_stack
        assert not app._redo_stack, app._redo_stack
        assert calls[-1][1]["devices"][0]["id"] == "h1", calls[-1]
    finally:
        m.api, app.refresh = orig_api, orig_refresh

def step_ap_cover():
    app.devices.clear(); app.links.clear()
    app.local = {"version": 1, "devices": [], "links": []}
    app.offline = True
    place("ap", 500, 400)
    ap = next(iter(app.devices))
    app._ap_online = lambda _id: True
    app.state = {"wlan": {"aps": [{"id": ap, "state": "up"}]}}
    app.redraw()
    assert app.canvas.find_withtag("apcover"), "AP 上线后没画覆盖圈"
    app._ap_online = lambda _id: False
    app.redraw()
    assert not app.canvas.find_withtag("apcover"), "AP 未上线却画了覆盖圈"
    del app._ap_online

def step_qemu_shelf():
    cell, pic, name = app.shelf_items["qemu_ce"]
    before = len(app.devices)
    app._shelf_click("qemu_ce", "CE6800 真机", "CE/S6800 真实镜像",
                     "qemu_ce", cell, ev(5, 5))
    app.on_click(ev(620, 500))
    assert len(app.devices) == before + 1, len(app.devices)
    d = list(app.devices.values())[-1]
    assert d["type"] == "qemu_ce", d
    assert app.icon_key(d) == "ce", app.icon_key(d)
    assert app.ifaces(d)[0] == "GE1/0/1"

def step_qemu_health_error():
    cell, _pic, _name = app.shelf_items["qemu_s5700"]
    before = len(app.devices)
    app._shelf_click("qemu_s5700", "S5700 真机", "S5700 真实镜像",
                     "qemu_s5700", cell, ev(5, 5))
    app.on_click(ev(700, 520))
    assert len(app.devices) == before + 1, len(app.devices)
    d = list(app.devices.values())[-1]
    shown = []
    orig = app._show_error
    app._show_error = lambda text: shown.append(text)
    try:
        app._apply_health([{
            "id": d["id"], "type": "qemu_s5700", "ready": False,
            "container": "exited", "vrp": False,
            "error": "真实镜像进程被系统内存压力终止（SIGKILL/-9）。"}])
        assert d["status"] == "stopped", d["status"]
        assert shown and "内存压力" in shown[-1], shown
        assert len(shown) == 1, shown
        # 同一条错误重复 poll 不重复弹，恢复 ready 后清掉记录
        app._apply_health([{
            "id": d["id"], "type": "qemu_s5700", "ready": False,
            "container": "exited", "vrp": False,
            "error": "真实镜像进程被系统内存压力终止（SIGKILL/-9）。"}])
        assert len(shown) == 1, shown
        app._apply_health([{
            "id": d["id"], "type": "qemu_s5700", "ready": True,
            "container": "running", "vrp": True}])
        assert d["status"] == "running" and not d.get("_health_error")
    finally:
        app._show_error = orig

def step_portable_paths():
    import tempfile
    d = tempfile.mkdtemp()
    old_ex = os.environ.pop("ENSP_CLONE_EXAMPLES_DIR", None)
    old_pw = os.environ.pop("ENSP_CLONE_VRP_INIT_PASSWORD", None)
    try:
        os.environ["ENSP_CLONE_EXAMPLES_DIR"] = d
        assert str(ensp_app.examples_dir({})) == d, ensp_app.examples_dir({})
        pw = ensp_app.bootstrap_password({})
        assert 8 <= len(pw) <= 16 and pw.startswith("Vrp") and pw.endswith("!"), pw
        assert ensp_app.bootstrap_password({}) != pw
        os.environ["ENSP_CLONE_VRP_INIT_PASSWORD"] = "EnvPass123!"
        assert ensp_app.examples_dir({"examples_dir": d}) == ensp_app.Path(d)
        assert ensp_app.bootstrap_password({"vrp_init_password": "CfgPass123!"}) == "EnvPass123!"
        os.environ.pop("ENSP_CLONE_VRP_INIT_PASSWORD", None)
        assert ensp_app.bootstrap_password({"vrp_init_password": "CfgPass123!"}) == "CfgPass123!"
    finally:
        os.environ.pop("ENSP_CLONE_EXAMPLES_DIR", None)
        if old_ex is not None:
            os.environ["ENSP_CLONE_EXAMPLES_DIR"] = old_ex
        if old_pw is not None:
            os.environ["ENSP_CLONE_VRP_INIT_PASSWORD"] = old_pw
        try:
            os.rmdir(d)
        except OSError:
            pass

def step_offline_profiles():
    # DEF-009：离线兜底表必须与生成的 Profile 文件一致，不能再手写漂移
    data = ensp_app._OFFLINE
    assert data.get("schema") == 1 and data.get("source") == "clone/app/profiles.json"
    for key, cat in data.get("catalog", {}).items():
        assert ensp_app.LOCAL_CATALOG[key]["ports"] == cat["ports"], key
        assert ensp_app.LOCAL_CATALOG[key]["if_prefix"] == cat["if_prefix"], key
    for key, raw in data.get("iface_spec", {}).items():
        assert ensp_app.App.IFACE_SPEC[key] == (raw[0], raw[1], raw[2],
                                                list(raw[3])), key
    assert ensp_app.LOCAL_CATALOG["ap"]["ports"] == 1
    assert ensp_app.App.IFACE_SPEC["ne"][0] == "GE3/0/"
    assert ensp_app.App.IFACE_SPEC["ap"][0] == "MultiGE0/0/"

def step_console_chrome():
    ts = ensp_app.terminal_style
    # 旧默认黑底/亮灰字应迁移到暖石墨配色；用户自定义颜色不受影响。
    migrated = ts.migrate_legacy_colors({"cli_fg": ts.LEGACY_DEFAULT_FG,
                                         "cli_bg": ts.LEGACY_DEFAULT_BG})
    assert migrated["cli_fg"] == ts.FG and migrated["cli_bg"] == ts.BG
    custom = {"cli_fg": "#FFAA00", "cli_bg": "#000000"}
    assert ts.migrate_legacy_colors(dict(custom)) == custom
    old_loop = ensp_app.ConsoleWin.loop
    ensp_app.ConsoleWin.loop = lambda self: None
    try:
        win = ensp_app.ConsoleWin(app, {"id": "ui-smoke", "name": "AR1",
                                        "type": "router"})
        win.withdraw()
        win._conn_state = "online"
        win._refresh_conn_status()
        assert "已连接" in win.lbl_conn.cget("text"), win.lbl_conn.cget("text")
        assert win.lbl_conn.cget("fg") == ensp_app.CONSOLE_OK
        assert win.scroll.__class__.__name__ == "DarkScrollbar"
        assert win.scroll.bg_color == ts.BG
        assert win.cget("bg") == ensp_app.CONSOLE_CHROME
        assert win.text.cget("bg") == ts.BG == "#111315"
        assert win.text.cget("fg") == ts.FG == "#E4E1DA"
        assert win.text.cget("padx") == 14
        assert win.lbl_foot.cget("text").startswith("就绪")
        for tag, want in (("syn_prompt", ts.PROMPT_COLOR),
                          ("syn_ip", ts.IP_COLOR),
                          ("syn_mac", ts.IP_COLOR),
                          ("syn_url", ts.URL_COLOR),
                          ("syn_err", ts.ERROR_COLOR),
                          ("syn_warn", ts.WARNING_COLOR),
                          ("syn_ok", ts.OK_COLOR)):
            assert win.text.tag_cget(tag, "foreground") == want, (tag, want)
        assert len(ts.ANSI_COLORS) == 16
        assert win.text.tag_cget("fg1", "foreground") == ts.ANSI_COLORS[1]
        win.clear_screen()
        win.destroy()
    finally:
        ensp_app.ConsoleWin.loop = old_loop

for name, fn in (("shelf+place", step_shelf), ("place", step_place), ("hit", step_hit), ("drag", step_drag),
                 ("select", step_sel), ("zoom", step_zoom),
                 ("delete", step_delete), ("redraw", step_link_mode),
                 ("hover_short_link", step_hover_short_link),
                 ("history_buttons", step_history_buttons),
                 ("history_undo", step_history_undo),
                 ("ap_cover", step_ap_cover),
                 ("qemu_shelf", step_qemu_shelf),
                 ("qemu_health_error", step_qemu_health_error),
                 ("portable_paths", step_portable_paths),
                 ("console_chrome", step_console_chrome),
                 ("offline_profiles", step_offline_profiles)):
    check(name, fn)

sys.stdout.flush()
print("FAILS:", len(fails))
sys.stdout.flush()
os._exit(1 if fails else 0)
