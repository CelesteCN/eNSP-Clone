"""生成连线光标：蓝色光纤接头（斜 45°，金色插芯，尾纤在后）。

输出：
  assets/fiber_cursor.png   预览
  assets/fiber_cursor.cur   Windows 光标（热点在金色插芯尖端）

.cursor 用 32bpp BMP + AND 掩码手写，Tk 在 Windows 上可以
canvas.config(cursor="@...fiber_cursor.cur") 直接用。
"""
import math
import struct
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
OUT = Path(__file__).resolve().parent / "assets"
PREVIEW = ROOT / "work" / "fiber_cursor_preview.png"
S = 44          # 最终尺寸
K = 10          # 超采样
TIP = (38, 38)  # 插芯尖端（热点）

BLUE = (43, 116, 200, 255)
BLUE_D = (18, 70, 140, 255)
BLUE_L = (122, 176, 240, 255)
GOLD = (232, 196, 74, 255)
GOLD_D = (158, 122, 26, 255)
BOOT = (240, 243, 246, 255)
BOOT_D = (158, 168, 180, 255)
CABLE = (214, 222, 231, 255)


def make():
    img = Image.new("RGBA", (S * K, S * K), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    ux, uy = -math.sqrt(0.5), -math.sqrt(0.5)   # 从尖端往尾部（左上）
    nx, ny = -uy, ux

    def pt(a, b):
        x = TIP[0] + ux * a + nx * b
        y = TIP[1] + uy * a + ny * b
        return (x * K, y * K)

    # 尾纤
    d.line([pt(34, 0), pt(24, 0)], fill=CABLE, width=int(2.8 * K))
    # 白色尾套
    d.polygon([pt(25, -3.6), pt(19.5, -3.6), pt(19.5, 3.6), pt(25, 3.6)],
              fill=BOOT, outline=BOOT_D, width=int(0.7 * K))
    # 蓝色接头本体（细长）
    d.polygon([pt(19.5, -4.8), pt(6.5, -4.8), pt(6.5, 4.8), pt(19.5, 4.8)],
              fill=BLUE, outline=BLUE_D, width=int(0.9 * K))
    # 本体高光
    d.line([pt(18.5, -3.3), pt(7.5, -3.3)], fill=BLUE_L, width=int(1.2 * K))
    # 卡扣（上侧小凸起）
    d.rectangle([pt(15.5, -6.4), pt(10.5, -4.6)], fill=BLUE_D)
    # 金色插芯
    d.polygon([pt(6.5, -2.6), pt(0.5, -2.6), pt(0.5, 2.6), pt(6.5, 2.6)],
              fill=GOLD, outline=GOLD_D, width=int(0.7 * K))
    # 插芯口
    d.line([pt(1.0, -1.8), pt(1.0, 1.8)], fill=GOLD_D, width=int(0.6 * K))
    return img.resize((S, S), Image.LANCZOS)


def save_cur(img, path, hot):
    img = img.convert("RGBA")
    w, h = img.size
    px = img.load()
    xor = bytearray()
    for y in range(h - 1, -1, -1):          # BMP 是自下而上
        row = bytearray()
        for x in range(w):
            r, g, b, a = px[x, y]
            row += bytes((b, g, r, a))
        while len(row) % 4:
            row.append(0)
        xor += row
    # AND 掩码：全透明处为 1
    mask_row_bytes = ((w + 31) // 32) * 4
    andmask = bytearray()
    for y in range(h - 1, -1, -1):
        bits = bytearray(mask_row_bytes)
        for x in range(w):
            if px[x, y][3] < 128:
                bits[x // 8] |= 0x80 >> (x % 8)
        andmask += bits
    bih = struct.pack("<IiiHHIIiiII", 40, w, h * 2, 1, 32, 0,
                      len(xor) + len(andmask), 0, 0, 0, 0)
    data = bih + bytes(xor) + bytes(andmask)
    header = struct.pack("<HHH", 0, 2, 1)   # reserved, type=cursor, count=1
    entry = struct.pack("<BBBBHHII", w % 256, h % 256, 0, 0,
                        hot[0], hot[1], len(data), 22)
    Path(path).write_bytes(header + entry + data)


if __name__ == "__main__":
    icon = make()
    icon.save(OUT / "fiber_cursor.png")
    save_cur(icon, OUT / "fiber_cursor.cur", TIP)
    PREVIEW.parent.mkdir(parents=True, exist_ok=True)
    icon.resize((S * 6, S * 6), Image.LANCZOS).save(PREVIEW)
    print("saved", OUT / "fiber_cursor.cur", icon.size)
