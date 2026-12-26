# -*- coding: utf-8 -*-
"""四分类判定：只自动识别验证码，其余默认灰箱；人工名单优先于自动识别。

名单支持两种键：
- 精确地址：`ae-item-radar45@newarrival.aliexpress.com`
- 整个域名：`*@aliexpress.com`（同时覆盖所有子域名，如 newarrival.aliexpress.com）

匹配优先级：精确地址 > 更具体的域名（子域名）> 上级域名 > 自动验证码识别。
"""
from __future__ import annotations

from . import config
from .imap_client import MailInfo


def verify_keyword_hits(mail: MailInfo) -> list[str]:
    text = ((mail.subject or "") + "\n" + (mail.body_text or "")).lower()
    return [kw for kw in config.VERIFY_KEYWORDS if kw.lower() in text]


def sender_domain(sender: str | None) -> str:
    s = (sender or "").strip().lower()
    if "@" not in s:
        return ""
    return s.rsplit("@", 1)[1].strip("<> ")


# 两级公共后缀（co.jp 等）：取品牌根域名时要保留三段
_TWO_LEVEL_SUFFIXES = frozenset({
    "co.jp", "ne.jp", "or.jp", "go.jp", "ac.jp", "ed.jp", "gr.jp", "ad.jp",
    "com.sg", "com.cn", "com.hk", "com.tw", "com.au", "com.my", "com.ph", "com.vn",
    "com.br", "com.mx", "com.ar", "com.tr", "com.co", "com.pe", "com.ua",
    "co.uk", "co.kr", "co.nz", "co.id", "co.th", "co.in", "co.za", "co.il", "co.id",
})


def root_domain(sender_or_domain: str | None) -> str:
    """取品牌根域名：ae-x@newarrival.aliexpress.com → aliexpress.com；
    xx@email.shop.co.jp → shop.co.jp；已是域名或 *@域名 也可传入。"""
    s = (sender_or_domain or "").strip().lower()
    if not s:
        return ""
    d = sender_domain(s) if "@" in s else s.lstrip("*@")
    parts = [p for p in d.split(".") if p]
    if len(parts) <= 2:
        return ".".join(parts)
    if ".".join(parts[-2:]) in _TWO_LEVEL_SUFFIXES:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def domain_matches(sender: str | None, domain: str) -> bool:
    """发件人是否属于该域名（含任意层级的子域名）。"""
    d = sender_domain(sender)
    dom = (domain or "").strip().lower().lstrip("@")
    if not d or not dom:
        return False
    return d == dom or d.endswith("." + dom)


def rule_for(rules: dict[str, str], sender: str | None) -> str | None:
    """查发件人对应的名单分类：先精确地址，再按域名从具体到宽泛逐级匹配。"""
    s = (sender or "").strip().lower()
    if not s:
        return None
    hit = rules.get(s)
    if hit:
        return hit
    if "@" not in s or not rules:
        return None
    parts = sender_domain(s).split(".")
    for i in range(len(parts) - 1):
        hit = rules.get("*@" + ".".join(parts[i:]))
        if hit:
            return hit
    return None


def classify_inbox(mail: MailInfo, rules: dict[str, str]) -> tuple[str, str]:
    """返回 (分类键, 判定理由)。仅用于收件箱新邮件自动归类。"""
    manual = rule_for(rules, mail.sender)
    if manual == config.CAT_CODE:
        return config.CAT_CODE, "命中验证码名单（人工优先）"
    if manual == config.CAT_WHITE:
        return config.CAT_WHITE, "命中白名单（人工优先于自动识别），留在收件箱"
    if manual == config.CAT_BLACK:
        return config.CAT_BLACK, "命中黑名单（人工优先）"
    if manual == config.CAT_GREY:
        return config.CAT_GREY, "命中灰名单（人工优先）"

    hits = verify_keyword_hits(mail)
    if hits:
        return config.CAT_CODE, "自动识别验证码关键词：" + "、".join(hits)
    return config.CAT_GREY, "非验证码且不在白/黑名单，自动进入灰箱"
