#!/usr/bin/env python3
"""把 AI 生成的小狗图转成 ESP32 待机屏保素材（复用 stars.bin 格式）。

输入:  .tmp/puppy-screensaver/<AI 生成的 png>
输出:  .tmp/puppy-screensaver/stars.bin
       前 32 字节 = 16 色 RGB565 调色板 (小端), 之后 24 帧 x 28800 字节 4bit 索引

和星空的区别: 只有一张静态图, 用轻微缩放 + 亮度呼吸做 24 帧循环。
小狗是暖色亮块而时间是白色大字, 所以整体压暗到 62% 保证文字可读。
"""
from __future__ import annotations

import math
import struct
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / ".tmp" / "puppy-screensaver"
OUT = SRC_DIR / "stars.bin"
PREVIEW = SRC_DIR / "preview" / "quantized.png"

W = H = 240
FRAME_COUNT = 24
PALETTE_SIZE = 16

# AI 生成图右下角有 "AI生成 / WORKBUDDY" 水印，用背景深色覆盖
WM_X0, WM_Y0 = 870, 940
BG = (9, 11, 18)
PUPPY_W = 170        # 小狗居中，四周留黑边，像手表 AOD 的暗底图
PUPPY_TOP = 58       # 居中略偏上，脸部对齐时间大字，身体落日期区
DIM = 0.52           # 压暗：白色时间 + 青色日期都要压在小狗上，必须够暗
BREATH_SCALE = 0.022 # 呼吸缩放幅度 ±2.2%
BREATH_LUMA = 0.045  # 呼吸亮度幅度 ±4.5%

# 16 色调色板：暗背景 0-2 / 青光晕 3-6 / 小狗暗部 7-9 / 主体 10-13 / 耳+五官 14-15
PALETTE_RGB = [
    (6, 8, 13), (10, 13, 20), (16, 21, 30),        # 背景
    (22, 58, 68), (35, 100, 112), (70, 150, 160), (115, 195, 205),  # 青光晕
    (95, 62, 34), (150, 105, 58), (195, 150, 92),  # 小狗暗部/轮廓
    (225, 190, 135), (245, 218, 175), (255, 240, 210), (255, 250, 235),  # 主体
    (205, 130, 62), (110, 68, 38),                 # 耳朵 + 鼻子/眼睛
]


def rgb565(r: int, g: int, b: int) -> int:
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


def load_base() -> Image.Image:
    """返回 240x240 底图：小狗缩到 150px 居中偏下，上方留给大字时间。"""
    files = sorted(SRC_DIR.glob("*.png"))
    if not files:
        raise SystemExit(f"没有找到小狗图: {SRC_DIR}")
    im = Image.open(files[0]).convert("RGB")
    px = im.load()
    for y in range(WM_Y0, im.height):
        for x in range(WM_X0, im.width):
            px[x, y] = BG
    puppy = im.resize((PUPPY_W, PUPPY_W), Image.LANCZOS)
    puppy = puppy.point([min(255, int(v * DIM)) for v in range(256)] * 3)
    canvas = Image.new("RGB", (W, H), BG)
    canvas.paste(puppy, ((W - PUPPY_W) // 2, PUPPY_TOP))
    return canvas


def breath_frame(base: Image.Image, i: int) -> Image.Image:
    """只让小狗那块做呼吸缩放/亮度变化，背景和时间区纹丝不动。"""
    ph = 2 * math.pi * i / FRAME_COUNT
    sc = 1.0 + BREATH_SCALE * math.sin(ph)
    luma = 1.0 + BREATH_LUMA * math.sin(ph)
    fw, fh = round(PUPPY_W * sc), round(PUPPY_W * sc)
    puppy = base.crop(((W - PUPPY_W) // 2, PUPPY_TOP,
                       (W + PUPPY_W) // 2, PUPPY_TOP + PUPPY_W))
    if fw != PUPPY_W:
        puppy = puppy.resize((fw, fh), Image.LANCZOS)
    if abs(luma - 1.0) > 1e-3:
        lut = [min(255, int(v * luma)) for v in range(256)]
        puppy = puppy.point(lut * 3)
    canvas = Image.new("RGB", (W, H), BG)
    canvas.paste(puppy, ((W - fw) // 2, PUPPY_TOP + (PUPPY_W - fh) // 2))
    return canvas


def main() -> None:
    base = load_base()
    frames = [breath_frame(base, i) for i in range(FRAME_COUNT)]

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
    print(f"写出 {OUT}: {len(out)} 字节 (调色板 32B + {FRAME_COUNT} 帧 x {W*H//2}B)")

    # 反量化预览 4 帧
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
        canvas.paste(im, (j * W, 0))
        d.text((j * W + 6, H + 6), f"frame {i:02d}", fill=(255, 180, 84))
    PREVIEW.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(PREVIEW)
    print(f"预览: {PREVIEW}")


if __name__ == "__main__":
    main()
