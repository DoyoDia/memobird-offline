"""
图像 -> 打印机数据

打印机吃的是一个完整的 1bpp BMP 文件（62 字节头 + 像素数据），
下面的实现严格照抄 App 里 cn.memobird.gtx.util.a 和 data.BMPFile 的行为：

  * 每行按 32 位对齐补齐（和标准 BMP 一致）
  * 像素判定用红通道：red < 128 记为 0（黑），否则记为 1（白）
  * 行尾补齐的像素填 1（白）
  * 位序 MSB 优先：bit = 1 << (7 - (i & 7))
  * 调色板 索引0=黑 索引1=白
  * biHeight 写正数，但像素仍按从上到下的顺序排

最后一条是 App 的写法，严格来说不符合 BMP 规范（正 biHeight 应该是自底向上），
但打印机就认这个，所以必须照做，不能"修正"。
"""

import os
import struct
import sys

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:  # pragma: no cover
    raise SystemExit("需要 Pillow：pip install pillow")


BMP_HEADER_SIZE = 62


def row_stride(width: int) -> int:
    """每行像素占多少字节（32 位对齐）。"""
    return ((width + 31) // 32) * 4


def pack_monochrome(image: "Image.Image") -> bytes:
    """
    把图像打包成 1bpp 位图数据（不含 BMP 头）。

    返回长度为 row_stride(width) * height 的字节串。
    """
    width, height = image.size
    rgb = image.convert("RGB")
    pixels = rgb.load()

    stride = row_stride(width)
    out = bytearray(stride * height)

    for y in range(height):
        base = y * stride
        for x in range(width):
            # 和 App 一致：只看红通道
            if pixels[x, y][0] >= 128:
                out[base + (x >> 3)] |= 1 << (7 - (x & 7))
        # 行尾补齐部分填白（置 1）
        for x in range(width, stride * 8):
            out[base + (x >> 3)] |= 1 << (7 - (x & 7))

    return bytes(out)


def build_bmp(image: "Image.Image",
              x_pels_per_meter: int = 0,
              y_pels_per_meter: int = 0,
              reserved1: int = 0,
              reserved2: int = 0) -> bytes:
    """
    生成打印机要的完整 1bpp BMP 字节串。

    后面四个参数对应 App 里 BMPFile 的构造参数。普通图片打印全传 0
    （见 GTX.java:238 和 DoImageSync.java:53），长图分段打印时才会用到。
    """
    width, height = image.size
    stride = row_stride(width)
    pixel_data = pack_monochrome(image)

    bf_size = (((width + 31) // 32) * 32 * height) // 8 + BMP_HEADER_SIZE

    header = b"".join([
        b"BM",
        struct.pack("<I", bf_size),
        struct.pack("<H", reserved1),
        struct.pack("<H", reserved2),
        struct.pack("<I", BMP_HEADER_SIZE),   # bfOffBits
        struct.pack("<I", 40),                # biSize
        struct.pack("<i", width),             # biWidth
        struct.pack("<i", height),            # biHeight（正数，但数据是自上而下）
        struct.pack("<H", 1),                 # biPlanes
        struct.pack("<H", 1),                 # biBitCount
        struct.pack("<I", 0),                 # biCompression
        struct.pack("<I", 0),                 # biSizeImage
        struct.pack("<i", x_pels_per_meter),
        struct.pack("<i", y_pels_per_meter),
        struct.pack("<I", 2),                 # biClrUsed
        struct.pack("<I", 2),                 # biClrImportant
        bytes([0, 0, 0, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF]),  # 调色板：黑, 白
    ])
    assert len(header) == BMP_HEADER_SIZE, len(header)
    return header + pixel_data[:stride * height]


# ------------------------------------------------------------- 预处理

def prepare(image: "Image.Image", width: int, dither: bool = True,
            threshold: int = 128, invert: bool = False) -> "Image.Image":
    """
    把任意图片处理成可以直接送去打印的黑白图。

    width    打印宽度（点）。GO Pro 是 384，HD 机型是 576。
    dither   True 用 Floyd-Steinberg 抖动（照片效果好），
             False 用固定阈值（线稿/文字更干净）。
    threshold  dither=False 时的二值化阈值。
    invert   反色。
    """
    # 带透明通道的先铺白底，否则透明区会被当成黑色
    if image.mode in ("RGBA", "LA", "P"):
        image = image.convert("RGBA")
        canvas = Image.new("RGB", image.size, (255, 255, 255))
        canvas.paste(image, mask=image.split()[-1])
        image = canvas

    image = image.convert("L")

    if image.width != width:
        height = max(1, round(image.height * width / image.width))
        image = image.resize((width, height), Image.LANCZOS)

    if invert:
        image = image.point(lambda v: 255 - v)

    if dither:
        image = image.convert("1")           # Pillow 默认就是 Floyd-Steinberg
    else:
        image = image.point(lambda v: 255 if v >= threshold else 0, mode="1")

    return image.convert("RGB")


def render_text(text: str, width: int, font_path: str = None,
                font_size: int = 24, line_spacing: int = 6,
                margin: int = 8, align: str = "left") -> "Image.Image":
    """
    把文字渲染成图片再打印。

    比用打印机内置字体（TEXT 指令）灵活得多：字体、字号、排版都能控制，
    而且不受 GBK 字符集限制。缺点是数据量大一些。
    """
    font = _load_font(font_path, font_size)

    usable = width - margin * 2
    lines = []
    for paragraph in text.split("\n"):
        if not paragraph:
            lines.append("")
            continue
        lines.extend(_wrap(paragraph, font, usable))

    line_height = font_size + line_spacing
    height = margin * 2 + max(1, len(lines)) * line_height

    image = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(image)

    y = margin
    for line in lines:
        if line:
            if align == "left":
                x = margin
            else:
                text_width = draw.textlength(line, font=font)
                x = (width - text_width) / 2 if align == "center" else width - margin - text_width
            draw.text((x, y), line, font=font, fill=(0, 0, 0))
        y += line_height

    return image


def _wrap(text: str, font, max_width: int) -> list:
    """按像素宽度折行。中英文混排都按字符逐个量，简单但够用。"""
    lines, current = [], ""
    for char in text:
        candidate = current + char
        if font.getlength(candidate) <= max_width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = char
    lines.append(current)
    return lines


def _font_candidates() -> list:
    """
    按平台给出候选字体，优先中文字体。

    Windows 和 macOS 必须单列：PIL 自带的默认字体是点阵的，
    遇到中文会整片变成方块。
    """
    if sys.platform == "win32":
        windir = os.environ.get("WINDIR", r"C:\Windows")
        fonts = os.path.join(windir, "Fonts")
        return [
            os.path.join(fonts, "msyh.ttc"),      # 微软雅黑
            os.path.join(fonts, "msyh.ttf"),
            os.path.join(fonts, "simhei.ttf"),    # 黑体
            os.path.join(fonts, "simsun.ttc"),    # 宋体
            os.path.join(fonts, "arial.ttf"),
        ]
    if sys.platform == "darwin":
        return [
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/STHeiti Medium.ttc",
            "/Library/Fonts/Arial Unicode.ttf",
            "/System/Library/Fonts/Helvetica.ttc",
        ]
    return [
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/arphic/uming.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]


_FONT_CANDIDATES = _font_candidates()


def _load_font(font_path, size):
    if font_path:
        return ImageFont.truetype(font_path, size)
    for candidate in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    # 兜底：PIL 自带的位图字体，中文会变方块
    return ImageFont.load_default()


def available_font() -> str:
    """返回第一个能用的中文字体路径，找不到返回 None。"""
    for candidate in _FONT_CANDIDATES:
        try:
            ImageFont.truetype(candidate, 20)
            return candidate
        except OSError:
            continue
    return None
