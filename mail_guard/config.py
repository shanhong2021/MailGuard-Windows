# -*- coding: utf-8 -*-
"""全局常量、邮箱服务商预设与样式配置。"""
from __future__ import annotations

import os
import sys

APP_NAME = "邮件四分类管家"
APP_VERSION = "1.4.1"

# 安卓版与 Windows 版分开发布；Windows 端展示该地址的下载二维码
ANDROID_DOWNLOAD_URL = "https://github.com/shanhong2021/MailGuard-Android/releases/latest/download/MailGuard-Android.apk"
ANDROID_RELEASE_API = "https://api.github.com/repos/shanhong2021/MailGuard-Android/releases/latest"
ANDROID_APK_ASSET = "MailGuard-Android.apk"

# 自定义 IMAP 文件夹（每个账号首次连接自动创建）
FOLDER_CODE = "验证码箱"
FOLDER_GREY = "灰箱"

# 分类键
CAT_CODE = "code"
CAT_WHITE = "white"
CAT_BLACK = "black"
CAT_GREY = "grey"
CATEGORIES = (CAT_CODE, CAT_WHITE, CAT_BLACK, CAT_GREY)
CATEGORY_NAMES = {
    CAT_CODE: "码箱",
    CAT_WHITE: "白箱",
    CAT_BLACK: "黑名单",
    CAT_GREY: "灰箱",
}
CATEGORY_SHORT = {
    CAT_CODE: "码",
    CAT_WHITE: "白",
    CAT_BLACK: "黑",
    CAT_GREY: "灰",
}
CATEGORY_TARGET_FOLDER = {
    CAT_CODE: FOLDER_CODE,
    CAT_WHITE: "INBOX",
    CAT_GREY: FOLDER_GREY,
    CAT_BLACK: "__JUNK__",  # 运行时替换为该账号原生垃圾箱
}

# 面板键
PANEL_CODE = "code"
PANEL_WHITE = "white"
PANEL_GREY = "grey"
PANEL_JUNK = "junk"
PANELS = (PANEL_CODE, PANEL_WHITE, PANEL_GREY, PANEL_JUNK)
PANEL_TITLES = {
    PANEL_CODE: "码箱",
    PANEL_WHITE: "白箱",
    PANEL_GREY: "灰箱",
    PANEL_JUNK: "查看垃圾箱",
}

# 自动识别验证码关键词（不区分英文大小写）
VERIFY_KEYWORDS = (
    "验证码",
    "認証コード",
    "verify code",
    "confirmation code",
    "一次性密码",
    "認証番号",
    "確認コード",
)

PROVIDERS = {
    "QQ": {
        "name": "QQ 邮箱",
        "tag": "QQ",
        "host": "imap.qq.com",
        "port": 993,
        "ssl": True,
        "credential_hint": "QQ 邮箱授权码（非登录密码）",
        "color": "#1E6FD9",
        "bg_shades": ("#E4F0FF", "#D2E6FF", "#F1F7FF"),
        "junk_candidates": ("垃圾邮件", "Junk", "Junk Email", "Spam"),
    },
    "Gmail": {
        "name": "Gmail",
        "tag": "Gmail",
        "host": "imap.gmail.com",
        "port": 993,
        "ssl": True,
        "credential_hint": "谷歌应用专用密码（非登录密码）",
        "color": "#B8860B",
        "bg_shades": ("#FEF3C7", "#FDE68A", "#FFFBEB"),
        "junk_candidates": ("[Gmail]/Spam", "[Gmail]/垃圾邮件", "[Gmail]/迷惑メール",
                            "[Gmail]/スパム", "Spam", "Junk", "垃圾邮件", "迷惑メール"),
    },
    "YahooJP": {
        "name": "Yahoo 日本",
        "tag": "YahooJP",
        "host": "imap.mail.yahoo.co.jp",
        "port": 993,
        "ssl": True,
        # Yahoo! JAPAN 没有 yahoo.com 那种应用专用密码，IMAP 使用 Yahoo! JAPAN ID 登录密码
        "credential_hint": "Yahoo! JAPAN ID 登录密码（非应用专用密码）",
        "color": "#7B3FE4",
        "bg_shades": ("#F2EAFF", "#E6D8FF", "#F9F5FF"),
        "junk_candidates": ("Bulk Mail", "迷惑メール", "Junk", "Spam", "Bulk"),
    },
    "HotmailJP": {
        "name": "Hotmail 日本 (hotmail.co.jp)",
        "tag": "Hotmail",
        "host": "imap-mail.outlook.com",
        "port": 993,
        "ssl": True,
        "credential_hint": "微软应用密码（非登录密码）",
        "color": "#0284C7",
        "bg_shades": ("#E0F2FE", "#BAE6FD", "#F0F9FF"),
        "junk_candidates": ("Junk Email", "Junk", "垃圾邮件", "迷惑メール"),
    },
}

GENERIC_JUNK_CANDIDATES = (
    "Junk", "Spam", "Junk Email", "Bulk Mail", "垃圾邮件", "垃圾箱", "迷惑メール", "Bulk",
)

# 模糊回退关键词：兼容 Gmail 中文/日文界面如「[Gmail]/垃圾邮件」「[Gmail]/迷惑メール」
JUNK_HINTS = ("spam", "junk", "垃圾邮件", "迷惑メール", "スパム", "bulk")

# 默认容错参数
DEFAULT_SETTINGS = {
    "scan_interval_sec": 120,
    "network_timeout": 12,
    "max_retries": 2,
    "max_fetch_per_folder": 500,
    "max_scan_per_account": 100,
}

MAX_PROCESSED_UIDS_PER_FOLDER = 20000

# 公共邮箱域名：整域加入名单会把该邮箱服务的所有用户一起处理，界面上要额外提醒
FREE_MAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "qq.com", "foxmail.com", "163.com", "126.com", "yeah.net",
    "sina.com", "sina.cn", "sohu.com", "aliyun.com", "yahoo.co.jp", "ymail.ne.jp", "yahoo.com",
    "outlook.com", "hotmail.com", "hotmail.co.jp", "live.com", "live.jp", "msn.com",
    "icloud.com", "me.com", "mac.com", "docomo.ne.jp", "ezweb.ne.jp", "softbank.ne.jp",
    "au.com", "nifty.com", "biglobe.ne.jp", "ocn.ne.jp",
})


def data_dir() -> str:
    """本地数据目录：优先 exe 同级 MailGuardData，不可写时回退到 %APPDATA%。"""
    if getattr(sys, "frozen", False):
        base = os.path.dirname(os.path.abspath(sys.executable))
        candidate = os.path.join(base, "MailGuardData")
    else:
        candidate = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "MailGuardData")
    try:
        os.makedirs(candidate, exist_ok=True)
        probe = os.path.join(candidate, ".probe")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(probe)
        return candidate
    except OSError:
        fallback = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "MailGuardData")
        os.makedirs(fallback, exist_ok=True)
        return fallback
