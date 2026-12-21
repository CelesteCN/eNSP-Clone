"""eNSP Clone 应用图标：深墨蓝圆角底，拓扑连线构成的字母 e 与中心活动节点。

沿用桌面界面的墨蓝/白/活动蓝配色，不使用渐变、光晕、紫粉或闪光符号。
按 4 倍超采样绘制并缩小到 512×512 透明圆角 PNG，并导出多尺寸 Windows .ico。
"""
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent / "assets"
OUT.mkdir(parents=True, exist_ok=True)

SIZE = 512
K = 4
S = SIZE * K

TILE = (30, 47, 64, 255)        # #1e2f40 深墨蓝
TILE_EDGE = (52, 78, 102, 255)  # #344e66 细边，白底上不糊边
INK = (242, 246, 250, 255)      # #f2f6fa 拓扑连线与字母 e
ACCENT = (52, 139, 240, 255)    # #348bf0 中心活动节点


def xy(x, y):
    return (x * K, y * K)


def build():
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # 圆角方形底座，留 8px 透明边，缩小后边缘干净
    d.rounded_rectangle([xy(8, 8), xy(SIZE - 8, SIZE - 8)], radius=112 * K,
                        fill=TILE, outline=TILE_EDGE, width=4 * K)

    cx, cy = 256, 256
    r_out = 154          # 外环外半径（Pillow arc 从外边界向内描边）
    stroke = 44
    r_mid = r_out - stroke / 2
    bar_y = 248

    # 字母 e 的外环：右下留开口，平切端面在缩小后仍干净
    d.arc([xy(cx - r_out, cy - r_out), xy(cx + r_out, cy + r_out)],
          start=78, end=398, fill=INK, width=stroke * K)

    # 横杠两端收进外环厚度内（到外环中心线为止），
    # 四个角都落在圆环实体内，外轮廓不会出现凸起。
    half = r_mid
    d.rectangle([xy(cx - half, bar_y - stroke / 2),
                 xy(cx + half, bar_y + stroke / 2)], fill=INK)

    # 中心活动节点：底色隔断压住横杠，仿拓扑图上的在线节点
    d.ellipse([xy(cx - 36, bar_y - 36), xy(cx + 36, bar_y + 36)], fill=TILE)
    d.ellipse([xy(cx - 24, bar_y - 24), xy(cx + 24, bar_y + 24)], fill=ACCENT)

    return img.resize((SIZE, SIZE), Image.Resampling.LANCZOS)


ICO_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64),
             (128, 128), (256, 256)]


if __name__ == "__main__":
    icon = build()
    icon.save(OUT / "app_icon.png")
    icon.save(OUT / "app_icon.ico", format="ICO", sizes=ICO_SIZES)
    print("wrote", OUT / "app_icon.png", icon.size)
    print("wrote", OUT / "app_icon.ico", "sizes=" + ",".join("%d" % s[0] for s in ICO_SIZES))
