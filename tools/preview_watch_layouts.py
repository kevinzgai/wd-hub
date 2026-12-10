#!/usr/bin/env python3
"""生成"手表屏保"风格的待机页预览（240x240，无眼睛，贴近真机效果）。

参考智能手表 AOD 表盘的经典元素：
  V1 天文表盘（Apple Watch Astronomy）—— 星空 + 超大居中时间
  V2 极简环（Minimal Watch face）   —— 外圈弧形电量环 + 大时间
  V3 模拟指针（Meridian）           —— 圆形表盘 + 时针分针 + 日期窗
  V4 模块化（Modular Compact）      —— 大时间 + 分隔线 + 信息模块

文字全部保留：时间 / 日期 / 状态 / 唤醒提示。背景直接从 stars.bin 解码，和真机一致。

用法: server/.venv/Scripts/python.exe tools/preview_watch_layouts.py
"""
from __future__ import annotations

import math
import struct
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
TMP = ROOT / ".tmp" / "starry-screensaver"
OUT = ROOT / "scripts" / "screenshots" / "watch-layouts.png"

W = H = 240
FONT_BIG = "/c/Windows/Fonts/simhei.ttf"
FONT_CN = "/c/Windows/Fonts/msyh.ttc"

# 真机配色（wb_view.c s_palettes[0]）
INK = (232, 242, 255)
CYAN = (53, 200, 236)
GREEN = (62, 213, 152)
HINT = (175, 198, 224)
DIM = (110, 130, 155)


def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size)


def centered(d: ImageDraw.ImageDraw, text: str, y: int, f, fill, cx: float = W / 2, anchor="ma"):
    box = d.textbbox((0, 0), text, font=f)
    x = cx - (box[2] - box[0]) / 2 - box[0]
    d.text((x, y), text, font=f, fill=fill)


def dim_bg(im: Image.Image, amount: int) -> Image.Image:
    overlay = Image.new("RGBA", im.size, (0, 0, 0, 0))
    ImageDraw.Draw(overlay).rectangle([0, 0, W, H], fill=(0, 0, 0, amount))
    return Image.alpha_composite(im.convert("RGBA"), overlay).convert("RGB")


def base_frame(idx: int = 5) -> Image.Image:
    """直接从 stars.bin 解码——和真机完全一致的 16 色画面（已去水印）。"""
    data = (TMP / "stars.bin").read_bytes()
    pal = []
    for i in range(16):
        c = struct.unpack_from("<H", data, i * 2)[0]
        pal.append((((c >> 11) & 0x1F) << 3, ((c >> 5) & 0x3F) << 2, (c & 0x1F) << 3))
    off = 32 + idx * (W * H // 2)
    raw = data[off:off + W * H // 2]
    im = Image.new("RGB", (W, H))
    px = im.load()
    for y in range(H):
        for x in range(0, W, 2):
            b = raw[(y * W + x) // 2]
            px[x, y] = pal[b >> 4]
            px[x + 1, y] = pal[b & 0x0F]
    return im


# ---- 4 个手表风格布局 ----
def layout_v1(im: Image.Image) -> Image.Image:
    """天文表盘：星空全屏，超大时间居中，日期在上、状态在下。"""
    im = dim_bg(im, 45)
    d = ImageDraw.Draw(im)
    centered(d, "11月02日 周日", 62, font(FONT_CN, 18), CYAN)
    centered(d, "21:34", 82, font(FONT_BIG, 62), INK)
    # 时间下方一条细分隔线
    d.line([58, 158, 182, 158], fill=DIM, width=1)
    centered(d, "无人打扰 · 在线", 168, font(FONT_CN, 15), GREEN)
    centered(d, "按任意键唤醒", 212, font(FONT_CN, 12), HINT)
    return im


def layout_v2(im: Image.Image) -> Image.Image:
    """极简环：外圈弧形电量环（87%）+ 中央大时间 + 底部信息。"""
    im = dim_bg(im, 70)
    d = ImageDraw.Draw(im)
    cx = cy = 120
    r = 104
    # 底环
    d.arc([cx - r, cy - r, cx + r, cy + r], start=0, end=360, fill=(40, 55, 70), width=5)
    # 电量进度弧：从顶部顺时针 87%
    d.arc([cx - r, cy - r, cx + r, cy + r], start=-90, end=-90 + 360 * 0.87, fill=CYAN, width=5)
    centered(d, "87%", 30, font(FONT_CN, 14), CYAN)
    centered(d, "21:34", 84, font(FONT_BIG, 56), INK)
    centered(d, "11月02日 周日", 152, font(FONT_CN, 16), CYAN)
    centered(d, "无人打扰 · 在线", 180, font(FONT_CN, 14), GREEN)
    centered(d, "按任意键唤醒", 202, font(FONT_CN, 12), HINT)
    return im


def layout_v3(im: Image.Image) -> Image.Image:
    """模拟指针：圆形表盘裁切星空 + 刻度 + 时针分针 + 日期窗。"""
    im = dim_bg(im, 35)
    cx = cy = 120
    r = 100
    # 圆形表盘：把星空裁成圆
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).ellipse([cx - r, cy - r, cx + r, cy + r], fill=255)
    disc = Image.composite(im, Image.new("RGB", (W, H), (6, 9, 14)), mask)
    d = ImageDraw.Draw(disc)
    # 外圈双环
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=CYAN, width=2)
    d.ellipse([cx - r + 6, cy - r + 6, cx + r - 6, cy + r - 6], outline=(60, 80, 100), width=1)
    # 12 个刻度
    for i in range(12):
        a = math.radians(i * 30 - 90)
        outer = r - 8
        inner = outer - (10 if i % 3 == 0 else 5)
        x1, y1 = cx + outer * math.cos(a), cy + outer * math.sin(a)
        x2, y2 = cx + inner * math.cos(a), cy + inner * math.sin(a)
        d.line([x1, y1, x2, y2], fill=INK if i % 3 == 0 else DIM, width=2 if i % 3 == 0 else 1)
    # 指针：21:34 → 时针 9 点偏下，分针指向 6.8 分位置
    ha = math.radians((21 % 12 + 34 / 60) * 30 - 90)
    ma = math.radians(34 * 6 - 90)
    d.line([cx, cy, cx + 48 * math.cos(ha), cy + 48 * math.sin(ha)], fill=INK, width=5)
    d.line([cx, cy, cx + 72 * math.cos(ma), cy + 72 * math.sin(ma)], fill=CYAN, width=3)
    d.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], fill=INK)
    # 日期窗（表盘下半，日期+状态合并）
    d.rounded_rectangle([70, 144, 170, 180], radius=6, fill=(6, 9, 14), outline=DIM, width=1)
    centered(d, "11月02日 周日", 146, font(FONT_CN, 13), CYAN)
    centered(d, "无人打扰 · 在线", 164, font(FONT_CN, 12), GREEN)
    # 唤醒提示放表盘下方（圆外），干净不压刻度
    centered(d, "按任意键唤醒", 228, font(FONT_CN, 11), HINT)
    return disc


def layout_v4(im: Image.Image) -> Image.Image:
    """模块化：顶部大时间 + 分隔线 + 三个信息模块 + 底部提示。"""
    im = dim_bg(im, 60)
    d = ImageDraw.Draw(im)
    centered(d, "21:34", 30, font(FONT_BIG, 58), INK)
    d.line([20, 104, 220, 104], fill=CYAN, width=1)
    # 三个模块
    cols = [(20, 96), (96, 144), (144, 220)]
    labels = [("11月02日", CYAN), ("周日", CYAN), ("87%", GREEN)]
    for (x0, x1), (txt, col) in zip(cols, labels):
        d.line([x0, 116, x1, 116], fill=(50, 65, 80), width=1)
        box = d.textbbox((0, 0), txt, font=font(FONT_CN, 14))
        d.text(((x0 + x1 - (box[2] - box[0])) / 2 - box[0], 122), txt, font=font(FONT_CN, 14), fill=col)
    centered(d, "无人打扰 · 在线", 158, font(FONT_CN, 16), GREEN)
    centered(d, "按任意键唤醒", 212, font(FONT_CN, 12), HINT)
    return im


def main() -> None:
    layouts = [
        ("V1 天文表盘", layout_v1),
        ("V2 极简环", layout_v2),
        ("V3 模拟指针", layout_v3),
        ("V4 模块化", layout_v4),
    ]
    cell_w, cell_h = W + 20, H + 46
    canvas = Image.new("RGB", (cell_w * len(layouts), cell_h + 20), (14, 16, 20))
    d = ImageDraw.Draw(canvas)
    f = font(FONT_CN, 15)

    for i, (name, fn) in enumerate(layouts):
        x0 = i * cell_w + 10
        im = fn(base_frame(5))
        canvas.paste(im, (x0, 10))
        d.text((x0, H + 16), name, font=f, fill=(255, 180, 84))

    OUT.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(OUT)
    print(f"预览已保存: {OUT}  ({canvas.width}x{canvas.height})")
    for i, (name, fn) in enumerate(layouts):
        single = OUT.parent / f"watch-{i + 1}.png"
        fn(base_frame(5)).save(single)
        print(f"  {name}: {single}")


if __name__ == "__main__":
    main()
