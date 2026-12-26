# -*- coding: utf-8 -*-
"""业务引擎：多账号并行扫描、面板加载、手动分类、批量清除。"""
from __future__ import annotations

import contextlib
import time
from dataclasses import dataclass, asdict
from typing import Callable

from . import config
from .classifier import classify_inbox
from .imap_client import IMAPSession, MailInfo, NetworkError
from .storage import Storage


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
        self._last_panels: dict[str, list[MailItem]] = {}
        self._auth_cooldown: dict[str, float] = {}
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

    @contextlib.contextmanager
    def _session(self, account: dict, settings: dict, respect_cooldown: bool = True):
        acc_id = account["id"]
        if respect_cooldown and time.time() < self._auth_cooldown.get(acc_id, 0):
            raise _CooldownSkip()
        acc = self._account_for_imap(account)
        with IMAPSession(acc, settings) as session:
            self._remember_login(acc, session)
            yield session

    def _handle_auth_failure(self, account_id: str, label: str, exc: Exception) -> None:
        if "校验失败" in str(exc) or "AUTHENTICATIONFAILED" in str(exc).upper():
            self._auth_cooldown[account_id] = time.time() + 600
            self.log("warn", label,
                     "认证失败：已暂停该账号自动同步 10 分钟（避免频繁登录触发邮箱临时封锁），"
                     "可随时点【重连】立即重试；Yahoo 日本请确认使用 16 位应用密码（アプリパスワード）")

    def _emit_live_item(self, account: dict, shade: int, panel: str, folder_name: str, mail) -> None:
        """归类一封就立刻把这一封加入面板，让用户看到列表和数量实时增加。"""
        if not self._last_panels:
            self._last_panels = {p: [] for p in config.PANELS}
        item = self._make_item(account, shade, panel, folder_name, mail)
        bucket = self._last_panels[panel]
        if any(existing.key == item.key for existing in bucket):
            return
        bucket.insert(0, item)
        snapshot = {p: list(v) for p, v in self._last_panels.items()}
        self.panels_ready(snapshot)

    def _folder_for_category(self, session: IMAPSession, category: str) -> tuple[str | None, str]:
        """返回 (IMAP 原始文件夹名, 显示名)。"""
        if category == config.CAT_CODE:
            return session.ensure_folder(config.FOLDER_CODE), config.FOLDER_CODE
        if category == config.CAT_GREY:
            return session.ensure_folder(config.FOLDER_GREY), config.FOLDER_GREY
        if category == config.CAT_WHITE:
            return "INBOX", "收件箱"
        if category == config.CAT_BLACK:
            raw = session.find_junk_folder()
            return raw, "原生垃圾箱"
        return None, "未知分类"

    def _junk_display_name(self, session: IMAPSession, raw: str | None) -> str:
        if not raw:
            return "原生垃圾箱"
        for name, val in session.folders.items():
            if val == raw:
                return name
        return "原生垃圾箱"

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
                    dest_raw, dest_name = self._folder_for_category(session, category)
                    if not dest_raw:
                        self.log("error", label, f"未找到原生垃圾箱，未移动邮件｜{mail.sender}｜{mail.subject}")
                        continue
                    try:
                        session.move_uid(uid, dest_raw)
                    except NetworkError as exc:
                        self.status(account["id"], "offline")
                        self.log("error", label, f"移动邮件失败，未移动邮件且未修改名单：{exc}")
                        return
                    self.storage.mark_uid_processed(account["id"], "INBOX", uid)
                    target_cn = {
                        config.CAT_CODE: "码箱",
                        config.CAT_GREY: "灰箱",
                        config.CAT_BLACK: self._junk_display_name(session, dest_raw),
                    }[category]
                    target_panel = {
                        config.CAT_CODE: config.PANEL_CODE,
                        config.CAT_GREY: config.PANEL_GREY,
                        config.CAT_BLACK: config.PANEL_JUNK,
                    }[category]
                    self._emit_live_item(account, shade, target_panel, target_cn, mail)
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
    def _make_item(self, account: dict, shade: int, panel: str, folder: str, mail: MailInfo) -> MailItem:
        return MailItem(
            key=f"{account['id']}|{folder}|{mail.uid}",
            account_id=account["id"],
            account_label=self.account_label(account),
            provider=account.get("provider", "QQ"),
            shade=shade,
            panel=panel,
            folder=folder,
            uid=mail.uid,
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
        cap = int(settings.get("max_fetch_per_folder", 300))
        result: dict[str, list[MailItem]] = {p: [] for p in config.PANELS}

        for idx, account in enumerate(accounts, start=1):
            label = self.account_label(account)
            self.progress(idx, len(accounts), f"正在同步 {label} …")
            try:
                with self._session(account, settings) as session:
                    self.status(account["id"], "online")
                    code_raw = session.ensure_folder(config.FOLDER_CODE)
                    grey_raw = session.ensure_folder(config.FOLDER_GREY)
                    junk_raw = session.find_junk_folder()
                    if not junk_raw:
                        self.log("warn", label, "未找到原生垃圾箱，垃圾箱面板将跳过此账号")

                    def fetch_folder(display_name: str, raw_name: str, panel: str | None, white_only: bool = False):
                        if session.select(display_name) < 1:
                            return
                        uids = session.search_uids("ALL")[-cap:]
                        # 批量只取邮件头，避免逐封下载整封邮件（含附件）导致界面长时间空白
                        for mail in session.fetch_headers_batch(uids):
                            if white_only and rules.get(mail.sender) != config.CAT_WHITE:
                                continue
                            result[panel].append(self._make_item(account, shades[account["id"]], panel, display_name, mail))

                    fetch_folder(config.FOLDER_CODE, code_raw, config.PANEL_CODE)
                    fetch_folder("INBOX", "INBOX", config.PANEL_WHITE, white_only=True)
                    fetch_folder(config.FOLDER_GREY, grey_raw, config.PANEL_GREY)
                    if junk_raw:
                        junk_name = next((k for k, v in session.folders.items() if v == junk_raw), None)
                        if junk_name:
                            fetch_folder(junk_name, junk_raw, config.PANEL_JUNK)
            except _CooldownSkip:
                continue
            except NetworkError as exc:
                self.status(account["id"], "offline")
                self.log("error", label, f"读取邮件失败：{exc}")
                self._handle_auth_failure(account["id"], label, exc)
            except Exception as exc:
                self.status(account["id"], "offline")
                self.log("error", label, f"读取邮件异常：{exc}")
            # 每同步完一个账号就先刷新面板，用户不必等所有邮箱全部跑完
            snapshot = {p: list(v) for p, v in result.items()}
            self._last_panels = snapshot
            self.panels_ready(snapshot)

        for panel in config.PANELS:
            result[panel].sort(key=lambda x: (x.date_str, int(x.uid) if x.uid.isdigit() else 0), reverse=True)
        self._last_panels = result
        self.panels_ready(result)
        return result

    def scan_all_and_load(self) -> None:
        accounts = self.enabled_accounts()
        total = max(1, len(accounts))
        # 先把现有邮件快速铺到四个面板，再后台逐账号自动归类，避免界面长时间空着
        self.load_panels()
        for idx, account in enumerate(accounts, start=1):
            if self._yield_to_user("系统"):
                return
            self.progress(idx, total, f"正在同步 {self.account_label(account)} …")
            self.scan_account(account)
        self.load_panels()
        self.progress(total, total, "同步完成")

    def rescan_account(self, account_id: str) -> None:
        account = self.storage.get_account(account_id)
        if not account:
            return
        label = self.account_label(account)
        self._auth_cooldown.pop(account_id, None)
        self.progress(1, 1, f"正在重连 {label} …")
        self.scan_account(account)
        self.load_panels()
        self.progress(1, 1, f"{label} 重连完成")

    # ---------- 手动操作 ----------
    def manual_action(self, item: dict, target_category: str) -> bool:
        """加入某分类时，把同一发件人在所有账号/面板中的现有邮件一并归拢到目标分类。"""
        account = self.storage.get_account(item["account_id"])
        if not account:
            self.log("error", "系统", "找不到对应账号，操作取消")
            return False
        label = self.account_label(account)
        sender = (item.get("sender") or "").strip().lower()
        source_folder = item["folder"]
        uid = str(item["uid"])
        from_junk = item.get("panel") == config.PANEL_JUNK
        old_rule = self.storage.get_rule(sender)
        settings = self._settings()
        short = config.CATEGORY_SHORT[target_category]

        # 先排当前这封，再把最近一次汇总中同一发件人的邮件按 账号 -> 文件夹 分组
        plan: dict[str, dict[str, list[str]]] = {}
        plan.setdefault(item["account_id"], {}).setdefault(source_folder, []).append(uid)
        if sender:
            for panel_items in self._last_panels.values():
                for m in panel_items:
                    if (m.sender or "").strip().lower() != sender:
                        continue
                    uids = plan.setdefault(m.account_id, {}).setdefault(m.folder, [])
                    if str(m.uid) not in uids:
                        uids.append(str(m.uid))

        moved: list[tuple[str, str, str]] = []
        dest_names: list[str] = []
        acc_id, acc_label = item["account_id"], label
        try:
            for acc_id, by_folder in plan.items():
                acc = self.storage.get_account(acc_id)
                if not acc or not acc.get("enabled", True):
                    continue
                acc_label = self.account_label(acc)
                with self._session(acc, settings, respect_cooldown=False) as session:
                    self.status(acc_id, "online")
                    dest_raw, dest_name = self._folder_for_category(session, target_category)
                    if not dest_raw:
                        raise NetworkError("未找到该账号的原生垃圾箱，无法移动（不新建文件夹）")
                    if dest_name not in dest_names:
                        dest_names.append(dest_name)
                    for folder, uids in by_folder.items():
                        if session.folders.get(folder, folder) == dest_raw:
                            continue
                        session.select(folder)
                        for u in uids:
                            session.move_uid(u, dest_raw)
                            moved.append((acc_id, folder, u))
        except NetworkError as exc:
            self.status(acc_id, "offline")
            self.log("error", acc_label,
                     f"手动【加入{short}】失败，未修改名单"
                     + (f"（已有 {len(moved)} 封邮件移动成功）" if moved else "（未移动邮件）")
                     + f"：{exc}")
            return False
        except Exception as exc:
            self.status(acc_id, "offline")
            self.log("error", acc_label, f"手动操作异常，未修改名单：{exc}")
            return False

        # 仅在全部移动成功后覆盖全局名单
        if from_junk and old_rule == config.CAT_BLACK:
            self.storage.remove_rule(sender)
            self.log("info", label, f"先从黑名单移除发件人：{sender}")
        self.storage.set_rule(sender, target_category)
        for acc_id, folder, u in moved:
            self.storage.mark_uid_processed(acc_id, folder, u)
        dest_text = " / ".join(dest_names) if dest_names else "目标文件夹"
        suffix = f"，共归拢 {len(moved)} 封同发件人邮件" if len(moved) > 1 else ""
        self.log(
            "info",
            label,
            f"手动操作【加入{short}】｜{sender}｜"
            f"名单 {old_rule or '无'} → {target_category}｜移至 {dest_text}{suffix}",
        )
        return True

    # ---------- 删除选中邮件（四面板均可，需勾选并二次确认） ----------
    def delete_selected(self, items: list[dict]) -> int:
        if not items:
            return 0
        settings = self._settings()
        groups: dict[tuple[str, str], list[str]] = {}
        labels: dict[str, str] = {}
        for it in items:
            groups.setdefault((it["account_id"], it["folder"]), []).append(str(it["uid"]))
            labels[it["account_id"]] = self.account_label(self.storage.get_account(it["account_id"]) or {})
        deleted = 0
        for (account_id, folder), uids in groups.items():
            account = self.storage.get_account(account_id)
            if not account:
                continue
            label = labels[account_id]
            try:
                with self._session(account, settings, respect_cooldown=False) as session:
                    self.status(account_id, "online")
                    session.select(folder)
                    for uid in uids:
                        try:
                            session.delete_uid(uid)
                        except NetworkError as exc:
                            self.status(account_id, "offline")
                            self.log("error", label, f"删除邮件失败：{exc}")
                            return deleted
                        self.storage.unmark_uid_processed(account_id, folder, uid)
                        deleted += 1
                self.log("warn", label, f"手动永久清除 {len(uids)} 封邮件（{folder}）")
            except NetworkError as exc:
                self.status(account_id, "offline")
                self.log("error", label, f"删除邮件失败：{exc}")
        return deleted
