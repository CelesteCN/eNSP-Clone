"""工具栏图标：一套单色线性图标。

设计取 24×24 单元，1.7 单元线宽，颜色 #34475a，透明底，按 4 倍超采样
导出 96px PNG（运行时按 DPI 缩放到目标尺寸，Lanczos 采样，边缘干净）。

改图标只改这个文件，再执行 `python make_ui_icons.py`。
"""
import math
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent / "assets" / "toolbar"
OUT.mkdir(parents=True, exist_ok=True)

BASE = 24
K = 4
S = BASE * K
INK = (52, 71, 90, 255)     # #34475a
W = 1.7


def new():
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    return img, ImageDraw.Draw(img)


def P(x, y):
    return (x * K, y * K)


def line(d, pts, w=W, color=INK):
    d.line([P(*p) for p in pts], fill=color, width=int(w * K), joint="curve")


def rect(d, x0, y0, x1, y1, r=0.0, w=W, fill=None):
    if r:
        d.rounded_rectangle([P(x0, y0), P(x1, y1)], radius=r * K, outline=INK,
                            width=int(w * K), fill=fill)
    else:
        d.rectangle([P(x0, y0), P(x1, y1)], outline=INK, width=int(w * K),
                    fill=fill)


def dot(d, x, y, r=1.1):
    d.ellipse([P(x - r, y - r), P(x + r, y + r)], fill=INK)


def arrow(d, x0, y0, x1, y1, w=W, head=3.2):
    ang = math.atan2(y1 - y0, x1 - x0)
    line(d, [(x0, y0), (x1, y1)], w=w)
    lx = x1 - math.cos(ang - 0.6) * head
    ly = y1 - math.sin(ang - 0.6) * head
    rx = x1 - math.cos(ang + 0.6) * head
    ry = y1 - math.sin(ang + 0.6) * head
    d.polygon([P(x1, y1), P(lx, ly), P(rx, ry)], fill=INK)


def save(img, name):
    img.save(OUT / (name + ".png"))


# --------------------------------------------------------------- 文件
def sheet(d, x0=4, y0=3, x1=17, y1=21, fold=4.5):
    line(d, [(x0, y0), (x1 - fold, y0), (x1, y0 + fold), (x1, y1), (x0, y1),
             (x0, y0)])
    line(d, [(x1 - fold, y0), (x1 - fold, y0 + fold), (x1, y0 + fold)])


def i_new_topo():
    img, d = new()
    sheet(d, 4, 3, 17, 20)
    line(d, [(16, 16), (16, 23)], w=2.0)
    line(d, [(12.5, 19.5), (19.5, 19.5)], w=2.0)
    save(img, "new_topo")


def i_new_paper():
    img, d = new()
    sheet(d, 4, 3, 17, 21)
    for y in (9, 12.5, 16):
        line(d, [(7, y), (14, y)], w=1.3)
    line(d, [(15, 20), (21, 20)], w=1.3)
    save(img, "new_paper")


def i_open():
    img, d = new()
    line(d, [(3, 19), (3, 6), (9, 6), (11, 8.5), (19, 8.5)])
    line(d, [(3, 19), (6.5, 11.5), (22, 11.5), (18.5, 19), (3, 19)])
    save(img, "open")


def i_save():
    img, d = new()
    line(d, [(4, 4), (18, 4), (20, 6), (20, 20), (4, 20), (4, 4)])
    rect(d, 8, 4, 16, 10)
    rect(d, 7, 13, 17, 20)
    save(img, "save")


def i_saveas():
    img, d = new()
    line(d, [(3, 5), (14, 5), (16, 7), (16, 12)])
    line(d, [(3, 5), (3, 20), (11, 20)])
    rect(d, 6, 3.5, 13, 8.5)
    line(d, [(13, 21), (19.5, 14.5), (21.5, 16.5), (15, 23)], w=1.4)
    save(img, "saveas")


def i_print():
    img, d = new()
    line(d, [(7, 4), (17, 4), (17, 8)])
    rect(d, 3, 8, 21, 16, r=1.5)
    line(d, [(7, 16), (7, 21), (17, 21), (17, 16)])
    dot(d, 18, 11, 1.0)
    save(img, "print")


# --------------------------------------------------------------- 编辑
def i_undo():
    img, d = new()
    d.arc([P(5, 7), P(19, 21)], start=0, end=170, fill=INK, width=int(W * K))
    line(d, [(5, 7), (5, 13)])
    d.polygon([P(5, 5.5), P(2.6, 11), P(7.4, 11)], fill=INK)
    save(img, "undo")


def i_redo():
    img, d = new()
    d.arc([P(5, 7), P(19, 21)], start=10, end=180, fill=INK, width=int(W * K))
    line(d, [(19, 7), (19, 13)])
    d.polygon([P(19, 5.5), P(16.6, 11), P(21.4, 11)], fill=INK)
    save(img, "redo")


# --------------------------------------------------------------- 选择
def i_cursor():
    img, d = new()
    d.polygon([P(6, 3), P(6, 19.5), P(10, 15.5), P(12.8, 22),
               P(15.4, 20.8), P(12.6, 14.6), P(18, 14.2)], fill=INK)
    save(img, "cursor")


def i_drag():
    """开掌手势。"""
    img, d = new()
    rect(d, 8, 12, 16, 21, r=2.5)
    for x in (9.5, 12, 14.5):
        line(d, [(x, 12), (x, 6.5)])
        d.arc([P(x - 1.2, 4.6), P(x + 1.2, 7.4)], start=180, end=360,
              fill=INK, width=int(W * K))
    line(d, [(17.4, 13.5), (20, 9.5)])
    d.arc([P(18.6, 7.4), P(21.4, 10.2)], start=200, end=20, fill=INK,
          width=int(W * K))
    save(img, "drag")


# --------------------------------------------------------------- 绘制
def i_del():
    img, d = new()
    line(d, [(6, 6), (18, 18)], w=2.0)
    line(d, [(18, 6), (6, 18)], w=2.0)
    save(img, "del")


def i_dellines():
    img, d = new()
    line(d, [(3, 14), (9, 14)], w=2.0)
    line(d, [(15, 14), (21, 14)], w=2.0)
    line(d, [(10, 8), (14, 12)], w=1.5)
    line(d, [(14, 8), (10, 12)], w=1.5)
    save(img, "dellines")


def i_text():
    img, d = new()
    line(d, [(5, 5), (19, 5)], w=2.0)
    line(d, [(12, 5), (12, 20)], w=2.0)
    save(img, "text")


def i_palette():
    img, d = new()
    d.ellipse([P(3.5, 3.5), P(20.5, 20.5)], outline=INK, width=int(W * K))
    dot(d, 9, 9, 1.4)
    dot(d, 15, 9, 1.4)
    dot(d, 9, 15, 1.4)
    d.ellipse([P(13.4, 13.4), P(17.6, 17.6)], outline=INK,
              width=int(1.3 * K))
    save(img, "palette")


# --------------------------------------------------------------- 缩放
def magnifier(d, cx=10.5, cy=10.5, r=6.0):
    d.ellipse([P(cx - r, cy - r), P(cx + r, cy + r)], outline=INK,
              width=int(W * K))
    line(d, [(cx + r * 0.72, cy + r * 0.72), (21, 21)], w=2.0)


def i_zoom_in():
    img, d = new()
    magnifier(d)
    line(d, [(7.5, 10.5), (13.5, 10.5)], w=1.6)
    line(d, [(10.5, 7.5), (10.5, 13.5)], w=1.6)
    save(img, "zoom_in")


def i_zoom_out():
    img, d = new()
    magnifier(d)
    line(d, [(7.5, 10.5), (13.5, 10.5)], w=1.6)
    save(img, "zoom_out")


def i_zoom_reset():
    img, d = new()
    magnifier(d, 10, 10, 5.6)
    line(d, [(7, 9), (12.6, 9)], w=1.4)
    line(d, [(7, 9), (7, 12.4)], w=1.4)
    line(d, [(12.6, 9), (12.6, 12.4)], w=1.4)
    save(img, "zoom_reset")


# --------------------------------------------------------------- 运行
def i_start():
    img, d = new()
    d.polygon([P(7, 4.5), P(7, 19.5), P(19, 12)], fill=(46, 160, 67, 255))
    save(img, "start")


def i_stop():
    img, d = new()
    d.rounded_rectangle([P(6.5, 6.5), P(17.5, 17.5)], radius=1.6 * K,
                        fill=(201, 74, 74, 255))
    save(img, "stop")


def i_capture():
    """抓包：相机。"""
    img, d = new()
    rect(d, 3, 7, 21, 19, r=2)
    d.arc([P(8.5, 9.5), P(15.5, 16.5)], start=0, end=360, fill=INK,
          width=int(1.6 * K))
    line(d, [(8, 7), (10, 4), (14, 4), (16, 7)])
    save(img, "capture")


# --------------------------------------------------------------- 视图
def i_labels():
    img, d = new()
    d.polygon([P(4, 4), P(14, 4), P(20, 10), P(11, 19), P(4, 12)],
              outline=INK, width=int(W * K))
    dot(d, 7.5, 7.5, 1.2)
    save(img, "labels")


def i_grid():
    img, d = new()
    rect(d, 4, 4, 20, 20)
    line(d, [(12, 4), (12, 20)], w=1.3)
    line(d, [(4, 12), (20, 12)], w=1.3)
    save(img, "grid")


def i_cli_all():
    img, d = new()
    rect(d, 3, 4.5, 21, 19.5, r=1.5)
    line(d, [(3, 8.5), (21, 8.5)], w=1.3)
    line(d, [(6, 12), (9.5, 15)], w=1.4)
    line(d, [(9.5, 15), (6, 18)], w=1.4)
    line(d, [(11.5, 17.5), (17, 17.5)], w=1.4)
    save(img, "cli_all")


def i_settings():
    img, d = new()
    cx = cy = 12
    for i in range(8):
        a = i * math.pi / 4
        x0 = cx + math.cos(a) * 6.4
        y0 = cy + math.sin(a) * 6.4
        x1 = cx + math.cos(a) * 9.0
        y1 = cy + math.sin(a) * 9.0
        line(d, [(x0, y0), (x1, y1)], w=2.6)
    d.ellipse([P(6.2, 6.2), P(17.8, 17.8)], outline=INK, width=int(W * K))
    d.ellipse([P(9.8, 9.8), P(14.2, 14.2)], outline=INK, width=int(W * K))
    save(img, "settings")


for fn in (i_new_topo, i_new_paper, i_open, i_save, i_saveas, i_print,
           i_undo, i_redo, i_cursor, i_drag, i_del, i_dellines, i_text,
           i_palette, i_zoom_in, i_zoom_out, i_zoom_reset, i_start, i_stop,
           i_capture, i_labels, i_grid, i_cli_all, i_settings):
    fn()
print("toolbar icons:", len(list(OUT.glob("*.png"))))
