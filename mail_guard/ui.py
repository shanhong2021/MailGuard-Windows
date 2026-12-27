# -*- coding: utf-8 -*-
"""Tkinter 桌面界面：现代简约四面板、账号状态栏、名单/账号管理、日志与预览。"""
from __future__ import annotations

import json
import os
import queue
import sys
import threading
import tkinter as tk
import webbrowser
from datetime import datetime
from tkinter import filedialog, messagebox, ttk

from . import config
from . import reply as reply_mod
from .classifier import root_domain
from .engine import Engine
from .imap_client import IMAPSession
from .card_style import (render_card, render_filter_chip, CARD_W, CARD_H, FILTER_CHIP_H,
                         PILL_X, PILL_W, BTN_X, BTN_W, DOT_ONLINE)

try:
    import qrcode
    from PIL import Image, ImageTk
except Exception:
    qrcode = None
    Image = None
    ImageTk = None

PANEL_BUTTONS = {
    config.PANEL_CODE: (config.CAT_WHITE, config.CAT_GREY, config.CAT_BLACK),
    config.PANEL_WHITE: (config.CAT_GREY, config.CAT_BLACK, config.CAT_CODE),
    config.PANEL_GREY: (config.CAT_WHITE, config.CAT_BLACK, config.CAT_CODE),
    config.PANEL_JUNK: (config.CAT_WHITE, config.CAT_GREY, config.CAT_CODE),
}

# 四个面板均支持勾选后删除选中邮件（必须勾选 + 二次确认，不提供整箱无差别清空）
CLEARABLE_PANELS = tuple(config.PANELS)

CAT_STYLE = {
    config.CAT_CODE: ("#4F46E5", "#EEF2FF"),
    config.CAT_WHITE: ("#0D9488", "#E6F7F4"),
    config.CAT_GREY: ("#B45309", "#FEF3C7"),
    config.CAT_BLACK: ("#DC2626", "#FEE2E2"),
}

BG = "#EEF2F8"
CARD = "#FFFFFF"
BORDER = "#E2E8F0"
TEXT = "#1E293B"
MUTED = "#64748B"
PRIMARY = "#2563EB"
FONT = ("Microsoft YaHei UI", 10)
FONT_B = ("Microsoft YaHei UI", 10, "bold")
FONT_TITLE = ("Microsoft YaHei UI", 16, "bold")


def fetch_android_release() -> tuple[str, str] | None:
    """读取安卓版 GitHub 最新 Release，返回 (版本号, APK 直链)。失败返回 None。"""
    import urllib.request
    try:
        req = urllib.request.Request(config.ANDROID_RELEASE_API, headers={"User-Agent": config.APP_NAME})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        tag = str(data.get("tag_name") or "").strip()
        assets = data.get("assets") or []
        apk_url = ""
        for asset in assets:
            if asset.get("name") == config.ANDROID_APK_ASSET:
                apk_url = asset.get("browser_download_url", "")
                break
        if not apk_url:
            for asset in assets:
                if str(asset.get("name", "")).lower().endswith(".apk"):
                    apk_url = asset.get("browser_download_url", "")
                    break
        if not apk_url:
            apk_url = data.get("html_url") or config.ANDROID_DOWNLOAD_URL
        return (tag, apk_url) if tag else None
    except Exception:
        return None


def icon_file() -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, "MailGuard.ico")


def chip_style(provider: str, shade: int) -> tuple[str, str]:
    preset = config.PROVIDERS.get(provider, config.PROVIDERS["QQ"])
    return preset["color"], preset["bg_shades"][shade % len(preset["bg_shades"])]


def draw_round(canvas, x1, y1, x2, y2, r, fill, outline="", width=1):
    r = max(1.0, min(float(r), (x2 - x1) / 2 - 1, (y2 - y1) / 2 - 1))
    pts = [
        x1 + r, y1, x1 + r, y1, x2 - r, y1, x2 - r, y1,
        x2, y1, x2, y1 + r, x2, y1 + r, x2, y2 - r, x2, y2 - r,
        x2, y2, x2 - r, y2, x2 - r, y2, x1 + r, y2, x1 + r, y2,
        x1, y2, x1, y2 - r, x1, y2 - r, x1, y1 + r, x1, y1 + r, x1, y1,
    ]
    return canvas.create_polygon(pts, smooth=True, splinesteps=18, fill=fill, outline=outline, width=width)


class RoundedButton(tk.Canvas):
    """圆角扁平按钮（Canvas 绘制，无第三方依赖）。"""

    def __init__(self, master, text: str, command=None, width: int = 110, height: int = 34,
                 fg: str = "#273449", bg: str = "#FFFFFF", hover: str | None = None,
                 border: str = "#D7DFEC", bold: bool = False, radius: int = 9, font_size: int = 10):
        super().__init__(master, width=width, height=height, bg=master["bg"],
                         highlightthickness=0, bd=0, cursor="hand2")
        self._text = text
        self._cmd = command
        self._fg, self._bg = fg, bg
        self._hover = hover or bg
        self._border = border
        self._radius = radius
        self._font = ("Microsoft YaHei UI", font_size, "bold" if bold else "normal")
        self._enabled = True
        self._draw()
        self.bind("<Enter>", lambda _=None: self._on_hover(True))
        self.bind("<Leave>", lambda _=None: self._on_hover(False))
        self.bind("<Button-1>", lambda _=None: self._click())

    def _draw(self, bg: str | None = None):
        self.delete("all")
        fill = bg or (self._bg if self._enabled else "#EEF1F5")
        fg = self._fg if self._enabled else "#A8B0BD"
        bd = self._border if self._enabled else "#E5E9F0"
        w, h = int(self["width"]), int(self["height"])
        r = max(2, min(self._radius, h / 2 - 1, w / 2 - 1))
        x1, y1, x2, y2 = 1.0, 1.0, w - 1.0, h - 1.0
        # 单条平滑多边形绘制圆角矩形，避免四段圆弧+描边产生的接缝/毛刺
        pts = [
            x1 + r, y1, x1 + r, y1, x2 - r, y1, x2 - r, y1,
            x2, y1, x2, y1 + r, x2, y1 + r, x2, y2 - r, x2, y2 - r,
            x2, y2, x2 - r, y2, x2 - r, y2, x1 + r, y2, x1 + r, y2,
            x1, y2, x1, y2 - r, x1, y2 - r, x1, y1 + r, x1, y1 + r, x1, y1,
        ]
        self.create_polygon(pts, smooth=True, splinesteps=18, fill=fill, outline=bd, width=1)
        self.create_text((w / 2, h / 2), text=self._text, fill=fg, font=self._font)

    def _on_hover(self, entering: bool):
        if self._enabled:
            self._draw(self._hover if entering else None)

    def _click(self):
        if self._enabled and self._cmd:
            self._cmd()

    def set_text(self, text: str):
        self._text = text
        self._draw()

    def set_enabled(self, enabled: bool):
        self._enabled = enabled
        self.configure(cursor="hand2" if enabled else "arrow")
        self._draw()

    def set_colors(self, fg: str = None, bg: str = None, hover: str = None, border: str = None):
        if fg:
            self._fg = fg
        if bg:
            self._bg = bg
        if hover:
            self._hover = hover
        if border:
            self._border = border
        self._draw()


class MailListView(tk.Canvas):
    """自绘邮件列表：支持复选框、账号彩色标签、行选中与滚动。"""

    COLS = (40, 156, 188, 0, 116)  # 0 = stretch
    HEADERS = ("", "邮箱账号", "发件人", "主题", "时间")
    ROW_H = 40
    HEAD_H = 36

    def __init__(self, master, on_select=None, on_toggle_check=None):
        super().__init__(master, bg=CARD, highlightthickness=1, highlightbackground=BORDER, bd=0,
                         yscrollincrement=self.ROW_H)
        self.items: list = []
        self.selected = -1
        self.checked: set[int] = set()
        # 范围勾选锚点：Shift+点击时从该行到点击行连续勾选/取消
        self._anchor: int | None = None
        self.empty_hint = "暂无邮件"
        self.on_select = on_select
        self.on_toggle_check = on_toggle_check
        self._redraw_job = None
        self._in_redraw = False
        self.scroll = ttk.Scrollbar(master, orient="vertical", command=self._scroll_cmd)
        self.configure(yscrollcommand=self._on_yscroll)
        self.pack(side="left", fill="both", expand=True)
        self.scroll.pack(side="right", fill="y")
        self.bind("<Configure>", lambda _=None: self._schedule_redraw())
        self.bind("<MouseWheel>", self._on_wheel)
        self.bind("<Button-1>", self._on_click)

    def _col_bounds(self):
        w = max(self.winfo_width(), 640)
        widths = list(self.COLS)
        fixed = sum(x for x in widths if x)
        widths[3] = max(120, w - fixed - 2)
        bounds, x = [], 0
        for cw in widths:
            bounds.append((x, x + cw))
            x += cw
        return bounds

    @staticmethod
    def same_item(a, b) -> bool:
        # 实时归类时同一封邮件的 UID 可能因 MOVE 变化，按内容特征也能认出是同一封
        return (a.key == b.key or
                (a.account_id, a.sender, a.subject, a.date_str) ==
                (b.account_id, b.sender, b.subject, b.date_str))

    def set_items(self, items: list, keep_state: bool = False):
        old_items, old_selected, old_checked = self.items, self.selected, self.checked
        old_anchor = self._anchor
        scroll = self.yview()[0] if keep_state else 0.0
        self.items = items
        self.selected = -1
        self.checked = set()
        self._anchor = None
        if keep_state:
            keys = {it.key: i for i, it in enumerate(items)}
            identities: dict[tuple, list[int]] = {}
            for i, it in enumerate(items):
                identities.setdefault((it.account_id, it.sender, it.subject, it.date_str), []).append(i)

            def locate(old, old_idx: int) -> int:
                if old.key in keys:
                    return keys[old.key]
                candidates = identities.get((old.account_id, old.sender, old.subject, old.date_str), [])
                if len(candidates) == 1:
                    return candidates[0]
                if candidates:
                    return min(candidates, key=lambda i: abs(i - old_idx))
                return -1

            if 0 <= old_selected < len(old_items):
                self.selected = locate(old_items[old_selected], old_selected)
            if old_anchor is not None and 0 <= old_anchor < len(old_items):
                idx = locate(old_items[old_anchor], old_anchor)
                self._anchor = idx if idx >= 0 else None
            self.checked = {idx for i in old_checked if 0 <= i < len(old_items)
                            for idx in [locate(old_items[i], i)] if idx >= 0}
        self.yview_moveto(scroll)
        self.redraw()

    def toggle_all(self, checked: bool):
        self.checked = set(range(len(self.items))) if checked else set()
        self._anchor = None
        self.redraw()

    def checked_indices(self) -> list[int]:
        return sorted(self.checked)

    def _on_click(self, event):
        y = self.canvasy(event.y)
        if y < self.HEAD_H:
            return
        row = int((y - self.HEAD_H) // self.ROW_H)
        if row < 0 or row >= len(self.items):
            return
        bounds = self._col_bounds()
        in_checkbox = bounds[0][0] <= event.x <= bounds[0][1]
        shift = bool(getattr(event, "state", 0) & 0x0001)
        self.apply_click(row, in_checkbox, shift)

    def apply_click(self, row: int, in_checkbox: bool, shift: bool = False):
        """处理行点击：复选框列切换勾选；Shift+点击从上次点击行到当前行连续勾选/取消；
        点击行本身则选中并预览。单独成函数便于测试。"""
        if not (0 <= row < len(self.items)):
            return
        changed = False
        if shift and self._anchor is not None and 0 <= self._anchor < len(self.items):
            lo, hi = sorted((self._anchor, row))
            # 以点击行当前状态为目标：未勾选→整段勾选，已勾选→整段取消
            if row in self.checked:
                for i in range(lo, hi + 1):
                    self.checked.discard(i)
            else:
                self.checked.update(range(lo, hi + 1))
            changed = True
        elif in_checkbox:
            if row in self.checked:
                self.checked.discard(row)
            else:
                self.checked.add(row)
            self._anchor = row
            changed = True
        else:
            # 选中某行时也记住它，之后按住 Shift 点其它行即可连续勾选
            self._anchor = row
        if not in_checkbox:
            self.selected = row
            if self.on_select:
                self.on_select(self.items[row])
        if changed and self.on_toggle_check:
            self.on_toggle_check()
        self.redraw()

    def _scroll_cmd(self, *args):
        self.yview(*args)
        self._schedule_redraw()

    def _on_yscroll(self, first, last):
        # 只更新滚动条，不在这里触发重绘：redraw 里 delete/scrollregion 都会回调本函数，
        # 若再调度重绘会形成死循环（update_idletasks 永不返回）。
        self.scroll.set(first, last)

    def _on_wheel(self, event):
        step = -1 if getattr(event, "delta", 0) > 0 else 1
        self.yview_scroll(step * 3, "units")
        self._schedule_redraw()
        return "break"

    def _schedule_redraw(self):
        if self._redraw_job is None:
            try:
                self._redraw_job = self.after_idle(self._run_redraw)
            except tk.TclError:
                self._redraw_job = None

    def _run_redraw(self):
        self._redraw_job = None
        self.redraw()

    def redraw(self):
        """只绘制可视区域内的行（虚拟列表），几百上千封邮件也能秒开、滚动不卡。"""
        self._redraw_job = None
        self._in_redraw = True
        try:
            self._redraw()
        finally:
            self._in_redraw = False

    def _redraw(self):
        self.delete("all")
        w = self.winfo_width()
        h = self.winfo_height()
        if w < 100:
            return
        bounds = self._col_bounds()
        total_h = self.HEAD_H + max(len(self.items), 1) * self.ROW_H
        self.configure(scrollregion=(0, 0, w, total_h))
        # 表头
        self.create_rectangle((0, 0, w, self.HEAD_H), fill="#F8FAFD", outline="")
        self.create_line((0, self.HEAD_H, w, self.HEAD_H), fill=BORDER)
        for i, title in enumerate(self.HEADERS):
            if title:
                self.create_text((bounds[i][0] + 10, self.HEAD_H / 2), anchor="w", text=title,
                                 fill=MUTED, font=FONT_B)

        if not self.items:
            hint = getattr(self, "empty_hint", "暂无邮件")
            for i, line in enumerate(hint.split("\n")):
                self.create_text((w / 2, self.HEAD_H + 64 + i * 24), anchor="center", text=line,
                                 fill="#64748B" if i == 0 else MUTED,
                                 font=("Microsoft YaHei UI", 11 if i == 0 else 9,
                                       "bold" if i == 0 else "normal"))
            return

        top = self.canvasy(0)
        first = max(0, int((top - self.HEAD_H) // self.ROW_H))
        visible = max(1, int(max(h, 120) // self.ROW_H)) + 2
        for row in range(first, min(len(self.items), first + visible)):
            self._draw_row(row, w, bounds)

    def _draw_row(self, row: int, w: int, bounds):
        it = self.items[row]
        y0 = self.HEAD_H + row * self.ROW_H
        y1 = y0 + self.ROW_H
        mid = (y0 + y1) / 2
        fg, bg = chip_style(it.provider, it.shade)
        selected = row == self.selected
        checked = row in self.checked
        # 勾选（含 Shift 连续勾选/全选）必须整行变色，否则只有小勾看不出已选中
        if checked and selected:
            row_bg = "#BFD7FF"
        elif checked:
            row_bg = "#D8E7FF"
        elif selected:
            row_bg = "#EAF2FF"
        else:
            row_bg = "#FFFFFF" if row % 2 == 0 else "#FBFCFE"
        self.create_rectangle((0, y0, w, y1), fill=row_bg, outline="")
        if checked:
            self.create_rectangle((0, y0, 4, y1), fill=PRIMARY if selected else "#3B82F6", outline="")
        elif selected:
            self.create_rectangle((0, y0, 3, y1), fill=PRIMARY, outline="")
        self.create_line((0, y1, w, y1), fill="#F0F3F8")
        # 自绘复选框，比字体符号更清晰
        cx = (bounds[0][0] + bounds[0][1]) / 2
        if row in self.checked:
            self.create_rectangle((cx - 8, mid - 8, cx + 8, mid + 8), fill=PRIMARY, outline=PRIMARY)
            self.create_line((cx - 4, mid, cx - 1, mid + 3.5, cx + 4.5, mid - 3.5),
                             fill="#FFFFFF", width=2, capstyle="round", joinstyle="round")
        else:
            self.create_rectangle((cx - 8, mid - 8, cx + 8, mid + 8), fill="#FFFFFF",
                                  outline="#C4CEDB", width=1)
        # 账号列：浅色底 + 彩色类型标签 + 账号标识
        ax0, ax1 = bounds[1]
        self.create_rectangle((ax0 + 4, y0 + 6, ax1 - 4, y1 - 6), fill=bg, outline="")
        tag = config.PROVIDERS.get(it.provider, {}).get("tag", it.provider)
        tag_w = 10 * len(tag) + 14
        self.create_rectangle((ax0 + 9, y0 + 10, ax0 + 9 + tag_w, y1 - 10), fill=fg, outline="")
        self.create_text((ax0 + 9 + tag_w / 2, mid), text=tag, fill="#FFFFFF",
                         font=("Microsoft YaHei UI", 8, "bold"))
        label_x = ax0 + 15 + tag_w
        self.create_text((label_x, mid), anchor="w",
                         text=self._clip(it.account_label, ax1 - label_x - 4, False),
                         fill=fg, font=("Microsoft YaHei UI", 9, "bold"))
        # 发件人 / 主题 / 时间
        sender = it.sender_name or it.sender
        self.create_text((bounds[2][0] + 8, mid), anchor="w",
                         text=self._clip(sender, bounds[2][1] - bounds[2][0] - 14, False),
                         fill=TEXT, font=FONT)
        self.create_text((bounds[3][0] + 8, mid), anchor="w",
                         text=self._clip(it.subject, bounds[3][1] - bounds[3][0] - 14, False),
                         fill=TEXT, font=FONT)
        self.create_text((bounds[4][0] + 6, mid), anchor="w", text=it.date_str[:16],
                         fill=MUTED, font=("Microsoft YaHei UI", 9))

    @staticmethod
    def _clip(text: str, max_px: int, _unused) -> str:
        text = str(text or "")
        limit = max(6, int(max_px / 9))
        return text if len(text) <= limit else text[:limit - 1] + "…"


class Worker(threading.Thread):
    """单线程任务队列：人工操作（加入/删除/重连）优先级高于自动同步，且定时刷新不堆积。"""
    URGENT_KINDS = ("manual", "delete", "scan_account", "stop")
    REFRESH_KINDS = ("startup", "refresh", "auto_refresh")

    def __init__(self, engine: Engine, emit):
        super().__init__(daemon=True)
        self.engine = engine
        self.emit = emit
        self._queue: queue.PriorityQueue = queue.PriorityQueue()
        self._seq = 0
        self._lock = threading.Lock()
        self._stop_flag = False
        self._running_kind: str | None = None

    @staticmethod
    def _priority(kind: str) -> int:
        if kind in Worker.URGENT_KINDS:
            return 0
        if kind in ("folder_view", "folder_list"):
            return 3  # 用户点选自定义文件夹时优先打开
        if kind in ("startup", "panels_only"):
            return 5
        return 9  # 定时刷新排最后

    def submit(self, task: tuple):
        kind = task[0]
        with self._lock:
            if kind in ("refresh", "auto_refresh"):
                # 队列中已有待执行的自动同步时不再重复入队，避免用户操作被无限推后
                queued = [entry[2][0] for entry in self._queue.queue]
                if any(k in self.REFRESH_KINDS for k in queued) or self._running_kind in self.REFRESH_KINDS:
                    return
            self._seq += 1
            self._queue.put((self._priority(kind), self._seq, task))

    def has_urgent(self) -> bool:
        with self._lock:
            return any(entry[0] == 0 for entry in self._queue.queue)

    def stop(self):
        self._stop_flag = True
        with self._lock:
            self._seq += 1
            self._queue.put((0, self._seq, ("stop",)))

    def run(self):
        while not self._stop_flag:
            try:
                _, _, task = self._queue.get(timeout=0.3)
            except queue.Empty:
                continue
            kind = task[0]
            if kind == "stop":
                self._queue.task_done()
                break
            self._running_kind = kind
            self.emit("busy", True)
            try:
                if kind == "auto_refresh":
                    self.engine.auto_refresh()
                elif kind in ("startup", "refresh"):
                    self.engine.scan_all_and_load()
                elif kind == "scan_account":
                    self.engine.rescan_account(task[1])
                elif kind == "panels_only":
                    self.engine.load_panels()
                elif kind == "folder_view":
                    self.engine.load_custom_folder(task[1])
                elif kind == "folder_list":
                    self.engine.list_custom_folders()
                elif kind == "manual":
                    item, target = task[1], task[2]
                    scope = task[3] if len(task) > 3 else "sender"
                    ok = self.engine.manual_action(item, target, scope)
                    self.emit("action_done", (ok, f"加入{config.CATEGORY_SHORT[target]}"))
                elif kind == "delete":
                    n = self.engine.delete_selected(task[1])
                    self.emit("action_done", (True, f"已永久清除 {n} 封邮件"))
            except Exception as exc:
                self.emit("log", ("error", "系统", f"后台任务异常：{exc}"))
            finally:
                self._running_kind = None
                self.emit("busy", False)
                self._queue.task_done()


class App(tk.Tk):
    def __init__(self, storage):
        super().__init__()
        self.storage = storage
        self.title(f"{config.APP_NAME}  v{config.APP_VERSION}")
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        # 高 DPI（如 250% 缩放）下逻辑屏幕较小，留出任务栏与窗口边框余量，避免按钮被挤出屏幕
        w = min(1180, max(900, int(sw * 0.88)))
        h = min(660, max(520, int(sh * 0.78)))
        x = max(8, (sw - w) // 2)
        y = max(8, int((sh - h) * 0.35))
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.minsize(min(900, w), min(520, h))
        self.configure(bg=BG)
        try:
            path = icon_file()
            if os.path.exists(path):
                self.iconbitmap(path)
        except Exception:
            pass

        self.current_panel = config.PANEL_CODE
        self.current_items: dict = {p: [] for p in config.PANELS}
        self.account_filter: str | None = None  # None=全部；"provider:QQ"=该服务商全部；account_id=单账号
        self.provider_combos: dict[str, dict] = {}
        self._account_bar_signature = None
        self.online_status: dict = {}
        self.active_accounts: list = []
        self._busy = False
        self._destroyed = False
        self._log_lines = 0
        self._preview_cache: dict[str, str] = {}
        self._preview_key: str | None = None
        self._pending_panels = None
        self._panels_job = None
        self.custom_folder: str | None = None
        self.custom_items: list = []
        self.custom_folders_by_acc: dict[str, list[str]] = {}
        self._custom_loading = False
        self._folder_reload_queued = False

        def emit(kind, payload=None):
            if not self._destroyed:
                try:
                    self.after(0, lambda: self._handle_emit(kind, payload))
                except Exception:
                    pass

        self.engine = Engine(
            storage,
            lambda lvl, label, msg: emit("log", (lvl, label, msg)),
            lambda cur, tot, txt: emit("progress", (cur, tot, txt)),
            lambda aid, st: emit("status", (aid, st)),
            lambda data: emit("panels", data),
        )
        self.engine.on_extra = lambda kind, payload: emit("extra", (kind, payload))
        self.worker = Worker(self.engine, emit)
        self.engine.should_yield = self.worker.has_urgent
        self.custom_folders_by_acc = {k: list(v) for k, v in self.engine.custom_folders_by_acc.items()}
        self._build_ui()
        self.refresh_account_bar()
        self.switch_panel(config.PANEL_CODE)
        self._refresh_folder_dropdown()
        self.append_log("info", "系统", "软件已启动，名单与已处理 UID 已从本地加载")
        if not storage.get_accounts():
            self.append_log("warn", "系统", "尚未添加邮箱账号，请点击右上角【账号管理】添加（仅使用授权码）")
        else:
            # 先用上次的面板缓存秒开界面，再从网络同步最新邮件（不阻塞启动）
            cached = self.engine.load_cached_panels()
            if cached:
                self._apply_panels(cached)
                self.append_log("info", "系统",
                                f"已恢复上次面板缓存（{sum(len(v) for v in cached.values())} 封），正在后台同步最新邮件…")
            self.worker.submit(("startup",))
        self.worker.start()
        self._schedule_scan()
        import time as _time
        self._last_android_qr_sync = _time.time()
        self._sync_android_release()
        self.bind("<Delete>", self._on_delete_key)
        self.bind("<Control-a>", self._on_select_all_key)
        self.bind("<Control-A>", self._on_select_all_key)
        self.bind("<Control-r>", self._on_reply_key)
        self.bind("<Control-R>", self._on_reply_key)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    def _on_delete_key(self, _=None):
        focus = self.focus_get()
        if isinstance(focus, (tk.Text, tk.Entry, ttk.Entry)):
            return
        if self._can_clear() and len(self.mail_list.checked_indices()) > 0:
            self.on_delete_selected()

    def _can_clear(self) -> bool:
        # 后台同步期间也允许勾选删除：Worker 为单线程队列，会等当前同步完成后串行执行，不会冲突
        return self.custom_folder is not None or self.current_panel in CLEARABLE_PANELS

    def _sync_android_release(self):
        """后台静默同步安卓最新版本；手机端发新版后电脑版二维码自动跟随更新。"""
        def _run():
            info = fetch_android_release()
            if not info or self._destroyed:
                return
            tag, url = info
            old = self.storage.get_settings().get("android_version", "")
            if old == tag and self.storage.get_settings().get("android_download_url") == url:
                return
            self.storage.set_setting("android_version", tag)
            self.storage.set_setting("android_download_url", url)
            if old and old != tag:
                msg = f"检测到安卓版更新 {old} → {tag}，已自动刷新电脑版下载二维码"
            else:
                msg = f"已同步安卓版 {tag} 的最新下载二维码"
            self.after(0, lambda: self.append_log("info", "系统", msg))
        threading.Thread(target=_run, daemon=True).start()

    # ---------- 界面构建 ----------
    def _build_ui(self):
        # 顶部标题栏
        header = tk.Frame(self, bg=CARD, height=62)
        header.pack(fill="x")
        header.pack_propagate(False)
        left = tk.Frame(header, bg=CARD)
        left.pack(side="left", padx=18, pady=8)
        badge = tk.Label(left, text="✉", bg=PRIMARY, fg="white", font=("Segoe UI Symbol", 14, "bold"),
                         width=2, height=1, padx=4, pady=4)
        badge.pack(side="left", padx=(0, 12))
        title_box = tk.Frame(left, bg=CARD)
        title_box.pack(side="left")
        tk.Label(title_box, text=config.APP_NAME, bg=CARD, fg="#0F172A", font=FONT_TITLE).pack(anchor="w")
        tk.Label(title_box, text="验证码 > 白名单 > 黑名单 > 灰名单  ·  只自动识别验证码  ·  人工操作优先",
                 bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 9)).pack(anchor="w", pady=(1, 0))
        right = tk.Frame(header, bg=CARD)
        right.pack(side="right", padx=20)
        self.btn_refresh = RoundedButton(right, "刷新同步", self.manual_refresh_all,
                                         width=104, fg="white", bg=PRIMARY, hover="#1D4ED8", border=PRIMARY, bold=True)
        self.btn_refresh.pack(side="left", padx=5)
        self.btn_rules = RoundedButton(right, "名单管理", self.open_rules_dialog, width=96)
        self.btn_rules.pack(side="left", padx=5)
        self.btn_accounts = RoundedButton(right, "账号管理", self.open_account_dialog, width=96)
        self.btn_accounts.pack(side="left", padx=5)
        self.btn_android = RoundedButton(right, "安卓版下载", self.open_android_dialog, width=106,
                                         fg="#7B3FE4", bg="#F2EAFF", hover="#E6D8FF", border="#7B3FE4", bold=True)
        self.btn_android.pack(side="left", padx=5)
        self.btn_backup = RoundedButton(right, "备份 / 导入", self.show_backup_menu, width=110)
        self.btn_backup.pack(side="left", padx=5)

        # 进度条
        self.progress_row = tk.Frame(self, bg=BG)
        self.progress_label = tk.Label(self.progress_row, text="", bg=BG, fg=PRIMARY, font=("Microsoft YaHei UI", 9))
        self.progress_label.pack(side="left", padx=20, pady=(6, 0))
        self.progress_bar = ttk.Progressbar(self.progress_row, mode="determinate", maximum=100)
        self.progress_bar.pack(side="left", fill="x", expand=True, padx=(10, 20), pady=(6, 2))
        self.progress_row.pack_forget()

        # 账号状态栏
        strip = tk.Frame(self, bg="#FAFBFE", height=48, highlightthickness=1, highlightbackground=BORDER)
        strip.pack(fill="x")
        strip.pack_propagate(False)
        tk.Label(strip, text="账号状态", bg="#FAFBFE", fg=MUTED, font=FONT_B).pack(side="left", padx=(20, 10))
        chip_box = tk.Frame(strip, bg="#FAFBFE")
        chip_box.pack(side="left", fill="both", expand=True, padx=(0, 16))
        self.chip_canvas = tk.Canvas(chip_box, bg="#FAFBFE", height=42, highlightthickness=0)
        self.chip_canvas.pack(side="top", fill="x")
        chip_scroll = tk.Scrollbar(chip_box, orient="horizontal", command=self.chip_canvas.xview,
                                   width=10, bg="#FAFBFE", troughcolor="#EEF2F8", bd=0, highlightthickness=0)
        chip_scroll.pack(side="bottom", fill="x")
        self.chip_frame = tk.Frame(self.chip_canvas, bg="#FAFBFE")
        self.chip_window = self.chip_canvas.create_window((0, 0), window=self.chip_frame, anchor="nw")
        self.chip_frame.bind("<Configure>", lambda _=None: self.chip_canvas.configure(
            scrollregion=self.chip_frame.bbox("all")))
        self.chip_canvas.bind("<MouseWheel>", lambda e: self.chip_canvas.xview_scroll(-1 * (e.delta // 120), "units"))
        self.chip_canvas.configure(xscrollcommand=chip_scroll.set)

        # 主体
        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True, padx=12, pady=8)

        nav = tk.Frame(body, bg=CARD, width=168, highlightthickness=1, highlightbackground=BORDER)
        nav.pack(side="left", fill="y", padx=(0, 12))
        nav.pack_propagate(False)
        tk.Label(nav, text="分类面板", bg=CARD, fg=MUTED, font=FONT_B).pack(anchor="w", padx=14, pady=(14, 8))
        self.nav_buttons: dict[str, RoundedButton] = {}
        for panel in config.PANELS:
            b = RoundedButton(nav, config.PANEL_TITLES[panel], lambda p=panel: self.switch_panel(p),
                              width=140, height=40, fg="#475569", bg="#FFFFFF", hover="#F0F5FF",
                              border="#E5EAF2", bold=True, font_size=10)
            b.pack(padx=12, pady=4)
            self.nav_buttons[panel] = b

        # 自定义文件夹入口：查看被邮箱自身规则分到「朋友」「工作」等文件夹里的邮件
        f_head = tk.Frame(nav, bg=CARD)
        f_head.pack(fill="x", padx=14, pady=(12, 4))
        tk.Label(f_head, text="邮箱文件夹", bg=CARD, fg=MUTED, font=FONT_B).pack(side="left")
        f_reload = tk.Label(f_head, text="刷新", bg=CARD, fg=PRIMARY,
                            font=("Microsoft YaHei UI", 8), cursor="hand2")
        f_reload.pack(side="right")
        f_reload.bind("<Button-1>", lambda _e: self.refresh_folder_list())
        self.folder_var = tk.StringVar(value="选择自定义文件夹…")
        self.folder_combo = ttk.Combobox(nav, textvariable=self.folder_var, state="readonly",
                                         font=("Microsoft YaHei UI", 9), width=18)
        self.folder_combo["values"] = ["选择自定义文件夹…"]
        self.folder_combo.pack(padx=12, pady=(0, 4), fill="x")
        self.folder_combo.bind("<<ComboboxSelected>>", self._on_folder_combo_selected)
        # 禁止滚轮在鼠标悬停时悄悄改选文件夹，避免误触发网络读取
        self.folder_combo.bind("<MouseWheel>", lambda _e: "break")

        tip = tk.Label(
            nav,
            text="规则说明\n• 自动仅识别验证码\n• 其余新邮件自动进灰箱\n• Shift+点击可连续勾选\n• Ctrl+A 全选当前面板\n• 勾选后可删除选中邮件\n• 删除需二次确认，不整箱清空\n• 同发件人加入分类会一并归拢",
            bg="#F8FAFD", fg=MUTED, font=("Microsoft YaHei UI", 9), justify="left", anchor="w",
        )
        tip.pack(fill="x", padx=12, pady=(10, 10), ipadx=8, ipady=8)

        right = tk.Frame(body, bg=BG)
        right.pack(side="left", fill="both", expand=True)

        # 工具栏：左侧标题+分类按钮，右侧全选+删除，绝不互相挤占
        toolbar = tk.Frame(right, bg=CARD, height=50, highlightthickness=1, highlightbackground=BORDER)
        toolbar.pack(fill="x", pady=(0, 8))
        toolbar.pack_propagate(False)
        self.panel_title = tk.Label(toolbar, text="码箱", bg=CARD, fg="#0F172A", font=FONT_TITLE)
        self.panel_title.pack(side="left", padx=(16, 6))
        self.panel_count = tk.Label(toolbar, text="0 封", bg="#EEF2FF", fg=PRIMARY,
                                    font=("Microsoft YaHei UI", 9, "bold"), padx=8, pady=2)
        self.panel_count.pack(side="left", padx=(0, 8))
        self.panel_count.bind("<Button-1>", lambda _=None: self._clear_account_filter())
        self.action_buttons: dict[str, RoundedButton] = {}
        action_frame = tk.Frame(toolbar, bg=CARD)
        action_frame.pack(side="left", padx=(6, 0))
        for cat in (config.CAT_WHITE, config.CAT_GREY, config.CAT_BLACK, config.CAT_CODE):
            fg, bg = CAT_STYLE[cat]
            b = RoundedButton(action_frame, f"加入{config.CATEGORY_SHORT[cat]}",
                              lambda c=cat: self.on_manual_action(c), width=82, height=32,
                              fg=fg, bg=bg, hover="#E2E8F0", border=fg, bold=True, font_size=9)
            b.pack(side="left", padx=3)
            self.action_buttons[cat] = b
        self.btn_reply = RoundedButton(action_frame, "回复邮件", self.on_reply_selected, width=78, height=32,
                                       fg="#1D4ED8", bg="#DBEAFE", hover="#BFDBFE", border="#93C5FD",
                                       bold=True, font_size=9)
        self.btn_reply.pack(side="left", padx=(10, 3))
        self.btn_reply.set_enabled(False)
        # 删除按钮与全选固定靠右（任何面板、任何窗口宽度都不会被挤出视野）
        self.btn_clear = RoundedButton(toolbar, "删除选中邮件", self.on_delete_selected, width=120, height=32,
                                       fg="white", bg="#DC2626", hover="#B91C1C", border="#DC2626", bold=True, font_size=9)
        self.btn_clear.pack(side="right", padx=(4, 14))
        self.var_select_all = tk.BooleanVar(value=False)
        self.chk_all = tk.Checkbutton(toolbar, text="全选", variable=self.var_select_all,
                                      command=self.on_select_all, bg=CARD, fg=TEXT, font=FONT,
                                      activebackground=CARD, bd=0, highlightthickness=0)
        self.chk_all.pack(side="right", padx=(4, 6))
        self.sel_count_label = tk.Label(toolbar, text="", bg=CARD, fg="#1D4ED8",
                                        font=("Microsoft YaHei UI", 9, "bold"))
        self.sel_count_label.pack(side="right", padx=(0, 8))

        # 邮件列表（上）与 预览/日志（下）：分隔条可上下拖动
        main_pane = tk.PanedWindow(right, orient="vertical", bg=BG,
                                   sashwidth=8, sashrelief="flat", sashcursor="sb_v_double_arrow")
        main_pane.pack(fill="both", expand=True, pady=(2, 0))
        list_holder = tk.Frame(main_pane, bg=BG)
        self.mail_list = MailListView(list_holder, on_select=self.on_row_selected,
                                      on_toggle_check=self._on_check_changed)
        main_pane.add(list_holder, stretch="always")

        # 预览 + 日志：分隔条可左右拖动，默认预览占约 68%
        bottom = tk.PanedWindow(main_pane, orient="horizontal", bg=BG,
                                sashwidth=8, sashrelief="flat", sashcursor="sb_h_double_arrow")
        preview_frame = tk.LabelFrame(bottom, text=" 邮件完整正文预览（可滚动查看） ", bg=CARD, fg="#334155",
                                      font=FONT_B, highlightthickness=1, highlightbackground=BORDER, bd=0)
        self.preview = tk.Text(preview_frame, wrap="word", bg=CARD, fg=TEXT, font=FONT,
                               relief="flat", bd=0, padx=12, pady=8, state="disabled")
        self.preview.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        log_frame = tk.LabelFrame(bottom, text=" 运行日志 ", bg=CARD, fg="#334155",
                                  font=FONT_B, highlightthickness=1, highlightbackground=BORDER, bd=0)
        self.log_text = tk.Text(log_frame, wrap="word", bg=CARD, fg=TEXT, font=("Microsoft YaHei UI", 9),
                                relief="flat", bd=0, padx=10, pady=6, state="disabled")
        self.log_text.tag_configure("info", foreground="#334155")
        self.log_text.tag_configure("warn", foreground="#B45309")
        self.log_text.tag_configure("error", foreground="#DC2626")
        self.log_text.tag_configure("ts", foreground="#94A3B8")
        self.log_text.pack(fill="both", expand=True, padx=6, pady=(0, 2))
        log_clear = tk.Button(log_frame, text="清空日志", command=lambda: self._clear_log(),
                              bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 8), bd=0, cursor="hand2")
        log_clear.pack(anchor="e", padx=8, pady=(0, 6))
        bottom.add(preview_frame, stretch="always")
        bottom.add(log_frame, stretch="always")
        main_pane.add(bottom, stretch="always")

        def _init_panes(_=None):
            if main_pane.winfo_width() > 100:
                main_pane.sash_place(0, 0, int(main_pane.winfo_height() * 0.58))
            if bottom.winfo_width() > 100:
                bottom.sash_place(0, int(bottom.winfo_width() * 0.68), 0)
        self.after(250, _init_panes)

        # 底部状态栏
        self.status_label = tk.Label(self, text="准备就绪", bg="#E8EEF9", fg=MUTED,
                                     font=("Microsoft YaHei UI", 9), anchor="w", padx=16, pady=4)
        self.status_label.pack(fill="x", side="bottom")

    # ---------- 事件与信号 ----------
    def _handle_emit(self, kind, payload):
        if kind == "log":
            self.append_log(*payload)
        elif kind == "progress":
            self.on_progress(*payload)
        elif kind == "status":
            self.on_status(*payload)
        elif kind == "panels":
            self.on_panels(payload)
        elif kind == "busy":
            self.on_busy(payload)
        elif kind == "extra":
            sub_kind, sub_payload = payload
            self._on_extra_event(sub_kind, sub_payload)
        elif kind == "action_done":
            ok, info = payload
            if ok:
                self.status_label.config(text=f"操作完成：{info}")
            else:
                self.status_label.config(text=f"操作未完成：{info}（详情见运行日志）")
            if self.custom_folder and not self._folder_reload_queued:
                self._folder_reload_queued = True
                self.after(150, self._submit_folder_reload)

    def on_progress(self, current, total, text):
        self.progress_row.pack(fill="x")
        self.progress_label.config(text=text)
        self.progress_bar["maximum"] = max(1, total)
        self.progress_bar["value"] = current

    def on_busy(self, busy):
        self._busy = busy
        if not busy:
            self.progress_row.pack_forget()
            self.refresh_account_bar()
            self._update_status_message()
        self.btn_refresh.set_enabled(not busy)
        self._refresh_buttons()

    def on_status(self, account_id, state):
        if self.online_status.get(account_id) != state:
            self.online_status[account_id] = state
            self.refresh_account_bar()
            self._update_status_message()

    def append_log(self, level, account_label, message):
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_text.config(state="normal")
        self.log_text.insert("end", f"{ts} ", "ts")
        self.log_text.insert("end", f"[{account_label}] {message}\n", level)
        self.log_text.see("end")
        self._log_lines += 1
        if self._log_lines > 600:
            self.log_text.delete("1.0", "10.0")
            self._log_lines -= 9
        self.log_text.config(state="disabled")

    def _clear_log(self):
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.config(state="disabled")
        self._log_lines = 0

    # ---------- 账号状态栏（按服务商分组下拉） ----------
    def _account_state(self, acc: dict) -> str:
        if not acc.get("enabled", True):
            return "disabled"
        return self.online_status.get(acc["id"], "offline")

    @staticmethod
    def _state_color(state: str) -> str:
        return "#10B981" if state == "online" else ("#94A3B8" if state == "disabled" else "#EF4444")

    def refresh_account_bar(self):
        self.active_accounts = self.storage.get_accounts()
        shades = self.engine.account_shades()
        groups: dict[str, list[dict]] = {}
        for acc in self.active_accounts:
            groups.setdefault(acc.get("provider", "QQ"), []).append(acc)
        signature = tuple(
            (p, tuple((a["id"], a.get("alias", ""), a.get("username", ""), a.get("enabled", True))
                      for a in accs))
            for p, accs in groups.items()
        )
        if signature != self._account_bar_signature:
            self._rebuild_account_bar(groups, shades)
            self._account_bar_signature = signature
        else:
            self._refresh_account_bar_states(groups, shades)
        self.chip_frame.update_idletasks()
        self.chip_canvas.configure(scrollregion=self.chip_frame.bbox("all"))

    def _rebuild_account_bar(self, groups: dict[str, list[dict]], shades: dict):
        for w in self.chip_frame.winfo_children():
            w.destroy()
        self.provider_combos.clear()
        self._all_chip = None
        self._make_filter_chip("全部账号", None)
        if not groups:
            tk.Label(self.chip_frame, text="暂无账号 — 请在【账号管理】中添加 QQ / Gmail / Yahoo 日本 / Hotmail 日本邮箱（仅授权码）",
                     bg="#FAFBFE", fg="#94A3B8", font=("Microsoft YaHei UI", 9)).pack(side="left", padx=6)
            return
        for provider, accs in groups.items():
            meta = config.PROVIDERS.get(provider, {})
            tag = meta.get("tag", provider)
            card = tk.Canvas(self.chip_frame, width=CARD_W, height=CARD_H, bg="#FAFBFE",
                             highlightthickness=0, bd=0)
            var = tk.StringVar()
            info = {
                "frame": card, "var": var, "combo": {"values": []},
                "choices": [], "tag": tag, "dot_color": DOT_ONLINE,
                "active": False, "hover": None, "photo": None,
                "img_item": None, "render_key": None, "menu": None,
            }
            info["img_item"] = card.create_image(0, 0, anchor="nw")
            self.provider_combos[provider] = info
            card.bind("<Button-1>", lambda e, p=provider: self._on_card_click(p, e))
            card.bind("<Motion>", lambda e, p=provider: self._on_card_motion(p, e))
            card.bind("<Leave>", lambda e, p=provider: self._on_card_leave(p))
            card.bind("<MouseWheel>",
                      lambda e: (self.chip_canvas.xview_scroll(-1 * (e.delta // 120), "units"), "break")[1])
            card.pack(side="left", padx=(0, 10), pady=1)
        self._refresh_account_bar_states(groups, shades)

    def _redraw_provider_card(self, info: dict, force: bool = False):
        key = (info["var"].get(), info["dot_color"], info["active"], info["hover"])
        if not force and key == info.get("render_key"):
            return
        info["render_key"] = key
        pil_img = render_card(info["tag"] if info["tag"] in ("QQ", "Gmail", "YahooJP", "HotmailJP") else "QQ",
                              key[0], key[1], active=key[2], hover=key[3])
        photo = ImageTk.PhotoImage(pil_img)
        info["photo"] = photo
        info["frame"].itemconfigure(info["img_item"], image=photo)

    def _card_hit_part(self, event) -> str | None:
        if PILL_X <= event.x <= PILL_X + PILL_W:
            return "pill"
        if BTN_X <= event.x <= BTN_X + BTN_W:
            return "btn"
        return None

    def _on_card_motion(self, provider: str, event):
        info = self.provider_combos.get(provider)
        if not info:
            return
        part = self._card_hit_part(event)
        if part != info.get("hover"):
            info["hover"] = part
            self._redraw_provider_card(info)
        info["frame"].configure(cursor="hand2" if part else "")

    def _on_card_leave(self, provider: str):
        info = self.provider_combos.get(provider)
        if not info:
            return
        info["hover"] = None
        info["frame"].configure(cursor="")
        self._redraw_provider_card(info)

    def _on_card_click(self, provider: str, event):
        info = self.provider_combos.get(provider)
        if not info:
            return
        part = self._card_hit_part(event)
        if part == "btn":
            self.reconnect_provider(provider)
        elif part == "pill":
            self._open_provider_menu(provider)

    def _open_provider_menu(self, provider: str):
        info = self.provider_combos.get(provider)
        if not info:
            return
        if info.get("menu") is not None:
            try:
                info["menu"].unpost()
            except Exception:
                pass
        menu = tk.Menu(self, tearoff=0, bg="#FFFFFF", fg="#1F2937", bd=1, relief="solid",
                       activebackground="#EAF2FF", activeforeground="#1D4ED8",
                       font=("Microsoft YaHei UI", 9))
        current_key = self._selected_filter_key(provider)
        for label, key in info["choices"]:
            prefix = "✓ " if key == current_key else "    "
            menu.add_command(label=prefix + label,
                             command=lambda t=label: self._choose_provider_label(provider, t))
        info["menu"] = menu
        x = info["frame"].winfo_rootx() + PILL_X
        y = info["frame"].winfo_rooty() + CARD_H + 2
        try:
            menu.post(x, y)
        finally:
            self.after(60000, lambda m=menu: self._forget_card_menu(info, m))

    @staticmethod
    def _forget_card_menu(info: dict, menu):
        try:
            if info.get("menu") is menu:
                info["menu"] = None
        except Exception:
            pass

    def _choose_provider_label(self, provider: str, label: str):
        info = self.provider_combos.get(provider)
        if not info:
            return
        info["var"].set(label)
        self._on_provider_selected(provider)

    def _refresh_account_bar_states(self, groups: dict[str, list[dict]], shades: dict):
        for provider, info in self.provider_combos.items():
            accs = groups.get(provider, [])
            choices: list[tuple[str, str]] = [(f"全部 {info['tag']}（{len(accs)}）", "provider:" + provider)]
            for acc in accs:
                # 状态已由胶囊右侧的绿/红/灰圆点展示，文字里不再重复放黑色圆点，避免排版杂乱
                suffix = "" if acc.get("enabled", True) else "（停用）"
                choices.append((f"{self.engine.account_label(acc)}{suffix}", acc["id"]))
            info["choices"] = choices
            info["combo"]["values"] = [text for text, _ in choices]
            keys = [key for _, key in choices]
            desired = self.account_filter if self.account_filter in keys else "provider:" + provider
            idx = keys.index(desired)
            info["var"].set(choices[idx][0])
            if desired.startswith("provider:"):
                states = [self._account_state(a) for a in accs if a.get("enabled", True)]
                color = "#58B672" if states and all(s == "online" for s in states) else (
                    "#EF4444" if "offline" in states else "#9AA4B2")
            else:
                acc = next((a for a in accs if a["id"] == desired), None)
                st = self._state_color(self._account_state(acc)) if acc else "#94A3B8"
                color = "#58B672" if st == "#10B981" else st
            info["dot_color"] = color
            info["active"] = self.account_filter is not None and (
                self.account_filter == "provider:" + provider or self.account_filter in keys[1:])
            self._redraw_provider_card(info)
        self._refresh_all_chip()

    def _make_filter_chip(self, text, account_id):
        pad_y = int((CARD_H - FILTER_CHIP_H) / 2) + 1  # 卡片 pack 的 pady=1，保证与卡片垂直中线完全对齐
        chip = tk.Canvas(self.chip_frame, height=FILTER_CHIP_H, width=90, bg="#FAFBFE",
                         highlightthickness=0, bd=0, cursor="hand2")
        chip.pack(side="left", padx=(2, 12), pady=pad_y)
        self._all_chip = {"canvas": chip, "text": text, "account_id": account_id,
                          "photo": None, "render_key": None, "img_item": chip.create_image(0, 0, anchor="nw")}
        chip.bind("<Button-1>", lambda _=None, aid=account_id: self.set_account_filter(aid))
        self._refresh_all_chip()

    def _refresh_all_chip(self):
        info = getattr(self, "_all_chip", None)
        if not info:
            return
        active = self.account_filter == info["account_id"]
        key = (active, info["text"])
        if info["render_key"] == key:
            return
        info["render_key"] = key
        pil_img = render_filter_chip(info["text"], active)
        info["canvas"].configure(width=pil_img.width, height=pil_img.height)
        photo = ImageTk.PhotoImage(pil_img)
        info["photo"] = photo
        info["canvas"].itemconfigure(info["img_item"], image=photo)

    def _selected_filter_key(self, provider: str) -> str:
        info = self.provider_combos.get(provider)
        if not info:
            return "provider:" + provider
        text = info["var"].get()
        return next((key for label, key in info["choices"] if label == text), "provider:" + provider)

    def _on_provider_selected(self, provider: str):
        self.account_filter = self._selected_filter_key(provider)
        self.refresh_account_bar()
        self._refresh_folder_dropdown()
        self._render_table(keep_selection=True)

    def reconnect_provider(self, provider: str):
        key = self._selected_filter_key(provider)
        self.account_filter = key
        if key.startswith("provider:"):
            for acc in self.active_accounts:
                if acc.get("provider") == provider and acc.get("enabled", True):
                    self.worker.submit(("scan_account", acc["id"]))
        else:
            self.worker.submit(("scan_account", key))
        self.refresh_account_bar()
        self._refresh_folder_dropdown()
        self._render_table(keep_selection=True)

    def _clear_account_filter(self):
        if not self.account_filter:
            return
        self.account_filter = None
        self.refresh_account_bar()
        self._refresh_folder_dropdown()
        self._render_table(keep_selection=True)

    def set_account_filter(self, account_id):
        self.account_filter = None if account_id == self.account_filter else account_id
        self.refresh_account_bar()
        self._refresh_folder_dropdown()
        self._render_table(keep_selection=True)

    def _update_status_message(self):
        accounts = [a for a in self.active_accounts if a.get("enabled", True)]
        online = sum(1 for a in accounts if self.online_status.get(a["id"]) == "online")
        self.status_label.config(
            text=f"账号在线 {online}/{len(accounts)}   ·   数据目录：{self.storage.dir}   ·   名单全局共用，重启不丢"
        )

    # ---------- 面板 ----------
    def manual_refresh_all(self):
        self.worker.submit(("refresh",))
        if self.custom_folder:
            self.worker.submit(("folder_view", self.custom_folder))
        self.refresh_folder_list()

    def refresh_folder_list(self):
        if not [a for a in self.storage.get_accounts() if a.get("enabled", True)]:
            return
        self.worker.submit(("folder_list",))

    def _on_folder_combo_selected(self, _event=None):
        val = self.folder_var.get()
        if val and val != "选择自定义文件夹…":
            self.open_custom_folder(val)

    def _scoped_folder_names(self) -> list[str]:
        """当前账号筛选范围内实际存在的自定义文件夹：
        - 全部账号：所有启用账号自定义文件夹的并集；
        - 全部 QQ / 全部 Gmail 等服务商筛选：该服务商账号自定义文件夹的并集；
        - 单个账号：只列该邮箱自己的自定义文件夹。
        """
        f = self.account_filter
        by_acc = self.custom_folders_by_acc
        if not f:
            return sorted({n for names in by_acc.values() for n in names if n})
        if f.startswith("provider:"):
            provider = f.split(":", 1)[1]
            acc_ids = [a["id"] for a in (self.active_accounts or self.storage.get_accounts())
                       if a.get("provider") == provider and a.get("enabled", True)]
            return sorted({n for aid in acc_ids for n in by_acc.get(aid, []) if n})
        return sorted(set(by_acc.get(f, [])))

    def _refresh_folder_dropdown(self, explicit_names: list[str] | None = None):
        """按当前选中的邮箱刷新自定义文件夹下拉列表；若正在查看的文件夹不属于新邮箱则退回原面板。"""
        if not hasattr(self, "folder_combo"):
            return
        if explicit_names is not None:
            names = [n for n in explicit_names if n]
        else:
            names = self._scoped_folder_names()
        vals = ["选择自定义文件夹…"] + names
        self.folder_combo["values"] = vals
        if self.custom_folder is None:
            self.folder_var.set(vals[0])
        elif self.custom_folder in vals:
            self.folder_var.set(self.custom_folder)
        else:
            prev = self.custom_folder
            self.switch_panel(self.current_panel)
            self.status_label.config(text=f"当前所选邮箱没有文件夹【{prev}】，已返回原面板（请重新选择该邮箱的文件夹）")

    def _set_folder_choices(self, names):
        self._refresh_folder_dropdown(explicit_names=list(names))

    def _on_extra_event(self, kind: str, payload):
        if kind == "folders_map":
            if isinstance(payload, dict):
                self.custom_folders_by_acc = {str(k): list(v) for k, v in payload.items()
                                              if isinstance(v, (list, tuple))}
            self._refresh_folder_dropdown()
        elif kind == "folders":
            # 兼容旧的并集推送：仅在尚未拿到分账号数据时使用，避免把别的邮箱文件夹混进当前账号
            if not self.custom_folders_by_acc:
                self._set_folder_choices(payload)
            else:
                self._refresh_folder_dropdown()
        elif kind == "folder_items":
            folder_name, items = payload
            if self.custom_folder and folder_name == self.custom_folder:
                self.custom_items = list(items)
                self._custom_loading = False
                self._render_table(keep_selection=True)
                self.status_label.config(text=f"文件夹【{folder_name}】已加载 {len(items)} 封邮件（只读展示）")

    def open_custom_folder(self, folder_name: str):
        """切换到某个自定义文件夹视图：展示该文件夹全部邮件（只读加载，不改动服务器分类）。"""
        self.custom_folder = folder_name
        self.custom_items = []
        self._custom_loading = True
        self.folder_var.set(folder_name)
        for b in self.nav_buttons.values():
            b.set_colors(fg="#475569", bg="#FFFFFF", hover="#F0F5FF", border="#E5EAF2")
        self.panel_title.config(text=folder_name)
        self.var_select_all.set(False)
        for b in self.action_buttons.values():
            b.pack_forget()
        for cat in PANEL_BUTTONS[config.PANEL_GREY]:
            self.action_buttons[cat].pack(side="left", padx=4)
        self._render_table(keep_selection=False)
        self.status_label.config(text=f"正在读取文件夹【{folder_name}】…")
        self.worker.submit(("folder_view", folder_name))

    def _submit_folder_reload(self):
        self._folder_reload_queued = False
        if self.custom_folder and not self._destroyed:
            self.worker.submit(("folder_view", self.custom_folder))

    def switch_panel(self, panel):
        self.custom_folder = None
        self._custom_loading = False
        if hasattr(self, "folder_var"):
            self.folder_var.set("选择自定义文件夹…")
        self.current_panel = panel
        for p, b in self.nav_buttons.items():
            b.set_colors(fg="#1D4ED8" if p == panel else "#475569",
                         bg="#DBEAFE" if p == panel else "#FFFFFF",
                         hover="#DBEAFE" if p == panel else "#F0F5FF",
                         border="#93C5FD" if p == panel else "#E5EAF2")
        self.panel_title.config(text=config.PANEL_TITLES[panel])
        self.var_select_all.set(False)
        # 先全部取消再按固定顺序排列，避免 pack_forget/repack 导致按钮顺序随切换漂移
        for b in self.action_buttons.values():
            b.pack_forget()
        for cat in PANEL_BUTTONS[panel]:
            self.action_buttons[cat].pack(side="left", padx=4)
        # 删除按钮位置固定，切到任意面板都不会“消失”
        self._render_table()

    def on_panels(self, data):
        """合并短时间内的多次面板推送（实时归类时每封推送一次），避免主线程被反复重绘拖死。"""
        self._pending_panels = data
        if self._panels_job is None and not self._destroyed:
            self._panels_job = self.after(40, self._apply_pending_panels)

    def _apply_pending_panels(self):
        self._panels_job = None
        data = self._pending_panels
        self._pending_panels = None
        if data is None or self._destroyed:
            return
        self._apply_panels(data)

    def _apply_panels(self, data):
        for p in config.PANELS:
            self.current_items[p] = data.get(p, [])
        self._render_table(keep_selection=True)

    def _items_for(self, panel: str):
        """按当前选中的账号范围返回某个面板的邮件：选了单个账号时各面板只显示该账号自己的邮件。"""
        return self._filter_scope(self.current_items.get(panel, []))

    def _filter_scope(self, items: list):
        if self.account_filter:
            if self.account_filter.startswith("provider:"):
                provider = self.account_filter.split(":", 1)[1]
                return [it for it in items if it.provider == provider]
            return [it for it in items if it.account_id == self.account_filter]
        return items

    def _visible_items(self):
        if self.custom_folder is not None:
            return self._filter_scope(self.custom_items)
        return self._items_for(self.current_panel)

    def _scope_label(self) -> str:
        key = self.account_filter
        if not key:
            return "全部账号"
        if key.startswith("provider:"):
            provider = key.split(":", 1)[1]
            tag = config.PROVIDERS.get(provider, {}).get("tag", provider)
            return f"全部 {tag} 账号"
        acc = next((a for a in self.active_accounts if a["id"] == key), None)
        return self.engine.account_label(acc) if acc else "所选账号"

    def _update_nav_counts(self):
        for p in config.PANELS:
            label = config.PANEL_TITLES[p]
            self.nav_buttons[p].set_text(f"{label}    {len(self._items_for(p))}")

    def _empty_hint(self, visible_items: list) -> str:
        if visible_items:
            return ""
        if self.custom_folder is not None:
            if self._custom_loading:
                return f"正在读取文件夹【{self.custom_folder}】，请稍候…"
            if self.account_filter:
                return f"当前账号筛选下，文件夹【{self.custom_folder}】暂无邮件\n点上方琥珀色徽标或【全部账号】可查看其它账号"
            return (f"文件夹【{self.custom_folder}】暂无邮件\n"
                    "若刚在邮箱网页端移动过邮件，可点上方【刷新同步】重新读取")
        if self.account_filter:
            scope = self._scope_label()
            return (f"{scope} 在本面板暂无邮件\n"
                    "当前按账号独立显示，点上方琥珀色数量提示或【全部账号】可查看其它账号")
        hints = {
            config.PANEL_CODE: "码箱暂无验证码邮件\n自动识别到验证码后会立刻出现在这里（不会自动删除）",
            config.PANEL_WHITE: ("白箱暂无邮件\n"
                                 "这里只显示你手动加入白名单的发件人留在收件箱的邮件\n"
                                 "普通新邮件会自动进入灰箱，不会自动放进白箱"),
            config.PANEL_GREY: "灰箱暂无邮件\n非验证码、非白/黑名单的新邮件会自动进入这里",
            config.PANEL_JUNK: "原生垃圾箱暂无邮件\n手动加入黑名单的发件人邮件会移动到这里",
        }
        base = hints.get(self.current_panel, "暂无邮件")
        if self._busy and not any(self.current_items.values()):
            base = "正在同步邮箱并加载邮件，请稍候…\n" + base
        return base

    def _render_table(self, keep_selection: bool = False):
        items = self._visible_items()
        self._update_nav_counts()
        if self.custom_folder and self._custom_loading:
            self.panel_count.config(text=f"{len(items)} 封 · 读取中…", bg="#EEF2FF", fg=PRIMARY, cursor="")
        elif self.account_filter:
            # 选中某个账号/某类邮箱后各面板独立计数；琥珀色徽标仅显示该范围数量（点此恢复全部账号）
            self.panel_count.config(text=f"{len(items)} 封 · 仅 {self._scope_label()}（点此看全部）",
                                    bg="#FEF3C7", fg="#B45309", cursor="hand2")
        else:
            self.panel_count.config(text=f"{len(items)} 封", bg="#EEF2FF", fg=PRIMARY, cursor="")
        self.mail_list.empty_hint = self._empty_hint(items)
        prev_item = None
        if keep_selection and 0 <= self.mail_list.selected < len(self.mail_list.items):
            prev_item = self.mail_list.items[self.mail_list.selected]
        self.mail_list.set_items(items, keep_state=keep_selection)
        still_same = (prev_item is not None and 0 <= self.mail_list.selected < len(items)
                      and self.mail_list.same_item(prev_item, items[self.mail_list.selected]))
        if not still_same:
            self._preview_key = None
            self.preview.config(state="normal")
            self.preview.delete("1.0", "end")
            self.preview.config(state="disabled")
        if not keep_selection:
            self.var_select_all.set(False)
        self._refresh_buttons()
        self._on_check_changed()

    def _refresh_buttons(self):
        has_sel = self.mail_list.selected >= 0
        # 勾选了邮件（复选框）也算操作对象：加入白/黑/码按钮必须亮起，不能只在“选中某一行”时才可用
        has_target = has_sel or bool(self.mail_list.checked)
        # 后台同步期间也允许人工分类：Worker 为单线程队列，点击后排队串行执行，不会冲突
        self.btn_clear.set_enabled(self._can_clear() and len(self.mail_list.checked_indices()) > 0)
        for b in self.action_buttons.values():
            b.set_enabled(has_target)
        if hasattr(self, "btn_reply"):
            self.btn_reply.set_enabled(has_sel)

    def _on_check_changed(self):
        items = self.mail_list.items
        n = len(self.mail_list.checked_indices())
        self.var_select_all.set(bool(items) and n >= len(items))
        if hasattr(self, "sel_count_label"):
            if n == 0:
                text = ""
            elif n >= len(items):
                text = f"已全选 {len(items)} 封"
            else:
                text = f"已选 {n} / {len(items)} 封"
            self.sel_count_label.config(text=text)
        self.btn_clear.set_enabled(self._can_clear() and n > 0)
        has_sel = self.mail_list.selected >= 0
        has_target = has_sel or n > 0
        for b in self.action_buttons.values():
            b.set_enabled(has_target)
        if hasattr(self, "btn_reply"):
            self.btn_reply.set_enabled(has_sel)

    def on_select_all(self):
        self.mail_list.toggle_all(self.var_select_all.get())
        self._on_check_changed()

    def _on_select_all_key(self, _event=None):
        """Ctrl+A 全选当前面板；焦点在输入框/文本框时不拦截，保留文本全选。"""
        focus = self.focus_get()
        if isinstance(focus, (tk.Entry, ttk.Entry, tk.Text, ttk.Combobox)):
            return None
        if self._destroyed:
            return "break"
        self.var_select_all.set(True)
        self.on_select_all()
        self.status_label.config(text=f"已全选当前面板 {len(self.mail_list.items)} 封邮件")
        return "break"

    def _on_reply_key(self, _event=None):
        focus = self.focus_get()
        if isinstance(focus, (tk.Entry, ttk.Entry, tk.Text, ttk.Combobox)):
            return None
        if not self._destroyed and self.mail_list.selected >= 0:
            self.on_reply_selected()
            return "break"
        return None

    def on_reply_selected(self):
        items = self._visible_items()
        row = self.mail_list.selected
        if not (0 <= row < len(items)):
            self.status_label.config(text="请先点击选中一封邮件，再点【回复邮件】")
            return
        item = items[row]
        ReplyDialog(self, self.engine, item, cached_body=self._preview_cache.get(item.key))
        self.status_label.config(text=f"正在撰写回复：{item.subject}")

    def on_row_selected(self, item):
        fg, bg = chip_style(item.provider, item.shade)
        self._preview_key = item.key
        cached = self._preview_cache.get(item.key)
        body = cached if cached is not None else "（正在加载完整正文…）"
        self.preview.config(state="normal")
        self.preview.delete("1.0", "end")
        self.preview.insert("end", item.subject + "\n", "head")
        self.preview.insert("end", f"账号：{config.PROVIDERS.get(item.provider, {}).get('tag', item.provider)} {item.account_label}\n", "meta")
        self.preview.insert("end", f"发件人：{item.sender_name or item.sender} <{item.sender}>\n", "meta")
        self.preview.insert("end", f"时间：{item.date_str}    文件夹：{item.folder}\n", "meta")
        self.preview.insert("end", "─" * 46 + "\n", "meta")
        # 用显式 mark 标记正文起点，避免 Tkinter Text 末尾隐式换行导致的索引偏移
        self.preview.mark_set("body_start", "end-1c")
        self.preview.mark_gravity("body_start", "left")
        self.preview.insert("body_start", "\n" + body, "body")
        self.preview.tag_configure("head", font=("Microsoft YaHei UI", 12, "bold"), foreground="#111827")
        self.preview.tag_configure("meta", font=("Microsoft YaHei UI", 9), foreground=fg)
        self.preview.tag_configure("body", font=FONT, foreground=TEXT)
        self.preview.config(state="disabled")
        self._refresh_buttons()
        if cached is None:
            threading.Thread(target=self._fetch_preview_body, args=(item,), daemon=True).start()

    def _fetch_preview_body(self, item):
        """点击邮件时才按需下载全文正文，不影响面板列表加载速度。"""
        try:
            account = self.storage.get_account(item.account_id)
            if not account:
                return
            acc = self.engine._account_for_imap(account)
            with IMAPSession(acc, self.storage.get_settings()) as session:
                session.select(item.folder)
                mail = session.fetch_mail(str(item.uid))
            body = (mail.body_text or mail.snippet or "（此邮件没有正文内容）") if mail else "（邮件已不存在或已被移动，无法加载正文）"
            self._preview_cache[item.key] = body
        except Exception as exc:
            body = f"（正文加载失败：{exc}）"
        if not self._destroyed:
            try:
                self.after(0, lambda: self._apply_preview_body(item.key, body))
            except Exception:
                pass

    def _apply_preview_body(self, key: str, body: str):
        if self._destroyed or self._preview_key != key:
            return
        self.preview.config(state="normal")
        start = "body_start" if "body_start" in self.preview.mark_names() else "1.0"
        self.preview.delete(start, "end")
        self.preview.insert(start, "\n" + body, "body")
        self.preview.config(state="disabled")

    def _manual_targets(self) -> list:
        """加入名单的操作对象：有勾选则批量作用于所有勾选邮件，否则作用于当前选中的一封。"""
        items = self._visible_items()
        checked = [items[i] for i in self.mail_list.checked_indices() if 0 <= i < len(items)]
        if checked:
            return checked
        row = self.mail_list.selected
        if 0 <= row < len(items):
            return [items[row]]
        return []

    def on_manual_action(self, category):
        targets = self._manual_targets()
        if not targets:
            self.status_label.config(text="请先勾选要加入的邮件，或点击选中其中一封")
            return
        unique: dict[str, object] = {}
        for it in targets:
            unique.setdefault(it.sender, it)
        senders = list(unique)
        # 弹窗选择生效范围（仅此地址 / 整个域名），并出现在最前，避免被遮挡看起来像“点了没反应”
        self.lift()
        self.focus_force()
        dlg = ScopeDialog(self, senders[0] if len(senders) == 1 else senders, category)
        self.wait_window(dlg)
        scope = dlg.result
        if scope not in ("sender", "domain"):
            return
        # 整域模式跳过公共邮箱（gmail.com 等），这些地址只按具体发件地址处理，避免误伤所有发信人
        plans: list[tuple[str, object, str]] = []
        for sender, it in unique.items():
            use_scope = scope
            if scope == "domain" and root_domain(sender).lower() in config.FREE_MAIL_DOMAINS:
                use_scope = "sender"
            plans.append((sender, it, use_scope))
        if len(plans) == 1 and scope == "sender":
            scope_text = senders[0]
        elif scope == "sender":
            scope_text = f"{len(plans)} 个发件地址"
        else:
            domains = sorted({root_domain(s) for s, _, sc in plans if sc == "domain"})
            scope_text = "整域 " + "、".join("@" + d for d in domains) if domains else ""
            sender_only = sum(1 for _, _, sc in plans if sc == "sender")
            if sender_only:
                extra = f"（另有 {sender_only} 个公共邮箱地址按单地址处理）"
                scope_text = (scope_text + extra) if scope_text else f"{sender_only} 个公共邮箱地址按单地址处理"
        self.append_log("info", "系统", f"已提交【加入{config.CATEGORY_SHORT[category]}】｜{scope_text}，将优先执行")
        self.status_label.config(text=f"正在执行：加入{config.CATEGORY_SHORT[category]} …")
        for _sender, it, use_scope in plans:
            self.worker.submit(("manual", it.to_dict(), category, use_scope))

    def on_delete_selected(self):
        if not self._can_clear():
            return
        items = self._visible_items()
        chosen = [items[i] for i in self.mail_list.checked_indices()]
        if not chosen:
            messagebox.showinfo("提示", "请先勾选要清除的邮件。", parent=self)
            return
        accounts = sorted({it.account_label for it in chosen})
        self.lift()
        self.focus_force()
        if not messagebox.askyesno(
            "⚠️ 永久删除二次确认",
            f"即将永久删除 {len(chosen)} 封邮件，涉及账号：{', '.join(accounts)}\n\n"
            "此操作将从服务器永久删除且无法恢复！\n确定要继续吗？",
            parent=self,
            icon="warning",
            default="no",
        ):
            return
        self.append_log("info", "系统", f"已提交永久删除 {len(chosen)} 封邮件，将中断当前自动同步优先执行")
        self.status_label.config(text=f"正在执行：永久删除 {len(chosen)} 封邮件 …")
        self.worker.submit(("delete", [it.to_dict() for it in chosen]))
        self.var_select_all.set(False)
        self.mail_list.checked.clear()
        self.mail_list.redraw()
        self._refresh_buttons()

    def _schedule_scan(self):
        interval = max(15, int(self.storage.get_settings().get("scan_interval_sec", 60)))
        self.after(interval * 1000, self._on_scan_timer)
        self._scan_interval = interval * 1000

    def _on_scan_timer(self):
        if not self._busy and [a for a in self.storage.get_accounts() if a.get("enabled", True)]:
            # 定时同步只增量处理收件箱新邮件，不整库重载；需要全量刷新时点「刷新同步」
            self.worker.submit(("auto_refresh",))
        # 每 30 分钟同步一次安卓最新正式版 Release，确保电脑里的下载二维码随安卓发版自动更新
        import time as _time
        now = _time.time()
        if now - getattr(self, "_last_android_qr_sync", 0) >= 1800:
            self._last_android_qr_sync = now
            self._sync_android_release()
        self.after(self._scan_interval, self._on_scan_timer)

    def on_close(self):
        self._destroyed = True
        self.worker.stop()
        self.destroy()

    # ---------- 备份 ----------
    def show_backup_menu(self):
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="导出名单 JSON 备份", command=self.export_backup)
        menu.add_command(label="导入名单 JSON 备份", command=self.import_backup)
        try:
            menu.tk_popup(self.btn_backup.winfo_rootx(), self.btn_backup.winfo_rooty() + self.btn_backup.winfo_height())
        finally:
            menu.grab_release()

    def export_backup(self):
        path = filedialog.asksaveasfilename(parent=self, title="导出发件人名单",
                                            initialfile="mail_lists_backup.json",
                                            defaultextension=".json", filetypes=[("JSON 文件", "*.json")])
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(self.storage.export_lists(), f, ensure_ascii=False, indent=2)
            messagebox.showinfo("导出成功", f"名单备份已保存到：\n{path}", parent=self)
            self.append_log("info", "系统", f"导出名单备份：{path}")
        except OSError as exc:
            messagebox.showerror("导出失败", str(exc), parent=self)

    def import_backup(self):
        path = filedialog.askopenfilename(parent=self, title="导入发件人名单", filetypes=[("JSON 文件", "*.json")])
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                payload = json.load(f)
            choice = messagebox.askyesnocancel(
                "导入方式",
                "选择导入方式：\n\n【是】合并导入（保留当前名单，同名发件人以备份为准）\n"
                "【否】全量替换（清空当前名单，仅保留备份内容）",
                parent=self,
            )
            if choice is None:
                return
            n = self.storage.import_lists(payload, "merge" if choice else "replace")
            self.append_log("info", "系统", f"导入名单备份 {n} 条（{'合并' if choice else '全量替换'}）：{path}")
            messagebox.showinfo("导入成功", f"已导入 {n} 条发件人分类记录。", parent=self)
        except Exception as exc:
            messagebox.showerror("导入失败", f"无法导入备份：{exc}", parent=self)

    def open_android_dialog(self):
        AndroidDownloadDialog(self, self.storage)

    # ---------- 弹窗 ----------
    def open_account_dialog(self):
        AccountDialog(self, self.storage)
        self.online_status.clear()
        self.refresh_account_bar()
        self._update_status_message()
        if [a for a in self.storage.get_accounts() if a.get("enabled", True)]:
            self.worker.submit(("startup",))
        self.append_log("info", "系统", "账号配置已更新")

    def open_rules_dialog(self):
        RulesDialog(self, self.storage)
        self.worker.submit(("panels_only",))
        self.append_log("info", "系统", "全局发件人名单已更新")


class BaseDialog(tk.Toplevel):
    def __init__(self, parent, title, width=780, height=540):
        super().__init__(parent)
        self.title(title)
        self.geometry(f"{width}x{height}")
        self.configure(bg=BG)
        self.transient(parent)
        self.grab_set()
        self.resizable(True, True)


class AccountDialog(BaseDialog):
    def __init__(self, parent, storage):
        super().__init__(parent, "账号管理（同类型支持多账号并行）", 880, 680)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"880x680+{max(0, (sw - 880) // 2)}+{max(4, (sh - 720) // 2)}")
        self.storage = storage
        self.editing_id = None
        note = tk.Label(self,
                        text="安全提示：QQ 填邮箱授权码；Gmail 填应用专用密码；Yahoo 日本填 Yahoo! JAPAN ID 登录密码"
                             "（Yahoo 日本没有应用专用密码）；Hotmail 填微软应用密码。严禁填写 QQ/Gmail/Hotmail 登录密码。"
                             "账号配置保存在本地 JSON 文件中。",
                        bg="#EFF6FF", fg="#1E40AF", font=FONT, wraplength=820, justify="left", anchor="w")
        note.pack(fill="x", padx=16, pady=(14, 8), ipadx=10, ipady=6)

        form = tk.Frame(self, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        form.pack(fill="x", padx=16)
        self.var_provider = tk.StringVar(value="QQ")
        self.var_alias = tk.StringVar()
        self.var_username = tk.StringVar()
        self.var_auth = tk.StringVar()
        self.var_enabled = tk.BooleanVar(value=True)

        fields = [
            ("邮箱类型", "provider", "请选择邮箱服务商（IMAP 服务器自动匹配）",
             "选择 QQ / Gmail / Yahoo 日本，同类型可添加多个账号并行使用"),
            ("账号标识", "alias", "例如：QQ-账号1、Gmail-工作",
             "自定义备注名，用于在邮件列表中区分同类型的不同账号；留空会自动生成"),
            ("邮箱地址", "username", "例如：123456@qq.com",
             "填写完整邮箱地址，作为 IMAP 登录用户名"),
            ("授权码", "auth", "授权码 / 应用专用密码 / Yahoo 日本登录密码",
             "QQ/Gmail/Hotmail 填授权码或应用专用密码；Yahoo 日本填 Yahoo! JAPAN ID 登录密码"),
        ]
        for idx, (title, key, placeholder, sub_hint) in enumerate(fields):
            r = idx * 2
            tk.Label(form, text=title, bg=CARD, fg=TEXT, font=FONT_B).grid(
                row=r, column=0, sticky="nw", padx=12, pady=(7, 0))
            if key == "provider":
                cb = ttk.Combobox(form, textvariable=self.var_provider, values=list(config.PROVIDERS.keys()),
                                  state="readonly", width=54, font=FONT)
                cb.grid(row=r, column=1, sticky="w", pady=(6, 0))
                cb.bind("<<ComboboxSelected>>", self.on_provider_changed)
            elif key == "alias":
                self._make_hinted_entry(form, r, self.var_alias, placeholder, width=56)
            elif key == "username":
                self._make_hinted_entry(form, r, self.var_username, placeholder, width=56)
            else:
                self._make_hinted_entry(form, r, self.var_auth, placeholder, show="*", width=56)
            tk.Label(form, text=sub_hint, bg=CARD, fg=MUTED,
                     font=("Microsoft YaHei UI", 9)).grid(row=r + 1, column=1, sticky="w", padx=2, pady=(2, 1))

        self.hint = tk.Label(form, text="", bg="#F5F8FF", fg="#1E40AF", font=("Microsoft YaHei UI", 9),
                             wraplength=800, justify="left", anchor="w")
        self.hint.grid(row=8, column=0, columnspan=2, sticky="ew", padx=12, pady=(5, 7), ipadx=10, ipady=6)
        self.on_provider_changed()
        tk.Checkbutton(form, text="启用此账号", variable=self.var_enabled, bg=CARD, fg=TEXT, font=FONT).grid(
            row=9, column=1, sticky="w", pady=(0, 7))

        ops = tk.Frame(self, bg=BG)
        ops.pack(fill="x", padx=16, pady=8)
        RoundedButton(ops, "添加账号", self.add_account, width=96, fg="white", bg=PRIMARY,
                      hover="#1D4ED8", border=PRIMARY, bold=True).pack(side="left", padx=3)
        RoundedButton(ops, "保存修改", self.save_account, width=96).pack(side="left", padx=3)
        RoundedButton(ops, "启用 / 停用", self.toggle_account, width=104).pack(side="left", padx=3)
        RoundedButton(ops, "删除账号", self.delete_account, width=96, fg="white", bg="#DC2626",
                      hover="#B91C1C", border="#DC2626", bold=True).pack(side="left", padx=3)
        RoundedButton(ops, "完成", self.destroy, width=84, fg="white", bg=PRIMARY,
                      hover="#1D4ED8", border=PRIMARY, bold=True).pack(side="right", padx=3)

        tk.Label(self, text="已添加账号（选中一行后，可点上方【保存修改】【启用 / 停用】或【删除账号】；右键也可删除）",
                 bg=BG, fg=MUTED, font=("Microsoft YaHei UI", 9), anchor="w").pack(fill="x", padx=20, pady=(2, 4))
        table_frame = tk.Frame(self, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        table_frame.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        cols = ("provider", "alias", "username", "auth", "state")
        self.tree = ttk.Treeview(table_frame, columns=cols, show="headings", height=5)
        for c, title, w in zip(cols, ("类型", "账号标识", "邮箱地址", "授权码", "状态"), (110, 140, 260, 120, 70)):
            self.tree.heading(c, text=title)
            self.tree.column(c, width=w, anchor="w")
        sb = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True, padx=4, pady=4)
        sb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self.load_selected)
        self.tree.bind("<Button-3>", self._on_tree_right_click)
        self.refresh()

    def _make_hinted_entry(self, parent, row, var, placeholder, show=None, width=56):
        """带灰色占位提示的输入框；占位文字不会写入变量，聚焦输入时自动切换密码掩码。"""
        ent = tk.Entry(parent, textvariable=var, width=width, font=FONT, fg="#94A3B8")

        def apply_placeholder():
            if var.get():
                ent.config(fg=TEXT, show=show or "")
            elif ent.focus_get() is not ent:
                ent.delete(0, "end")
                ent.insert(0, placeholder)
                ent.config(fg="#94A3B8", show="")

        ent.insert(0, placeholder)

        def on_focus_in(_=None):
            if not var.get() and ent.get() == placeholder:
                ent.delete(0, "end")
            ent.config(fg=TEXT, show=show or "")

        def on_focus_out(_=None):
            apply_placeholder()

        ent.bind("<FocusIn>", on_focus_in)
        ent.bind("<FocusOut>", on_focus_out)
        var.trace_add("write", lambda *_: self.after(0, apply_placeholder))
        ent.grid(row=row, column=1, sticky="w", pady=(9, 0))
        return ent

    def on_provider_changed(self, _=None):
        p = config.PROVIDERS.get(self.var_provider.get(), config.PROVIDERS["QQ"])
        guide = {
            "QQ": "QQ 邮箱网页版 → 设置 → 账号与安全 → IMAP/SMTP 服务 → 开启并生成授权码（16 位，去掉空格）",
            "Gmail": "Google 账号 → 安全性 → 开启两步验证 → 应用专用密码 → 生成 16 位应用专用密码",
            "YahooJP": "Yahoo! JAPAN 没有应用专用密码，请填写 Yahoo! JAPAN ID 登录密码。长期登录必做（网页版 mail.yahoo.co.jp → ⚙ 設定 → メール設定 → IMAP/POP/SMTPアクセス）：①「Yahoo! JAPAN公式サービス以外からのアクセス」设为「許可する」；②IMAP 设为「利用する」并保存；③同页「海外からのアクセス制限」设为「無効」（挂 VPN 也会被当海外拦截）；保存后等 5–10 分钟再点重连。若被 F003 临时锁定，等 6–8 小时且期间不要反复重试。",
            "HotmailJP": "account.microsoft.com/security → セキュリティ → 2段階認証をオン → アプリパスワード → 生成（16 位，去掉空格）",
        }.get(self.var_provider.get(), "请到邮箱官网开启 IMAP 并生成应用授权码")
        self.hint.config(text=f"服务器：{p['host']}:{p['port']}（SSL）  ｜  凭据：{p['credential_hint']}\n"
                              f"获取方式：{guide}")

    def refresh(self):
        for row in self.tree.get_children():
            self.tree.delete(row)
        for acc in self.storage.get_accounts():
            p = config.PROVIDERS.get(acc.get("provider", "QQ"), config.PROVIDERS["QQ"])
            self.tree.insert("", "end", iid=acc["id"], values=(
                p["name"], acc.get("alias", ""), acc.get("username", ""),
                "*" * min(12, len(acc.get("auth_code", ""))),
                "启用" if acc.get("enabled", True) else "停用"))

    def load_selected(self, _=None):
        sel = self.tree.selection()
        if not sel:
            return
        self.editing_id = sel[0]
        acc = self.storage.get_account(self.editing_id)
        if not acc:
            return
        self.var_provider.set(acc.get("provider", "QQ"))
        self.var_alias.set(acc.get("alias", ""))
        self.var_username.set(acc.get("username", ""))
        self.var_auth.set(acc.get("auth_code", ""))
        self.var_enabled.set(acc.get("enabled", True))
        self.on_provider_changed()

    def _read_form(self):
        provider = self.var_provider.get()
        p = config.PROVIDERS[provider]
        return {
            "provider": provider, "alias": self.var_alias.get().strip(),
            "host": p["host"], "port": p["port"], "use_ssl": p["ssl"],
            "username": self.var_username.get().strip(), "auth_code": self.var_auth.get().strip(),
            "enabled": self.var_enabled.get(),
        }

    def _validate(self, data):
        if "@" not in data["username"]:
            messagebox.showwarning("输入有误", "请填写完整的邮箱地址。", parent=self)
            return False
        if not data["auth_code"]:
            messagebox.showwarning("输入有误", "请填写授权码 / 应用专用密码（禁止使用登录密码）。", parent=self)
            return False
        return True

    def add_account(self):
        data = self._read_form()
        if not self._validate(data):
            return
        dup = [a for a in self.storage.get_accounts()
               if a.get("provider") == data["provider"] and a.get("username", "").lower() == data["username"].lower()]
        if dup:
            messagebox.showwarning("重复账号", "该邮箱账号已存在，请直接选中后修改。", parent=self)
            return
        self.storage.add_account(data)
        self.editing_id = None
        self.var_alias.set("")
        self.var_username.set("")
        self.var_auth.set("")
        self.refresh()
        messagebox.showinfo("添加成功", f"已添加 {data['username']}，首次同步时将自动创建【验证码箱】【灰箱】。", parent=self)

    def save_account(self):
        if not self.editing_id:
            messagebox.showinfo("提示", "请先在下方列表选中要修改的账号。", parent=self)
            return
        data = self._read_form()
        if self._validate(data):
            self.storage.update_account(self.editing_id, data)
            self.refresh()
            messagebox.showinfo("保存成功", "账号信息已保存。", parent=self)

    def toggle_account(self):
        sel = self.tree.selection()
        if not sel:
            return
        acc = self.storage.get_account(sel[0])
        self.storage.update_account(sel[0], {"enabled": not acc.get("enabled", True)})
        self.refresh()

    def _on_tree_right_click(self, event):
        row = self.tree.identify_row(event.y)
        if row:
            self.tree.selection_set(row)
            self.delete_account()

    def delete_account(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先在下方列表选中要删除的账号。", parent=self)
            return
        acc = self.storage.get_account(sel[0])
        if not acc:
            return
        if messagebox.askyesno("删除账号",
                               f"确定删除账号 {acc.get('alias')}（{acc.get('username')}）？\n\n"
                               "仅移除本地账号配置与该账号的已处理 UID 记录；\n"
                               "全局发件人名单保留，邮箱服务器上的邮件不受影响。",
                               parent=self):
            self.storage.delete_account(sel[0])
            self.editing_id = None
            self.var_alias.set("")
            self.var_username.set("")
            self.var_auth.set("")
            self.refresh()


class ReplyDialog(BaseDialog):
    """纯文本回复窗口：光标停在顶部供输入回复，下方自动附上可编辑的原邮件引用。"""

    PLACEHOLDER = "（正在加载原邮件引用内容…）"

    def __init__(self, parent, engine, item, cached_body: str | None = None):
        super().__init__(parent, f"回复邮件 - {item.subject}", 800, 640)
        self.app = parent
        self.engine = engine
        self.item = item
        self.context: dict | None = None
        self.attachments: list[str] = []
        self._closed = False
        self._sending = False
        # 跨线程回调必须经队列由主线程消费，禁止在后台线程里直接调 Tk after()（非 mainloop 下会阻塞）
        self._cb_queue: queue.Queue = queue.Queue()
        self._poll_job = self.after(80, self._poll_callbacks)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        dlg_w = min(800, sw - 40)
        dlg_h = min(640, sh - 96)
        dlg_w = max(520, min(dlg_w, sw - 24))
        dlg_h = max(460, min(dlg_h, sh - 72))
        pos_x = max(0, (sw - dlg_w) // 2)
        pos_y = max(6, (sh - 48 - dlg_h) // 2)
        self.geometry(f"{dlg_w}x{dlg_h}+{pos_x}+{pos_y}")
        self.minsize(min(600, sw - 40), min(480, sh - 80))

        account = engine.storage.get_account(item.account_id) or {}
        try:
            cached_login = engine.storage.get_settings().get("imap_login_user:" + item.account_id, "")
        except Exception:
            cached_login = ""
        acc_email = reply_mod.from_address_for(account, cached_login) or account.get("username") or ""
        info_frame = tk.Frame(self, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        info_frame.pack(side="top", fill="x", padx=16, pady=(12, 6))

        def _row(r, label, widget):
            tk.Label(info_frame, text=label, bg=CARD, fg=TEXT, font=FONT_B).grid(
                row=r, column=0, sticky="w", padx=(12, 8), pady=4)
            widget.grid(row=r, column=1, sticky="ew", padx=(0, 12), pady=4)
            info_frame.columnconfigure(1, weight=1)

        self.sender_label = tk.Label(info_frame, text=f"{item.account_label}   <{acc_email}>",
                                     bg=CARD, fg=MUTED, font=FONT, anchor="w", justify="left")
        _row(0, "发件账号", self.sender_label)
        self.to_var = tk.StringVar(value=item.sender)
        self.to_entry = tk.Entry(info_frame, textvariable=self.to_var, font=FONT, relief="solid", bd=1)
        _row(1, "收件人", self.to_entry)
        self.subject_var = tk.StringVar(value=reply_mod.reply_subject(item.subject))
        self.subject_entry = tk.Entry(info_frame, textvariable=self.subject_var, font=FONT, relief="solid", bd=1)
        _row(2, "主题", self.subject_entry)

        # 关键：底部按钮栏、状态栏、附件栏先 pack(side="bottom") 固定占位，
        # 避免正文 Text 控件请求高度过大把底部按钮挤出窗口可视范围。
        ops = tk.Frame(self, bg=BG)
        ops.pack(side="bottom", fill="x", padx=16, pady=(6, 12))
        tk.Label(ops, text="快捷键 Ctrl+Enter 发送", bg=BG, fg=MUTED,
                 font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(4, 0))
        self.btn_send = RoundedButton(ops, "发送回复", self.send_reply, width=140, height=38,
                                      fg="white", bg="#2563EB", hover="#1D4ED8", border="#2563EB",
                                      bold=True, font_size=10)
        self.btn_send.pack(side="right", padx=(6, 0))
        RoundedButton(ops, "取消", self._on_close, width=88, height=38).pack(side="right")

        self.status_var = tk.StringVar(value="" if cached_body is not None else "正在从邮箱读取完整原邮件与回复头信息…")
        tk.Label(self, textvariable=self.status_var, bg=BG, fg="#2563EB",
                 font=("Microsoft YaHei UI", 9), anchor="w").pack(side="bottom", fill="x", padx=18)

        self.att_frame = tk.Frame(self, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        self.att_frame.pack(side="bottom", fill="x", padx=16, pady=(4, 4))
        att_head = tk.Frame(self.att_frame, bg=CARD)
        att_head.pack(fill="x", padx=8, pady=(6, 4))
        self.btn_add_att = RoundedButton(att_head, "添加附件", self.add_attachments, width=100, height=30,
                                         fg="#1D4ED8", bg="#EFF6FF", hover="#DBEAFE", border="#BFDBFE", font_size=9)
        self.btn_add_att.pack(side="left")
        self.btn_remove_att = RoundedButton(att_head, "移除所选", self.remove_selected_attachments, width=88, height=30, font_size=9)
        self.btn_remove_att.pack(side="left", padx=(6, 0))
        self.btn_clear_att = RoundedButton(att_head, "清空附件", self.clear_attachments, width=84, height=30, font_size=9)
        self.btn_clear_att.pack(side="left", padx=(6, 0))
        self.att_summary_var = tk.StringVar()
        tk.Label(att_head, textvariable=self.att_summary_var, bg=CARD, fg=MUTED,
                 font=("Microsoft YaHei UI", 9), anchor="e").pack(side="right", padx=(8, 2))
        self.att_listbox = tk.Listbox(self.att_frame, height=3, font=("Microsoft YaHei UI", 9),
                                      activestyle="none", selectmode="extended", exportselection=False,
                                      relief="flat", bg="#F8FAFC", fg=TEXT)
        self.att_listbox.bind("<Double-Button-1>", self._on_att_double_click)
        self._refresh_attachment_ui()

        hint = tk.Label(self,
                        text="在顶部空白处输入回复内容（下方引用原文可直接编辑或删减）。回复会从该邮件所属邮箱发出。",
                        bg=BG, fg=MUTED, font=("Microsoft YaHei UI", 9), anchor="w")
        hint.pack(side="top", fill="x", padx=18, pady=(2, 4))

        text_wrap = tk.Frame(self, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        text_wrap.pack(side="top", fill="both", expand=True, padx=16, pady=(0, 2))
        self.body_text = tk.Text(text_wrap, wrap="word", bg=CARD, fg=TEXT, font=FONT, height=12,
                                 relief="flat", bd=0, padx=14, pady=10, undo=True)
        sb = ttk.Scrollbar(text_wrap, orient="vertical", command=self.body_text.yview)
        self.body_text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.body_text.pack(side="left", fill="both", expand=True)

        self.body_text.insert("1.0", "\n\n")
        self.body_text.mark_set("quote_start", "end-1c")
        self.body_text.mark_gravity("quote_start", "left")
        base_orig = {
            "orig_from": f"{item.sender_name} <{item.sender}>" if item.sender_name else item.sender,
            "orig_date": item.date_str,
            "orig_subject": item.subject,
        }
        self._base_body = cached_body if cached_body is not None else (item.snippet or "")
        self._quote_placeholder = cached_body is None
        initial_quote = reply_mod.format_quote(base_orig, self._base_body) if cached_body is not None else self.PLACEHOLDER
        self.body_text.insert("quote_start", initial_quote)
        self.body_text.mark_set("insert", "1.0")
        self.body_text.focus_set()

        self.bind("<Control-Return>", self._on_ctrl_enter)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        threading.Thread(target=self._load_context, daemon=True).start()

    def _on_ctrl_enter(self, _event=None):
        self.send_reply()
        return "break"

    def add_attachments(self):
        if self._sending:
            return
        paths = filedialog.askopenfilenames(title="选择要发送的文件（可多选）", parent=self)
        if not paths:
            return
        merged = self.attachments + list(paths)
        try:
            validated = reply_mod.validate_attachments(merged)
        except Exception as exc:
            messagebox.showwarning("附件不可用", str(exc), parent=self)
            return
        self.attachments = validated
        self._refresh_attachment_ui()

    def remove_selected_attachments(self):
        if self._sending:
            return
        sel = list(self.att_listbox.curselection())
        if not sel:
            return
        self.attachments = [p for i, p in enumerate(self.attachments) if i not in set(sel)]
        self._refresh_attachment_ui()

    def _on_att_double_click(self, event):
        if self._sending:
            return
        idx = self.att_listbox.nearest(event.y)
        if 0 <= idx < len(self.attachments):
            self.attachments.pop(idx)
            self._refresh_attachment_ui()

    def clear_attachments(self):
        if self._sending:
            return
        self.attachments = []
        self._refresh_attachment_ui()

    def _refresh_attachment_ui(self):
        total = sum(os.path.getsize(p) for p in self.attachments if os.path.isfile(p))
        if self.attachments:
            names = "、".join(os.path.basename(p) for p in self.attachments[:2])
            more = f" 等 {len(self.attachments)} 个文件" if len(self.attachments) > 2 else ""
            self.att_summary_var.set(f"{names}{more}（共 {total / (1024 * 1024):.2f}MB，双击移除）")
            self.att_listbox.delete(0, "end")
            for p in self.attachments:
                try:
                    size_kb = os.path.getsize(p) / 1024
                    size_txt = f"{size_kb:.0f} KB" if size_kb < 1024 else f"{size_kb / 1024:.2f} MB"
                except OSError:
                    size_txt = "大小未知"
                self.att_listbox.insert("end", f"{os.path.basename(p)}    ({size_txt})")
            self.att_listbox.config(height=min(4, max(2, len(self.attachments))))
            if not self.att_listbox.winfo_manager():
                self.att_listbox.pack(fill="x", padx=8, pady=(0, 6))
            self.btn_remove_att.set_enabled(not self._sending)
            self.btn_clear_att.set_enabled(not self._sending)
        else:
            self.att_summary_var.set("可发送文档 / 图片 / 压缩包（总大小上限 18MB）")
            self.att_listbox.delete(0, "end")
            if self.att_listbox.winfo_manager():
                self.att_listbox.pack_forget()
            self.btn_remove_att.set_enabled(False)
            self.btn_clear_att.set_enabled(False)
        self.btn_add_att.set_enabled(not self._sending)

    def _schedule_cb(self, fn):
        if self._closed:
            return
        self._cb_queue.put(fn)

    def _poll_callbacks(self):
        if self._closed:
            return
        try:
            while True:
                fn = self._cb_queue.get_nowait()
                if not self._closed:
                    fn()
        except queue.Empty:
            pass
        if not self._closed:
            self._poll_job = self.after(80, self._poll_callbacks)

    def _load_context(self):
        try:
            ctx = self.engine.fetch_reply_context(self.item.account_id, self.item.folder, str(self.item.uid))
        except Exception as exc:
            err = str(exc)
            self._schedule_cb(lambda err=err: self._apply_context(None, err))
            return
        self._schedule_cb(lambda: self._apply_context(ctx, None))

    def _apply_context(self, ctx: dict | None, error: str | None):
        if self._closed or not self.winfo_exists():
            return
        self._quote_placeholder = False
        if ctx:
            self.context = ctx
            account = self.engine.storage.get_account(self.item.account_id) or {}
            fa = reply_mod.from_address_for(account, ctx.get("login_user", ""),
                                            ctx.get("delivered_to", ""), ctx.get("to_header", ""))
            self.sender_label.config(text=f"{self.item.account_label}   <{fa or (account.get('username') or '')}>")
            # 用户尚未手动改过收件人时才用 Reply-To 覆盖默认发件人
            if self.to_var.get().strip() == (self.item.sender or "").strip():
                self.to_var.set(ctx.get("to") or self.item.sender)
            quote = reply_mod.format_quote(ctx)
            self.body_text.delete("quote_start", "end")
            self.body_text.insert("quote_start", quote)
            self.status_var.set("已加载原邮件与引用（回复将自动关联原邮件会话）")
        else:
            # 读取失败时把占位符换成已有摘要引用，保证仍可正常回复
            if self._quote_placeholder:
                self.body_text.delete("quote_start", "end")
                base_orig = {
                    "orig_from": f"{self.item.sender_name} <{self.item.sender}>" if self.item.sender_name else self.item.sender,
                    "orig_date": self.item.date_str,
                    "orig_subject": self.item.subject,
                }
                self.body_text.insert("quote_start", reply_mod.format_quote(base_orig, self._base_body))
                self._quote_placeholder = False
            short_err = (error or "").replace("\n", " ")[:120]
            self.status_var.set(f"未加载完整引用（{short_err}），不影响手动填写后发送")

    def send_reply(self):
        if self._sending:
            return
        to_text = self.to_var.get().strip()
        if not reply_mod.parse_recipients(to_text):
            messagebox.showwarning("收件人无效", "请填写正确的收件人邮箱地址（多个地址可用逗号分隔）", parent=self)
            return
        full_body = self.body_text.get("1.0", "end-1c")
        # 如果只删光了正文且引用还是占位符，提示补充内容；正常引用块也算有效正文
        if not full_body.strip():
            messagebox.showwarning("正文为空", "请先输入回复内容", parent=self)
            return
        subject = self.subject_var.get().strip() or reply_mod.reply_subject(self.item.subject)
        att_list = list(self.attachments)
        try:
            reply_mod.validate_attachments(att_list)
        except Exception as exc:
            messagebox.showwarning("附件不可用", str(exc), parent=self)
            return
        self._sending = True
        self.btn_send.set_text("发送中…")
        self.btn_send.set_enabled(False)
        self._refresh_attachment_ui()
        self.status_var.set("正在通过邮箱 SMTP 发送回复（含附件时文件较大需多等几秒），请稍候…")

        def _run():
            try:
                from_addr = self.engine.send_reply(
                    self.item.account_id, to_text=to_text, subject=subject,
                    full_body=full_body, orig=self.context, attachments=att_list,
                )
            except Exception as exc:
                err = str(exc)
                self._schedule_cb(lambda err=err: self._send_done(to_text, "", err))
                return
            self._schedule_cb(lambda: self._send_done(to_text, from_addr, None))

        threading.Thread(target=_run, daemon=True).start()

    def _send_done(self, to_text: str, from_addr: str, error: str | None):
        if self._closed or not self.winfo_exists():
            return
        self._sending = False
        self._refresh_attachment_ui()
        if error:
            self.btn_send.set_text("发送回复")
            self.btn_send.set_enabled(True)
            self.status_var.set("发送失败，请检查提示后重试")
            messagebox.showerror("回复发送失败", error, parent=self)
            return
        self.status_var.set(f"已从 {from_addr} 发送成功")
        try:
            self.app.status_label.config(text=f"已回复邮件给 {to_text}（发件箱：{from_addr}）")
        except Exception:
            pass
        messagebox.showinfo("回复已发送", f"已从 {from_addr}\n成功发送回复给：\n{to_text}", parent=self)
        self._on_close()

    def _on_close(self):
        self._closed = True
        if self._poll_job is not None:
            try:
                self.after_cancel(self._poll_job)
            except Exception:
                pass
            self._poll_job = None
        self.destroy()


class ScopeDialog(BaseDialog):
    """加入名单时选择生效范围：整个域名（推荐）或仅这一个发件地址。"""

    def __init__(self, parent, sender, category):
        cat_name = config.CATEGORY_NAMES.get(category, category)
        raw = list(sender) if isinstance(sender, (list, tuple, set)) else [sender]
        self.senders = sorted({(s or "").strip() for s in raw if (s or "").strip()})
        self.multi = len(self.senders) > 1
        title = f"把选中的 {len(self.senders)} 位发件人加入{cat_name}" if self.multi else f"加入{cat_name}"
        super().__init__(parent, title, 620, 400)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"620x400+{max(0, (sw - 620) // 2)}+{max(4, (sh - 460) // 2)}")
        self.result: str | None = None
        self.sender = self.senders[0] if self.senders else ""
        # 整域按品牌根域名生效（ae-x@newarrival.aliexpress.com → aliexpress.com）
        self.domain = root_domain(self.sender) if (not self.multi and "@" in self.sender) else ""
        domains = sorted({root_domain(s) for s in self.senders if "@" in s})
        self.free_domains = [d for d in domains if d.lower() in config.FREE_MAIL_DOMAINS]
        brand_domains = [d for d in domains if d.lower() not in config.FREE_MAIL_DOMAINS]
        dest = {
            config.CAT_WHITE: "留在收件箱（白箱）",
            config.CAT_GREY: "进入灰箱",
            config.CAT_BLACK: "自动移入原生垃圾箱",
            config.CAT_CODE: "自动移入验证码箱",
        }.get(category, "进入目标分类")
        if self.multi:
            preview = "、".join(self.senders[:3]) + (" 等" if len(self.senders) > 3 else "")
            head = f"已勾选 {len(self.senders)} 位发件人（{preview}）加入【{cat_name}】"
            sub = f"现有同发件人邮件会一并归拢，以后新邮件{dest}。请选择生效范围："
        else:
            head = f"把 {self.sender} 加入【{cat_name}】"
            sub = f"现有同发件人邮件会一并归拢，以后新邮件{dest}。请选择生效范围："
        tk.Label(self, text=head, bg=BG, fg="#111827",
                 font=("Microsoft YaHei UI", 12, "bold")).pack(anchor="w", padx=20, pady=(16, 2))
        tk.Label(self, text=sub, bg=BG, fg=MUTED, font=("Microsoft YaHei UI", 9)).pack(anchor="w", padx=20)

        box = tk.Frame(self, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        box.pack(fill="both", expand=True, padx=20, pady=(10, 6))

        row1 = tk.Frame(box, bg=CARD)
        row1.pack(fill="x", padx=14, pady=(12, 0))
        if self.multi:
            dom_label = f"各自整个域名（{len(brand_domains)} 个品牌域名，含子域名）"
            if not brand_domains:
                dom_label = "所选都是公共邮箱，无可按整域处理的品牌域名"
        else:
            dom_label = f"整个域名  @{self.domain}（品牌级，含所有子域名）"
        dom_btn = RoundedButton(row1, dom_label, lambda: self._choose("domain"),
                                width=340, height=34, fg="white", bg=PRIMARY, hover="#1D4ED8", border=PRIMARY,
                                bold=True, font_size=9)
        dom_btn.pack(side="left")
        if brand_domains:
            tk.Label(row1, text="  推荐", bg=CARD, fg="#DC2626",
                     font=("Microsoft YaHei UI", 9, "bold")).pack(side="left")
        else:
            dom_btn.set_enabled(False)
        tk.Label(box, text="适合 Temu / AliExpress / Alibaba / Pinterest 这类会用几十个不同地址、\n"
                           "不同子域名群发的商家：以后换任何新地址、新子域名都自动生效。",
                 bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 9), justify="left", anchor="w").pack(
            fill="x", padx=14, pady=(4, 8))

        if self.multi and self.free_domains:
            shown = "、".join("@" + d for d in self.free_domains[:4])
            tk.Label(box, text=f"⚠ 其中含公共邮箱域名（{shown}）：整域会误伤所有用该邮箱的人，这些地址将只按具体发件地址处理。",
                     bg="#FEF2F2", fg="#B91C1C", font=("Microsoft YaHei UI", 9), justify="left", anchor="w",
                     wraplength=540).pack(fill="x", padx=14, pady=(0, 8))
        elif not self.multi and self.domain.lower() in config.FREE_MAIL_DOMAINS:
            tk.Label(box, text=f"⚠ @{self.domain} 是公共邮箱域名：整域加入会把所有用该邮箱发信的人一起处理，请谨慎选择。",
                     bg="#FEF2F2", fg="#B91C1C", font=("Microsoft YaHei UI", 9), justify="left", anchor="w",
                     wraplength=540).pack(fill="x", padx=14, pady=(0, 8))

        tk.Frame(box, bg="#F1F5F9", height=1).pack(fill="x", padx=14)

        row2 = tk.Frame(box, bg=CARD)
        row2.pack(fill="x", padx=14, pady=(10, 0))
        sender_label = f"仅这 {len(self.senders)} 个发件地址" if self.multi else "仅这一个发件地址"
        RoundedButton(row2, sender_label, lambda: self._choose("sender"), width=220, height=32,
                      fg=TEXT, bg="#F1F5F9", hover="#E2E8F0", border="#CBD5E1", bold=False,
                      font_size=9).pack(side="left")
        tk.Label(box, text="只处理上面这些具体地址；同一品牌从其它地址/子域名发来的邮件以后仍会按默认规则进灰箱。",
                 bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 9), justify="left", anchor="w").pack(
            fill="x", padx=14, pady=(4, 10))

        bottom = tk.Frame(self, bg=BG)
        bottom.pack(fill="x", padx=20, pady=(2, 12))
        tk.Label(bottom, text="提示：名单在“名单管理”里可以随时修改或删除（整域规则显示为 *@域名）。",
                 bg=BG, fg=MUTED, font=("Microsoft YaHei UI", 8)).pack(side="left")
        RoundedButton(bottom, "取消", lambda: self._choose(None), width=72, height=30,
                      fg=TEXT, bg="#E2E8F0", hover="#CBD5E1", border="#CBD5E1").pack(side="right")
        self.bind("<Escape>", lambda _e=None: self._choose(None))

    def _choose(self, scope):
        self.result = scope
        self.destroy()


class RulesDialog(BaseDialog):
    def __init__(self, parent, storage):
        super().__init__(parent, "全局发件人名单管理（全部邮箱账号共用）", 760, 540)
        self.storage = storage
        top = tk.Frame(self, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        top.pack(fill="x", padx=16, pady=(14, 8))
        tk.Label(top, text="新增 / 修改发件人（或整域 @域名）", bg=CARD, fg=TEXT, font=FONT_B).grid(row=0, column=0, padx=10, pady=8)
        self.var_sender = tk.StringVar()
        tk.Entry(top, textvariable=self.var_sender, width=34, font=FONT).grid(row=0, column=1, pady=8)
        self.var_cat = tk.StringVar(value=config.CATEGORY_NAMES[config.CAT_WHITE])
        ttk.Combobox(top, textvariable=self.var_cat, values=[config.CATEGORY_NAMES[c] for c in config.CATEGORIES],
                     state="readonly", width=10).grid(row=0, column=2, padx=8, pady=8)
        RoundedButton(top, "添加", self.add_rule, width=76, fg="white", bg=PRIMARY,
                      hover="#1D4ED8", border=PRIMARY, bold=True).grid(row=0, column=3, pady=8)

        filt = tk.Frame(self, bg=BG)
        filt.pack(fill="x", padx=16)
        tk.Label(filt, text="筛选", bg=BG, fg=MUTED, font=FONT).pack(side="left")
        self.var_filter = tk.StringVar()
        e = tk.Entry(filt, textvariable=self.var_filter, font=FONT)
        e.pack(side="left", fill="x", expand=True, padx=8)
        e.bind("<KeyRelease>", lambda _=None: self.refresh())
        self.count_label = tk.Label(filt, text="", bg=BG, fg=MUTED, font=FONT)
        self.count_label.pack(side="right")

        tf = tk.Frame(self, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        tf.pack(fill="both", expand=True, padx=16, pady=6)
        self.tree = ttk.Treeview(tf, columns=("sender", "cat"), show="headings")
        self.tree.heading("sender", text="发件人")
        self.tree.heading("cat", text="分类")
        self.tree.column("sender", width=520, anchor="w")
        self.tree.column("cat", width=140, anchor="w")
        sb = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True, padx=4, pady=4)
        sb.pack(side="right", fill="y")
        self.tree.tag_configure("code", foreground="#4F46E5")
        self.tree.tag_configure("white", foreground="#0D9488")
        self.tree.tag_configure("grey", foreground="#B45309")
        self.tree.tag_configure("black", foreground="#DC2626")

        bot = tk.Frame(self, bg=BG)
        bot.pack(fill="x", padx=16, pady=12)
        tk.Label(bot, text="选中后修改分类：", bg=BG, fg=MUTED, font=FONT).pack(side="left")
        self.var_edit_cat = tk.StringVar(value=config.CATEGORY_NAMES[config.CAT_WHITE])
        ttk.Combobox(bot, textvariable=self.var_edit_cat,
                     values=[config.CATEGORY_NAMES[c] for c in config.CATEGORIES],
                     state="readonly", width=10).pack(side="left", padx=6)
        RoundedButton(bot, "覆盖分类", self.change_selected, width=86).pack(side="left", padx=4)
        RoundedButton(bot, "删除记录", self.delete_selected, width=86, fg="white", bg="#DC2626",
                      hover="#B91C1C", border="#DC2626", bold=True).pack(side="left", padx=4)
        RoundedButton(bot, "导出 JSON", self.parent().export_backup, width=94).pack(side="left", padx=4)
        RoundedButton(bot, "导入 JSON", self.parent().import_backup, width=94).pack(side="left", padx=4)
        RoundedButton(bot, "完成", self.destroy, width=80, fg="white", bg=PRIMARY,
                      hover="#1D4ED8", border=PRIMARY, bold=True).pack(side="right")
        self.refresh()

    def refresh(self):
        for row in self.tree.get_children():
            self.tree.delete(row)
        rules = self.storage.get_rules()
        kw = self.var_filter.get().strip().lower()
        domain_n = sum(1 for k in rules if k.startswith("*@"))
        rows = []
        for sender, cat in sorted(rules.items()):
            disp = self._display_key(sender)
            if kw and kw not in sender and kw not in disp and kw not in config.CATEGORY_NAMES.get(cat, ""):
                continue
            rows.append((sender, disp, cat))
        self.count_label.config(text=f"共 {len(rules)} 条记录（其中整域规则 {domain_n} 条）")
        for sender, disp, cat in rows:
            self.tree.insert("", "end", iid=sender, values=(disp, config.CATEGORY_NAMES.get(cat, "灰箱")),
                             tags=(cat,))

    @staticmethod
    def _display_key(key: str) -> str:
        return "整域 " + key if key.startswith("*@") else key

    def add_rule(self):
        sender = self.var_sender.get().strip().lower()
        if not sender:
            messagebox.showwarning("输入有误", "请输入发件人邮箱地址；也可以输入整个域名（如 @aliexpress.com 或 aliexpress.com）整域加入。",
                                   parent=self)
            return
        # 支持直接输入域名：@aliexpress.com / aliexpress.com → *@aliexpress.com（含所有子域名）
        if sender.startswith("@"):
            sender = "*@" + sender[1:]
        elif "@" not in sender and "." in sender:
            sender = "*@" + sender
        cat = next((c for c, n in config.CATEGORY_NAMES.items() if n == self.var_cat.get()), config.CAT_WHITE)
        old = self.storage.get_rule(sender)
        if old and old != cat:
            if not messagebox.askyesno("重复发件人校验",
                                       f"发件人 {sender} 已存在于【{config.CATEGORY_NAMES[old]}】。\n"
                                       f"是否覆盖为【{config.CATEGORY_NAMES[cat]}】？", parent=self):
                return
        self.storage.set_rule(sender, cat)
        self.var_sender.set("")
        self.refresh()

    def change_selected(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选中一条记录。", parent=self)
            return
        cat = next((c for c, n in config.CATEGORY_NAMES.items() if n == self.var_edit_cat.get()), None)
        if cat:
            self.storage.set_rule(sel[0], cat)
            self.refresh()

    def delete_selected(self):
        sel = self.tree.selection()
        if not sel:
            return
        if messagebox.askyesno("删除记录", f"确定删除 {self._display_key(sel[0])} 的分类记录？", parent=self):
            self.storage.remove_rule(sel[0])
            self.refresh()


class AndroidDownloadDialog(BaseDialog):
    """显示安卓版独立下载二维码（安卓版与 Windows 版分开发布）。"""

    def __init__(self, parent, storage):
        super().__init__(parent, "安卓版下载二维码", 440, 520)
        self.storage = storage
        self._photo = None
        url = storage.get_settings().get("android_download_url", config.ANDROID_DOWNLOAD_URL)
        tk.Label(self, text="扫码下载安卓版", bg=BG, fg="#111827",
                 font=("Microsoft YaHei UI", 14, "bold")).pack(pady=(16, 4))
        tk.Label(self, text="安卓版与 Windows 版分开发布，扫码后在手机浏览器打开下载。",
                 bg=BG, fg=MUTED, font=("Microsoft YaHei UI", 9)).pack()
        ver = storage.get_settings().get("android_version", "")
        self.version_label = tk.Label(self, text=f"当前已同步安卓版：{ver}" if ver else "正在同步安卓最新版本…",
                                      bg=BG, fg="#4F46E5", font=("Microsoft YaHei UI", 9, "bold"))
        self.version_label.pack()
        self.qr_label = tk.Label(self, bg="white", width=280, height=280,
                                 highlightthickness=1, highlightbackground=BORDER)
        self.qr_label.pack(pady=10)

        # 底部按钮与地址栏先 pack(side="bottom")，避免小屏下被二维码挤出窗口底部
        bottom_box = tk.Frame(self, bg=BG)
        bottom_box.pack(side="bottom", fill="x")
        btn_row = tk.Frame(bottom_box, bg=BG)
        btn_row.pack(side="bottom", pady=(4, 10))
        RoundedButton(btn_row, "检查安卓更新", self.check_update, width=116,
                      fg="#4F46E5", bg="#EEF2FF", hover="#E0E7FF", border="#4F46E5", bold=True).pack(side="left", padx=4)
        RoundedButton(btn_row, "刷新二维码", self.refresh_qr, width=96).pack(side="left", padx=4)
        RoundedButton(btn_row, "打开下载页", self.open_link, width=96,
                      fg="#7B3FE4", bg="#F2EAFF", hover="#E6D8FF", border="#7B3FE4", bold=True).pack(side="left", padx=4)
        RoundedButton(btn_row, "关闭", self.destroy, width=64, fg="white", bg=PRIMARY,
                      hover="#1D4ED8", border=PRIMARY, bold=True).pack(side="left", padx=4)
        self.var_url = tk.StringVar(value=url)
        tk.Entry(bottom_box, textvariable=self.var_url, font=FONT, width=48).pack(side="bottom", padx=20, pady=6)
        tk.Label(bottom_box, text="下载地址（安卓发新版后自动同步，也可手动修改）", bg=BG, fg=MUTED,
                 font=("Microsoft YaHei UI", 9)).pack(side="bottom")
        self.refresh_qr(save=False)
        threading.Thread(target=self._fetch_latest, daemon=True).start()

    def check_update(self):
        threading.Thread(target=lambda: self._fetch_latest(True), daemon=True).start()

    def _fetch_latest(self, show_toast=False):
        info = fetch_android_release()
        if not info:
            if show_toast:
                self.after(0, lambda: messagebox.showinfo("检查更新", "暂时无法连接更新服务器，二维码仍指向当前版本。", parent=self))
            return
        tag, url = info
        self.storage.set_setting("android_version", tag)
        self.storage.set_setting("android_download_url", url)
        def _apply():
            self.var_url.set(url)
            self.refresh_qr(save=False)
            self.version_label.config(text=f"当前已同步安卓版：{tag}")
            if show_toast:
                messagebox.showinfo("检查更新", f"已是最新安卓版 {tag}，二维码已同步。", parent=self)
        self.after(0, _apply)

    def refresh_qr(self, save: bool = True):
        url = self.var_url.get().strip()
        if not url:
            return
        if save:
            self.storage.set_setting("android_download_url", url)
        if qrcode is None:
            self.qr_label.config(text="缺少二维码依赖")
            return
        qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M,
                           box_size=8, border=2)
        qr.add_data(url)
        qr.make(fit=True)
        img = qr.make_image(fill_color="#1E3A8A", back_color="white").convert("RGB")
        img = img.resize((260, 260), Image.Resampling.LANCZOS)
        self._photo = ImageTk.PhotoImage(img)
        self.qr_label.config(image=self._photo, text="")

    def open_link(self):
        url = self.var_url.get().strip()
        if url:
            self.storage.set_setting("android_download_url", url)
            webbrowser.open(url)
