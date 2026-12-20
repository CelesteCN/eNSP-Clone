# -*- coding: utf-8 -*-
"""对话框冒烟：设置/调色板/打印/许可证 能打开、尺寸不超出屏幕、能关掉。"""
import os, sys, traceback

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
os.environ.setdefault("ENSP_NO_BACKEND", "1")
import ensp_app

app = ensp_app.App()
app.offline = True
SW, SH = app.winfo_screenwidth(), app.winfo_screenheight()
fails = []
queue = [("settings", app.open_settings), ("palette", app.open_palette),
         ("print", app.print_dialog), ("licenses", app.open_licenses)]

def box():
    outs = []
    for w in app.winfo_children():
        if w.winfo_class() == "Toplevel":
            w.update_idletasks()
            outs.append((w.title(), w.winfo_width(), w.winfo_height()))
    return outs

def close_all():
    for w in list(app.winfo_children()):
        if w.winfo_class() == "Toplevel":
            try:
                w.grab_release(); w.destroy()
            except Exception:
                pass

def run_next():
    if not queue:
        sys.stdout.flush()
        print("FAILS:", len(fails)); sys.stdout.flush()
        os._exit(1 if fails else 0)
    name, fn = queue.pop(0)
    app.after(700, lambda: check(name))     # 先排队再打开：open_* 里有 wait_window
    try:
        fn()
    except Exception as e:
        fails.append((name, e)); traceback.print_exc(); print("FAIL open", name, e)

def check(name):
    try:
        boxes = box()
        if not boxes:
            raise AssertionError("没有弹出对话框")
        for title, w, h in boxes:
            print(f"ok   {name}: {title} {w}x{h}")
            if w > SW or h > SH:
                raise AssertionError(f"对话框超出屏幕 {w}x{h} > {SW}x{SH}")
    except Exception as e:
        fails.append((name, e)); print("FAIL", name, e)
    close_all()
    app.after(400, run_next)

app.after(800, run_next)
app.mainloop()
