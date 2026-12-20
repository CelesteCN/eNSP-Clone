"""把拓扑渲染成一张 PNG（给「打印」用）。

不依赖 Tk 的画布截图，直接按设备坐标用 Pillow 画：
白底 + 淡网格 + 连线 + 设备图标 + 设备名 + 接口名。
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ASSETS = Path(__file__).resolve().parent / "assets"
ICONS = ASSETS / "devices"


def icon_key(dev):
    """和桌面端一致：按型号/名字选字形。"""
    ic = dev.get("icon")
    if ic and (ICONS / f"{ic}_gl.png").is_file():
        return ic
    t = (dev.get("type") or "").lower()
    s = ((dev.get("model") or "") + " " + (dev.get("name") or "")).upper()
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
    if t == "pc":
        return "pc_client"
    return "ne"


def icon_file(dev):
    key = icon_key(dev)
    for name in (f"{key}_gl.png", "ne_gl.png"):
        p = ICONS / name
        if p.is_file():
            return p
    return None


def _font(size):
    for p in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf"):
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            continue
    return ImageFont.load_default()


def render(topo: dict, out_path, width=1600, margin=60, title=""):
    devices = topo.get("devices", [])
    links = topo.get("links", [])
    by_id = {d["id"]: d for d in devices}

    if devices:
        xs = [d["x"] for d in devices]
        ys = [d["y"] for d in devices]
    else:
        xs, ys = [0, 600], [0, 400]
    min_x, max_x = min(xs) - 80, max(xs) + 80
    min_y, max_y = min(ys) - 80, max(ys) + 80
    span_x = max(max_x - min_x, 200)
    span_y = max(max_y - min_y, 160)

    scale = (width - 2 * margin) / span_x
    height = int(span_y * scale) + 2 * margin + (40 if title else 0)

    img = Image.new("RGB", (width, height), (255, 255, 255))
    d = ImageDraw.Draw(img)

    top = margin + (40 if title else 0)
    if title:
        d.text((margin, 14), title, fill=(30, 50, 70), font=_font(22))

    # 淡网格
    step = int(40 * scale)
    if step >= 8:
        for gx in range(margin, width - margin, step):
            d.line([(gx, top), (gx, height - margin)], fill=(242, 246, 250), width=1)
        for gy in range(top, height - margin, step):
            d.line([(margin, gy), (width - margin, gy)], fill=(242, 246, 250), width=1)

    def sx(x):
        return margin + (x - min_x) * scale

    def sy(y):
        return top + (y - min_y) * scale

    icon_px = max(int(76 * scale), 18)
    name_font = _font(max(int(13 * scale), 9))
    port_font = _font(max(int(11 * scale), 8))

    # 调色板画的形状（直线/矩形/椭圆）
    for sh in topo.get("shapes") or []:
        col = sh.get("color", "#2f6fd0")
        rgb = tuple(int(col[i:i + 2], 16) for i in (1, 3, 5)) if col.startswith("#") else (47, 111, 208)
        w = max(1, int(sh.get("width", 1)))
        x0, y0 = sx(sh["x0"]), sy(sh["y0"])
        x1, y1 = sx(sh["x1"]), sy(sh["y1"])
        filled = bool(sh.get("fill", False))
        if sh.get("kind") == "line":
            d.line([(x0, y0), (x1, y1)], fill=rgb, width=w)
        elif sh.get("kind") == "rect":
            d.rectangle([min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)],
                        fill=rgb if filled else None, outline=rgb, width=w)
        else:
            d.ellipse([min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)],
                      fill=rgb if filled else None, outline=rgb, width=w)

    # AP 的无线覆盖范围（淡蓝，和画布一致）
    for dev in devices:
        if icon_key(dev) == "ap":
            r = icon_px * 3.1
            d.ellipse([sx(dev["x"]) - r, sy(dev["y"]) - r,
                       sx(dev["x"]) + r, sy(dev["y"]) + r], fill=(245, 250, 254))

    # 连线
    for l in links:
        a, b = by_id.get(l["a"]), by_id.get(l["b"])
        if not a or not b:
            continue
        d.line([(sx(a["x"]), sy(a["y"])), (sx(b["x"]), sy(b["y"]))],
               fill=(79, 140, 255), width=max(int(2 * scale), 1))

    # 设备：和画布一样，圆底（运行中绿、启动中黄、停止灰）+ 白色字形
    cache = {}
    circle_fill = {"running": (46, 194, 79, 255), "starting": (232, 179, 60, 255)}
    for dev in devices:
        key = icon_key(dev)
        path = icon_file(dev)
        cx, cy = sx(dev["x"]), sy(dev["y"])
        r = icon_px / 2
        status = dev.get("status")
        fill = circle_fill.get(status, (111, 111, 111, 255))
        ck = (key, status, icon_px)
        if ck not in cache:
            k4 = 4
            side = icon_px * k4
            big = Image.new("RGBA", (side, side), (0, 0, 0, 0))
            bd = ImageDraw.Draw(big)
            pad = side * 0.045          # 圆比方形略小，和货架图标同比例
            bd.ellipse([pad, pad, side - pad, side - pad], fill=fill)
            if path:
                g = Image.open(path).convert("RGBA").resize(
                    (side, side), Image.LANCZOS)
                big.alpha_composite(g)
            cache[ck] = big.resize((icon_px, icon_px), Image.LANCZOS)
        icon = cache[ck]
        img.paste(icon, (int(cx - r), int(cy - r)), icon)
        text = dev.get("name", "")
        tw = d.textlength(text, font=name_font)
        d.text((sx(dev["x"]) - tw / 2, sy(dev["y"]) + icon_px / 2 + 4),
               text, fill=(30, 30, 30), font=name_font)

    # 接口名
    kind_prefix = {"switch": ("GE1/0/", 1),
                   "cloud": ("Ethernet0/0/", 0), "pc": ("GE1/0/", 0),
                   "ap": ("MultiGE0/0/", 0), "ac": ("GE0/0/", 1),
                   "usg": ("GE0/0/", 0), "sta": ("Wlan0/0/", 0),
                   "ce": ("GE1/0/", 1)}
    for l in links:
        a, b = by_id.get(l["a"]), by_id.get(l["b"])
        if not a or not b:
            continue
        for dev, port, other in ((a, l["a_port"], b), (b, l["b_port"], a)):
            if dev["type"] == "router":
                st = (dev.get("icon") or "").lower()
                md = (dev.get("model") or "").upper()
                if st == "ar" or md.startswith("AR"):
                    pref, first = "GE0/0/", 0
                elif st == "ne" or md.startswith("NE"):
                    pref, first = "GE0/7/", 0
                else:
                    pref, first = "GE3/0/", 0
            else:
                pref, first = kind_prefix.get(dev["type"], ("GE0/0/", 0))
            iface = f"{pref}{first + port}"
            dx, dy = other["x"] - dev["x"], other["y"] - dev["y"]
            dist = max((dx * dx + dy * dy) ** 0.5, 1)
            ux, uy = dx / dist, dy / dist
            px = sx(dev["x"]) + ux * icon_px * 0.9 - uy * icon_px * 0.22
            py = sy(dev["y"]) + uy * icon_px * 0.9 + ux * icon_px * 0.22
            d.text((px, py), iface, fill=(120, 120, 120), font=port_font)

    # 文字标注
    for t in topo.get("texts") or []:
        d.text((sx(t.get("x", 0)), sy(t.get("y", 0))), t.get("text", ""),
               fill=(31, 58, 86), font=_font(max(int(14 * scale), 10)))

    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    img.save(p, "PNG")
    return p
