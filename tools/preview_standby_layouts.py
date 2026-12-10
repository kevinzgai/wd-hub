#!/usr/bin/env python3
"""生成待机页布局方案预览图（240x240，贴近真机效果）。

用真实星空帧做背景，PIL 画眼睛+文字模拟 LVGL 渲染，出 4 个布局版本供挑选。
定稿后把选中的坐标抄进 device/main/wb_view.c 的 build_standby()。

用法: server/.venv/Scripts/python.exe tools/preview_standby_layouts.py
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
TMP = ROOT / ".tmp" / "starry-screensaver"
FRAMES = TMP / "frames"
OUT = ROOT / "scripts" / "screenshots" / "standby-layouts.png"

W = H = 240
FONT_BIG = "/c/Windows/Fonts/simhei.ttf"
FONT_CN = "/c/Windows/Fonts/msyh.ttc"

# 真机配色（wb_view.c s_palettes[0]）
INK = (232, 242, 255)     # 0xE8F2FF 时间
CYAN = (53, 200, 236)     # 0x35C8EC 日期
GREEN = (62, 213, 152)    # 0x3ED598 状态
HINT = (175, 198, 224)    # 0xAFC6E0 提示
EYE_GREY = (200, 208, 218)


def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size)


def centered(d: ImageDraw.ImageDraw, text: str, y: int, f, fill, anchor="ma"):
    """LVGL 的 set_text_align(CENTER)：整行文字按屏幕宽居中。"""
    box = d.textbbox((0, 0), text, font=f)
    x = (W - (box[2] - box[0])) / 2 - box[0]
    d.text((x, y), text, font=f, fill=fill)


def draw_eyes(d: ImageDraw.ImageDraw, cx: float, cy: float, scale: float = 1.0):
    """两只灰度弯月眼（模拟 wb_eyes.c 的眯眼状态）。"""
    span = 56 * scale
    rw = 46 * scale
    rh = 27 * scale
    for sx in (cx - span, cx + span):
        # 眉毛：向上翘的短线
        d.arc([sx - rw, cy - rh - 14 * scale, sx + rw, cy - rh + 8 * scale],
              start=200, end=340, fill=(120, 128, 138), width=max(1, int(3 * scale)))
        # 眼睛：上弧（闭眼弯月）
        d.arc([sx - rw, cy - rh, sx + rw, cy + rh],
              start=195, end=345, fill=EYE_GREY, width=max(2, int(5 * scale)))
        d.arc([sx - rw, cy - rh, sx + rw, cy + rh],
              start=15, end=165, fill=(110, 118, 128), width=max(1, int(2 * scale)))
        # 瞳孔（眯眼时露一点）
        pr = 7 * scale
        px = sx + (6 if sx < cx else -6) * scale
        d.ellipse([px - pr, cy - 6 * scale - pr, px + pr, cy - 6 * scale + pr],
                  fill=(150, 160, 172))
        d.ellipse([px - pr * 0.4, cy - 8 * scale - pr * 0.4,
                   px + pr * 0.4, cy - 8 * scale + pr * 0.4], fill=(235, 240, 245))


def dim_bg(im: Image.Image, amount: int = 90):
    """文字区压暗背景，保证可读性（LVGL 里用半透明黑矩形实现）。"""
    overlay = Image.new("RGBA", im.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    d.rectangle([0, 0, W, H], fill=(0, 0, 0, amount))
    return Image.alpha_composite(im.convert("RGBA"), overlay).convert("RGB")


def base_frame(idx: int = 5) -> Image.Image:
    """直接从 stars.bin 解码——和真机完全一致的 16 色画面（且已去水印）。"""
    import struct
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


# ---- 4 个布局方案 ----
def layout_v1(im: Image.Image) -> Image.Image:
    """经典分层：眼睛在上，时间居中，下面依次日期/状态/提示。"""
    d = ImageDraw.Draw(im)
    draw_eyes(d, 120, 62, 1.0)
    centered(d, "21:34", 108, font(FONT_BIG, 30), INK)
    centered(d, "11月02日 周日", 150, font(FONT_CN, 16), CYAN)
    centered(d, "无人打扰 · 在线", 182, font(FONT_CN, 16), GREEN)
    centered(d, "按任意键唤醒", 214, font(FONT_CN, 12), HINT)
    return im


def layout_v2(im: Image.Image) -> Image.Image:
    """大时钟：72px 时间做主视觉，眼睛缩到顶部，信息压缩到底部。"""
    im = dim_bg(im, 70)
    d = ImageDraw.Draw(im)
    draw_eyes(d, 120, 34, 0.55)
    centered(d, "21:34", 66, font(FONT_BIG, 64), INK)   # 模拟 font_cn_72
    centered(d, "11月02日 周日", 152, font(FONT_CN, 18), CYAN)
    centered(d, "无人打扰 · 在线", 184, font(FONT_CN, 15), GREEN)
    centered(d, "按任意键唤醒", 214, font(FONT_CN, 12), HINT)
    return im


def layout_v3(im: Image.Image) -> Image.Image:
    """上下分区：上半星空+眼睛，下半半透明黑卡放时间信息。"""
    im = dim_bg(im, 55)
    d = ImageDraw.Draw(im)
    draw_eyes(d, 120, 56, 0.9)
    # 下半卡片
    d.rounded_rectangle([12, 118, 228, 228], radius=10, fill=(6, 9, 14), outline=(53, 200, 236), width=1)
    centered(d, "21:34", 126, font(FONT_BIG, 32), INK)
    centered(d, "11月02日 周日", 166, font(FONT_CN, 16), CYAN)
    centered(d, "无人打扰 · 在线", 190, font(FONT_CN, 15), GREEN)
    centered(d, "按任意键唤醒", 210, font(FONT_CN, 12), HINT)
    return im


def layout_v4(im: Image.Image) -> Image.Image:
    """极简对称：眼睛居中偏上，时间紧贴其下，日期状态合并一行，提示最底。"""
    im = dim_bg(im, 45)
    d = ImageDraw.Draw(im)
    draw_eyes(d, 120, 50, 0.85)
    centered(d, "21:34", 104, font(FONT_BIG, 40), INK)
    centered(d, "11月02日 周日 · 无人打扰", 162, font(FONT_CN, 14), CYAN)
    centered(d, "在线", 186, font(FONT_CN, 14), GREEN)
    centered(d, "按任意键唤醒", 214, font(FONT_CN, 12), HINT)
    return im


def main() -> None:
    layouts = [
        ("V1 经典分层", layout_v1),
        ("V2 大时钟", layout_v2),
        ("V3 卡片分区", layout_v3),
        ("V4 极简对称", layout_v4),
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
    for i, (name, _) in enumerate(layouts):
        single = OUT.parent / f"standby-{i+1}.png"
        fn(base_frame(5)).save(single)
        print(f"  {name}: {single}")


if __name__ == "__main__":
    main()
