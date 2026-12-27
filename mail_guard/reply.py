# -*- coding: utf-8 -*-
"""邮件回复：只读拉取原邮件回复信息 + 通过 SMTP 发送纯文本回复（复用账号授权码/密码）。"""
from __future__ import annotations

import email
import email.policy
import email.utils
import mimetypes
import os
import smtplib
import ssl
from email.message import EmailMessage

# 邮箱 SMTP 单封邮件上限通常约 25MB（base64 编码后体积约放大 33%），原始附件总量限制在 18MB 以内最稳妥
MAX_ATTACHMENT_BYTES = 18 * 1024 * 1024

from .imap_client import _decode_header_value, parse_message

# 各服务商 SMTP 配置（与 IMAP 使用同一套授权码 / 应用专用密码 / Yahoo ID 密码）
SMTP_PRESETS = {
    "QQ": ("smtp.qq.com", 465, True),
    "Gmail": ("smtp.gmail.com", 465, True),
    "YahooJP": ("smtp.mail.yahoo.co.jp", 465, True),
    "HotmailJP": ("smtp.office365.com", 587, False),  # STARTTLS
}


class ReplySendError(Exception):
    """回复拉取或发送失败，消息已转为可直接展示给用户的中文说明。"""


def reply_subject(subject: str) -> str:
    s = (subject or "").strip() or "(无主题)"
    if s.lower().startswith("re:"):
        return s
    return f"Re: {s}"


def parse_recipients(to_text: str) -> list[str]:
    """支持用英文/中文逗号、分号分隔多个收件人，返回合法邮箱地址列表。"""
    normalized = (to_text or "").replace("，", ",").replace("；", ",").replace(";", ",")
    addrs = [addr for _name, addr in email.utils.getaddresses([normalized]) if addr and "@" in addr]
    # 去重且保持顺序
    seen: set[str] = set()
    out: list[str] = []
    for a in addrs:
        key = a.lower()
        if key not in seen:
            seen.add(key)
            out.append(a)
    return out


def format_quote(orig: dict, body_text: str | None = None) -> str:
    """生成放在用户回复正文下方的引用块。"""
    orig = orig or {}
    lines = [
        "",
        "",
        "---------------- 原始邮件 ----------------",
        f"发件人：{orig.get('orig_from') or orig.get('from') or '(未知发件人)'}",
        f"时间：{orig.get('orig_date') or orig.get('date') or ''}",
        f"主题：{orig.get('orig_subject') or orig.get('subject') or ''}",
        "",
    ]
    body = body_text if body_text is not None else (orig.get("body") or "")
    body = body[:60000]
    for line in body.splitlines():
        lines.append("> " + line if line.strip() else ">")
    return "\n".join(lines)


def _best_payload(data) -> bytes:
    best = b""
    for item in data or []:
        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes):
            if len(item[1]) > len(best):
                best = item[1]
        elif isinstance(item, bytes) and len(item) > len(best) and b"\n" in item:
            best = item
    return best


def fetch_reply_context(session, uid: str) -> dict:
    """在已选中的文件夹中按 UID 只读下载原邮件（BODY.PEEK 不改变已读标记）。"""
    status, data = session._cmd(session.conn.uid, "FETCH", str(uid), "(BODY.PEEK[])")
    raw = _best_payload(data) if status == "OK" else b""
    if not raw:
        raise ReplySendError("原邮件已不存在或已被移动，无法读取回复内容（仍可直接填写正文发送）")
    info = parse_message(raw, str(uid))
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    reply_to = email.utils.parseaddr(_decode_header_value(str(msg.get("Reply-To") or "")))[1]
    orig_from_addr = reply_to or info.sender
    to_header = email.utils.parseaddr(_decode_header_value(str(msg.get("To") or "")))[1]
    delivered_to = _decode_header_value(str(msg.get("Delivered-To") or "")).strip()
    sender_disp = f"{info.sender_name} <{info.sender}>" if info.sender_name else info.sender
    return {
        "to": orig_from_addr,
        "subject": reply_subject(info.subject),
        "message_id": str(msg.get("Message-ID") or "").strip(),
        "references": str(msg.get("References") or "").strip(),
        "orig_from": sender_disp,
        "orig_date": info.date_str,
        "orig_subject": info.subject,
        "body": info.body_text or info.snippet or "",
        "to_header": to_header,
        "delivered_to": delivered_to,
    }


def from_address_for(account: dict, login_user: str = "", delivered_to: str = "", to_header: str = "") -> str:
    """推导 SMTP 发件人地址：优先账号自身邮箱地址；Yahoo 容错只填 ID 登录或地址笔误。"""
    provider = account.get("provider", "")
    username = (account.get("username") or "").strip()
    if provider != "YahooJP":
        if "@" in username:
            return username
        if login_user and "@" in login_user:
            return login_user
        return username
    # Yahoo 日本：只认本机登录 ID 对应的 yahoo.co.jp / ymail.ne.jp 地址，避免转发信的 Delivered-To 串号
    local = (login_user or username.split("@", 1)[0]).split("@", 1)[0].lower()
    for addr in (delivered_to, to_header, username):
        addr = (addr or "").strip()
        if "@" not in addr:
            continue
        a_local, a_dom = addr.split("@", 1)
        if a_local.lower() == local and a_dom.lower() in ("yahoo.co.jp", "ymail.ne.jp"):
            return f"{a_local}@{a_dom.lower()}"
    return f"{local}@yahoo.co.jp"


def validate_attachments(paths: list[str] | None) -> list[str]:
    """去重并校验附件存在且总大小不超限，返回规范化路径列表。"""
    out: list[str] = []
    total = 0
    for raw in paths or []:
        p = os.path.abspath(os.fspath(raw))
        if p in out:
            continue
        if not os.path.exists(p):
            raise ReplySendError(f"附件不存在或已被移动：\n{os.path.basename(p)}")
        if not os.path.isfile(p):
            raise ReplySendError(f"只能附加文件，不能附加文件夹：\n{os.path.basename(p)}")
        size = os.path.getsize(p)
        total += size
        out.append(p)
    if total > MAX_ATTACHMENT_BYTES:
        mb = total / (1024 * 1024)
        raise ReplySendError(
            f"附件总大小 {mb:.1f}MB 超过 {MAX_ATTACHMENT_BYTES // (1024 * 1024)}MB 上限"
            "（邮箱服务器对编码后的单封邮件通常限制 25MB）。\n请分批发送，或先压缩/上传到网盘后发送链接。"
        )
    return out


def build_reply_message(*, from_addr: str, to_text: str, subject: str, full_body: str,
                        orig: dict | None = None, attachments: list[str] | None = None) -> EmailMessage:
    recips = parse_recipients(to_text)
    if not recips:
        raise ReplySendError("收件人邮箱地址格式不正确，请检查后再发送")
    att_paths = validate_attachments(attachments)
    orig = orig or {}
    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = ", ".join(recips)
    msg["Subject"] = (subject or "").strip() or reply_subject(orig.get("orig_subject", ""))
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg["Message-ID"] = email.utils.make_msgid("mailguard")
    if orig.get("message_id"):
        msg["In-Reply-To"] = orig["message_id"]
        refs = (orig.get("references") or "").strip()
        msg["References"] = (refs + " " + orig["message_id"]).strip()
    msg.set_content(full_body, subtype="plain", charset="utf-8")
    for path in att_paths:
        ctype, _ = mimetypes.guess_type(os.path.basename(path))
        if ctype and "/" in ctype:
            maintype, subtype = ctype.split("/", 1)
        else:
            maintype, subtype = "application", "octet-stream"
        with open(path, "rb") as fh:
            data = fh.read()
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=os.path.basename(path))
    return msg


def smtp_login_candidates(account: dict, from_addr: str, login_user: str = "") -> list[str]:
    username = (account.get("username") or "").strip()
    if account.get("provider") == "YahooJP":
        ordered = [from_addr, login_user, username.split("@", 1)[0], username]
    else:
        ordered = [username, from_addr, login_user]
    out: list[str] = []
    for item in ordered:
        item = (item or "").strip()
        if item and item not in out:
            out.append(item)
    return out


def send_reply_email(account: dict, settings: dict, msg: EmailMessage,
                     from_addr: str, login_user: str = "") -> None:
    provider = account.get("provider", "")
    preset = SMTP_PRESETS.get(provider)
    if not preset:
        raise ReplySendError(f"暂不支持该服务商（{provider}）的 SMTP 回复发送")
    host, port, use_ssl = preset
    timeout = max(int(settings.get("network_timeout", 12) or 12), 15)
    password = account.get("auth_code") or ""
    candidates = smtp_login_candidates(account, from_addr, login_user)

    client = None
    try:
        if use_ssl:
            client = smtplib.SMTP_SSL(host, port, timeout=timeout, context=ssl.create_default_context())
        else:
            client = smtplib.SMTP(host, port, timeout=timeout)
            client.ehlo()
            client.starttls(context=ssl.create_default_context())
            client.ehlo()

        last_auth_err: Exception | None = None
        logged_in = False
        for user in candidates:
            try:
                client.login(user, password)
                logged_in = True
                break
            except smtplib.SMTPAuthenticationError as exc:
                last_auth_err = exc
                continue
        if not logged_in:
            detail = str(last_auth_err)[:140] if last_auth_err else "无可用登录名"
            raise ReplySendError(
                "SMTP 登录被邮箱服务器拒绝。请确认：1) 授权码/应用密码与 IMAP 相同且 SMTP 服务已开启；"
                "2) Yahoo 日本网页版 設定→IMAP/POP/SMTPアクセス 中已允许「公式サービス以外からのアクセス」并把 SMTP 设为「利用する」。"
                f"服务器返回：{detail}"
            )

        client.send_message(msg, from_addr=from_addr)
    except ReplySendError:
        raise
    except smtplib.SMTPRecipientsRefused as exc:
        raise ReplySendError(f"收件人地址被服务器拒收：{exc}") from exc
    except (smtplib.SMTPException, OSError, TimeoutError, ssl.SSLError) as exc:
        raise ReplySendError(f"通过 {host} 发送回复失败：{exc}") from exc
    finally:
        if client is not None:
            try:
                client.quit()
            except Exception:
                pass
