#!/usr/bin/env python3
"""把 AI 生成的星空视频帧转成 ESP32 待机屏保素材。

输入:  .tmp/starry-screensaver/frames/f_*.png  (240x240 RGB, ffmpeg 抽帧)
输出:  .tmp/starry-screensaver/stars.bin
       前 32 字节 = 16 色 RGB565 调色板 (小端), 之后每帧 240*240/2 = 28800 字节 4bit 索引
       全局共用一套调色板, 循环播放时颜色不跳。

固件侧: fopen("/spiffs/stars.bin"), 读 32B 调色板, 每帧读 28800B, 自定义 4bit->RGB565 解码到 canvas。

用法: server/.venv/Scripts/python.exe tools/gen_starry_frames.py
"""
from __future__ import annotations

import struct
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / ".tmp" / "starry-screensaver" / "frames"
OUT = ROOT / ".tmp" / "starry-screensaver" / "stars.bin"
PREVIEW = ROOT / ".tmp" / "starry-screensaver" / "preview" / "quantized.png"

W = H = 240
FRAME_COUNT = 24
PALETTE_SIZE = 16

# AI 生成图左上角有约 29x17 的浅色水印, 用纯黑覆盖 (那里本来就是深空背景)
WM_X0, WM_Y0, WM_X1, WM_Y1 = 0, 0, 34, 22

# 星空原始图 99% 像素亮度 < 30, 直接量化会把 16 色全浪费在近黑档。
# 先把暗部压死、把星星/流星的高光拉开到 0..255, 再量化才能保留亮度层次。
LUT = []
for v in range(256):
    if v < 24:
        LUT.append(v // 2)                       # 深空背景压黑
    else:
        LUT.append(min(255, int((v - 24) * 255 / 176)))  # 星星/流星拉开


def rgb565(r: int, g: int, b: int) -> int:
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


def remove_watermark(im: Image.Image) -> Image.Image:
    px = im.load()
    for y in range(WM_Y0, WM_Y1):
        for x in range(WM_X0, WM_X1):
            px[x, y] = (2, 3, 10)   # 与周围深空底色一致
    return im


def stretch(im: Image.Image) -> Image.Image:
    return im.point(LUT * 3)


def main() -> None:
    files = sorted(SRC.glob("f_*.png"))
    if not files:
        raise SystemExit(f"没有找到帧: {SRC}")

    # 均匀取 FRAME_COUNT 帧
    picked = [files[round(i * (len(files) - 1) / (FRAME_COUNT - 1))] for i in range(FRAME_COUNT)]
    frames = [stretch(remove_watermark(
        Image.open(f).convert("RGB").resize((W, H), Image.LANCZOS))) for f in picked]

    # 固定 16 色调色板: 星星/流星只占 <1% 像素, MEDIANCUT 按数量分箱会
    # 把全部色阶分给深空背景, 星星全糊成一档。手工按亮度梯度分配 4 档深空 +
    # 6 档蓝 + 4 档亮星 + 2 档暖色星, 循环播放时颜色也绝不跳。
    palette_rgb = [
        (2, 3, 10), (4, 8, 20), (6, 12, 30), (9, 18, 45),      # 深空 0-3
        (14, 28, 65), (20, 42, 90), (28, 60, 120), (40, 85, 160),  # 蓝 4-7
        (60, 120, 200), (90, 160, 230), (130, 190, 240), (170, 215, 250),  # 亮蓝 8-11
        (210, 235, 255), (255, 255, 255), (255, 220, 170), (180, 230, 220),  # 星 12-15
    ]
    palette_img = Image.new("P", (1, 1))
    palette_img.putpalette([c for rgb in palette_rgb for c in rgb])

    pal = palette_img.getpalette()[: PALETTE_SIZE * 3]
    pal565 = [rgb565(pal[i * 3], pal[i * 3 + 1], pal[i * 3 + 2]) for i in range(PALETTE_SIZE)]

    out = bytearray()
    for c in pal565:
        out += struct.pack("<H", c)

    idx_frames = []
    for f in frames:
        q = f.quantize(palette=palette_img, dither=Image.FLOYDSTEINBERG)
        raw = q.tobytes()  # 每像素 1 字节索引 (0..15)
        idx = bytearray(W * H // 2)
        # 两个相邻像素打包进一个字节: 高 4bit = 左像素, 低 4bit = 右像素
        for y in range(H):
            row = y * W
            for x in range(0, W, 2):
                idx[(row + x) // 2] = (raw[row + x] << 4) | raw[row + x + 1]
        out += idx
        idx_frames.append(bytes(idx))

    OUT.write_bytes(out)
    print(f"写出 {OUT}: {len(out)} 字节 (调色板 32B + {FRAME_COUNT} 帧 x {W*H//2}B)")

    # 反量化预览: 用调色板还原 5 帧, 看 16 色下星空还认不认得出
    prev_sel = [0, 5, 10, 15, 20]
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
    print("调色板 RGB565:", " ".join(f"{c:04X}" for c in pal565))


if __name__ == "__main__":
    main()
