# -*- coding: utf-8 -*-
"""账号选择卡片的高清矢量绘制（PIL 4 倍超采样，圆角与图标无锯齿）。"""
from __future__ import annotations

import os
from PIL import Image, ImageDraw, ImageFont

# 参考图配色：柔和底色 + 细描边 + 白色信封身配品牌色封盖
CARD_STYLE = {
    "QQ":      {"bg": "#E6F0FD", "border": "#C1D5F2", "flap": "#4670D9"},
    "Gmail":   {"bg": "#FCF3CC", "border": "#EAD79B", "flap": "#F1BF42"},
    "YahooJP": {"bg": "#F1EAFD", "border": "#D2C3F2", "flap": "#E9333D"},
    "HotmailJP": {"bg": "#E8F4FD", "border": "#BFDDF3", "flap": "#1694E8"},
}
ACTIVE_BORDER = "#3662E3"
PILL_BORDER = "#DAE0E7"
BTN_BORDER = "#DAE0E7"
TEXT_COLOR = "#2C2F35"
CHEVRON_COLOR = "#6B7280"
DOT_ONLINE = "#58B672"

# 固定几何参数（像素）
CARD_W, CARD_H = 257, 40
ICON_X, ICON_W, ICON_H = 11, 24, 16
PILL_X, PILL_W, PILL_H = 43, 134, 25
DOT_R = 4
DOT_CX = PILL_X + PILL_W + 8 + DOT_R          # 189
BTN_X, BTN_W, BTN_H = DOT_CX + DOT_R + 8, 47, 25  # 201..248
SS = 4  # 超采样倍数

_FONT_CACHE: dict[tuple[int, bool], ImageFont.FreeTypeFont] = {}


def _font(size_px: int, bold: bool = False):
    key = (size_px * SS, bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    windir = os.environ.get("WINDIR", r"C:\Windows")
    fname = "msyhbd.ttc" if bold else "msyh.ttc"
    path = os.path.join(windir, "Fonts", fname)
    try:
        f = ImageFont.truetype(path, size_px * SS)
    except Exception:
        f = ImageFont.load_default()
    _FONT_CACHE[key] = f
    return f


def _rr(d: ImageDraw.ImageDraw, box, radius, fill=None, outline=None, width=1):
    x0, y0, x1, y1 = [v * SS for v in box]
    d.rounded_rectangle((x0, y0, x1, y1), radius=radius * SS, fill=fill,
                        outline=outline, width=max(1, int(width * SS)))


def _draw_centered_text(d: ImageDraw.ImageDraw, box, text, font, fill):
    x0, y0, x1, y1 = box
    bbox = d.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    cx = (x0 + x1) * SS / 2
    cy = (y0 + y1) * SS / 2
    d.text((cx - tw / 2 - bbox[0], cy - th / 2 - bbox[1]), text, font=font, fill=fill)


def _draw_left_vcenter_text(d: ImageDraw.ImageDraw, x_px: float, box_y, text, font, fill):
    """固定左内边距、垂直居中绘制文字，避免短文字在胶囊里左右偏移显得“歪”。"""
    _x0, y0, _x1, y1 = box_y
    bbox = d.textbbox((0, 0), text, font=font)
    th = bbox[3] - bbox[1]
    cy = (y0 + y1) * SS / 2
    d.text((x_px * SS - bbox[0], cy - th / 2 - bbox[1]), text, font=font, fill=fill)


def _fit_text(d: ImageDraw.ImageDraw, text: str, font, max_w_px: float) -> str:
    if d.textlength(text, font=font) <= max_w_px * SS:
        return text
    ell = "…"
    while text and d.textlength(text + ell, font=font) > max_w_px * SS:
        text = text[:-1]
    return text + ell


def _draw_envelope(d: ImageDraw.ImageDraw, provider: str):
    style = CARD_STYLE.get(provider, CARD_STYLE["QQ"])
    x0, y0 = ICON_X, (CARD_H - ICON_H) // 2
    x1, y1 = x0 + ICON_W, y0 + ICON_H
    # 白色信封身（浅灰描边）
    _rr(d, (x0, y0, x1, y1), 1.6, fill="#FFFFFF", outline="#B9C1CE", width=0.8)
    # 底部折痕线（两侧向中间汇合）
    tip_x, tip_y = (x0 + x1) / 2, y0 + ICON_H * 0.70
    d.line(((x0 + 1) * SS, (y1 - 1) * SS, tip_x * SS, tip_y * SS),
           fill="#D2D8E2", width=max(1, int(0.7 * SS)))
    d.line(((x1 - 1) * SS, (y1 - 1) * SS, tip_x * SS, tip_y * SS),
           fill="#D2D8E2", width=max(1, int(0.7 * SS)))
    # 品牌色倒三角封盖（略内缩避免盖住外框）
    d.polygon(((x0 + 0.6) * SS, (y0 + 0.6) * SS, (x1 - 0.6) * SS, (y0 + 0.6) * SS,
               tip_x * SS, tip_y * SS), fill=style["flap"])
    # 封盖下缘白色亮边（参考图的立体分层线）
    d.line(((x0 + 1.2) * SS, (y0 + 1.2) * SS, tip_x * SS, (tip_y + 0.8) * SS, (x1 - 1.2) * SS, (y0 + 1.2) * SS),
           fill="#FFFFFF", width=max(1, int(0.8 * SS)), joint="curve")
    # 顶部细线让封盖边缘利落
    d.line(((x0 + 1) * SS, y0 * SS, (x1 - 1) * SS, y0 * SS), fill="#B9C1CE", width=max(1, int(0.6 * SS)))

    # QQ / Gmail 封盖尖角处的小徽标（参考图细节）
    if provider in ("QQ", "Gmail"):
        bx, by, br = tip_x, tip_y + 0.3, 3.3
        _rr(d, (bx - br, by - br, bx + br, by + br), br,
            fill="#FFFFFF", outline=style["flap"] if provider == "QQ" else "#B58900", width=0.8)
        f = _font(5, bold=True)
        letter = "Q" if provider == "QQ" else "G"
        bbox = d.textbbox((0, 0), letter, font=f)
        d.text((bx * SS - (bbox[2] - bbox[0]) / 2 - bbox[0],
                by * SS - (bbox[3] - bbox[1]) / 2 - bbox[1]),
               letter, font=f, fill=style["flap"] if provider == "QQ" else "#8A6400")


def render_card(provider: str, text: str, dot_color: str = DOT_ONLINE,
                active: bool = False, hover: str | None = None) -> Image.Image:
    """绘制一张完整账号卡片，返回透明背景的 RGBA 图（已降采样到实际尺寸）。"""
    style = CARD_STYLE.get(provider, CARD_STYLE["QQ"])
    W, H = CARD_W * SS, CARD_H * SS
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # 卡片底与描边
    border_col = ACTIVE_BORDER if active else style["border"]
    _rr(d, (0.6, 0.6, CARD_W - 0.6, CARD_H - 0.6), 10,
        fill=style["bg"], outline=border_col, width=1.4 if active else 1.0)

    _draw_envelope(d, provider)

    # 白色下拉胶囊：文字固定左内边距（12px），箭头固定在右侧（距右缘约 11px），左右留白对称不“歪”
    pill_fill = "#F8FAFF" if hover == "pill" else "#FFFFFF"
    py0 = (CARD_H - PILL_H) / 2
    py1 = (CARD_H + PILL_H) / 2
    _rr(d, (PILL_X, py0, PILL_X + PILL_W, py1),
        6.5, fill=pill_fill, outline=PILL_BORDER, width=0.9)
    font = _font(12)
    pad_left = 12
    ax = PILL_X + PILL_W - 14  # 箭头中心
    text_max_w = (ax - 8) - (PILL_X + pad_left)
    shown = _fit_text(d, text, font, text_max_w)
    _draw_left_vcenter_text(d, PILL_X + pad_left, (0, py0, 0, py1), shown, font, TEXT_COLOR)

    # 下拉箭头（干净的两段折线）
    ay = CARD_H / 2
    d.line(((ax - 3.4) * SS, (ay - 1.8) * SS, ax * SS, (ay + 1.8) * SS, (ax + 3.4) * SS, (ay - 1.8) * SS),
           fill=CHEVRON_COLOR, width=max(1, int(1.3 * SS)), joint="curve")

    # 状态圆点
    _rr(d, (DOT_CX - DOT_R, CARD_H / 2 - DOT_R, DOT_CX + DOT_R, CARD_H / 2 + DOT_R), DOT_R, fill=dot_color)

    # 重连按钮
    by0, by1 = (CARD_H - BTN_H) / 2, (CARD_H + BTN_H) / 2
    btn_fill = "#F3F6FB" if hover == "btn" else "#FFFFFF"
    _rr(d, (BTN_X, by0, BTN_X + BTN_W, by1), 6.5, fill=btn_fill, outline=BTN_BORDER, width=0.9)
    _draw_centered_text(d, (BTN_X, by0, BTN_X + BTN_W, by1), "重连", font, "#333942")

    return img.resize((CARD_W, CARD_H), Image.LANCZOS)


FILTER_CHIP_H = 28


def render_filter_chip(text: str = "全部账号", active: bool = False) -> Image.Image:
    """绘制与账号卡片垂直居中对齐的圆角「全部账号」按钮。"""
    font = _font(12)
    tmp = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    d_tmp = ImageDraw.Draw(tmp)
    tw = d_tmp.textlength(text, font=font) / SS
    w = max(78, int(tw + 28))
    W, H = w * SS, FILTER_CHIP_H * SS
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    fill = "#E8F0FF" if active else "#FFFFFF"
    border = "#3662E3" if active else "#D6DFEA"
    tcol = "#1D4ED8" if active else "#475569"
    _rr(d, (0.6, 0.6, w - 0.6, FILTER_CHIP_H - 0.6), 9, fill=fill, outline=border, width=1.2 if active else 1.0)
    _draw_centered_text(d, (0, 0, w, FILTER_CHIP_H), text, font, tcol)
    out = img.resize((w, FILTER_CHIP_H), Image.LANCZOS)
    out.info["w"] = w
    return out
