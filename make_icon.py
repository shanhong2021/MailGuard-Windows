# -*- coding: utf-8 -*-
"""生成应用图标：渐变圆角底板 + 信封 + 四分类色点，输出 ICO 与 PNG。"""
from __future__ import annotations

import os
from PIL import Image, ImageDraw, ImageFilter

ROOT = os.path.dirname(os.path.abspath(__file__))
S = 2048  # 超采样画布


def rounded_mask(size: int, radius: int) -> Image.Image:
    m = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(m)
    d.rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
    return m


def make_icon() -> tuple[str, str]:
    # 背景渐变
    grad = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    px = grad.load()
    top = (79, 140, 255)
    bottom = (37, 70, 216)
    for y in range(S):
        t = y / (S - 1)
        r = int(top[0] + (bottom[0] - top[0]) * t)
        g = int(top[1] + (bottom[1] - top[1]) * t)
        b = int(top[2] + (bottom[2] - top[2]) * t)
        for x in range(S):
            px[x, y] = (r, g, b, 255)
    # 斜向高光
    glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((-300, -450, 1500, 900), fill=(255, 255, 255, 45))
    glow = glow.filter(ImageFilter.GaussianBlur(180))
    grad = Image.alpha_composite(grad, glow)
    grad.putalpha(rounded_mask(S, 440))

    # 阴影
    canvas = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    shadow.paste((12, 26, 86, 95), (0, 0, S, S), rounded_mask(S, 440))
    shadow = shadow.filter(ImageFilter.GaussianBlur(55))
    canvas.alpha_composite(shadow, (0, 70))
    canvas.alpha_composite(grad)

    d = ImageDraw.Draw(canvas)
    # 信封主体（带轻阴影）
    env_shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(env_shadow).rounded_rectangle((430, 680, 1618, 1440), radius=100, fill=(12, 30, 90, 80))
    env_shadow = env_shadow.filter(ImageFilter.GaussianBlur(35))
    canvas.alpha_composite(env_shadow, (0, 35))
    d = ImageDraw.Draw(canvas)
    d.rounded_rectangle((430, 650, 1618, 1410), radius=100, fill=(255, 255, 255, 255))
    # 信封折盖
    d.polygon([(450, 730), (1024, 1130), (1598, 730)], fill=(232, 240, 255, 255))
    d.line([(450, 730), (1024, 1130), (1598, 730)], fill=(196, 214, 248, 255), width=22, joint="curve")
    d.line([(430, 1380), (830, 1060)], fill=(226, 234, 250, 255), width=18)
    d.line([(1618, 1380), (1218, 1060)], fill=(226, 234, 250, 255), width=18)

    # 四分类色点：码(靛蓝) 白(青绿) 灰(琥珀) 黑(红)
    colors = [(79, 70, 229), (13, 148, 136), (245, 158, 11), (239, 68, 68)]
    centers = [740, 930, 1120, 1310]
    for cx, col in zip(centers, colors):
        r = 56
        d.ellipse((cx - r - 8, 1200 - r - 8, cx + r + 8, 1200 + r + 8), fill=(255, 255, 255, 255))
        d.ellipse((cx - r, 1200 - r, cx + r, 1200 + r), fill=col + (255,))

    ico_path = os.path.join(ROOT, "MailGuard.ico")
    png_path = os.path.join(ROOT, "MailGuard_icon.png")
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    frames = [canvas.resize(sz, Image.Resampling.LANCZOS) for sz in sizes]
    frames[-1].save(ico_path, format="ICO", sizes=sizes)
    canvas.resize((512, 512), Image.Resampling.LANCZOS).save(png_path, format="PNG")
    return ico_path, png_path


if __name__ == "__main__":
    print(make_icon())
