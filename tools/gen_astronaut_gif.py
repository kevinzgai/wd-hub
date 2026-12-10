#!/usr/bin/env python3
"""从用户给的真 GIF 逐帧提取，转成 ESP32 待机屏保 stars.bin。

输入:  C:/Users/Administrator/Downloads/203526qre64haq3ccoobqi.gif
       (350x350, 173 帧, 2.88s 一轮, 宇航员翻转 + 星星闪烁)
输出:  .tmp/astronaut-screensaver/stars.bin (24 帧真逐帧, 非伪造动效)

做法: 173 帧均匀抽 24 帧; 统一用全集 bbox 裁剪 (避免逐帧裁导致画面跳动),
等比缩到 118px 放时间下方; 量化到固定 16 色 RGB565 调色板。
"""
from __future__ import annotations

import struct
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
GIF = Path(r"C:\Users\Administrator\Downloads\203526qre64haq3ccoobqi.gif")
SRC_DIR = ROOT / ".tmp" / "astronaut-screensaver"
OUT = SRC_DIR / "stars.bin"
PREVIEW = SRC_DIR / "preview" / "gif-quantized.png"

W = H = 240
FRAME_COUNT = 24
PALETTE_SIZE = 16

BG = (8, 8, 10)
BODY_W = 90                # 缩小到 90px，放右下角给文字让位
BODY_X = 142               # 右下角 x 起点，左侧留给日期/状态/提示
BODY_TOP = 146
DIM = 0.94                 # 细线稿轻压暗，保住霓虹色

# 16 色: 黑背景 / 灰蓝线 / 亮白 / 面罩绿 / 霓虹青粉橙
PALETTE_RGB = [
    (8, 8, 10), (15, 15, 20), (24, 24, 30),           # 背景 0-2
    (42, 46, 58), (75, 80, 96), (110, 116, 138), (145, 150, 172),  # 灰蓝线 3-6
    (180, 185, 205), (212, 216, 232), (242, 244, 250), (255, 255, 255),  # 亮线 7-10
    (95, 150, 105), (145, 195, 150), (195, 228, 198),  # 面罩绿 11-13
    (70, 175, 180), (230, 120, 150),                   # 霓虹青/粉 14-15
]


def rgb565(r, g, b):
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


def load_frames() -> list[Image.Image]:
    im = Image.open(GIF)
    total = im.n_frames
    picked = [round(i * (total - 1) / (FRAME_COUNT - 1)) for i in range(FRAME_COUNT)]

    # 先过一遍所有帧，算全集 bbox（统一裁剪，避免逐帧裁导致抖动）
    all_boxes = []
    for i in range(total):
        im.seek(i)
        px = im.convert("RGB").load()
        xs, ys = [], []
        for y in range(0, im.height, 2):
            for x in range(0, im.width, 2):
                r, g, b = px[x, y]
                if r + g + b > 60:
                    xs.append(x); ys.append(y)
        if xs:
            all_boxes.append((min(xs), min(ys), max(xs) + 1, max(ys) + 1))
    box = (min(b[0] for b in all_boxes), min(b[1] for b in all_boxes),
           max(b[2] for b in all_boxes), max(b[3] for b in all_boxes))
    print(f"GIF {total} 帧, 统一裁剪框 {box}, 抽帧索引 {picked}")

    bh = round((box[3] - box[1]) * BODY_W / (box[2] - box[0]))
    frames = []
    for idx in picked:
        im.seek(idx)
        f = im.convert("RGB").crop(box).resize((BODY_W, bh), Image.LANCZOS)
        f = f.point([min(255, int(v * DIM)) for v in range(256)] * 3)
        canvas = Image.new("RGB", (W, H), BG)
        canvas.paste(f, (BODY_X, BODY_TOP))
        frames.append(canvas)
    return frames


def main() -> None:
    frames = load_frames()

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
    print(f"写出 {OUT}: {len(out)} 字节 (32B + {FRAME_COUNT} x {W*H//2}B)")

    prev_sel = [0, 6, 12, 18]
    canvas = Image.new("RGB", (W * len(prev_sel), H + 26), (8, 8, 12))
    d = ImageDraw.Draw(canvas)
    fb = ImageFont.truetype(r"C:\Windows\Fonts\arialbd.ttf", 52)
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
        dd = ImageDraw.Draw(im)
        bb = dd.textbbox((0, 0), "21:34", font=fb)
        dd.text(((W - (bb[2] - bb[0])) // 2, 62), "21:34", font=fb, fill=(235, 240, 245))
        canvas.paste(im, (j * W, 0))
        d.text((j * W + 6, H + 6), f"gif frame {i:02d}", fill=(255, 180, 84))
    PREVIEW.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(PREVIEW)
    print(f"预览: {PREVIEW}")


if __name__ == "__main__":
    main()
