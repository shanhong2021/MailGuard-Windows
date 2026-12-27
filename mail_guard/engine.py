# -*- coding: utf-8 -*-
"""业务引擎：多账号并行扫描、面板加载、手动分类、批量清除。

线程模型：所有方法都在 Worker 单线程中执行；面板状态维护在 self._last_panels 中，
每次变化只做增量更新并推送给 UI，不再为了刷新界面重连全部账号。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import time
from dataclasses import dataclass, asdict
from typing import Callable

from . import config
from . import reply as reply_mod
from .classifier import classify_inbox, domain_matches, root_domain, rule_for
from .imap_client import IMAPSession, MailInfo, NetworkError
from .storage import Storage

CATEGORY_PANEL = {
    config.CAT_CODE: config.PANEL_CODE,
    config.CAT_WHITE: config.PANEL_WHITE,
    config.CAT_GREY: config.PANEL_GREY,
    config.CAT_BLACK: config.PANEL_JUNK,
}


@dataclass
class MailItem:
    key: str
    account_id: str
    account_label: str
    provider: str
    shade: int
    panel: str
    folder: str
    uid: str
    sender: str
    sender_name: str
    subject: str
    date_str: str
    snippet: str

    def to_dict(self) -> dict:
        return asdict(self)


class _CooldownSkip(Exception):
    """认证失败冷却期内跳过自动登录，避免触发邮箱临时封锁。"""


class Engine:
    def __init__(
        self,
        storage: Storage,
        emit_log: Callable[[str, str, str], None],
        emit_progress: Callable[[int, int, str], None],
        emit_status: Callable[[str, str], None],
        emit_panels: Callable[[dict], None],
    ):
        self.storage = storage
        self.log = emit_log
        self.progress = emit_progress
        self.status = emit_status
        self.panels_ready = emit_panels
        # 可选扩展回调：自定义文件夹列表 / 自定义文件夹邮件列表（UI 注入，避免改动构造函数签名）
        self.on_extra: Callable[[str, object], None] | None = None
        self._custom_items: dict[str, list[MailItem]] = {}
        self._folder_map_path = os.path.join(storage.dir, "custom_folders_cache.json")
        self.custom_folders_by_acc: dict[str, list[str]] = self._load_folder_map_cache()
        self._last_panels: dict[str, list[MailItem]] = {}
        self._auth_cooldown: dict[str, float] = {}
        self._auth_fails: dict[str, int] = {}
        self._cache_path = os.path.join(storage.dir, "panels_cache.json")
        self._cache_saved_at = 0.0
        # 由 UI 注入：当用户手动操作在等待时返回 True，自动扫描立即让路
        self.should_yield: Callable[[], bool] | None = None

    def _yield_to_user(self, label: str) -> bool:
        if self.should_yield and self.should_yield():
            self.log("info", label, "收到手动操作，已暂停自动归类，优先执行你的操作")
            return True
        return False

    # ---------- 账号展示信息 ----------
    def enabled_accounts(self) -> list[dict]:
        return [a for a in self.storage.get_accounts() if a.get("enabled", True)]

    @staticmethod
    def account_label(account: dict) -> str:
        alias = (account.get("alias") or "").strip()
        if not alias:
            alias = f"{config.PROVIDERS.get(account.get('provider', 'QQ'), {}).get('tag', '邮箱')}-{account['username'].split('@')[0]}"
        return f"[{alias}]"

    def account_shades(self) -> dict[str, int]:
        counters: dict[str, int] = {}
        result: dict[str, int] = {}
        for acc in self.storage.get_accounts():
            p = acc.get("provider", "QQ")
            idx = counters.get(p, 0)
            counters[p] = idx + 1
            result[acc["id"]] = idx % 3
        return result

    def _settings(self) -> dict:
        return self.storage.get_settings()

    def _account_for_imap(self, account: dict) -> dict:
        cached = self._settings().get("imap_login_user:" + account["id"])
        if cached:
            account = dict(account)
            account["_cached_login_user"] = cached
        return account

    def _remember_login(self, account: dict, session) -> None:
        try:
            used = session.account.get("_login_user_used")
        except Exception:
            used = None
        if used:
            self.storage.set_setting("imap_login_user:" + account["id"], used)

    # 认证失败的退避时间（秒）：10 分钟 → 30 分钟 → 2 小时 → 6 小时 → 12 小时。
    # 密码错/账号被临时锁时如果每 10 分钟就自动重试，会不断重置邮箱的失败计数导致永远解不开。
    AUTH_BACKOFF = (600, 1800, 7200, 21600, 43200)

    @staticmethod
    def _auth_sig(account: dict) -> str:
        raw = f"{account.get('provider', '')}|{account.get('username', '')}|{account.get('auth_code', '')}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def _cooldown_until(self, account: dict, settings: dict) -> float:
        """返回该账号的认证冷却截止时间；若用户改过密码/账号信息，自动作废旧冷却。"""
        acc_id = account["id"]
        until = self._auth_cooldown.get(acc_id, 0.0)
        if until <= 0:
            try:
                until = float(settings.get("auth_until:" + acc_id, 0) or 0)
            except (TypeError, ValueError):
                until = 0.0
            if until > 0:
                self._auth_cooldown[acc_id] = until
        if until <= time.time():
            return 0.0
        # 账号的密码/用户名变了：视为用户已处理，立即允许重试
        saved_sig = settings.get("auth_sig:" + acc_id)
        if saved_sig and saved_sig != self._auth_sig(account):
            self._reset_auth_failure(account)
            return 0.0
        return until

    def _reset_auth_failure(self, account: dict) -> None:
        acc_id = account["id"]
        self._auth_cooldown.pop(acc_id, None)
        self._auth_fails.pop(acc_id, None)
        try:
            settings = self._settings()
            if settings.get("auth_until:" + acc_id) or settings.get("auth_fails:" + acc_id):
                self.storage.set_setting("auth_fails:" + acc_id, 0)
                self.storage.set_setting("auth_until:" + acc_id, 0)
        except Exception:
            pass

    @contextlib.contextmanager
    def _session(self, account: dict, settings: dict, respect_cooldown: bool = True):
        if respect_cooldown and time.time() < self._cooldown_until(account, settings):
            raise _CooldownSkip()
        acc = self._account_for_imap(account)
        session_obj = IMAPSession(acc, settings)
        try:
            label = self.account_label(account)
            session_obj.logger = lambda level, msg, _label=label: self.log(level, _label, msg)
        except Exception:
            pass
        with session_obj as session:
            self._reset_auth_failure(account)
            self._remember_login(acc, session)
            yield session

    def _handle_auth_failure(self, account_id: str, label: str, exc: Exception) -> None:
        if "校验失败" in str(exc) or "AUTHENTICATIONFAILED" in str(exc).upper():
            settings = self._settings()
            account = self.storage.get_account(account_id) or {}
            try:
                fails = int(settings.get(f"auth_fails:{account_id}", 0) or 0) + 1
            except (TypeError, ValueError):
                fails = 1
            delay = self.AUTH_BACKOFF[min(fails - 1, len(self.AUTH_BACKOFF) - 1)]
            until = time.time() + delay
            self._auth_fails[account_id] = fails
            self._auth_cooldown[account_id] = until
            try:
                self.storage.set_setting(f"auth_fails:{account_id}", fails)
                self.storage.set_setting(f"auth_until:{account_id}", until)
                self.storage.set_setting(f"auth_sig:{account_id}", self._auth_sig(account))
            except Exception:
                pass
            wait = f"{delay // 60} 分钟" if delay < 3600 else f"{delay // 3600} 小时"
            server_msg = str(exc)
            if len(server_msg) > 120:
                server_msg = server_msg[:120] + "…"
            self.log("warn", label,
                     f"认证被服务器拒绝（{server_msg}）。连续第 {fails} 次失败，"
                     f"已暂停该账号自动重试 {wait}（避免反复登录让邮箱临时锁定越锁越久），"
                     "可随时点【重连】立即重试。Yahoo 日本请核对："
                     "①填写 Yahoo! JAPAN ID 登录密码（Yahoo 日本没有应用专用密码），且与网页登录密码一致；"
                     "②設定 → IMAP/POP/SMTPアクセス：「公式サービス以外からのアクセス」= 許可する，IMAP 和 SMTP = 利用する，并点保存；"
                     "③同页「海外からのアクセス制限」= 無効；"
                     "④失败多次会被临时锁定数小时，锁定期间请勿反复重试")

    # ---------- 面板缓存辅助 ----------
    @staticmethod
    def _sort_key(item: MailItem):
        return (item.date_str, int(item.uid) if str(item.uid).isdigit() else 0)

    @staticmethod
    def _rule_for(rules: dict, sender: str) -> str | None:
        return rule_for(rules, sender)

    @staticmethod
    def _display_for_raw(session: IMAPSession, raw: str | None) -> str:
        if not raw:
            return ""
        if raw == "INBOX":
            return "INBOX"
        for name, val in session.folders.items():
            if val == raw:
                return name
        return ""

    def _emit_panels(self, panels: dict[str, list[MailItem]]) -> None:
        self._last_panels = panels
        self.panels_ready({p: list(panels.get(p, [])) for p in config.PANELS})
        self._save_panels_cache()

    # ---------- 面板磁盘缓存：启动时立即显示上次结果，后台再同步最新邮件 ----------
    def load_cached_panels(self) -> dict[str, list[MailItem]] | None:
        try:
            with open(self._cache_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict):
            return None
        rules = self.storage.get_rules()
        fields = tuple(MailItem.__dataclass_fields__)
        panels: dict[str, list[MailItem]] = {p: [] for p in config.PANELS}
        for p in config.PANELS:
            entries = raw.get(p)
            if not isinstance(entries, list):
                continue
            for d in entries:
                try:
                    item = MailItem(**{k: d[k] for k in fields})
                except (KeyError, TypeError):
                    continue
                rule = self._rule_for(rules, item.sender)
                if p == config.PANEL_WHITE and rule != config.CAT_WHITE:
                    continue
                if p == config.PANEL_GREY and rule in (config.CAT_BLACK, config.CAT_WHITE, config.CAT_CODE):
                    continue
                panels[p].append(item)
        if not any(panels.values()):
            return None
        self._last_panels = panels
        return {p: list(v) for p, v in panels.items()}

    def _save_panels_cache(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._cache_saved_at < 1.5:
            return
        self._cache_saved_at = now
        try:
            data = {p: [asdict(m) for m in self._last_panels.get(p, [])] for p in config.PANELS}
            tmp = self._cache_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, self._cache_path)
        except OSError:
            pass

    def _emit_live_item(self, account: dict, shade: int, panel: str, folder_display: str,
                        mail: MailInfo, uid: str | None = None) -> None:
        """归类一封就立刻把这一封加入面板，让用户看到列表和数量实时增加。

        uid 必须是邮件移动后在新文件夹中的真实 UID（由 COPYUID 或服务器搜索得到），
        否则后续预览/归拢会操作到错误的邮件。
        """
        real_uid = str(mail.uid if uid is None else uid)
        if not real_uid:
            return
        if not self._last_panels:
            self._last_panels = {p: [] for p in config.PANELS}
        item = self._make_item(account, shade, panel, folder_display, mail, uid=real_uid)
        bucket = self._last_panels.setdefault(panel, [])
        ident = (item.account_id, item.sender, item.subject, item.date_str)
        for existing in bucket:
            if existing.key == item.key or (existing.account_id, existing.sender,
                                            existing.subject, existing.date_str) == ident:
                return
        bucket.insert(0, item)
        self._emit_panels({p: list(v) for p, v in self._last_panels.items()})

    def _target_folder(self, session: IMAPSession, category: str) -> tuple[str | None, str]:
        """返回 (IMAP 原始文件夹名, 可选择/可显示的文件夹名)。"""
        if category == config.CAT_CODE:
            return session.ensure_folder(config.FOLDER_CODE), config.FOLDER_CODE
        if category == config.CAT_GREY:
            return session.ensure_folder(config.FOLDER_GREY), config.FOLDER_GREY
        if category == config.CAT_WHITE:
            return "INBOX", "INBOX"
        if category == config.CAT_BLACK:
            raw = session.find_junk_folder()
            if not raw:
                return None, ""
            return raw, self._display_for_raw(session, raw)
        return None, ""

    def _fetch_items(self, session: IMAPSession, account: dict, panel: str,
                     folder_display: str, uids: list[str], cap: int = 300) -> list[MailItem]:
        """批量取邮件头并生成面板项（不做全文下载）。"""
        clean = [str(u) for u in uids if str(u).isdigit()]
        if not clean:
            return []
        clean = clean[-cap:]
        shade = self.account_shades().get(account["id"], 0)
        items = [self._make_item(account, shade, panel, folder_display, m)
                 for m in session.fetch_headers_batch(clean)]
        items.sort(key=self._sort_key, reverse=True)
        return items

    def _locate_moved_uid(self, session: IMAPSession, dest_display: str, mail: MailInfo) -> str:
        """服务器未返回 COPYUID 时，在目标文件夹里按发件人+主题+日期找回新 UID。"""
        try:
            if session.select(dest_display) < 1:
                return ""
            hits = session.search_from(mail.sender)
            if hits is None:
                hits = session.search_uids("ALL")[-30:]
            for m in reversed(session.fetch_headers_batch(hits[-30:])):
                if m.subject == mail.subject and (not mail.date_str or m.date_str == mail.date_str):
                    return m.uid
        except Exception:
            return ""
        return ""

    # ---------- 扫描收件箱 ----------
    def scan_account(self, account: dict) -> None:
        label = self.account_label(account)
        settings = self._settings()
        rules = self.storage.get_rules()
        shade = self.account_shades().get(account["id"], 0)
        done = 0
        try:
            with self._session(account, settings) as session:
                self.status(account["id"], "online")
                session.ensure_folder(config.FOLDER_CODE)
                session.ensure_folder(config.FOLDER_GREY)
                junk_raw = session.find_junk_folder()
                if not junk_raw:
                    self.log("warn", label, "未找到该邮箱原生垃圾箱，黑名单邮件暂不移动（不新建文件夹）")

                session.select("INBOX")
                uids = session.search_uids("ALL")
                processed = self.storage.get_processed_uids(account["id"], "INBOX")
                cap = int(settings.get("max_scan_per_account", 100))
                candidates = [u for u in uids if u not in processed][:cap]
                if candidates:
                    self.log("info", label, f"发现 {len(candidates)} 封待处理收件箱邮件")

                for uid in candidates:
                    if self._yield_to_user(label):
                        return
                    mail = session.fetch_mail(uid)
                    if mail is None:
                        continue
                    category, reason = classify_inbox(mail, rules)
                    if category == config.CAT_WHITE:
                        self.storage.mark_uid_processed(account["id"], "INBOX", uid)
                        self._emit_live_item(account, shade, config.PANEL_WHITE, "INBOX", mail)
                        done += 1
                        self.progress(done, max(1, len(candidates)),
                                      f"正在同步 {label} … 已归类 {done}/{len(candidates)} 封")
                        self.log("info", label, f"留在收件箱（白箱）｜{mail.sender}｜{mail.subject}｜{reason}")
                        continue
                    dest_raw, dest_display = self._target_folder(session, category)
                    if not dest_raw:
                        self.log("error", label, f"未找到原生垃圾箱，未移动邮件｜{mail.sender}｜{mail.subject}")
                        continue
                    try:
                        new_uid = session.move_uid(uid, dest_raw)
                    except NetworkError as exc:
                        self.status(account["id"], "offline")
                        self.log("error", label, f"移动邮件失败，未移动邮件且未修改名单：{exc}")
                        return
                    # MOVE 后 UID 会变化：优先用 COPYUID，拿不到就回目标文件夹搜一下，
                    # 无论如何不能把旧 UID 放进目标面板（否则加入/删除会操作到错误邮件）
                    if not new_uid:
                        new_uid = self._locate_moved_uid(session, dest_display, mail)
                        try:
                            session.select("INBOX")
                        except Exception:
                            pass
                    self.storage.mark_uid_processed(account["id"], "INBOX", uid)
                    target_cn = {
                        config.CAT_CODE: "码箱",
                        config.CAT_GREY: "灰箱",
                        config.CAT_BLACK: dest_display or "原生垃圾箱",
                    }[category]
                    target_panel = CATEGORY_PANEL[category]
                    self._emit_live_item(account, shade, target_panel, dest_display, mail, uid=new_uid or "")
                    done += 1
                    self.progress(done, max(1, len(candidates)),
                                  f"正在同步 {label} … 已归类 {done}/{len(candidates)} 封")
                    self.log("info", label, f"自动归类 → {target_cn}｜{mail.sender}｜{mail.subject}｜{reason}")
        except _CooldownSkip:
            return
        except NetworkError as exc:
            self.status(account["id"], "offline")
            self.log("error", label, f"同步失败（不移动邮件、不修改名单）：{exc}")
            self._handle_auth_failure(account["id"], label, exc)
        except Exception as exc:
            self.status(account["id"], "offline")
            self.log("error", label, f"处理异常（不移动邮件、不修改名单）：{exc}")

    # ---------- 汇总面板加载 ----------
    def _make_item(self, account: dict, shade: int, panel: str, folder: str,
                   mail: MailInfo, uid: str | None = None) -> MailItem:
        real_uid = str(uid if uid is not None else mail.uid)
        return MailItem(
            key=f"{account['id']}|{folder}|{real_uid}",
            account_id=account["id"],
            account_label=self.account_label(account),
            provider=account.get("provider", "QQ"),
            shade=shade,
            panel=panel,
            folder=folder,
            uid=real_uid,
            sender=mail.sender,
            sender_name=mail.sender_name,
            subject=mail.subject,
            date_str=mail.date_str,
            snippet=mail.snippet,
        )

    def load_panels(self) -> dict:
        accounts = self.enabled_accounts()
        shades = self.account_shades()
        settings = self._settings()
        rules = self.storage.get_rules()
        cap = int(settings.get("max_fetch_per_folder", 500))
        result: dict[str, list[MailItem]] = {p: [] for p in config.PANELS}
        # 上次成功的面板数据（启动时来自本地缓存）。某个账号本次同步失败（网络抖动/认证冷却）时
        # 保留该账号上次的数据，绝不因为一个邮箱暂时连不上就把它所有邮件从界面和缓存里抹掉。
        prev_by_acc: dict[str, dict[str, list[MailItem]]] = {}
        for p in config.PANELS:
            for m in self._last_panels.get(p, []):
                prev_by_acc.setdefault(m.account_id, {}).setdefault(p, []).append(m)
        keep_accs: set[str] = set()
        folder_set: set[str] = set()
        folder_by_acc: dict[str, list[str]] = {}

        def merged() -> dict[str, list[MailItem]]:
            out = {p: list(v) for p, v in result.items()}
            for acc_id in keep_accs:
                for p, items in prev_by_acc.get(acc_id, {}).items():
                    out[p].extend(items)
            for p in config.PANELS:
                out[p].sort(key=self._sort_key, reverse=True)
            return out

        for idx, account in enumerate(accounts, start=1):
            acc_id = account["id"]
            label = self.account_label(account)
            self.progress(idx, len(accounts), f"正在同步 {label} …")
            fresh: dict[str, list[MailItem]] = {p: [] for p in config.PANELS}
            ok = False
            try:
                with self._session(account, settings) as session:
                    self.status(acc_id, "online")
                    session.ensure_folder(config.FOLDER_CODE)
                    session.ensure_folder(config.FOLDER_GREY)
                    junk_raw = session.find_junk_folder()
                    if not junk_raw:
                        self.log("warn", label, "未找到原生垃圾箱，垃圾箱面板将跳过此账号")
                    acc_cf = [n for n in session.folders if self._is_custom_folder_name(session, n)]
                    folder_by_acc[acc_id] = acc_cf
                    for fname in acc_cf:
                        folder_set.add(fname)

                    def fetch_folder(display_name: str, panel: str, white_only: bool = False):
                        if session.select(display_name) < 1:
                            return
                        uids = session.search_uids("ALL")[-cap:]
                        # 批量只取邮件头，避免逐封下载整封邮件（含附件）导致界面长时间空白
                        for mail in session.fetch_headers_batch(uids):
                            if white_only and self._rule_for(rules, mail.sender) != config.CAT_WHITE:
                                continue
                            fresh[panel].append(self._make_item(account, shades[account["id"]], panel,
                                                                display_name, mail))

                    # 先处理灰箱：已加入名单（黑/白/码）却还留在灰箱的旧邮件，按规则移回目标文件夹，
                    # 随后加载其它文件夹时会立刻在正确面板里出现，不再“加入黑了还在灰箱出现”
                    if session.select(config.FOLDER_GREY) >= 1:
                        grey_uids = session.search_uids("ALL")[-cap:]
                        misplaced: dict[str, list[str]] = {}
                        for mail in session.fetch_headers_batch(grey_uids):
                            rule = self._rule_for(rules, mail.sender)
                            if rule in (config.CAT_BLACK, config.CAT_WHITE, config.CAT_CODE):
                                misplaced.setdefault(rule, []).append(mail.uid)
                            else:
                                fresh[config.PANEL_GREY].append(
                                    self._make_item(account, shades[account["id"]], config.PANEL_GREY,
                                                    config.FOLDER_GREY, mail))
                        moved_notes: list[str] = []
                        for rule, uids in misplaced.items():
                            try:
                                dest_raw, _dest_disp = self._target_folder(session, rule)
                                if not dest_raw:
                                    continue
                                session.move_uids(uids, dest_raw)
                                moved_notes.append(f"{config.CATEGORY_NAMES.get(rule, rule)} {len(uids)} 封")
                            except NetworkError as exc:
                                self.log("warn", label, f"灰箱旧邮件按名单归位失败（保留原位）：{exc}")
                        if moved_notes:
                            self.log("info", label, "灰箱中已加入名单的旧邮件已自动归位：" + "、".join(moved_notes))

                    fetch_folder(config.FOLDER_CODE, config.PANEL_CODE)
                    fetch_folder("INBOX", config.PANEL_WHITE, white_only=True)
                    if junk_raw:
                        junk_name = self._display_for_raw(session, junk_raw)
                        if junk_name:
                            fetch_folder(junk_name, config.PANEL_JUNK)
                ok = True
            except _CooldownSkip:
                pass
            except NetworkError as exc:
                self.status(acc_id, "offline")
                self.log("error", label, f"读取邮件失败：{exc}")
                self._handle_auth_failure(acc_id, label, exc)
            except Exception as exc:
                self.status(acc_id, "offline")
                self.log("error", label, f"读取邮件异常：{exc}")

            if ok:
                for p in config.PANELS:
                    result[p].extend(fresh[p])
                keep_accs.discard(acc_id)
            else:
                keep_accs.add(acc_id)
                if acc_id in prev_by_acc:
                    self.log("info", label, "本次未完成同步，面板保留该账号上次同步的邮件（不会清空）")
            # 每同步完一个账号就先刷新面板（含失败账号保留的上次数据），用户不必等所有邮箱全部跑完
            self._emit_panels(merged())

        final = merged()
        self._emit_panels(final)
        self._save_panels_cache(force=True)
        self._record_account_folders(folder_by_acc)
        if folder_set:
            self._emit_extra("folders", sorted(folder_set))
        return final

    # ---------- 自定义文件夹浏览（查看被分到「朋友」等邮箱自带文件夹里的邮件） ----------
    def _load_folder_map_cache(self) -> dict[str, list[str]]:
        try:
            with open(self._folder_map_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                return {str(k): [str(x) for x in v] for k, v in raw.items() if isinstance(v, list)}
        except (OSError, ValueError):
            pass
        return {}

    def _save_folder_map_cache(self) -> None:
        try:
            tmp = self._folder_map_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.custom_folders_by_acc, f, ensure_ascii=False)
            os.replace(tmp, self._folder_map_path)
        except OSError:
            pass

    def folder_map_snapshot(self) -> dict[str, list[str]]:
        return {k: sorted(set(v)) for k, v in self.custom_folders_by_acc.items()}

    def _record_account_folders(self, fresh_by_acc: dict[str, list[str]]) -> None:
        """更新已成功读取到文件夹列表的账号记录；本次未读到的账号保留上次结果，并剔除已删除账号。"""
        valid_ids = {a["id"] for a in self.storage.get_accounts()}
        merged = {aid: list(v) for aid, v in self.custom_folders_by_acc.items() if aid in valid_ids}
        for aid, names in fresh_by_acc.items():
            merged[aid] = sorted(set(names))
        self.custom_folders_by_acc = merged
        self._save_folder_map_cache()
        self._emit_extra("folders_map", self.folder_map_snapshot())

    def _emit_extra(self, kind: str, payload) -> None:
        if self.on_extra:
            try:
                self.on_extra(kind, payload)
            except Exception:
                pass

    def _is_custom_folder_name(self, session: IMAPSession, name: str) -> bool:
        low = (name or "").strip().lower()
        if not low or name in (config.FOLDER_CODE, config.FOLDER_GREY):
            return False
        excluded = {
            "inbox", "sent", "sent messages", "draft", "drafts", "trash", "deleted",
            "deleted messages", "bulk mail", "junk", "spam", "junk email", "迷惑メール",
            "垃圾邮件", "垃圾箱", "已发送", "草稿", "已删除",
        }
        if low in excluded or low == "[gmail]" or low.startswith("[gmail]/"):
            return False
        junk_raw = session.find_junk_folder()
        if junk_raw and (name == junk_raw or name == self._display_for_raw(session, junk_raw)):
            return False
        return True

    def list_custom_folders(self) -> list[str]:
        settings = self._settings()
        fresh_by_acc: dict[str, list[str]] = {}
        for account in self.enabled_accounts():
            acc_id = account["id"]
            label = self.account_label(account)
            try:
                with self._session(account, settings) as session:
                    self.status(acc_id, "online")
                    fresh_by_acc[acc_id] = [n for n in session.folders
                                            if self._is_custom_folder_name(session, n)]
            except _CooldownSkip:
                continue
            except Exception as exc:
                self.log("warn", label, f"获取自定义文件夹列表失败（跳过）：{exc}")
        self._record_account_folders(fresh_by_acc)
        union = sorted({n for names in self.custom_folders_by_acc.values() for n in names})
        self._emit_extra("folders", union)
        return union

    def load_custom_folder(self, folder_name: str) -> list[MailItem]:
        """读取某个自定义文件夹里的邮件（只读展示，不自动移动其中邮件）。失败账号保留其上次数据。"""
        folder_name = (folder_name or "").strip()
        if not folder_name:
            return []
        settings = self._settings()
        shades = self.account_shades()
        cap = int(settings.get("max_fetch_per_folder", 500))
        prev_by_acc: dict[str, list[MailItem]] = {}
        for m in self._custom_items.get(folder_name, []):
            prev_by_acc.setdefault(m.account_id, []).append(m)
        merged_items: list[MailItem] = []
        accounts = self.enabled_accounts()
        for idx, account in enumerate(accounts, start=1):
            acc_id = account["id"]
            label = self.account_label(account)
            self.progress(idx, len(accounts), f"正在读取文件夹【{folder_name}】{label} …")
            fresh: list[MailItem] = []
            ok = False
            disp_found = folder_name
            try:
                with self._session(account, settings) as session:
                    self.status(acc_id, "online")
                    if folder_name in session.folders:
                        disp_found = folder_name
                    else:
                        low_map = {k.lower(): k for k in session.folders}
                        disp_found = low_map.get(folder_name.lower(), "")
                    if not disp_found:
                        ok = True  # 该账号没有同名文件夹，正常返回 0 封
                    else:
                        session.select(disp_found)
                        uids = session.search_uids("ALL")[-cap:]
                        for mail in session.fetch_headers_batch(uids):
                            fresh.append(self._make_item(account, shades.get(acc_id, 0), "folder",
                                                        disp_found, mail))
                        ok = True
                        self.log("info", label, f"文件夹【{disp_found}】读取到 {len(fresh)} 封邮件")
            except _CooldownSkip:
                ok = False
            except NetworkError as exc:
                self.status(acc_id, "offline")
                self.log("error", label, f"读取文件夹【{folder_name}】失败：{exc}")
                self._handle_auth_failure(acc_id, label, exc)
            except Exception as exc:
                self.status(acc_id, "offline")
                self.log("error", label, f"读取文件夹【{folder_name}】异常：{exc}")
            merged_items.extend(fresh if ok else prev_by_acc.get(acc_id, []))
        merged_items.sort(key=self._sort_key, reverse=True)
        self._custom_items[folder_name] = merged_items
        self._emit_extra("folder_items", (folder_name, merged_items))
        return merged_items

    def _scan_accounts(self, accounts: list[dict]) -> None:
        total = max(1, len(accounts))
        for idx, account in enumerate(accounts, start=1):
            if self._yield_to_user("系统"):
                return
            self.progress(idx, total, f"正在同步 {self.account_label(account)} …")
            self.scan_account(account)
        self.progress(total, total, "同步完成")

    def scan_all_and_load(self) -> None:
        """启动 / 手动刷新：先铺出现有邮件，再逐账号归类收件箱新邮件（归类时实时更新面板）。"""
        accounts = self.enabled_accounts()
        self.load_panels()
        self._scan_accounts(accounts)

    def auto_refresh(self) -> None:
        """后台定时增量同步：只处理收件箱新邮件，不重载全部面板（大幅减少流量与等待）。"""
        if not self._last_panels:
            self.scan_all_and_load()
            return
        self._scan_accounts(self.enabled_accounts())

    def rescan_account(self, account_id: str) -> None:
        account = self.storage.get_account(account_id)
        if not account:
            return
        label = self.account_label(account)
        self._reset_auth_failure(account)
        self.progress(1, 1, f"正在重连 {label} …")
        self.scan_account(account)
        self.load_panels()
        self.progress(1, 1, f"{label} 重连完成")

    # ---------- 手动操作 ----------
    # ---------- 邮件回复（由 UI 后台线程直接调用，不占用 Worker 队列） ----------
    def fetch_reply_context(self, account_id: str, folder: str, uid: str) -> dict:
        """只读获取原邮件的 Reply-To、Message-ID、References 与正文引用内容。"""
        account = self.storage.get_account(account_id)
        if not account:
            raise reply_mod.ReplySendError("找不到该邮件所属的邮箱账号")
        with self._session(account, self._settings()) as session:
            session.select(folder or "INBOX")
            ctx = reply_mod.fetch_reply_context(session, str(uid))
            ctx["login_user"] = session.account.get("_login_user_used", "")
            return ctx

    def send_reply(self, account_id: str, *, to_text: str, subject: str,
                   full_body: str, orig: dict | None = None,
                   attachments: list[str] | None = None) -> str:
        """通过账号 SMTP 发送回复（可带文件附件），返回发件人地址。失败抛出 ReplySendError。"""
        account = self.storage.get_account(account_id)
        if not account:
            raise reply_mod.ReplySendError("找不到发件账号（可能已被删除）")
        orig = orig or {}
        settings = self._settings()
        login_user = orig.get("login_user") or settings.get("imap_login_user:" + account_id, "") or ""
        from_addr = reply_mod.from_address_for(
            account, login_user, orig.get("delivered_to", ""), orig.get("to_header", "")
        )
        msg = reply_mod.build_reply_message(
            from_addr=from_addr, to_text=to_text, subject=subject, full_body=full_body, orig=orig,
            attachments=attachments,
        )
        reply_mod.send_reply_email(account, settings, msg, from_addr, login_user)
        extra = f"，附件 {len(attachments)} 个" if attachments else ""
        self.log("info", self.account_label(account), f"已回复邮件给 {msg['To']}（主题：{msg['Subject']}{extra}）")
        return from_addr

    def manual_action(self, item: dict, target_category: str, scope: str = "sender") -> bool:
        """加入某分类：服务器端按发件人（或整个域名）全量搜索并归拢邮件，成功后覆盖全局名单并即时更新面板。

        scope:
          - "sender"：只处理该发件人地址（精确地址）；
          - "domain"：处理该发件人所在域名及所有子域名（名单键为 *@example.com），
            适合 AliExpress / Temu / Alibaba / Pinterest 这类会用几十个不同地址、不同子域名群发的商家。
        - 当前账号（domain 范围时为全部启用账号）：在 INBOX / 验证码箱 / 灰箱 / 原生垃圾箱 中按 FROM 搜索并批量移动；
        - 其它账号（sender 范围）：仅当面板缓存中存在同发件人邮件时一并归拢；
        - 任何网络/服务器错误都中止且不修改名单；
        - 成功后直接从服务器读取目标文件夹中匹配的邮件来更新面板，UID 准确，无需整库重载。
        """
        account_id = item.get("account_id")
        account = self.storage.get_account(account_id) if account_id else None
        if not account:
            self.log("error", "系统", "找不到对应账号，操作取消")
            return False
        label = self.account_label(account)
        sender = (item.get("sender") or "").strip().lower()
        if not sender or "@" not in sender:
            self.log("error", label, "该邮件没有有效发件人地址，无法加入名单")
            return False
        scope = "domain" if scope == "domain" else "sender"
        # 整域按品牌根域名生效：ae-x@newarrival.aliexpress.com → *@aliexpress.com（含所有子域名）
        domain = root_domain(sender)
        if scope == "domain":
            if "." not in domain or not domain.isascii():
                self.log("error", label, f"发件人域名 {domain or '（空）'} 无法整域加入，请改用「仅此地址」")
                return False
            rule_key = f"*@{domain}"
            # 服务器 FROM 搜索用根域名做子串匹配（能命中所有子域名），再用 matches() 精确过滤
            search_term = domain

            def matches(addr: str) -> bool:
                return domain_matches(addr, domain)
        else:
            rule_key = sender
            search_term = sender

            def matches(addr: str) -> bool:
                return (addr or "").strip().lower() == sender
        old_rule = self.storage.get_rule(rule_key)
        settings = self._settings()
        short = config.CATEGORY_SHORT[target_category]
        target_panel = CATEGORY_PANEL[target_category]
        scope_text = f"整域 @{domain}（含子域名）" if scope == "domain" else sender

        # 需要处理的账号：sender 范围 = 当前账号 + 其它缓存中有匹配邮件的账号；
        # domain 范围 = 全部启用账号（整个品牌一起归拢）。同时收集缓存 UID 作为搜索回退与过滤依据。
        acc_ids: list[str] = [account_id]
        if scope == "domain":
            for acc in self.enabled_accounts():
                if acc["id"] not in acc_ids:
                    acc_ids.append(acc["id"])
        cached_uids: dict[str, dict[str, list[str]]] = {}
        for panel_items in self._last_panels.values():
            for m in panel_items:
                if not matches(m.sender):
                    continue
                by_folder = cached_uids.setdefault(m.account_id, {})
                lst = by_folder.setdefault(m.folder, [])
                mu = str(m.uid)
                if mu and mu not in lst:
                    lst.append(mu)
                if m.account_id not in acc_ids:
                    acc_ids.append(m.account_id)

        def filter_hits(session: IMAPSession, acc_id: str, disp: str, uids: list[str]) -> list[str]:
            """服务器 FROM 搜索是子串匹配（搜 aliexpress.com 也会命中 not-aliexpress.com），
            整域归拢时按真实发件人域名再过滤一遍，避免误移其它域名的邮件。"""
            if scope != "domain" or not uids:
                return uids
            try:
                mails = session.fetch_headers_batch(uids)
                return [m.uid for m in mails if matches(m.sender)]
            except NetworkError:
                raise
            except Exception:
                cached = set(cached_uids.get(acc_id, {}).get(disp, []))
                return [u for u in uids if u in cached]

        moved_total = 0
        dest_names: list[str] = []
        refreshed: list[tuple[str, str, list[MailItem]]] = []
        touched: set[str] = set()
        failed_acc, failed_label = account_id, label
        try:
            for acc_id in acc_ids:
                acc = self.storage.get_account(acc_id)
                if not acc or not acc.get("enabled", True):
                    continue
                acc_label = self.account_label(acc)
                failed_acc, failed_label = acc_id, acc_label
                with self._session(acc, settings, respect_cooldown=False) as session:
                    self.status(acc_id, "online")
                    code_raw = session.ensure_folder(config.FOLDER_CODE)
                    grey_raw = session.ensure_folder(config.FOLDER_GREY)
                    junk_raw = session.find_junk_folder()
                    dest_raw, dest_display = self._target_folder(session, target_category)
                    if not dest_raw or not dest_display:
                        raise NetworkError("未找到该账号的原生垃圾箱，无法移动（不新建文件夹）")
                    if dest_display not in dest_names:
                        dest_names.append(dest_display)

                    # 源文件夹：INBOX / 验证码箱 / 灰箱 / 原生垃圾箱 中除目标外的全部；
                    # 若本次操作是从某个自定义文件夹（如「朋友」）发起的，也一并归拢该文件夹里的同发件人邮件
                    sources: list[tuple[str, str]] = []
                    seen_raw: set[str] = set()
                    junk_display = self._display_for_raw(session, junk_raw)
                    candidates = [("INBOX", "INBOX"), (config.FOLDER_CODE, code_raw),
                                  (config.FOLDER_GREY, grey_raw), (junk_display, junk_raw)]
                    extra_folder = (item.get("folder") or "").strip()
                    if extra_folder and extra_folder in session.folders and extra_folder not in (
                            "INBOX", config.FOLDER_CODE, config.FOLDER_GREY, junk_display):
                        candidates.append((extra_folder, session.folders[extra_folder]))
                    for disp, raw in candidates:
                        if not raw or not disp or raw in seen_raw or raw == dest_raw:
                            continue
                        seen_raw.add(raw)
                        sources.append((disp, raw))

                    for disp, raw in sources:
                        session.select(disp)
                        found = session.search_from(search_term)
                        if found is None:  # 非 ASCII 发件人无法服务器搜索，回退到面板缓存
                            found = cached_uids.get(acc_id, {}).get(disp, [])
                        else:
                            found = filter_hits(session, acc_id, disp, found)
                        if not found:
                            continue
                        session.move_uids(found, dest_raw)
                        moved_total += len(found)
                        if raw == "INBOX":
                            for u in found:
                                self.storage.mark_uid_processed(acc_id, "INBOX", u)

                    # 从服务器读取目标文件夹中匹配的全部邮件，拿到准确的新 UID 列表
                    session.select(dest_display)
                    dest_uids = session.search_from(search_term)
                    if dest_uids is None:
                        dest_uids = cached_uids.get(acc_id, {}).get(dest_display, [])
                    else:
                        dest_uids = filter_hits(session, acc_id, dest_display, dest_uids)
                    items = self._fetch_items(session, acc, target_panel, dest_display, dest_uids)
                    refreshed.append((acc_id, dest_display, items))
                    touched.add(acc_id)
        except NetworkError as exc:
            self.status(failed_acc, "offline")
            self.log("error", failed_label,
                     f"手动【加入{short}】失败，未修改名单"
                     + (f"（已移动 {moved_total} 封）" if moved_total else "（未移动邮件）")
                     + f"：{exc}")
            return False
        except Exception as exc:
            self.status(failed_acc, "offline")
            self.log("error", failed_label, f"手动操作异常，未修改名单：{exc}")
            return False

        # 仅在全部移动成功后写入全局名单（人工优先）
        if scope == "domain":
            # 清掉该域名下旧的精确地址规则 / 子域规则，避免“更具体的旧规则”压住新的整域规则
            for key in list(self.storage.get_rules().keys()):
                if key.startswith("*@"):
                    if domain_matches("x@" + key[2:], domain):
                        self.storage.remove_rule(key)
                elif matches(key):
                    self.storage.remove_rule(key)
        self.storage.set_rule(rule_key, target_category)
        self._apply_manual_result(matches, touched, target_panel, refreshed)

        dest_text = " / ".join(dest_names) if dest_names else "目标文件夹"
        suffix = f"，共归拢 {moved_total} 封匹配邮件" if moved_total > 1 else ""
        self.log(
            "info",
            label,
            f"手动操作【加入{short}】｜{scope_text}｜"
            f"名单 {old_rule or '无'} → {target_category}｜移至 {dest_text}{suffix}",
        )
        return True

    def _apply_manual_result(self, matches, touched: set[str], target_panel: str,
                             refreshed: list[tuple[str, str, list[MailItem]]]) -> None:
        """把归拢结果增量写回面板缓存并立即推送 UI（不发任何网络请求）。"""
        panels = {p: list(self._last_panels.get(p, [])) for p in config.PANELS}
        for p in panels:
            panels[p] = [m for m in panels[p]
                         if not (m.account_id in touched and matches(m.sender))]
        keys = {m.key for m in panels[target_panel]}
        for _acc_id, _dest_display, items in refreshed:
            for m in items:
                if m.key in keys:
                    continue
                keys.add(m.key)
                panels[target_panel].append(m)
        for p in panels:
            panels[p].sort(key=self._sort_key, reverse=True)
        self._emit_panels(panels)
        self._save_panels_cache(force=True)

    # ---------- 删除选中邮件（四面板均可，需勾选并二次确认） ----------
    def delete_selected(self, items: list[dict]) -> int:
        if not items:
            return 0
        settings = self._settings()
        groups: dict[tuple[str, str], list[str]] = {}
        for it in items:
            uid = str(it.get("uid") or "")
            if not uid:
                continue
            groups.setdefault((it["account_id"], it["folder"]), []).append(uid)
        deleted = 0
        deleted_keys: set[str] = set()
        for (account_id, folder), uids in groups.items():
            account = self.storage.get_account(account_id)
            if not account:
                continue
            label = self.account_label(account)
            try:
                with self._session(account, settings, respect_cooldown=False) as session:
                    self.status(account_id, "online")
                    session.select(folder)
                    session.delete_uids(uids)
                    for uid in uids:
                        self.storage.unmark_uid_processed(account_id, folder, uid)
                        deleted_keys.add(f"{account_id}|{folder}|{uid}")
                    deleted += len(uids)
                self.log("warn", label, f"手动永久清除 {len(uids)} 封邮件（{folder}）")
            except NetworkError as exc:
                self.status(account_id, "offline")
                self.log("error", label, f"删除邮件失败：{exc}")
        if deleted_keys:
            panels = {p: [m for m in self._last_panels.get(p, []) if m.key not in deleted_keys]
                      for p in config.PANELS}
            self._emit_panels(panels)
            self._save_panels_cache(force=True)
        return deleted
