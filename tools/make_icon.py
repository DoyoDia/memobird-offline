#!/usr/bin/env python3
"""
生成项目图标

图标是画出来的而不是直接塞一个二进制进仓库，这样谁都能改、能复现。

    python3 tools/make_icon.py

产出：
    assets/icon.png    512×512，README 和文档用
    assets/icon.ico    16/24/32/48/64/128/256 多尺寸，Windows exe 用
    assets/icon-64.png 小尺寸预览，用来检查缩小后还认不认得出

画的是一台吐着纸条的热敏打印机 —— 纸条上那几道横线在 16 像素下会糊成一团，
所以线条特意画得又粗又少，宁可简单也不能糊。
"""

import os

from PIL import Image, ImageDraw

# 和 GUI 同一套配色
BRAND = (37, 99, 235)          # #2563eb
BRAND_DARK = (29, 78, 216)
PAPER = (255, 255, 255)
PAPER_SHADE = (226, 232, 240)
INK = (31, 35, 40)
BODY = (248, 250, 252)

SIZE = 1024                     # 先画大图再缩，边缘更干净


def rounded(draw, box, radius, fill, outline=None, width=0):
    draw.rounded_rectangle(box, radius=radius, fill=fill,
                           outline=outline, width=width)


def draw_icon() -> Image.Image:
    img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # —— 底板 ——
    # 纯色。试过在底部压一道深色想做出层次，结果缩小后是一条突兀的横线，
    # 看着像画错了而不是设计，不如干脆平涂。
    rounded(d, (0, 0, SIZE - 1, SIZE - 1), 224, BRAND)

    # —— 纸条（先画，让机身压住它的下缘）——
    paper_left, paper_right = 300, 724
    paper_top, paper_bottom = 132, 560
    d.rectangle((paper_left, paper_top, paper_right, paper_bottom), fill=PAPER)

    # 撕口：顶边画成锯齿
    tooth = 36
    points = []
    x = paper_left
    up = True
    while x < paper_right:
        points.append((x, paper_top if up else paper_top - 26))
        x += tooth
        up = not up
    points.append((paper_right, paper_top))
    points.append((paper_right, paper_top + 40))
    points.append((paper_left, paper_top + 40))
    d.polygon(points, fill=PAPER)

    # 纸上的内容：少而粗，缩到 16px 也不糊成一片
    line_x0, line_x1 = paper_left + 54, paper_right - 54
    for i, (y, ratio) in enumerate(((236, 1.0), (312, 0.72), (388, 0.88))):
        x1 = line_x0 + (line_x1 - line_x0) * ratio
        rounded(d, (line_x0, y, x1, y + 34), 17, INK)

    # 纸的右边压一道浅灰，做出厚度
    d.rectangle((paper_right - 16, paper_top, paper_right, paper_bottom),
                fill=PAPER_SHADE)

    # —— 机身 ——
    body = (196, 508, 828, 848)
    rounded(d, body, 88, BODY)

    # 出纸口
    rounded(d, (262, 544, 762, 610), 33, INK)

    # 指示灯
    d.ellipse((272, 686, 344, 758), fill=BRAND)
    # 出风口/纹理，两道就够
    for y in (690, 734):
        rounded(d, (400, y, 700, y + 26), 13, PAPER_SHADE)

    return img


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    assets = os.path.join(os.path.dirname(here), "assets")
    os.makedirs(assets, exist_ok=True)

    icon = draw_icon()

    png = os.path.join(assets, "icon.png")
    icon.resize((512, 512), Image.LANCZOS).save(png)
    print("已生成", png)

    small = os.path.join(assets, "icon-64.png")
    icon.resize((64, 64), Image.LANCZOS).save(small)
    print("已生成", small)

    ico = os.path.join(assets, "icon.ico")
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    icon.save(ico, format="ICO", sizes=sizes)
    print("已生成", ico, "尺寸", [s[0] for s in sizes])


if __name__ == "__main__":
    main()
