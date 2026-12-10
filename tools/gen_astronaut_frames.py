#!/usr/bin/env python3
"""把用户给的宇航员线稿图转成 ESP32 待机屏保素材（复用 stars.bin 格式）。

输入:  .tmp/astronaut-screensaver/astronaut.jpg  (350x350 静态 JPEG)
输出:  .tmp/astronaut-screensaver/stars.bin
       32B RGB565 调色板 + 24 帧 x 28800B 4bit 索引

线稿图与原图不同: 大面积纯黑背景 + 细亮线, 压暗太多会糊掉线条;
细线不挡白色大字, 所以只轻微压暗, 靠"漂浮 + 呼吸"做动效。
"""
from __future__ import annotations

import math
import struct
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / ".tmp" / "astronaut-screensaver"
OUT = SRC_DIR / "stars.bin"
PREVIEW = SRC_DIR / "preview" / "quantized.png"

W = H = 240
FRAME_COUNT = 24
PALETTE_SIZE = 16

BG = (8, 8, 10)
BODY_W = 118               # 宇航员缩到 118px，放时间大字下方
BODY_TOP = 118             # 时间区 y=66..138 留空，宇航员从 y=118 起
DIM = 0.94                 # 细线稿几乎不压暗，保住霓虹线条
FLOAT_PX = 2.0             # 漂浮幅度 ±2px
BREATH_SCALE = 0.022       # 呼吸缩放 ±2.2%
BREATH_LUMA = 0.035        # 亮度呼吸 ±3.5%

# 16 色: 黑背景 / 灰蓝线条 / 亮白 / 淡绿面罩 / 暗红点缀
PALETTE_RGB = [
    (8, 8, 10), (14, 14, 18), (22, 22, 28),          # 背景 0-2
    (40, 42, 52), (70, 74, 90), (105, 110, 132), (140, 145, 168),  # 灰蓝线 3-6
    (175, 180, 200), (205, 210, 228), (235, 238, 248), (255, 255, 255),  # 亮线 7-10
    (95, 150, 105), (140, 195, 145), (190, 225, 195),  # 面罩绿 11-13
    (110, 55, 50), (190, 105, 90),                   # 暗红点缀 14-15
]


def rgb565(r, g, b):
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


def load_base() -> Image.Image:
    """返回 240x240 底图：裁掉四周纯黑边，宇航员缩放后放时间下方。"""
    files = sorted(SRC_DIR.glob("*.jpg")) + sorted(SRC_DIR.glob("*.png"))
    if not files:
        raise SystemExit(f"没有找到宇航员图: {SRC_DIR}")
    im = Image.open(files[0]).convert("RGB")
    px = im.load()
    # 找非黑主体 bbox，裁掉浪费的边距
    xs, ys = [], []
    for y in range(im.height):
        for x in range(im.width):
            r, g, b = px[x, y]
            if r + g + b > 60:
                xs.append(x); ys.append(y)
    im = im.crop((min(xs), min(ys), max(xs) + 1, max(ys) + 1))
    # 等比缩到 BODY_W 宽
    bh = round(im.height * BODY_W / im.width)
    im = im.resize((BODY_W, bh), Image.LANCZOS)
    im = im.point([min(255, int(v * DIM)) for v in range(256)] * 3)
    canvas = Image.new("RGB", (W, H), BG)
    canvas.paste(im, ((W - BODY_W) // 2, BODY_TOP))
    return canvas


def float_frame(base: Image.Image, i: int) -> Image.Image:
    """只让宇航员那块漂浮 + 呼吸，文字区纹丝不动。"""
    ph = 2 * math.pi * i / FRAME_COUNT
    dy = FLOAT_PX * math.sin(ph)
    sc = 1.0 + BREATH_SCALE * math.sin(ph + 0.6)
    luma = 1.0 + BREATH_LUMA * math.sin(ph + 1.2)
    body = base.crop(((W - BODY_W) // 2, BODY_TOP, (W + BODY_W) // 2, H))
    fw, fh = round(body.width * sc), round(body.height * sc)
    if fw != body.width:
        body = body.resize((fw, fh), Image.LANCZOS)
    if abs(luma - 1.0) > 1e-3:
        lut = [min(255, int(v * luma)) for v in range(256)]
        body = body.point(lut * 3)
    canvas = Image.new("RGB", (W, H), BG)
    canvas.paste(body, ((W - fw) // 2, round(BODY_TOP + dy)))
    return canvas


def main() -> None:
    base = load_base()
    frames = [float_frame(base, i) for i in range(FRAME_COUNT)]

    pal_img = Image.new("P", (1, 1))
    pal_img.putpalette([c for rgb in PALETTE_RGB for c in rgb])
    pal = pal_img.getpalette()[: PALETTE_SIZE * 3]
    pal565 = [rgb565(pal[i * 3], pal[i * 3 + 1], pal[i * 3 + 2]) for i in range(PALETTE_SIZE)]

    out = bytearray()
    for c in pal565:
        out += struct.pack("<H", c)

    idx_frames = []
    for f in frames:
        q = f.quantize(palette=pal_img, dither=Image.FLOYDSTEINBERG)
        raw = q.tobytes()
        idx = bytearray(W * H // 2)
        for y in range(H):
            row = y * W
            for x in range(0, W, 2):
                idx[(row + x) // 2] = (raw[row + x] << 4) | raw[row + x + 1]
        out += idx
        idx_frames.append(bytes(idx))

    OUT.write_bytes(out)
    print(f"写出 {OUT}: {len(out)} 字节")

    prev_sel = [0, 6, 12, 18]
    canvas = Image.new("RGB", (W * len(prev_sel), H + 26), (8, 8, 12))
    d = ImageDraw.Draw(canvas)
    for j, i in enumerate(prev_sel):
        idx = idx_frames[i]
        im = Image.new("RGB", (W, H))
        p = im.load()
        for y in range(H):
            for x in range(0, W, 2):
                b = idx[(y * W + x) // 2]
                for dx, ci in ((0, b >> 4), (1, b & 0xF)):
                    c = pal565[ci]
                    p[x + dx, y] = (((c >> 11) & 0x1F) << 3, ((c >> 5) & 0x3F) << 2, (c & 0x1F) << 3)
        # 叠文字看可读性
        dd = ImageDraw.Draw(im)
        from PIL import ImageFont
        fb = ImageFont.truetype(r"C:\Windows\Fonts\arialbd.ttf", 52)
        bb = dd.textbbox((0, 0), "21:34", font=fb)
        dd.text(((W - (bb[2] - bb[0])) // 2, 62), "21:34", font=fb, fill=(235, 240, 245))
        canvas.paste(im, (j * W, 0))
        d.text((j * W + 6, H + 6), f"frame {i:02d}", fill=(255, 180, 84))
    PREVIEW.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(PREVIEW)
    print(f"预览: {PREVIEW}")


if __name__ == "__main__":
    main()
