# -*- coding: utf-8 -*-
"""IMAP 底层客户端：modified UTF-7 文件夹名、重试容错、邮件解析与移动。"""
from __future__ import annotations

import base64
import email
import email.header
import email.policy
import email.utils
import html
import imaplib
import re
import socket
import ssl
import time
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime

from . import config


class NetworkError(Exception):
    """网络/服务器异常，禁止移动邮件或修改本地名单。"""


class AuthError(NetworkError):
    """账号/授权码认证失败：不做反复重试，避免触发邮箱临时登录限制。"""


NETWORK_EXCEPTIONS = (
    imaplib.IMAP4.error,
    OSError,
    socket.timeout,
    ssl.SSLError,
    TimeoutError,
    ConnectionError,
)


# ---------- IMAP modified UTF-7 ----------
def encode_mutf7(text: str) -> str:
    out: list[str] = []
    buf = bytearray()

    def flush() -> None:
        if buf:
            b64 = base64.b64encode(bytes(buf)).decode("ascii").rstrip("=").replace(",", "/")
            out.append("&" + b64 + "-")
            buf.clear()

    for ch in text:
        code = ord(ch)
        if 0x20 <= code <= 0x7E and ch != "&":
            flush()
            out.append(ch)
        elif ch == "&":
            flush()
            out.append("&-")
        else:
            buf.extend(ch.encode("utf-16-be"))
    flush()
    return "".join(out)


def decode_mutf7(text: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(text):
        amp = text.find("&", i)
        if amp < 0:
            out.append(text[i:])
            break
        out.append(text[i:amp])
        dash = text.find("-", amp + 1)
        if dash < 0:
            out.append(text[amp:])
            break
        part = text[amp + 1:dash]
        if part == "":
            out.append("&")
        else:
            b64 = part.replace(",", "+") + "=" * ((4 - len(part) % 4) % 4)
            try:
                out.append(base64.b64decode(b64).decode("utf-16-be"))
            except Exception:
                out.append(text[amp:dash + 1])
        i = dash + 1
    return "".join(out)


def _read_quoted_or_literal(data: bytes, pos: int) -> tuple[bytes, int]:
    """读取 LIST 响应中的引号串或字面量，返回原始字节与结束位置。"""
    n = len(data)
    while pos < n and data[pos] in (32, 9):
        pos += 1
    if pos >= n:
        return b"", pos
    if data[pos] == ord('"'):
        pos += 1
        buf = bytearray()
        while pos < n:
            c = data[pos]
            if c == ord("\\") and pos + 1 < n:
                buf.append(data[pos + 1])
                pos += 2
                continue
            if c == ord('"'):
                pos += 1
                break
            buf.append(c)
            pos += 1
        return bytes(buf), pos
    if data[pos] == ord("{"):
        end = data.find(b"}", pos)
        if end < 0:
            return b"", n
        size = int(data[pos + 1:end].split(b"+")[0])
        start = end + 1
        if data[start:start + 2] == b"\r\n":
            start += 2
        return data[start:start + size], min(start + size, n)
    end = pos
    while end < n and data[end] not in (32, 9, 13, 10):
        end += 1
    return data[pos:end], end


def parse_list_line(line: bytes) -> tuple[str, set[str]] | None:
    """解析 LIST 响应行 -> (解码后的文件夹名, flags 集合)。"""
    try:
        line = line.strip()
        if not line.startswith(b"("):
            return None
        depth = 0
        flags_end = -1
        in_quote = False
        for i, c in enumerate(line):
            if c == ord('"'):
                in_quote = not in_quote
            elif not in_quote and c == ord("("):
                depth += 1
            elif not in_quote and c == ord(")"):
                depth -= 1
                if depth == 0:
                    flags_end = i
                    break
        if flags_end < 0:
            return None
        flags = {f.decode("ascii", errors="ignore").upper() for f in line[1:flags_end].split()}
        pos = flags_end + 1
        # delimiter token
        _, pos = _read_quoted_or_literal(line, pos)
        raw_name, _ = _read_quoted_or_literal(line, pos)
        name = decode_mutf7(raw_name.decode("ascii", errors="replace"))
        return name, flags
    except Exception:
        return None


@dataclass
class MailInfo:
    uid: str
    sender: str
    sender_name: str
    subject: str
    date_str: str
    snippet: str
    body_text: str = field(repr=False, default="")
    flags: str = ""


def _decode_header_value(raw: str | None) -> str:
    if not raw:
        return ""
    try:
        parts = email.header.decode_header(raw)
        chunks: list[str] = []
        for text, charset in parts:
            if isinstance(text, bytes):
                cs = charset or "utf-8"
                try:
                    chunks.append(text.decode(cs, errors="replace"))
                except (LookupError, UnicodeError):
                    try:
                        chunks.append(text.decode("utf-8", errors="replace"))
                    except Exception:
                        chunks.append(text.decode("latin-1", errors="replace"))
            else:
                chunks.append(str(text))
        return "".join(chunks).strip()
    except Exception:
        return str(raw).strip()


def _html_to_text(raw_html: str) -> str:
    """把 HTML 正文转成保留段落换行的可读纯文本，供完整预览显示。"""
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw_html)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|tr|li|h[1-6]|table|blockquote|section)>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text).replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t\u00a0]+", " ", line).strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def parse_message(raw: bytes, uid: str, flags: str = "") -> MailInfo:
    """解析 RFC822 邮件，兼容中文/日文编码。"""
    try:
        msg = email.message_from_bytes(raw, policy=email.policy.default)
    except Exception:
        msg = email.message_from_bytes(raw)
    from_raw = _decode_header_value(msg.get("From"))
    sender_name, sender = email.utils.parseaddr(from_raw)
    if not sender:
        sender = sender_name or from_raw or "(未知发件人)"
        sender_name = ""
    sender = sender.strip().lower()
    sender_name = _decode_header_value(sender_name)
    subject = _decode_header_value(msg.get("Subject")) or "(无主题)"

    date_str = ""
    date_raw = msg.get("Date")
    if date_raw:
        try:
            dt = parsedate_to_datetime(str(date_raw))
            date_str = dt.strftime("%Y-%m-%d %H:%M")
        except Exception:
            date_str = str(date_raw)[:32]

    plain = ""
    try:
        if msg.is_multipart():
            for part in msg.walk():
                ctype = part.get_content_type()
                disp = str(part.get("Content-Disposition") or "")
                if ctype == "text/plain" and "attachment" not in disp.lower():
                    try:
                        plain = part.get_content()
                    except Exception:
                        payload = part.get_payload(decode=True) or b""
                        plain = payload.decode("utf-8", errors="replace")
                    break
            if not plain:
                for part in msg.walk():
                    if part.get_content_type() == "text/html" and "attachment" not in str(part.get("Content-Disposition") or "").lower():
                        try:
                            plain = _html_to_text(part.get_content())
                        except Exception:
                            payload = part.get_payload(decode=True) or b""
                            plain = _html_to_text(payload.decode("utf-8", errors="replace"))
                        break
        else:
            try:
                plain = msg.get_content()
            except Exception:
                payload = msg.get_payload(decode=True) or b""
                for enc in ("utf-8", "gb18030", "iso-2022-jp", "shift_jis", "latin-1"):
                    try:
                        plain = payload.decode(enc)
                        break
                    except UnicodeDecodeError:
                        continue
                else:
                    plain = payload.decode("utf-8", errors="replace")
            if msg.get_content_type() == "text/html":
                plain = _html_to_text(plain)
    except Exception:
        plain = ""

    if not isinstance(plain, str):
        plain = str(plain)
    plain = re.sub(r"\r\n", "\n", plain)
    snippet = re.sub(r"\s+", " ", plain).strip()[:400]
    return MailInfo(
        uid=str(uid),
        sender=sender,
        sender_name=sender_name,
        subject=subject,
        date_str=date_str,
        snippet=snippet,
        body_text=plain[:200000],
        flags=flags,
    )


def _expand_uid_set(spec: str) -> list[int]:
    """展开 IMAP UID 集合（如 1,3:5,8）为整数列表。"""
    out: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if ":" in part:
            a, b = part.split(":", 1)
            lo, hi = int(a), int(b)
            if lo > hi:
                lo, hi = hi, lo
            out.extend(range(lo, hi + 1))
        else:
            out.append(int(part))
    return out


def parse_copyuid(data, src_uids: list[str]) -> list[str]:
    """解析 UID MOVE/COPY 响应中的 [COPYUID <validity> <src> <dst>]，按 src_uids 顺序返回新 UID（未知为空串）。"""
    mapping: dict[str, str] = {}
    for item in data or []:
        try:
            chunk = item.decode("ascii", "ignore") if isinstance(item, bytes) else str(item)
        except Exception:
            continue
        for m in re.finditer(r"COPYUID\s+\d+\s+([0-9:,*]+)\s+([0-9:,*]+)", chunk):
            try:
                src = _expand_uid_set(m.group(1))
                dst = _expand_uid_set(m.group(2))
            except ValueError:
                continue
            if len(src) == len(dst):
                for s, d in zip(src, dst):
                    mapping[str(s)] = str(d)
    return [mapping.get(str(u), "") for u in src_uids]


def _uids_from_search(data) -> list[str]:
    text = b" ".join(d for d in (data or []) if isinstance(d, bytes)).decode("ascii", errors="ignore")
    return [x for x in text.split() if x.isdigit()]


def retry_call(fn, attempts: int = 3, base_delay: float = 0.8):
    """有限次数重试；失败抛 NetworkError。"""
    last_exc: Exception | None = None
    for i in range(max(1, attempts)):
        try:
            return fn()
        except AuthError:
            raise
        except NETWORK_EXCEPTIONS as exc:
            last_exc = exc
            if i < attempts - 1:
                time.sleep(base_delay * (i + 1))
    raise NetworkError(f"网络或服务器异常：{last_exc}") from last_exc


class IMAPSession:
    """一次连接一个账号；所有操作带有限重试。"""

    def __init__(self, account: dict, settings: dict):
        self.account = account
        self.timeout = int(settings.get("network_timeout", 12))
        self.max_retries = int(settings.get("max_retries", 2)) + 1
        self.conn: imaplib.IMAP4_SSL | None = None
        self.folders: dict[str, str] = {}  # 解码名 -> 原始名
        self.logger = None  # 可选回调 (level, message)，由 engine 注入到运行日志

    def __enter__(self) -> "IMAPSession":
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def connect(self) -> None:
        host = self.account["host"]
        port = int(self.account.get("port", 993))
        username = self.account["username"]
        auth_code = self.account["auth_code"]

        def _open():
            if self.account.get("use_ssl", True):
                conn = imaplib.IMAP4_SSL(host, port, timeout=self.timeout)
            else:
                conn = imaplib.IMAP4(host, port, timeout=self.timeout)
            # 优先使用上次登录成功的用户名，避免 Yahoo! JAPAN 每次都先失败一次再回退 ID
            candidates: list[str] = []
            cached = self.account.get("_cached_login_user")
            if cached and cached != username:
                candidates.append(cached)
            candidates.append(username)
            if self.account.get("provider") == "YahooJP" and "@" in username:
                short = username.split("@", 1)[0]
                if short not in candidates:
                    candidates.append(short)
            first_auth_err = None
            for candidate in candidates:
                try:
                    conn.login(candidate, auth_code)
                except imaplib.IMAP4.error as err:
                    upper = str(err).upper()
                    if any(k in upper for k in ("AUTHENTICATIONFAILED", "INCORRECT USERNAME",
                                                "INVALID CREDENTIAL", "LOGIN FAILED", "INVALID LOGIN")):
                        if first_auth_err is None:
                            first_auth_err = err
                        continue
                    try:
                        conn.logout()
                    except Exception:
                        pass
                    raise
                except Exception:
                    try:
                        conn.logout()
                    except Exception:
                        pass
                    raise
                else:
                    self.account["_login_user_used"] = candidate
                    return conn
            try:
                conn.logout()
            except Exception:
                pass
            raise AuthError(f"账号或授权码校验失败：{first_auth_err}")

        self.conn = retry_call(_open, self.max_retries)
        # QQ 邮箱 IMAP 需要客户端 ID，否则可能返回 Unsafe Login
        if self.account.get("provider") == "QQ":
            try:
                self.conn._simple_command("ID", '("name" "MailGuard" "version" "1.0.0")')
            except Exception:
                pass
        self.refresh_folders()

    def close(self) -> None:
        if self.conn is not None:
            try:
                self.conn.logout()
            except Exception:
                pass
            self.conn = None

    def _cmd(self, fn, *args, **kwargs):
        if self.conn is None:
            raise NetworkError("IMAP 未连接")
        return retry_call(lambda: fn(*args, **kwargs), self.max_retries)

    @staticmethod
    def _qfolder(raw: str) -> str:
        """IMAP 文件夹名加引号；imaplib 不会自动转义参数。"""
        return '"' + raw.replace("\\", "\\\\").replace('"', '\\"') + '"'

    def refresh_folders(self) -> dict[str, str]:
        # imaplib.list 默认参数为 ('""', '*')，必须传带引号的空串；
        # 传 Python 空串 "" 会发出畸形命令 'LIST  *'，QQ 邮箱会返回 [CLIENTBUG] LIST parameters。
        status, data = self._cmd(self.conn.list)
        if status != "OK":
            raise NetworkError(f"读取文件夹列表失败：{status}")
        mapping: dict[str, str] = {}
        for raw in data or []:
            parsed = parse_list_line(raw if isinstance(raw, bytes) else str(raw).encode("utf-8"))
            if parsed:
                name, flags = parsed
                if "\\Noselect" in flags:
                    continue
                mapping[name] = encode_mutf7(name)
        self.folders = mapping
        return mapping

    def subscribe_folder(self, raw: str, display_name: str = "") -> bool:
        """执行 IMAP SUBSCRIBE 订阅文件夹。

        任何异常或服务器拒绝（NO/BAD）只记警告日志并返回 False，绝不抛出、不中断主流程。
        """
        label = display_name or raw
        try:
            if self.conn is None:
                raise NetworkError("IMAP 未连接")
            # 直接执行一次（不走网络重试），避免某些服务器拒绝 SUBSCRIBE 时白白等待
            status, _ = self.conn.subscribe(self._qfolder(raw))
            if str(status).upper() != "OK":
                self._warn(f"订阅文件夹【{label}】未成功（服务器返回 {status}），不影响后续读写与分类")
                return False
            return True
        except Exception as exc:
            self._warn(f"订阅文件夹【{label}】时出现异常：{exc}（已忽略，不影响后续邮件操作）")
            return False

    def _warn(self, message: str) -> None:
        logger = self.logger
        if callable(logger):
            try:
                logger("warn", message)
            except Exception:
                pass

    def ensure_folder(self, name: str) -> str:
        if name in self.folders:
            self.subscribe_folder(self.folders[name], name)
            return self.folders[name]
        raw = encode_mutf7(name)
        status, _ = self._cmd(self.conn.create, self._qfolder(raw))
        if status != "OK":
            # 某些服务器创建后需刷新列表才能识别
            self.refresh_folders()
            if name in self.folders:
                self.subscribe_folder(self.folders[name], name)
                return self.folders[name]
            raise NetworkError(f"创建文件夹【{name}】失败：{status}")
        self.folders[name] = raw
        # QQ 创建后通常自动订阅，Gmail 与日本 Yahoo 不会；所有邮箱统一显式 SUBSCRIBE（失败仅警告）
        self.subscribe_folder(raw, name)
        return raw

    def find_junk_folder(self) -> str | None:
        provider = self.account.get("provider", "")
        candidates = config.PROVIDERS.get(provider, {}).get("junk_candidates", ())
        lowered = {name.lower(): name for name in self.folders}
        for cand in candidates:
            if cand.lower() in lowered:
                return self.folders[lowered[cand.lower()]]
        for cand in config.GENERIC_JUNK_CANDIDATES:
            if cand.lower() in lowered:
                return self.folders[lowered[cand.lower()]]
        # 模糊回退：兼容 Gmail 中文/日文界面的「[Gmail]/垃圾邮件」「[Gmail]/迷惑メール」等
        for name, raw in self.folders.items():
            low = name.lower()
            if any(hint in low for hint in config.JUNK_HINTS):
                return raw
        return None

    def select(self, folder_name: str) -> int:
        raw = "INBOX" if folder_name == "INBOX" else self._qfolder(self.folders.get(folder_name, encode_mutf7(folder_name)))
        status, data = self._cmd(self.conn.select, raw, False)
        if status != "OK":
            raise NetworkError(f"无法打开文件夹【{folder_name}】：{status}")
        try:
            return int(data[0])
        except (TypeError, ValueError, IndexError):
            return 0

    def search_uids(self, criterion: str = "ALL") -> list[str]:
        status, data = self._cmd(self.conn.uid, "SEARCH", None, criterion)
        if status != "OK":
            raise NetworkError(f"搜索文件夹失败：{status}")
        return _uids_from_search(data)

    def search_from(self, sender: str) -> list[str] | None:
        """按发件人地址搜索当前文件夹全部 UID（不受面板 300 封上限影响）。

        返回 None 表示该发件人地址无法用服务器搜索（非 ASCII），调用方应回退到缓存。
        返回 [] 表示搜索成功但没有匹配邮件。
        """
        addr = (sender or "").strip()
        if not addr or not addr.isascii():
            return None
        quoted = '"' + addr.replace("\\", "\\\\").replace('"', '\\"') + '"'
        try:
            status, data = self._cmd(self.conn.uid, "SEARCH", "FROM", quoted)
        except NetworkError:
            raise
        if status != "OK":
            return []
        return _uids_from_search(data)

    def fetch_headers_batch(self, uids: list[str], batch_size: int = 80) -> list[MailInfo]:
        """批量只取邮件头，供面板列表高速加载（不下载正文和附件）。"""
        result: list[MailInfo] = []
        query = "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)] FLAGS)"
        for start in range(0, len(uids), batch_size):
            chunk = uids[start:start + batch_size]
            status, data = self._cmd(self.conn.uid, "FETCH", ",".join(chunk), query)
            if status != "OK" or not data:
                continue
            grouped: dict[str, dict] = {}
            current_uid: str | None = None
            for item in data:
                if not isinstance(item, tuple) or len(item) < 2:
                    continue
                meta = item[0] if isinstance(item[0], bytes) else b""
                payload = item[1] if isinstance(item[1], bytes) else b""
                # 不同服务器 UID 位置不同：QQ 常见 `(UID 123 BODY[...]`，
                # 雅虎是 `(FLAGS (...) UID 123 BODY[...]`，必须在整个响应段里搜索 UID 令牌
                m = re.search(rb"\bUID\s+(\d+)", meta)
                if m:
                    current_uid = m.group(1).decode("ascii")
                if current_uid is None:
                    continue
                entry = grouped.setdefault(current_uid, {"head": b"", "flags": ""})
                if b"HEADER.FIELDS" in meta or len(payload) > len(entry["head"]):
                    entry["head"] = payload
                if not entry["flags"]:
                    fm = re.search(rb"FLAGS\s*\(([^)]*)\)", meta)
                    if fm:
                        entry["flags"] = fm.group(1).decode("ascii", errors="ignore")
            for uid in chunk:
                entry = grouped.get(uid)
                if entry and entry["head"]:
                    result.append(parse_message(entry["head"], uid, entry["flags"]))
        return result

    def fetch_mail(self, uid: str) -> MailInfo | None:
        status, data = self._cmd(self.conn.uid, "FETCH", uid, "(BODY.PEEK[] FLAGS)")
        if status != "OK" or not data:
            return None
        flags = ""
        best = b""
        for item in data:
            if isinstance(item, tuple) and len(item) >= 2:
                meta = item[0] if isinstance(item[0], bytes) else b""
                payload = item[1] if isinstance(item[1], bytes) else b""
                if b"FLAGS" in meta and not flags:
                    m = re.search(rb"FLAGS\s*\(([^)]*)\)", meta)
                    if m:
                        flags = m.group(1).decode("ascii", errors="ignore")
                if len(payload) > len(best):
                    best = payload
            elif isinstance(item, bytes) and len(item) > len(best) and b"\n" in item:
                best = item
        if not best:
            return None
        return parse_message(best, uid, flags)

    def move_uid(self, uid: str, dest_raw: str) -> str | None:
        """移动一封邮件，返回目标文件夹中的新 UID（服务器未返回 COPYUID 时为 None）。"""
        uids = self.move_uids([str(uid)], dest_raw)
        return uids[0] if uids and uids[0] else None

    def move_uids(self, uids: list[str], dest_raw: str) -> list[str]:
        """批量移动邮件（单条 UID MOVE 命令），返回与 uids 顺序对应的新 UID 列表（未知为空串）。

        优先 UID MOVE；不支持则 COPY + \\Deleted + EXPUNGE。失败抛 NetworkError。
        """
        uids = [str(u) for u in uids if str(u).strip()]
        if not uids:
            return []
        dest = self._qfolder(dest_raw)
        uid_set = ",".join(uids)
        try:
            status, data = self.conn.uid("MOVE", uid_set, dest)
        except Exception:
            status, data = "NO", []
        if status == "OK":
            got = parse_copyuid(data, uids)
            return [g or "" for g in got]
        # 回退：COPY 到目标文件夹，再打 \Deleted 并 EXPUNGE
        status, data = self._cmd(self.conn.uid, "COPY", uid_set, dest)
        if status != "OK":
            raise NetworkError(f"复制邮件失败：{status}")
        got = parse_copyuid(data, uids)
        status, _ = self._cmd(self.conn.uid, "STORE", uid_set, "+FLAGS", r"(\Deleted)")
        if status != "OK":
            raise NetworkError(f"标记删除失败：{status}")
        status, _ = self._cmd(self.conn.expunge)
        if status != "OK":
            raise NetworkError(f"永久删除失败：{status}")
        return [g or "" for g in got]

    def delete_uid(self, uid: str) -> None:
        self.delete_uids([str(uid)])

    def delete_uids(self, uids: list[str]) -> None:
        """批量永久删除（标记 \\Deleted 后 EXPUNGE）。失败抛 NetworkError。"""
        uids = [str(u) for u in uids if str(u).strip()]
        if not uids:
            return
        uid_set = ",".join(uids)
        status, _ = self._cmd(self.conn.uid, "STORE", uid_set, "+FLAGS", r"(\Deleted)")
        if status != "OK":
            raise NetworkError(f"标记删除失败：{status}")
        status, _ = self._cmd(self.conn.expunge)
        if status != "OK":
            raise NetworkError(f"永久删除失败：{status}")
