# -*- coding: utf-8 -*-
"""四分类判定：只自动识别验证码，其余默认灰箱；人工名单优先于自动识别。"""
from __future__ import annotations

from . import config
from .imap_client import MailInfo


def verify_keyword_hits(mail: MailInfo) -> list[str]:
    text = ((mail.subject or "") + "\n" + (mail.body_text or "")).lower()
    return [kw for kw in config.VERIFY_KEYWORDS if kw.lower() in text]


def classify_inbox(mail: MailInfo, rules: dict[str, str]) -> tuple[str, str]:
    """返回 (分类键, 判定理由)。仅用于收件箱新邮件自动归类。"""
    manual = rules.get((mail.sender or "").strip().lower())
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
