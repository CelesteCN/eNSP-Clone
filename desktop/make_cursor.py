"""生成连线时的鼠标图：蓝色 RJ45 水晶头（金色针脚 + 一小段网线）。

eNSP 连线光标就是一个水晶头；这里画 36px，4 倍超采样再缩小。
光标热点在针脚那头（anchor="s"），点哪儿线就落在哪儿。
"""
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent / "assets"
OUT.mkdir(parents=True, exist_ok=True)
S = 44          # 导出尺寸（比 eNSP 那个略大一点，好点）
K = 8
W = S * K

BLUE = (33, 112, 205, 255)
BLUE_D = (18, 74, 148, 255)
BLUE_L = (86, 153, 232, 255)
GOLD = (232, 196, 74, 255)
GOLD_D = (176, 138, 32, 255)
GRAY = (226, 231, 237, 255)
GRAY_D = (150, 160, 172, 255)


def P(x, y):
    return (x * K, y * K)


img = Image.new("RGBA", (W, W), (0, 0, 0, 0))
d = ImageDraw.Draw(img)

# 网线（上面一小段，带阴影）
d.line([P(18, 1), P(18, 9)], fill=GRAY_D, width=int(5.2 * K))
d.line([P(18, 1), P(18, 9)], fill=GRAY, width=int(3.6 * K))

# 卡扣
d.rounded_rectangle([P(14, 6), P(22, 10)], radius=1 * K,
                    fill=GRAY, outline=GRAY_D, width=1 * K)

# 水晶头本体
d.rounded_rectangle([P(9, 8), P(27, 28)], radius=2.5 * K,
                    fill=BLUE, outline=BLUE_D, width=1 * K)
# 高光
d.rounded_rectangle([P(11, 10), P(15, 26)], radius=1.5 * K, fill=BLUE_L)
# 侧面暗部
d.line([P(24, 10), P(24, 26)], fill=BLUE_D, width=int(1.2 * K))

# 金色针脚块
d.rounded_rectangle([P(10, 27), P(26, 33)], radius=1 * K,
                    fill=GOLD, outline=GOLD_D, width=1 * K)
for x in (14, 18, 22):
    d.line([P(x, 28), P(x, 32)], fill=GOLD_D, width=int(0.9 * K))

img.resize((S, S), Image.LANCZOS).save(OUT / "cursor_plug.png")
print("saved", OUT / "cursor_plug.png")
