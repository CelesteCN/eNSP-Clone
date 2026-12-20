"""设备图标：扁平设备外形 + 透明底。

设计取 56×56 单元，按 4 倍超采样绘制再缩到 76 和 32 像素导出。
线宽 1.6 单元，颜色 #34475a，填充白色（压在网格上也清楚），
不再画蓝色圆底：类型靠外形区分，状态由画布上另加的 6px 状态点表示。

导出：
  <key>.png     76px，货架与画布共用（画布按需缩放）
  <key>_s.png   32px，货架缩略用的兜底尺寸
  <key>_gl.png  与 <key>.png 同内容（旧代码按这个名字加载，保留兼容）

改图标只改这个文件，再执行 `python make_dev_icons.py`。
"""
import math
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent / "assets" / "devices"
OUT.mkdir(parents=True, exist_ok=True)

BASE = 56            # 设计尺寸
K = 4                # 超采样倍数
S = 76               # 导出尺寸
STROKE = (52, 71, 90, 255)      # #34475a
FILL = (255, 255, 255, 255)
ACCENT = (31, 111, 208, 255)    # #1f6fd0，只用在“活动”标记上
W = 1.6


def new():
    img = Image.new("RGBA", (BASE * K, BASE * K), (0, 0, 0, 0))
    return img, ImageDraw.Draw(img)


def P(x, y):
    return (x * K, y * K)


def box(d, x0, y0, x1, y1, r=0.0, fill=FILL, width=W):
    if r:
        d.rounded_rectangle([P(x0, y0), P(x1, y1)], radius=r * K,
                            fill=fill, outline=STROKE, width=int(width * K))
    else:
        d.rectangle([P(x0, y0), P(x1, y1)], fill=fill, outline=STROKE,
                    width=int(width * K))


def line(d, pts, width=W, color=STROKE):
    d.line([P(*p) for p in pts], fill=color, width=int(width * K),
           joint="curve")


def dot(d, x, y, r=0.9, fill=STROKE):
    d.ellipse([P(x - r, y - r), P(x + r, y + r)], fill=fill)


def arrow(d, x0, y0, x1, y1, w=W, head=4.0, color=STROKE):
    ang = math.atan2(y1 - y0, x1 - x0)
    line(d, [(x0, y0), (x1, y1)], width=w, color=color)
    lx = x1 - math.cos(ang - 0.55) * head
    ly = y1 - math.sin(ang - 0.55) * head
    rx = x1 - math.cos(ang + 0.55) * head
    ry = y1 - math.sin(ang + 0.55) * head
    d.polygon([P(x1, y1), P(lx, ly), P(rx, ry)], fill=color)


def save(img, name):
    img.resize((S, S), Image.LANCZOS).save(OUT / f"{name}.png")
    img.resize((S * 2, S * 2), Image.LANCZOS).save(OUT / f"{name}_2x.png")
    img.resize((32, 32), Image.LANCZOS).save(OUT / f"{name}_s.png")
    img.save(OUT / f"{name}_gl.png")


# ---------------------------------------------------------------- 交换机
def switch(name, ports, top=18, bottom=38):
    """扁机箱 + 一排端口 + 两个上行口。"""
    img, d = new()
    box(d, 5, top, 51, bottom, r=1.5)
    x = 9.0
    step = (42.0) / ports
    for i in range(ports):
        d.rectangle([P(x + i * step, bottom - 5.5),
                     P(x + i * step + step * 0.66, bottom - 2.6)],
                    fill=STROKE)
    # 上行口：机箱上沿两个小凸起
    d.rectangle([P(16, top - 3), P(22, top)], fill=FILL, outline=STROKE,
                width=int(W * K))
    d.rectangle([P(34, top - 3), P(40, top)], fill=FILL, outline=STROKE,
                width=int(W * K))
    line(d, [(10, top + 4.5), (22, top + 4.5)], width=1.2)
    line(d, [(10, top + 8.5), (18, top + 8.5)], width=1.2)
    dot(d, 44, top + 5, 1.3, ACCENT)
    save(img, name)


def icon_s():
    switch("s", 8)


def icon_ce():
    switch("ce", 12, 16, 40)


# ---------------------------------------------------------------- 路由器
def icon_ne():
    """立式机箱 + 顶部双向箭头。"""
    img, d = new()
    box(d, 17, 7, 39, 49, r=2)
    line(d, [(20, 15), (36, 15)], width=1.3)
    arrow(d, 28, 30, 28, 20, head=3.6)
    arrow(d, 28, 36, 28, 46, head=3.6)
    arrow(d, 22, 33, 12, 33, head=3.6)
    arrow(d, 34, 33, 44, 33, head=3.6)
    dot(d, 22, 44, 1.2, ACCENT)
    dot(d, 27, 44, 1.2)
    dot(d, 32, 44, 1.2)
    save(img, "ne")


def icon_ar():
    """扁平盒 + 四向箭头。"""
    img, d = new()
    box(d, 6, 20, 50, 36, r=2)
    arrow(d, 28, 28, 28, 16, head=3.6)
    arrow(d, 28, 28, 28, 40, head=3.6)
    arrow(d, 28, 28, 16, 28, head=3.6)
    arrow(d, 28, 28, 40, 28, head=3.6)
    save(img, "ar")


# ---------------------------------------------------------------- 防火墙
def icon_usg():
    """砖墙。"""
    img, d = new()
    d.rectangle([P(8, 16), P(48, 40)], fill=FILL)
    for y in (23, 30):
        d.line([P(8, y), P(48, y)], fill=STROKE, width=int(1.4 * K))
    for y0, y1 in ((16, 23), (23, 30), (30, 40)):
        x = 14
        while x < 48:
            d.line([P(x, y0), P(x, y1)], fill=STROKE, width=int(1.4 * K))
            x += 12
    d.rectangle([P(8, 16), P(48, 40)], outline=STROKE, width=int(W * K))
    save(img, "usg")


# ---------------------------------------------------------------- 无线
def icon_ap():
    """底座 + 天线 + 两道弧。"""
    img, d = new()
    d.rounded_rectangle([P(18, 36), P(38, 44)], radius=1.5 * K, fill=FILL,
                        outline=STROKE, width=int(W * K))
    d.polygon([P(28, 12), P(21, 36), P(35, 36)], fill=FILL, outline=STROKE,
              width=int(W * K))
    d.ellipse([P(26.4, 10.6), P(29.6, 13.8)], fill=STROKE)
    for r in (7.5, 13.0):
        d.arc([P(28 - r, 12 - r), P(28 + r, 12 + r)], start=134, end=226,
              fill=STROKE, width=int(1.4 * K))
        d.arc([P(28 - r, 12 - r), P(28 + r, 12 + r)], start=314, end=406,
              fill=STROKE, width=int(1.4 * K))
    save(img, "ap")


def icon_ac():
    """机柜 + 左侧入箭头。"""
    img, d = new()
    box(d, 26, 8, 44, 48, r=2)
    line(d, [(26, 16), (44, 16)], width=1.2)
    for y in (22, 27, 32):
        line(d, [(29, y), (41, y)], width=1.2)
    for y in (20, 36):
        arrow(d, 8, y, 23, y, head=3.4)
    save(img, "ac")


def icon_sta():
    """笔记本 + WiFi 弧。"""
    img, d = new()
    box(d, 12, 20, 44, 38, r=1.5)
    d.polygon([P(6, 42), P(50, 42), P(45, 38), P(11, 38)], fill=FILL,
              outline=STROKE, width=int(W * K))
    dot(d, 28, 31, 1.2)
    for r in (5.5, 9.5):
        d.arc([P(28 - r, 28 - r), P(28 + r, 28 + r)], start=205, end=335,
              fill=STROKE, width=int(1.3 * K))
    save(img, "sta")


# ---------------------------------------------------------------- 终端
def icon_pc_client():
    """显示器 + 底座。"""
    img, d = new()
    box(d, 6, 12, 50, 36, r=2)
    d.rectangle([P(10, 16), P(46, 32)], fill=FILL, outline=STROKE,
                width=int(1.2 * K))
    d.rectangle([P(24, 36), P(32, 43)], fill=FILL, outline=STROKE,
                width=int(W * K))
    line(d, [(14, 44), (42, 44)], width=2.0)
    save(img, "pc_client")


def icon_pc_server():
    """塔式机箱 + 硬盘槽。"""
    img, d = new()
    box(d, 16, 6, 40, 50, r=2)
    d.rectangle([P(20, 10), P(36, 15)], fill=FILL, outline=STROKE,
                width=int(1.2 * K))
    d.rectangle([P(20, 18), P(36, 23)], fill=FILL, outline=STROKE,
                width=int(1.2 * K))
    for y in (30, 35, 40):
        d.rectangle([P(20, y), P(31, y + 3)], fill=STROKE)
    dot(d, 35, 31.5, 1.1, ACCENT)
    save(img, "pc_server")


def icon_pc_dual():
    """双网卡：塔式机箱 + 两个网口。"""
    img, d = new()
    box(d, 16, 6, 40, 50, r=2)
    d.rectangle([P(20, 10), P(36, 15)], fill=FILL, outline=STROKE,
                width=int(1.2 * K))
    for y in (33, 40):
        d.rectangle([P(20, y), P(30, y + 4)], fill=FILL, outline=STROKE,
                    width=int(1.2 * K))
        line(d, [(21.5, y + 2), (24.5, y + 2)], width=1.1)
    dot(d, 35, 12.5, 1.1, ACCENT)
    save(img, "pc_dual")


def icon_cloud():
    """云轮廓。"""
    img, d = new()
    blobs = [(10, 26, 26, 42), (20, 16, 40, 36), (32, 25, 47, 40)]
    for x0, y0, x1, y1 in blobs:
        d.ellipse([P(x0, y0), P(x1, y1)], fill=STROKE)
    d.rectangle([P(18, 30), P(38, 41)], fill=STROKE)
    t = 1.6
    for x0, y0, x1, y1 in blobs:
        d.ellipse([P(x0 + t, y0 + t), P(x1 - t, y1 - t)], fill=FILL)
    d.rectangle([P(18 + t, 30), P(38 - t, 41 - t)], fill=FILL)
    save(img, "cloud")


def icon_hub():
    img, d = new()
    box(d, 8, 26, 48, 40, r=2)
    for x in (16, 24, 32, 40):
        line(d, [(x, 26), (x, 16)], width=1.6)
        dot(d, x, 15, 1.1)
    save(img, "hub")


def icon_link():
    """折线 + 两端接头（货架“连线”项）。"""
    img, d = new()
    line(d, [(16, 12), (16, 30), (40, 30), (40, 44)], width=2.0)
    d.rounded_rectangle([P(11, 6), P(21, 14)], radius=1.5 * K, fill=FILL,
                        outline=STROKE, width=int(1.3 * K))
    d.rounded_rectangle([P(35, 42), P(45, 50)], radius=1.5 * K, fill=FILL,
                        outline=STROKE, width=int(1.3 * K))
    save(img, "link")


for fn in (icon_s, icon_ce, icon_ne, icon_ar, icon_usg, icon_ac, icon_ap,
           icon_sta, icon_pc_client, icon_pc_server, icon_pc_dual,
           icon_cloud, icon_hub, icon_link):
    fn()
print("icons:", len(list(OUT.glob("*.png"))))
