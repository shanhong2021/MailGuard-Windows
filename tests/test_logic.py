# -*- coding: utf-8 -*-
"""离线单元测试：编码、解析、分类优先级、持久化、引擎容错。"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import email
import email.policy
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mail_guard import config
from mail_guard.classifier import classify_inbox, verify_keyword_hits
from mail_guard.engine import Engine
from mail_guard.imap_client import NetworkError, decode_mutf7, encode_mutf7, parse_list_line, parse_message
from mail_guard.storage import Storage


def fake_fetch_response(uid_to_raw: dict[str, bytes], uid_set: str):
    """模拟 IMAP UID FETCH 批量头部响应，供 fetch_headers_batch 解析。"""
    out = []
    for uid in uid_set.split(","):
        raw = uid_to_raw.get(uid)
        if raw is None:
            continue
        meta = (f"{uid} (UID {uid} FLAGS () BODY[HEADER.FIELDS (FROM SUBJECT DATE)] "
                + "{" + str(len(raw)) + "}").encode("ascii")
        out.append((meta, raw))
        out.append(b")")
    return ("OK", out) if out else ("OK", [None])


def build_raw_mail(sender: str, subject: str, body: str, charset: str = "utf-8") -> bytes:
    from email.header import Header
    from email.mime.text import MIMEText
    msg = MIMEText(body, "plain", charset)
    display = "Test User" if charset.lower().startswith("iso-2022-jp") else "测试用户"
    msg["From"] = f"{Header(display, charset).encode()} <{sender}>"
    msg["To"] = "me@example.com"
    msg["Subject"] = Header(subject, charset)
    msg["Date"] = "Sat, 26 Dec 2026 10:00:00 +0900"
    return msg.as_bytes()


class TestMUTF7(unittest.TestCase):
    def test_chinese_folder_roundtrip(self):
        for name in ("验证码箱", "灰箱", "&特殊", "[Gmail]/Spam", "迷惑メール", "INBOX"):
            enc = encode_mutf7(name)
            self.assertTrue(all(ord(c) < 128 for c in enc))
            self.assertEqual(decode_mutf7(enc), name)

    def test_parse_list_line(self):
        line = b'(\\HasNoChildren) "/" "&XfJSIJZk-"'
        parsed = parse_list_line(line)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed[0], "已删除")
        line2 = ('(\\HasNoChildren) "/" "' + encode_mutf7("验证码箱") + '"').encode("ascii")
        self.assertEqual(parse_list_line(line2)[0], "验证码箱")


class TestParseMessage(unittest.TestCase):
    def test_japanese_subject_and_body(self):
        raw = build_raw_mail("info@example.jp", "認証コードのお知らせ", "あなたの認証番号は 123456 です。", "iso-2022-jp")
        mail = parse_message(raw, "42")
        self.assertEqual(mail.uid, "42")
        self.assertEqual(mail.sender, "info@example.jp")
        self.assertIn("認証コード", mail.subject)
        self.assertIn("認証番号", mail.body_text)

    def test_chinese_subject(self):
        raw = build_raw_mail("no-reply@qq.com", "您的验证码", "验证码为 888888", "utf-8")
        mail = parse_message(raw, "7")
        self.assertEqual(mail.subject, "您的验证码")
        self.assertEqual(verify_keyword_hits(mail), ["验证码"])


class TestClassifier(unittest.TestCase):
    def test_keyword_priority_and_manual_override(self):
        mail = parse_message(build_raw_mail("a@x.com", "Your verify code", "123456"), "1")
        self.assertEqual(classify_inbox(mail, {})[0], config.CAT_CODE)
        # 人工白名单优先于自动验证码识别
        self.assertEqual(classify_inbox(mail, {"a@x.com": config.CAT_WHITE})[0], config.CAT_WHITE)
        # 人工码名单最高
        self.assertEqual(classify_inbox(mail, {"a@x.com": config.CAT_CODE})[0], config.CAT_CODE)

    def test_default_grey_and_blacklist(self):
        mail = parse_message(build_raw_mail("news@x.com", "Weekly digest", "hello"), "2")
        self.assertEqual(classify_inbox(mail, {})[0], config.CAT_GREY)
        self.assertEqual(classify_inbox(mail, {"news@x.com": config.CAT_BLACK})[0], config.CAT_BLACK)
        self.assertEqual(classify_inbox(mail, {"news@x.com": config.CAT_GREY})[0], config.CAT_GREY)

    def test_domain_rule_and_priority(self):
        from mail_guard.classifier import root_domain, rule_for
        self.assertEqual(root_domain("ae-item-radar45@newarrival.aliexpress.com"), "aliexpress.com")
        self.assertEqual(root_domain("x@email.shop.co.jp"), "shop.co.jp")
        self.assertEqual(root_domain("marketing@sph.com.sg"), "sph.com.sg")
        self.assertEqual(root_domain("*@temuemail.com"), "temuemail.com")
        self.assertEqual(root_domain("a@b.com"), "b.com")

        rules = {"*@aliexpress.com": config.CAT_BLACK, "promotion@aliexpress.com": config.CAT_WHITE}
        # 精确地址比整域更具体，优先
        self.assertEqual(rule_for(rules, "promotion@aliexpress.com"), config.CAT_WHITE)
        self.assertEqual(rule_for(rules, "ae-x@newarrival.aliexpress.com"), config.CAT_BLACK)
        self.assertEqual(rule_for(rules, "ae@aliexpress.com"), config.CAT_BLACK)
        # 不能误伤名字相似的其它域名
        self.assertIsNone(rule_for(rules, "ae@not-aliexpress.com"))
        self.assertIsNone(rule_for(rules, "ae@aliexpress.com.evil.com"))

        rules2 = {"*@aliexpress.com": config.CAT_BLACK, "*@newarrival.aliexpress.com": config.CAT_GREY}
        self.assertEqual(rule_for(rules2, "ae@newarrival.aliexpress.com"), config.CAT_GREY)
        self.assertEqual(rule_for(rules2, "ae@deals.aliexpress.com"), config.CAT_BLACK)

        mail = parse_message(build_raw_mail("ae-ai-market16@deals.aliexpress.com", "Sale", "hello"), "9")
        self.assertEqual(classify_inbox(mail, {"*@aliexpress.com": config.CAT_BLACK})[0], config.CAT_BLACK)
        temu = parse_message(build_raw_mail("email@sales.temuemail.com", "Sale", "hello"), "10")
        self.assertEqual(classify_inbox(temu, {"*@aliexpress.com": config.CAT_BLACK})[0], config.CAT_GREY)

    def test_all_keywords(self):
        for kw in config.VERIFY_KEYWORDS:
            mail = parse_message(build_raw_mail("a@x.com", f"Hello {kw}", ""), "3")
            self.assertIn(kw, verify_keyword_hits(mail), kw)


class TestStorage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mailguard_test_")
        self.s = Storage(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_accounts_and_rules_persistence(self):
        a1 = self.s.add_account({"provider": "QQ", "username": "q1@qq.com", "auth_code": "code1"})
        a2 = self.s.add_account({"provider": "QQ", "username": "q2@qq.com", "auth_code": "code2"})
        self.assertEqual(a1["alias"], "QQ-账号1")
        self.assertEqual(a2["alias"], "QQ-账号2")
        self.assertEqual(len(self.s.get_accounts()), 2)
        self.s.set_rule("A@X.COM", "white")
        self.assertEqual(self.s.get_rule("a@x.com"), "white")
        self.assertEqual(self.s.set_rule("a@x.com", "black"), "white")
        s2 = Storage(self.tmp)
        self.assertEqual(s2.get_rule("a@x.com"), "black")
        self.assertEqual(len(s2.get_accounts()), 2)

    def test_backup_export_import(self):
        self.s.set_rule("a@x.com", "code")
        self.s.set_rule("b@x.com", "white")
        self.s.set_rule("c@x.com", "grey")
        backup = self.s.export_lists()
        self.assertEqual(backup["lists"]["code"], ["a@x.com"])
        self.assertEqual(backup["lists"]["white"], ["b@x.com"])
        self.s.set_rule("a@x.com", "black")
        self.s.import_lists(backup, "merge")
        self.assertEqual(self.s.get_rule("a@x.com"), "code")
        self.s.import_lists(backup, "replace")
        self.assertEqual(self.s.get_rules(), {"a@x.com": "code", "b@x.com": "white", "c@x.com": "grey"})

    def test_junk_folder_localized_gmail(self):
        """Gmail 中文/日文界面的原生垃圾箱名也能识别，不再提示未找到。"""
        from mail_guard.imap_client import IMAPSession
        for folder_name in ("[Gmail]/垃圾邮件", "[Gmail]/迷惑メール", "[Gmail]/スパム", "[Gmail]/Spam"):
            sess = IMAPSession.__new__(IMAPSession)
            sess.account = {"provider": "Gmail"}
            sess.folders = {"INBOX": "INBOX", "[Gmail]/所有邮件": "&all-", folder_name: "&junk-"}
            self.assertEqual(sess.find_junk_folder(), "&junk-", folder_name)

    def test_uid_tracking(self):
        self.assertFalse(self.s.is_uid_processed("acc1", "INBOX", "100"))
        self.s.mark_uid_processed("acc1", "INBOX", "100")
        self.assertTrue(self.s.is_uid_processed("acc1", "INBOX", "100"))
        self.assertFalse(self.s.is_uid_processed("acc2", "INBOX", "100"))
        self.s.unmark_uid_processed("acc1", "INBOX", "100")
        self.assertFalse(self.s.is_uid_processed("acc1", "INBOX", "100"))


class FakeSession:
    """模拟 IMAP 会话，用于验证引擎行为与网络失败保护。

    MOVE 后像真实服务器一样给邮件分配新 UID（递增），并支持按 FROM 搜索。
    """
    def __init__(self, account, settings):
        self.account = account
        self.folders = {"INBOX": "INBOX", "[Gmail]/Spam": "[Gmail]/Spam"}
        self.data = {
            "INBOX": [
                ("1", build_raw_mail("code@x.com", "您的验证码", "123456")),
                ("2", build_raw_mail("vip@x.com", "Important", "hello")),
                ("3", build_raw_mail("spam@x.com", "Buy now", "hello")),
                ("4", build_raw_mail("other@x.com", "News", "hello")),
            ],
            "验证码箱": [],
            "灰箱": [],
            "[Gmail]/Spam": [],
        }
        self.moves: list[tuple[str, str, str]] = []
        self.fail_on_move = False
        self.current = "INBOX"

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def ensure_folder(self, name):
        if name not in self.folders:
            self.folders[name] = encode_mutf7(name)
        self.data.setdefault(name, [])
        return self.folders[name]

    def find_junk_folder(self):
        return self.folders.get("[Gmail]/Spam")

    def select(self, name):
        self.current = name
        return len(self.data.get(name, []))

    def search_uids(self, criterion="ALL"):
        return [uid for uid, _ in self.data.get(self.current, [])]

    def search_from(self, sender):
        # 真实 IMAP 的 SEARCH FROM 是子串匹配（搜 aliexpress.com 也会命中 not-aliexpress.com）
        want = (sender or "").strip().lower()
        return [u for u, raw in self.data.get(self.current, [])
                if want in parse_message(raw, u).sender.lower()]

    def fetch_mail(self, uid):
        for u, raw in self.data.get(self.current, []):
            if u == uid:
                return parse_message(raw, uid)
        return None

    def fetch_headers_batch(self, uids, batch_size=80):
        out = []
        for u in uids:
            m = self.fetch_mail(u)
            if m is not None:
                out.append(m)
        return out

    def _next_uid(self, folder) -> str:
        nums = [int(u) for u, _ in self.data.get(folder, []) if u.isdigit()]
        return str(max(nums + [1000]) + 1)

    def move_uid(self, uid, dest_raw):
        new = self.move_uids([uid], dest_raw)
        return new[0] if new and new[0] else None

    def move_uids(self, uids, dest_raw):
        if self.fail_on_move:
            raise NetworkError("模拟网络中断")
        dest = next((k for k, raw in self.folders.items() if raw == dest_raw), dest_raw)
        out: list[str] = []
        for uid in uids:
            item = next(((u, raw) for u, raw in self.data.get(self.current, []) if u == uid), None)
            if item:
                self.data[self.current].remove(item)
                new_uid = self._next_uid(dest)
                self.data.setdefault(dest, []).append((new_uid, item[1]))
                self.moves.append((self.current, uid, dest))
                out.append(new_uid)
            else:
                out.append("")
        return out

    def delete_uid(self, uid):
        self.delete_uids([uid])

    def delete_uids(self, uids):
        before = len(self.data.get(self.current, []))
        self.data[self.current] = [(u, r) for u, r in self.data.get(self.current, [])
                                   if u not in {str(x) for x in uids}]
        return before - len(self.data[self.current])


class TestEngine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mailguard_eng_")
        self.s = Storage(self.tmp)
        self.acc = self.s.add_account({"provider": "Gmail", "username": "me@gmail.com", "auth_code": "app"})
        self.logs = []
        self.panels = {}
        self.panel_events = []
        self.engine = Engine(
            self.s,
            lambda lvl, label, msg: self.logs.append((lvl, label, msg)),
            lambda a, b, txt: None,
            lambda aid, st: None,
            lambda data: (self.panels.update(data),
                          self.panel_events.append(sum(len(v) for v in data.values()))),
        )

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_scan_and_idempotency(self):
        orig = __import__("mail_guard.engine", fromlist=["IMAPSession"]).IMAPSession
        sess = FakeSession(self.acc, {})
        self.s.set_rule("vip@x.com", config.CAT_WHITE)
        self.s.set_rule("spam@x.com", config.CAT_BLACK)
        __import__("mail_guard.engine", fromlist=["IMAPSession"]).IMAPSession = lambda a, s: sess
        try:
            self.engine.scan_account(self.acc)
            self.assertEqual(len(sess.moves), 3)  # code, black, grey; white stays
            self.assertEqual(len(sess.data["验证码箱"]), 1)
            self.assertEqual(len(sess.data["灰箱"]), 1)
            self.assertEqual(len(sess.data["[Gmail]/Spam"]), 1)
            self.assertEqual(len(sess.data["INBOX"]), 1)  # white remains
            # 每归类一封就即时刷新一次面板，数量逐级递增（1→2→3→4）
            self.assertEqual(self.panel_events, [1, 2, 3, 4])
            # 移动进目标文件夹的面板项必须使用新文件夹中的真实 UID（不是源 INBOX 的旧 UID）
            self.assertEqual(self.engine._last_panels[config.PANEL_CODE][0].uid, "1001")
            self.assertEqual(self.engine._last_panels[config.PANEL_GREY][0].uid, "1001")
            self.assertEqual(self.engine._last_panels[config.PANEL_JUNK][0].uid, "1001")
            # 二次扫描不重复处理
            self.engine.scan_account(self.acc)
            self.assertEqual(len(sess.moves), 3)
        finally:
            __import__("mail_guard.engine", fromlist=["IMAPSession"]).IMAPSession = orig

    def test_manual_domain_scope_moves_all_subdomains(self):
        """点【加入黑】选“整个域名”：同名品牌不同地址/子域名的邮件全部移走，且不误伤相似域名。"""
        mod = __import__("mail_guard.engine", fromlist=["IMAPSession"])
        orig = mod.IMAPSession
        sess = FakeSession(self.acc, {})
        sess.data["灰箱"] = [
            ("101", build_raw_mail("ae-item-radar45@newarrival.aliexpress.com", "New arrivals", "hello")),
            ("102", build_raw_mail("promotion@aliexpress.com", "Sale", "hello")),
            ("103", build_raw_mail("email@sales.temuemail.com", "Temu", "hello")),
            ("104", build_raw_mail("ae@not-aliexpress.com", "Fake", "hello")),
        ]
        mod.IMAPSession = lambda a, s: sess
        try:
            self.engine.load_panels()
            grey = self.engine._last_panels[config.PANEL_GREY]
            self.assertEqual(len(grey), 4)
            # 旧的精确白名单，应被新的整域黑名单覆盖并删除
            self.s.set_rule("promotion@aliexpress.com", config.CAT_WHITE)
            item = next(m.to_dict() for m in grey if m.uid == "101")

            ok = self.engine.manual_action(item, config.CAT_BLACK, scope="domain")
            self.assertTrue(ok)

            rules = self.s.get_rules()
            self.assertEqual(rules.get("*@aliexpress.com"), config.CAT_BLACK)
            self.assertNotIn("promotion@aliexpress.com", rules, "整域加入后旧的精确规则未清理")
            self.assertNotIn("ae-item-radar45@newarrival.aliexpress.com", rules)

            # 只移走两个 AliExpress 地址；temuemail 与相似域名 not-aliexpress.com 必须留下
            junk = [parse_message(raw, u).sender for u, raw in sess.data["[Gmail]/Spam"]]
            self.assertEqual(sorted(junk), ["ae-item-radar45@newarrival.aliexpress.com", "promotion@aliexpress.com"])
            left = sorted(parse_message(raw, u).sender for u, raw in sess.data["灰箱"])
            self.assertEqual(left, ["ae@not-aliexpress.com", "email@sales.temuemail.com"])

            # 面板增量更新：灰箱剩 2 封，垃圾箱有 2 封 AliExpress
            panels = self.engine._last_panels
            self.assertEqual(sorted(m.sender for m in panels[config.PANEL_GREY]), left)
            self.assertEqual(sorted(m.sender for m in panels[config.PANEL_JUNK]),
                             ["ae-item-radar45@newarrival.aliexpress.com", "promotion@aliexpress.com"])

            # 以后的新邮件：任意 AliExpress 子域名新地址自动进黑名单；temu 仍按默认灰箱
            new_ali = parse_message(build_raw_mail("ae-whatever10@selections.aliexpress.com", "New", "hi"), "5")
            self.assertEqual(classify_inbox(new_ali, rules)[0], config.CAT_BLACK)
            new_temu = parse_message(build_raw_mail("email@sales.temuemail.com", "New", "hi"), "6")
            self.assertEqual(classify_inbox(new_temu, rules)[0], config.CAT_GREY)
        finally:
            mod.IMAPSession = orig

    def test_manual_network_failure_no_rule_change(self):
        mod = __import__("mail_guard.engine", fromlist=["IMAPSession"])
        orig = mod.IMAPSession
        sess = FakeSession(self.acc, {})
        sess.folders["灰箱"] = encode_mutf7("灰箱")
        sess.data["灰箱"] = [("55", build_raw_mail("code@x.com", "Hi", "hello"))]
        sess.fail_on_move = True
        mod.IMAPSession = lambda a, s: sess
        try:
            item = {"account_id": self.acc["id"], "folder": "灰箱", "uid": "55", "sender": "code@x.com", "panel": "grey"}
            ok = self.engine.manual_action(item, config.CAT_WHITE)
            self.assertFalse(ok)
            self.assertIsNone(self.s.get_rule("code@x.com"))
            self.assertTrue(any(lvl == "error" for lvl, _, _ in self.logs))
        finally:
            mod.IMAPSession = orig

    def test_manual_from_junk_removes_black_then_overrides(self):
        mod = __import__("mail_guard.engine", fromlist=["IMAPSession"])
        orig = mod.IMAPSession
        sess = FakeSession(self.acc, {})
        sess.data["INBOX"].pop(0)
        sess.data["[Gmail]/Spam"].append(("99", build_raw_mail("spam@x.com", "Hi", "body")))
        mod.IMAPSession = lambda a, s: sess
        self.s.set_rule("spam@x.com", config.CAT_BLACK)
        try:
            item = {"account_id": self.acc["id"], "folder": "[Gmail]/Spam", "uid": "99",
                    "sender": "spam@x.com", "panel": "junk"}
            ok = self.engine.manual_action(item, config.CAT_WHITE)
            self.assertTrue(ok)
            self.assertEqual(self.s.get_rule("spam@x.com"), config.CAT_WHITE)
            self.assertEqual(len(sess.data["INBOX"]), 4)
        finally:
            mod.IMAPSession = orig


    def test_manual_action_sweeps_all_same_sender_and_updates_panels_without_reload(self):
        """加入黑名单后：灰箱/垃圾箱里同一发件人全部归拢，面板立即更新且 UID 准确（不整库重载）。"""
        mod = __import__("mail_guard.engine", fromlist=["IMAPSession"])
        orig = mod.IMAPSession
        sess = FakeSession(self.acc, {})
        sess.folders["灰箱"] = encode_mutf7("灰箱")
        sess.folders["验证码箱"] = encode_mutf7("验证码箱")
        sess.data["INBOX"] = []
        sess.data["灰箱"] = [
            ("302", build_raw_mail("temu@x.com", "Sale 1", "hi")),
            ("303", build_raw_mail("other@x.com", "Other", "hi")),
            ("305", build_raw_mail("Temu@x.com", "Sale 2", "hi")),
        ]
        sess.data["[Gmail]/Spam"] = [("401", build_raw_mail("temu@x.com", "Old junk", "hi"))]
        mod.IMAPSession = lambda a, s: sess
        try:
            self.engine.load_panels()
            self.assertEqual({m.uid for m in self.engine._last_panels[config.PANEL_GREY]},
                             {"302", "303", "305"})
            item = {"account_id": self.acc["id"], "folder": "灰箱", "uid": "302",
                    "sender": "temu@x.com", "panel": config.PANEL_GREY}
            ok = self.engine.manual_action(item, config.CAT_BLACK)
            self.assertTrue(ok)
            self.assertEqual(self.s.get_rule("temu@x.com"), config.CAT_BLACK)
            # 灰箱中所有 temu 邮件（含大小写不同、缓存里另一封）全部移走，其他人的保留
            grey = self.engine._last_panels[config.PANEL_GREY]
            self.assertEqual([m.sender for m in grey], ["other@x.com"])
            # 垃圾箱面板更新为服务器上该发件人的全部邮件，且新 UID 不是旧 UID
            junk = self.engine._last_panels[config.PANEL_JUNK]
            self.assertEqual(len(junk), 3)
            self.assertTrue(all(m.sender == "temu@x.com" for m in junk))
            self.assertTrue({m.uid for m in junk}.isdisjoint({"302", "305"}))
            self.assertEqual(len(sess.moves), 2)  # 302 与 305，且都以黑名单垃圾箱为目标
            self.assertTrue(all(dest == "[Gmail]/Spam" for _, _, dest in sess.moves))
        finally:
            mod.IMAPSession = orig

    def test_load_panels_hides_stale_grey_items_for_blacklisted_sender(self):
        """规则已改为黑名单的发件人即使还留在灰箱文件夹里，也不在灰箱面板显示。"""
        mod = __import__("mail_guard.engine", fromlist=["IMAPSession"])
        orig = mod.IMAPSession
        sess = FakeSession(self.acc, {})
        sess.folders["灰箱"] = encode_mutf7("灰箱")
        sess.folders["验证码箱"] = encode_mutf7("验证码箱")
        sess.data["INBOX"] = []
        sess.data["[Gmail]/Spam"] = []
        sess.data["灰箱"] = [
            ("302", build_raw_mail("temu@x.com", "Sale", "hi")),
            ("303", build_raw_mail("other@x.com", "Other", "hi")),
        ]
        self.s.set_rule("temu@x.com", config.CAT_BLACK)
        mod.IMAPSession = lambda a, s: sess
        try:
            panels = self.engine.load_panels()
            self.assertEqual([m.sender for m in panels[config.PANEL_GREY]], ["other@x.com"])
            # 旧邮件不只隐藏，还会按名单真正移到原生垃圾箱并出现在垃圾箱面板
            self.assertEqual([m.sender for m in panels[config.PANEL_JUNK]], ["temu@x.com"])
        finally:
            mod.IMAPSession = orig


    def test_panels_cache_restores_without_network_and_honors_rules(self):
        """重启后可从本地缓存秒开面板；缓存恢复时同样按最新名单过滤灰箱。"""
        mod = __import__("mail_guard.engine", fromlist=["IMAPSession"])
        orig = mod.IMAPSession
        sess = FakeSession(self.acc, {})
        sess.folders["灰箱"] = encode_mutf7("灰箱")
        sess.folders["验证码箱"] = encode_mutf7("验证码箱")
        sess.data["INBOX"] = []
        sess.data["[Gmail]/Spam"] = []
        sess.data["灰箱"] = [
            ("302", build_raw_mail("temu@x.com", "Sale", "hi")),
            ("303", build_raw_mail("other@x.com", "Other", "hi")),
        ]
        mod.IMAPSession = lambda a, s: sess
        try:
            self.engine.load_panels()
        finally:
            mod.IMAPSession = orig
        # 新引擎不联网，直接读缓存
        eng2 = Engine(self.s, lambda *a: None, lambda *a: None, lambda *a: None, lambda *a: None)
        cached = eng2.load_cached_panels()
        self.assertIsNotNone(cached)
        self.assertEqual({m.sender for m in cached[config.PANEL_GREY]}, {"temu@x.com", "other@x.com"})
        # 名单改为黑名单后，缓存恢复时灰箱不再出现该发件人
        self.s.set_rule("temu@x.com", config.CAT_BLACK)
        eng3 = Engine(self.s, lambda *a: None, lambda *a: None, lambda *a: None, lambda *a: None)
        cached2 = eng3.load_cached_panels()
        self.assertEqual([m.sender for m in cached2[config.PANEL_GREY]], ["other@x.com"])

    def test_load_panels_keeps_previous_items_when_account_fails(self):
        """某个账号同步失败/冷却时，保留它上次的面板邮件，不清空界面与缓存。"""
        mod = __import__("mail_guard.engine", fromlist=["IMAPSession"])
        orig = mod.IMAPSession
        acc2 = self.s.add_account({"provider": "QQ", "username": "two@qq.com", "auth_code": "auth"})
        self.s.set_rule("vip@x.com", config.CAT_WHITE)

        s1 = FakeSession(self.acc, {})
        s2 = FakeSession(acc2, {})
        s2.folders["灰箱"] = encode_mutf7("灰箱")
        s2.folders["验证码箱"] = encode_mutf7("验证码箱")
        s2.data["INBOX"] = [("201", build_raw_mail("other2@x.com", "News2", "hello"))]
        s2.data["灰箱"] = [("301", build_raw_mail("grey2@x.com", "Grey2", "hello"))]
        fail = {"acc1": False}

        def factory(account, settings):
            if account["id"] == self.acc["id"]:
                if fail["acc1"]:
                    raise NetworkError("模拟网络中断")
                return s1
            return s2

        mod.IMAPSession = factory
        try:
            panels = self.engine.load_panels()
            self.assertEqual([m.account_id for m in panels[config.PANEL_WHITE]], [self.acc["id"]])
            self.assertEqual([m.account_id for m in panels[config.PANEL_GREY]], [acc2["id"]])

            # 账号1 连接失败后重新加载：其白箱邮件必须保留，账号2 的数据正常刷新
            fail["acc1"] = True
            panels2 = self.engine.load_panels()
            self.assertEqual([m.account_id for m in panels2[config.PANEL_WHITE]], [self.acc["id"]],
                             "失败账号的白箱邮件被清空")
            self.assertEqual([m.account_id for m in panels2[config.PANEL_GREY]], [acc2["id"]])
            self.assertEqual(len(self.engine._last_panels[config.PANEL_WHITE]), 1)
            # 推送与缓存同样保留数据
            self.assertEqual([m.account_id for m in self.panels[config.PANEL_WHITE]], [self.acc["id"]])
            with open(os.path.join(self.tmp, "panels_cache.json"), encoding="utf-8") as f:
                cache = json.load(f)
            self.assertEqual([it["account_id"] for it in cache["white"]], [self.acc["id"]])
            self.assertTrue(any("保留该账号上次同步的邮件" in msg for _, _, msg in self.logs))

            # 账号1 恢复后正常刷新，且不重复保留旧数据
            fail["acc1"] = False
            panels3 = self.engine.load_panels()
            self.assertEqual([m.account_id for m in panels3[config.PANEL_WHITE]], [self.acc["id"]])
            self.assertEqual(len(panels3[config.PANEL_WHITE]), 1, "账号恢复后出现重复邮件")
            self.assertEqual(len(panels3[config.PANEL_GREY]), 1)
        finally:
            mod.IMAPSession = orig



    def test_parse_copyuid_single_and_multi(self):
        from mail_guard.imap_client import parse_copyuid
        self.assertEqual(parse_copyuid([b"[COPYUID 38505 3955 4001] (Success)"], ["3955"]), ["4001"])
        self.assertEqual(
            parse_copyuid([b"12 (UID 9) [COPYUID 1 5,6,9 10,11,20]"], ["5", "6", "9"]),
            ["10", "11", "20"],
        )
        self.assertEqual(parse_copyuid([b"done"], ["5"]), [""])


class TestIMAPCommands(unittest.TestCase):
    def test_list_uses_imaplib_quoted_defaults(self):
        """QQ 邮箱要求 LIST "" "*"，不能传 Python 空串造成 'LIST  *'。"""
        from mail_guard.imap_client import IMAPSession
        calls = []
        code_raw = encode_mutf7("验证码箱")

        class FakeConn:
            def list(self, *args, **kwargs):
                calls.append((args, kwargs))
                return ("OK", [b'(\\HasNoChildren) "/" "INBOX"',
                               ('(\\HasNoChildren) "/" "' + code_raw + '"').encode("ascii")])

        sess = IMAPSession({"provider": "QQ"}, {})
        sess.conn = FakeConn()
        mapping = sess.refresh_folders()
        self.assertEqual(calls, [((), {})])
        self.assertEqual(mapping["INBOX"], "INBOX")
        self.assertEqual(decode_mutf7(mapping["验证码箱"]), "验证码箱")

    def test_engine_with_real_imap_session_commands(self):
        """用真实 IMAPSession 命令层跑通完整扫描路径，防止出现运行时未定义名/畸形命令。"""
        import shutil
        from mail_guard.imap_client import IMAPSession, encode_mutf7

        tmp = tempfile.mkdtemp(prefix="mg_real_session_")
        try:
            storage = Storage(tmp)
            acc = {"id": "acc1", "provider": "QQ", "alias": "[QQ-账号1]",
                   "host": "imap.qq.com", "port": 993, "use_ssl": True,
                   "username": "test@qq.com", "auth_code": "fake", "enabled": True}
            storage.add_account(acc)
            raw = build_raw_mail("news@qq.com", "今日验证码 123456", "您的验证码是 123456")
            commands = []

            class FakeConn:
                def __init__(self):
                    self.folders = {"INBOX": "INBOX", "垃圾邮件": encode_mutf7("垃圾邮件"),
                                    "验证码箱": encode_mutf7("验证码箱"), "灰箱": encode_mutf7("灰箱")}
                    self.current = "INBOX"

                def list(self, *args):
                    commands.append(("LIST", args))
                    return ("OK", [('(\\HasNoChildren) "/" "' + raw_name + '"').encode("ascii")
                                   for raw_name in self.folders.values()])

                def create(self, name):
                    commands.append(("CREATE", name))
                    return ("OK", [b"created"])

                def select(self, name, readonly=False):
                    commands.append(("SELECT", name))
                    self.current = name
                    return ("OK", [b"1"])

                def uid(self, cmd, *args):
                    commands.append(("UID", cmd, args))
                    if cmd == "SEARCH":
                        return ("OK", [b"101"])
                    if cmd == "FETCH":
                        return fake_fetch_response({"101": raw}, args[0])
                    return ("OK", [b"done"])

                def expunge(self):
                    commands.append(("EXPUNGE",))
                    return ("OK", [b"done"])

                def logout(self):
                    return ("OK", [b"bye"])

            orig_connect = IMAPSession.connect

            def fake_connect(self):
                self.conn = FakeConn()
                self.refresh_folders()

            IMAPSession.connect = fake_connect
            try:
                eng = Engine(storage, lambda *a: None, lambda *a: None, lambda *a: None, lambda *a: None)
                eng.scan_account(acc)
            finally:
                IMAPSession.connect = orig_connect
            self.assertIn(("LIST", ()), commands)
            self.assertIn(("UID", "MOVE", ("101", '"' + encode_mutf7("验证码箱") + '"')), commands)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_engine_panels_manual_delete_real_commands(self):
        """汇总读取、手动操作、一键清除均走真实 IMAPSession 命令层。"""
        import shutil
        from mail_guard.imap_client import IMAPSession, encode_mutf7

        tmp = tempfile.mkdtemp(prefix="mg_real_panels_")
        try:
            storage = Storage(tmp)
            acc = {"id": "acc1", "provider": "QQ", "alias": "[QQ-账号1]",
                   "host": "imap.qq.com", "port": 993, "use_ssl": True,
                   "username": "test@qq.com", "auth_code": "fake", "enabled": True}
            saved = storage.add_account(acc)
            aid = saved["id"]
            storage.set_rule("boss@qq.com", config.CAT_WHITE)
            code_raw, grey_raw, junk_raw = (encode_mutf7(n) for n in ("验证码箱", "灰箱", "垃圾邮件"))

            mails = {
                "验证码箱": {"201": build_raw_mail("svc@qq.com", "验证码 654321", "验证码 654321")},
                "INBOX": {"202": build_raw_mail("boss@qq.com", "工作邮件", "hello")},
                "灰箱": {"203": build_raw_mail("news@qq.com", " Newsletter ", "hello")},
                "垃圾邮件": {"204": build_raw_mail("spam@qq.com", "广告", "buy now")},
            }
            commands = []

            class FakeConn:
                def __init__(self):
                    self.folders = {"INBOX": "INBOX", "垃圾邮件": junk_raw,
                                    "验证码箱": code_raw, "灰箱": grey_raw}
                    self.current = "INBOX"

                def list(self, *args):
                    commands.append(("LIST", args))
                    return ("OK", [('(\\HasNoChildren) "/" "' + v + '"').encode("ascii")
                                   for v in self.folders.values()])

                def create(self, name):
                    commands.append(("CREATE", name))
                    return ("OK", [b"created"])

                def select(self, name, readonly=False):
                    commands.append(("SELECT", name))
                    key = name.strip('"')
                    disp = next((k for k, v in self.folders.items() if v == key), key)
                    self.current = disp
                    return ("OK", [str(len(mails.get(disp, {}))).encode()])

                def uid(self, cmd, *args):
                    commands.append(("UID", cmd, args))
                    if cmd == "SEARCH":
                        folder = mails.get(self.current, {})
                        if len(args) >= 2 and args[0] == "FROM":
                            want = str(args[1]).strip('"').lower()
                            hits = [u for u, raw in folder.items()
                                    if parse_message(raw, u).sender == want]
                        else:
                            hits = list(folder)
                        return ("OK", [" ".join(hits).encode()])
                    if cmd == "FETCH":
                        return fake_fetch_response(mails.get(self.current, {}), args[0])
                    return ("OK", [b"done"])

                def expunge(self):
                    commands.append(("EXPUNGE",))
                    return ("OK", [b"done"])

                def logout(self):
                    return ("OK", [b"bye"])

            orig_connect = IMAPSession.connect

            def fake_connect(self):
                self.conn = FakeConn()
                self.refresh_folders()

            IMAPSession.connect = fake_connect
            logs = []
            try:
                eng = Engine(storage, lambda *a: logs.append(a), lambda *a: None, lambda *a: None, lambda *a: None)
                panels = eng.load_panels()
                self.assertEqual([i.uid for i in panels[config.PANEL_CODE]], ["201"])
                self.assertEqual([i.uid for i in panels[config.PANEL_WHITE]], ["202"])
                self.assertEqual([i.uid for i in panels[config.PANEL_GREY]], ["203"])
                self.assertEqual([i.uid for i in panels[config.PANEL_JUNK]], ["204"])

                ok = eng.manual_action({"account_id": aid, "folder": "灰箱", "uid": "203",
                                        "sender": "news@qq.com", "panel": config.PANEL_GREY}, config.CAT_WHITE)
                self.assertTrue(ok, f"manual_action 失败：{logs}")
                self.assertEqual(storage.get_rule("news@qq.com"), config.CAT_WHITE)
                self.assertIn(("UID", "MOVE", ("203", '"INBOX"')), commands)

                n = eng.delete_selected([{"account_id": aid, "folder": "验证码箱", "uid": "201"}])
                self.assertEqual(n, 1)
                self.assertIn(("UID", "STORE", ("201", "+FLAGS", r"(\Deleted)")), commands)
                self.assertIn(("EXPUNGE",), commands)
            finally:
                IMAPSession.connect = orig_connect
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_find_junk_folder_uses_config(self):
        from mail_guard.imap_client import IMAPSession
        sess = IMAPSession({"provider": "QQ"}, {})
        sess.folders = {"INBOX": "INBOX", "垃圾邮件": "&g0l6P3ux-"}
        self.assertEqual(sess.find_junk_folder(), "&g0l6P3ux-")

    def test_folder_quoting(self):
        from mail_guard.imap_client import IMAPSession
        self.assertEqual(IMAPSession._qfolder("INBOX"), '"INBOX"')
        self.assertEqual(IMAPSession._qfolder("&UXZO1mWHTvZZOQ-"), '"&UXZO1mWHTvZZOQ-"')
        self.assertEqual(IMAPSession._qfolder('a"b\\c'), '"a\\"b\\\\c"')

    def test_yahoo_jp_username_fallback(self):
        import imaplib
        from mail_guard.imap_client import IMAPSession
        attempts = []

        class FakeConn:
            def login(self, user, pwd):
                attempts.append(user)
                if user == "lili@yahoo.co.jp":
                    raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")

            def list(self):
                return ("OK", [b'(\\HasNoChildren) "/" "INBOX"'])

            def id(self, *a, **k):
                return ("OK", [b"NIL"])

            def logout(self):
                pass

        orig = imaplib.IMAP4_SSL
        imaplib.IMAP4_SSL = lambda *a, **k: FakeConn()
        try:
            s = IMAPSession({"provider": "YahooJP", "host": "imap.mail.yahoo.co.jp", "port": 993,
                             "use_ssl": True, "username": "lili@yahoo.co.jp", "auth_code": "app"}, {})
            s.connect()
            self.assertEqual(attempts, ["lili@yahoo.co.jp", "lili"])
        finally:
            imaplib.IMAP4_SSL = orig


    def test_manual_action_regroups_same_sender_across_panels(self):
        """人工加入某分类时，同一发件人在其它面板的现有邮件也一并归拢。"""
        import shutil
        from mail_guard.engine import Engine
        from mail_guard.imap_client import IMAPSession, encode_mutf7

        tmp = tempfile.mkdtemp(prefix="mg_regroup_")
        try:
            storage = Storage(tmp)
            acc = {"id": "acc1", "provider": "QQ", "alias": "[QQ-账号1]",
                   "host": "imap.qq.com", "port": 993, "use_ssl": True,
                   "username": "test@qq.com", "auth_code": "fake", "enabled": True}
            aid = storage.add_account(acc)["id"]
            code_raw, grey_raw, junk_raw = (encode_mutf7(n) for n in ("验证码箱", "灰箱", "垃圾邮件"))
            mails = {
                "验证码箱": {"301": build_raw_mail("news@qq.com", "验证码 111111", "code")},
                "灰箱": {"302": build_raw_mail("NEWS@qq.com", "活动通知", "hello"),
                        "303": build_raw_mail("other@qq.com", "其他邮件", "hi")},
                "垃圾邮件": {"304": build_raw_mail("news@qq.com", "广告", "buy now")},
                "INBOX": {},
            }
            commands, logs = [], []

            class FakeConn:
                def __init__(self):
                    self.folders = {"INBOX": "INBOX", "垃圾邮件": junk_raw,
                                    "验证码箱": code_raw, "灰箱": grey_raw}
                    self.current = "INBOX"

                def list(self, *args):
                    commands.append(("LIST", args))
                    return ("OK", [('(\\HasNoChildren) "/" "' + v + '"').encode("ascii")
                                   for v in self.folders.values()])

                def select(self, name, readonly=False):
                    key = name.strip('"')
                    self.current = next((k for k, v in self.folders.items() if v == key), key)
                    return ("OK", [str(len(mails.get(self.current, {}))).encode()])

                def uid(self, cmd, *args):
                    commands.append(("UID", cmd, args))
                    if cmd == "SEARCH":
                        folder = mails.get(self.current, {})
                        if len(args) >= 2 and args[0] == "FROM":
                            want = str(args[1]).strip('"').lower()
                            hits = [u for u, raw in folder.items()
                                    if parse_message(raw, u).sender == want]
                        else:
                            hits = list(folder)
                        return ("OK", [" ".join(hits).encode()])
                    if cmd == "FETCH":
                        return fake_fetch_response(mails.get(self.current, {}), args[0])
                    return ("OK", [b"done"])

                def logout(self):
                    return ("OK", [b"bye"])

            orig_connect = IMAPSession.connect
            IMAPSession.connect = lambda self: setattr(self, "conn", FakeConn()) or self.refresh_folders()
            try:
                eng = Engine(storage, lambda *a: logs.append(a), lambda *a: None,
                             lambda *a: None, lambda *a: None)
                eng.load_panels()
                ok = eng.manual_action({"account_id": aid, "folder": "灰箱", "uid": "302",
                                        "sender": "news@qq.com", "panel": config.PANEL_GREY},
                                       config.CAT_WHITE)
                self.assertTrue(ok, f"manual_action 失败：{logs}")
                self.assertEqual(storage.get_rule("news@qq.com"), config.CAT_WHITE)
                for uid in ("301", "302", "304"):
                    self.assertIn(("UID", "MOVE", (uid, '"INBOX"')), commands)
                self.assertNotIn(("UID", "MOVE", ("303", '"INBOX"')), commands)
                self.assertTrue(any("共归拢 3 封" in str(log) for log in logs))
            finally:
                IMAPSession.connect = orig_connect
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


    def test_yahoo_login_cache_and_auth_no_retry(self):
        """成功后记住登录名，避免每次先错一次；认证失败不反复重试触发限流。"""
        import imaplib
        from mail_guard.imap_client import AuthError, IMAPSession

        attempts = []
        fail_all = [False]

        class FakeConn:
            def login(self, user, pwd):
                attempts.append(user)
                if fail_all[0] or user != "lili":
                    raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")

            def list(self):
                return ("OK", [b'(\\HasNoChildren) "/" "INBOX"'])

            def id(self, *a, **k):
                return ("OK", [b"NIL"])

            def logout(self):
                pass

        orig = imaplib.IMAP4_SSL
        imaplib.IMAP4_SSL = lambda *a, **k: FakeConn()
        try:
            acc = {"provider": "YahooJP", "host": "imap.mail.yahoo.co.jp", "port": 993,
                   "use_ssl": True, "username": "lili@yahoo.co.jp", "auth_code": "app"}
            s = IMAPSession(acc, {"max_retries": 2})
            s.connect()
            self.assertEqual(acc["_login_user_used"], "lili")

            attempts.clear()
            cached = dict(acc, _cached_login_user="lili")
            IMAPSession(cached, {"max_retries": 2}).connect()
            self.assertEqual(attempts, ["lili"])

            attempts.clear()
            fail_all[0] = True
            with self.assertRaises(AuthError):
                IMAPSession(acc, {"max_retries": 2}).connect()
            self.assertEqual(attempts, ["lili@yahoo.co.jp", "lili"])
        finally:
            imaplib.IMAP4_SSL = orig


    def test_auto_scan_yields_to_user_action(self):
        """用户手动操作排队时，自动归类应立刻让路，避免按钮点下去长时间无反应。"""
        from mail_guard import engine as engine_mod

        tmp = tempfile.mkdtemp()
        try:
            s = Storage(tmp)
            acc = s.add_account({"provider": "Gmail", "username": "me@gmail.com",
                                 "auth_code": "app", "enabled": True})
            sess = FakeSession(acc, {})
            orig = engine_mod.IMAPSession
            engine_mod.IMAPSession = lambda a, st: sess
            try:
                logs = []
                eng = Engine(s, lambda lvl, label, msg: logs.append(msg),
                             lambda *a: None, lambda *a: None, lambda d: None)
                state = {"urgent": False}
                eng.should_yield = lambda: state["urgent"]
                # 自动扫描第一封后，模拟用户提交了手动操作
                orig_fetch = sess.fetch_mail
                def fetch_and_request(uid):
                    state["urgent"] = True
                    return orig_fetch(uid)
                sess.fetch_mail = fetch_and_request
                eng.scan_account(acc)
                self.assertEqual(len(sess.moves), 1, "收到手动操作后仍继续自动归类")
                self.assertTrue(any("优先执行你的操作" in m for m in logs))
            finally:
                engine_mod.IMAPSession = orig
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


    def test_full_body_text_from_html_and_long_plain(self):
        """预览需要完整正文：HTML 转可读换行文本、解码实体，且不再截断到 8000 字。"""
        long_line = "应当完整显示的正文内容" * 1200  # > 8000 字符
        raw_html = (
            "From: a@example.com\r\nSubject: HTML 全文\r\nDate: Fri, 25 Dec 2026 10:00:00 +0900\r\n"
            "Content-Type: text/html; charset=utf-8\r\n\r\n"
            "<html><body><p>第一段 &amp; 内容</p><p>第二段<br>换行内容</p></body></html>"
        ).encode("utf-8")
        m = parse_message(raw_html, "1")
        self.assertIn("第一段 & 内容", m.body_text)
        self.assertIn("第二段\n换行内容", m.body_text)
        self.assertNotIn("<p>", m.body_text)

        raw_long = (
            "From: a@example.com\r\nSubject: 长正文\r\nDate: Fri, 25 Dec 2026 10:00:00 +0900\r\n"
            "Content-Type: text/plain; charset=utf-8\r\n\r\n" + long_line
        ).encode("utf-8")
        m2 = parse_message(raw_long, "2")
        self.assertEqual(len(m2.body_text), len(long_line))
        self.assertEqual(len(m2.snippet), 400)


class TestAuthBackoff(unittest.TestCase):
    """认证失败指数退避：避免每 10 分钟自动重试把邮箱的临时锁定越锁越久。"""

    def setUp(self):
        from mail_guard import engine as engine_mod
        from mail_guard.imap_client import AuthError

        self.mod = engine_mod
        self.AuthError = AuthError
        self.orig = engine_mod.IMAPSession
        self.tmp = tempfile.mkdtemp(prefix="mailguard_backoff_")
        self.s = Storage(self.tmp)
        self.acc = self.s.add_account({"provider": "YahooJP", "username": "lili@yahoo.co.jp",
                                       "auth_code": "secret-pw", "enabled": True})
        self.attempts = []
        self.logs = []
        outer = self

        class FailingSession:
            def __init__(self, account, settings):
                outer.attempts.append(account)

            def __enter__(self):
                raise outer.AuthError("账号或授权码校验失败：[AUTHENTICATIONFAILED] Incorrect username or password.")

            def __exit__(self, *a):
                return False

        engine_mod.IMAPSession = FailingSession
        self.engine = self._make_engine()

    def _make_engine(self):
        return self.mod.Engine(
            self.s,
            lambda lvl, label, msg: self.logs.append((lvl, label, msg)),
            lambda *a: None, lambda *a: None, lambda *a: None,
        )

    def tearDown(self):
        self.mod.IMAPSession = self.orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_exponential_backoff_skip_and_reset(self):
        acc = self.acc
        # 第 1 次失败：冷却 10 分钟
        self.engine.scan_account(acc)
        self.assertEqual(len(self.attempts), 1)
        self.assertEqual(self.s.get_settings().get(f"auth_fails:{acc['id']}"), 1)
        until1 = self.engine._auth_cooldown[acc["id"]]
        self.assertTrue(590 <= until1 - time.time() <= 600)

        # 冷却期内自动同步不再尝试登录
        self.engine.scan_account(acc)
        self.engine.load_panels()
        self.assertEqual(len(self.attempts), 1)

        # 重启软件（新 Engine 实例）仍遵守磁盘上的冷却，避免反复登录
        self.engine = self._make_engine()
        self.engine.scan_account(acc)
        self.assertEqual(len(self.attempts), 1)

        # 冷却结束后再次失败：退避升级为 30 分钟
        self.engine._auth_cooldown[acc["id"]] = time.time() - 1
        self.engine.scan_account(acc)
        self.assertEqual(len(self.attempts), 2)
        self.assertEqual(self.s.get_settings().get(f"auth_fails:{acc['id']}"), 2)
        self.assertTrue(1790 <= self.engine._auth_cooldown[acc["id"]] - time.time() <= 1800)

        # 有了网络也仍在冷却：不再尝试
        self.engine.scan_account(acc)
        self.assertEqual(len(self.attempts), 2)

        # 点了【重连】：立即重试（冷却清零后重新从第 1 次计数）
        self.engine.rescan_account(acc["id"])
        self.assertEqual(len(self.attempts), 3)
        self.assertEqual(self.s.get_settings().get(f"auth_fails:{acc['id']}"), 1)

        # 用户改了密码：旧冷却自动作废，无需等退避
        until = self.s.get_settings().get(f"auth_until:{acc['id']}")
        self.assertGreater(until, time.time())
        self.s.update_account(acc["id"], {"auth_code": "new-secret-pw"})
        self.engine.scan_account(self.s.get_account(acc["id"]))
        self.assertEqual(len(self.attempts), 4, "改密码后应立刻允许重新登录")

    def test_log_mentions_server_message_and_backoff(self):
        self.engine.scan_account(self.acc)
        warns = [m for lvl, _, m in self.logs if lvl == "warn"]
        self.assertTrue(warns)
        self.assertIn("Incorrect username or password", warns[-1])
        self.assertIn("10 分钟", warns[-1])
        self.assertIn("重连", warns[-1])


class TestFolderSubscribe(unittest.TestCase):
    """新建文件夹后所有邮箱统一 SUBSCRIBE；订阅失败只警告不中断。"""

    class _FakeConn:
        def __init__(self, create_status="OK", sub_status="OK", sub_exc=None):
            self.create_status = create_status
            self.sub_status = sub_status
            self.sub_exc = sub_exc
            self.created = []
            self.subs = []

        def create(self, mbox):
            self.created.append(mbox)
            return self.create_status, [b"OK"]

        def subscribe(self, mbox):
            self.subs.append(mbox)
            if self.sub_exc is not None:
                raise self.sub_exc
            return self.sub_status, [b"OK"]

    def _session(self, provider: str, conn):
        from mail_guard.imap_client import IMAPSession
        sess = IMAPSession({"provider": provider}, {"max_retries": 0})
        sess.conn = conn
        warnings = []
        sess.logger = lambda level, msg: warnings.append((level, msg)) if level == "warn" else None
        return sess, warnings

    def test_all_providers_subscribe_after_create(self):
        for provider in ("QQ", "Gmail", "YahooJP"):
            with self.subTest(provider=provider):
                conn = self._FakeConn()
                sess, warnings = self._session(provider, conn)
                raw = sess.ensure_folder("验证码箱")
                self.assertTrue(conn.created, f"{provider} 未执行 CREATE")
                self.assertEqual(conn.subs, [sess._qfolder(raw)], f"{provider} 未执行 SUBSCRIBE")
                self.assertEqual(warnings, [])

    def test_subscribe_exception_only_warns(self):
        conn = self._FakeConn(sub_exc=RuntimeError("SUBSCRIBE connection reset"))
        sess, warnings = self._session("Gmail", conn)
        raw = sess.ensure_folder("灰箱")  # 不应抛出异常
        self.assertTrue(raw)
        self.assertEqual(len(warnings), 1)
        self.assertIn("订阅文件夹", warnings[0][1])

    def test_subscribe_rejected_only_warns_and_existing_folder_also_tolerates(self):
        conn = self._FakeConn(sub_status="NO")
        sess, warnings = self._session("YahooJP", conn)
        raw = sess.ensure_folder("验证码箱")
        self.assertTrue(raw)
        self.assertTrue(warnings)
        # 已存在的文件夹再次 ensure 也不因 SUBSCRIBE 失败而中断
        sess.ensure_folder("验证码箱")
        self.assertTrue(warnings)


class TestCustomFolders(unittest.TestCase):
    def test_batch_headers_parse_yahoo_flags_before_uid_format(self):
        """雅虎 IMAP 批量 FETCH 响应格式为 `(FLAGS (...) UID 10001 BODY[...]`，UID 不在括号首位。"""
        from mail_guard.imap_client import IMAPSession
        raw = build_raw_mail("lili200708@qq.com", "テスト01", "正文")

        class Conn:
            def uid(self, cmd, uid_set, query):
                assert cmd == "FETCH"
                return ("OK", [
                    (b"1 (FLAGS (\\Seen) UID 10001 BODY[HEADER.FIELDS (FROM SUBJECT DATE)] {" +
                        str(len(raw)).encode() + b"}", raw),
                    b")",
                    (b"2 (FLAGS (\\Seen \\Flagged) UID 10002 BODY[HEADER.FIELDS (FROM SUBJECT DATE)] {" +
                        str(len(raw)).encode() + b"}", raw),
                    b")",
                ])
        sess = IMAPSession({"provider": "YahooJP"}, {"max_retries": 0})
        sess.conn = Conn()
        mails = sess.fetch_headers_batch(["10001", "10002"])
        self.assertEqual([m.uid for m in mails], ["10001", "10002"])
        self.assertEqual(mails[0].sender, "lili200708@qq.com")
        self.assertEqual(mails[0].subject, "テスト01")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mailguard_cf_")
        self.s = Storage(self.tmp)
        self.acc = self.s.add_account({"provider": "YahooJP", "username": "u@yahoo.co.jp", "auth_code": "pw"})
        self.s.add_account({"provider": "Gmail", "username": "g@gmail.com", "auth_code": "pw"})
        self.extra = []
        self.engine = Engine(self.s, lambda *a: None, lambda *a: None, lambda *a: None, lambda d: None)
        self.engine.on_extra = lambda kind, payload: self.extra.append((kind, payload))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_sessions(self):
        import mail_guard.engine as eng_mod
        ysess = FakeSession(self.s.get_accounts()[0], {})
        ysess.folders.update({"朋友": encode_mutf7("朋友"), "Sent": "Sent", "Bulk Mail": "Bulk Mail"})
        ysess.data["朋友"] = [
            ("10001", build_raw_mail("lili200708@qq.com", "テスト01", "body1")),
            ("10002", build_raw_mail("other@example.com", "テスト02", "body2")),
        ]
        ysess.data["Sent"] = []
        ysess.data["Bulk Mail"] = []
        gsess = FakeSession(self.s.get_accounts()[1], {})
        gsess.folders.update({"朋友": encode_mutf7("朋友"), "工作": encode_mutf7("工作")})
        gsess.data["朋友"] = [("55", build_raw_mail("lili200708@qq.com", "Gmail侧的朋友邮件", "b3"))]
        gsess.data["工作"] = []
        orig = eng_mod.IMAPSession
        eng_mod.IMAPSession = lambda a, s: (ysess if a["provider"] == "YahooJP" else gsess)
        return eng_mod, orig, ysess, gsess

    def test_list_and_load_custom_folder_readonly_and_failure_keeps(self):
        eng_mod, orig, ysess, gsess = self._make_sessions()
        try:
            names = self.engine.list_custom_folders()
            self.assertIn("朋友", names)
            self.assertIn("工作", names)
            for excluded in ("INBOX", "验证码箱", "灰箱", "Bulk Mail", "Sent"):
                self.assertNotIn(excluded, names)
            # 订阅弹窗/系统文件夹排除规则不误伤「朋友」等自定义夹
            items = self.engine.load_custom_folder("朋友")
            self.assertEqual(len(items), 3)
            self.assertEqual({i.folder for i in items}, {"朋友"})
            self.assertTrue(all(i.panel == "folder" for i in items))
            self.assertEqual(ysess.moves, [], "只读查看自定义文件夹不得移动邮件")
            self.assertEqual(len(ysess.data["朋友"]), 2)
            # 模拟雅虎读取失败：保留雅虎在「朋友」的上次数据，Gmail 正常更新
            self.assertTrue(any(k == "folder_items" and len(v[1]) == 3
                                for k, v in self.extra if k == "folder_items"))
            eng_mod.IMAPSession = lambda a, s: (_ for _ in ()).throw(NetworkError("yahoo down")) \
                if a["provider"] == "YahooJP" else gsess
            items2 = self.engine.load_custom_folder("朋友")
            self.assertEqual(len(items2), 3, "雅虎失败时应保留其上次读取的邮件，而不是清零")
        finally:
            eng_mod.IMAPSession = orig

    def test_manual_action_from_custom_folder_moves_matching_in_that_folder(self):
        eng_mod, orig, ysess, gsess = self._make_sessions()
        try:
            # 明确选中 lili200708@qq.com 在「朋友」里的邮件
            target = next(m for m in self.engine.load_custom_folder("朋友")
                          if m.account_id == self.acc["id"] and m.sender == "lili200708@qq.com")
            self.engine._last_panels = {p: [] for p in config.PANELS}
            ok = self.engine.manual_action(target.to_dict(), config.CAT_BLACK, scope="sender")
            self.assertTrue(ok)
            # 「朋友」里 lili200708@qq.com 被移去垃圾箱，other@example.com 保留在「朋友」
            self.assertEqual(len(ysess.data["朋友"]), 1)
            remaining_sender = parse_message(ysess.data["朋友"][0][1], "x").sender
            self.assertEqual(remaining_sender, "other@example.com")
            junk_n = len(ysess.data.get("Junk", [])) + len(ysess.data.get("[Gmail]/Spam", []))
            self.assertGreaterEqual(junk_n, 1, "邮件应移入原生垃圾箱")
        finally:
            eng_mod.IMAPSession = orig

    def test_custom_folders_recorded_per_account_and_persisted(self):
        eng_mod, orig, ysess, gsess = self._make_sessions()
        ysess.folders["房产中介"] = encode_mutf7("房产中介")
        gsess.folders.pop("房产中介", None)
        gid = self.s.get_accounts()[1]["id"]
        try:
            self.engine.list_custom_folders()
            yf = self.engine.custom_folders_by_acc[self.acc["id"]]
            gf = self.engine.custom_folders_by_acc[gid]
            self.assertIn("房产中介", yf)
            self.assertIn("朋友", yf)
            self.assertNotIn("工作", yf, "雅虎的文件夹列表混入了谷歌专属的「工作」")
            self.assertIn("工作", gf)
            self.assertIn("朋友", gf)
            self.assertNotIn("房产中介", gf, "谷歌的文件夹列表混入了雅虎专属的「房产中介」")
            # 磁盘缓存可跨实例恢复
            eng2 = Engine(self.s, lambda *a: None, lambda *a: None, lambda *a: None, lambda d: None)
            self.assertEqual(eng2.custom_folders_by_acc[self.acc["id"]], sorted(yf))
            # 某次列表获取失败的账号保留其上次文件夹列表，不被清空
            eng_mod.IMAPSession = lambda a, s: (_ for _ in ()).throw(NetworkError("yahoo down")) \
                if a["provider"] == "YahooJP" else gsess
            self.engine.list_custom_folders()
            self.assertEqual(self.engine.custom_folders_by_acc[self.acc["id"]], sorted(yf))
            self.assertIn("folders_map", [k for k, _ in self.extra])
        finally:
            eng_mod.IMAPSession = orig


class TestReply(unittest.TestCase):
    def _raw_with_reply_headers(self) -> bytes:
        raw = build_raw_mail("friend@example.jp", "请确认行程", "下周三下午三点见，如何？", "utf-8")
        extra = (b"Reply-To: reply-desk@example.jp\r\n"
                 b"Message-ID: <orig-123@example.jp>\r\n"
                 b"References: <root-1@example.jp>\r\n"
                 b"Delivered-To: me@yahoo.co.jp\r\n")
        return raw.replace(b"Subject:", extra + b"Subject:", 1)

    def test_subject_recipients_and_quote(self):
        from mail_guard import reply as r
        self.assertEqual(r.reply_subject("你好"), "Re: 你好")
        self.assertEqual(r.reply_subject("Re: 你好"), "Re: 你好")
        self.assertEqual(r.reply_subject("  "), "Re: (无主题)")
        self.assertEqual(r.parse_recipients("a@x.com，b@y.com; a@x.com"), ["a@x.com", "b@y.com"])
        self.assertEqual(r.parse_recipients("not-an-address"), [])
        quote = r.format_quote({"orig_from": "张三 <z@x.com>", "orig_date": "2026-12-27 10:00",
                                "orig_subject": "你好"}, "第一行\n\n第二行")
        self.assertIn("发件人：张三 <z@x.com>", quote)
        self.assertIn("> 第一行", quote)
        self.assertIn("> 第二行", quote)

    def test_build_message_headers_and_recipient_error(self):
        from mail_guard import reply as r
        orig = {"message_id": "<orig-123@example.jp>", "references": "<root-1@example.jp>",
                "orig_subject": "请确认行程"}
        body = "没问题，下周三见。\n\n" + r.format_quote(orig, "下周三下午三点见")
        msg = r.build_reply_message(from_addr="me@qq.com", to_text="friend@example.jp",
                                    subject=r.reply_subject(orig["orig_subject"]), full_body=body, orig=orig)
        self.assertEqual(msg["From"], "me@qq.com")
        self.assertEqual(msg["To"], "friend@example.jp")
        self.assertEqual(str(msg["Subject"]), "Re: 请确认行程")
        self.assertEqual(msg["In-Reply-To"], "<orig-123@example.jp>")
        self.assertEqual(msg["References"], "<root-1@example.jp> <orig-123@example.jp>")
        payload = msg.get_payload(decode=True).decode("utf-8")
        self.assertIn("没问题，下周三见。", payload)
        self.assertIn("下周三下午三点见", payload)
        with self.assertRaises(r.ReplySendError):
            r.build_reply_message(from_addr="me@qq.com", to_text="bad", subject="s", full_body="b")

    def test_fetch_reply_context_uses_body_peek(self):
        from mail_guard import reply as r
        raw = self._raw_with_reply_headers()
        calls = []

        class Conn:
            def uid(self, cmd, uid, query):
                calls.append((cmd, uid, query))
                return "OK", [(b"1 (UID 5 BODY[] {%d}" % len(raw), raw), b")"]

        class Sess:
            conn = Conn()

            def _cmd(self, fn, *args):
                return fn(*args)

        ctx = r.fetch_reply_context(Sess(), "5")
        self.assertEqual(ctx["to"], "reply-desk@example.jp")
        self.assertEqual(ctx["subject"], "Re: 请确认行程")
        self.assertEqual(ctx["message_id"], "<orig-123@example.jp>")
        self.assertEqual(ctx["delivered_to"], "me@yahoo.co.jp")
        self.assertIn("下周三下午三点见", ctx["body"])
        self.assertIn("BODY.PEEK[]", calls[0][2], "读取回复原文必须使用 BODY.PEEK 避免改已读状态")

        class EmptySess:
            conn = Conn()

            def _cmd(self, fn, *args):
                return "OK", []

        with self.assertRaises(r.ReplySendError):
            r.fetch_reply_context(EmptySess(), "5")

    def test_from_address_yahoo_typo_and_login_candidates(self):
        from mail_guard import reply as r
        yacc = {"provider": "YahooJP", "username": "lili201126@ahoo.co.jp"}
        self.assertEqual(r.from_address_for(yacc, "lili201126"), "lili201126@yahoo.co.jp")
        self.assertEqual(r.from_address_for(yacc, "lili201126", "lili201126@ymail.ne.jp"),
                         "lili201126@ymail.ne.jp")
        qacc = {"provider": "QQ", "username": "123@qq.com"}
        self.assertEqual(r.from_address_for(qacc, "123"), "123@qq.com")
        ycands = r.smtp_login_candidates(yacc, "lili201126@yahoo.co.jp", "lili201126")
        self.assertEqual(ycands[0], "lili201126@yahoo.co.jp")
        self.assertFalse(ycands[0].endswith("@ahoo.co.jp"))

    def test_send_reply_email_retries_candidates_and_reports_auth_failure(self):
        import smtplib as _smtplib
        from mail_guard import reply as r
        msg = r.build_reply_message(from_addr="123@qq.com", to_text="f@example.com",
                                    subject="Re: hi", full_body="body", orig={})
        logins, sent, quits = [], [], []
        state = {"fail_all": False}
        prev_ssl, prev_smtp = r.smtplib.SMTP_SSL, r.smtplib.SMTP

        class FakeSMTP:
            def __init__(self, host, port, timeout=None, context=None):
                self.host, self.port = host, port

            def ehlo(self):
                pass

            def starttls(self, context=None):
                pass

            def login(self, user, pw):
                logins.append((self.host, user, pw))
                if state["fail_all"] or user.endswith("@ahoo.co.jp"):
                    raise _smtplib.SMTPAuthenticationError(535, b"bad")

            def send_message(self, m, from_addr=None):
                sent.append((m, from_addr))

            def quit(self):
                quits.append(True)

        try:
            r.smtplib.SMTP_SSL = FakeSMTP
            r.smtplib.SMTP = FakeSMTP
            # 第二个候选成功（Gmail username 即完整邮箱；测试 Yahoo 多候选）
            ymsg = r.build_reply_message(from_addr="lili201126@yahoo.co.jp", to_text="f@example.com",
                                         subject="Re: y", full_body="hi", orig={})
            r.send_reply_email({"provider": "YahooJP", "username": "lili201126@ahoo.co.jp",
                                "auth_code": "pw"}, {"network_timeout": 12}, ymsg,
                               "lili201126@yahoo.co.jp", "lili201126")
            self.assertTrue(sent, "候选登录成功后应调用 send_message")
            self.assertEqual(sent[-1][1], "lili201126@yahoo.co.jp", "信封发件人必须与 From 一致")
            self.assertTrue(quits, "发送完成后必须退出 SMTP 连接")

            sent.clear()
            state["fail_all"] = True
            # QQ 全部候选登录失败 → 中文报错
            with self.assertRaises(r.ReplySendError) as ctx:
                r.send_reply_email({"provider": "QQ", "username": "wrong@qq.com", "auth_code": "bad"},
                                   {"network_timeout": 12}, msg, "123@qq.com")
            self.assertIn("SMTP 登录被邮箱服务器拒绝", str(ctx.exception))
        finally:
            r.smtplib.SMTP_SSL, r.smtplib.SMTP = prev_ssl, prev_smtp

    def test_engine_reply_flow(self):
        from mail_guard import engine as eng_mod
        from mail_guard import reply as r
        tmp = tempfile.mkdtemp(prefix="mg_reply_test_")
        try:
            storage = Storage(tmp)
            acc = storage.add_account({"provider": "QQ", "username": "me@qq.com", "auth_code": "auth"})
            engine = Engine(storage, lambda *a: None, lambda *a: None, lambda *a: None, lambda d: None)
            raw = self._raw_with_reply_headers()
            orig_session = eng_mod.IMAPSession
            orig_send = r.send_reply_email
            captured = {}

            class FakeSess:
                def __init__(self, a, s):
                    self.account = dict(a)
                    self.account["_login_user_used"] = "me@qq.com"
                    self.conn = self

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def select(self, folder):
                    captured["folder"] = folder
                    return 1

                def _cmd(self, fn, *args):
                    return fn(*args)

                def uid(self, cmd, uid, query):
                    captured["uid"] = uid
                    return "OK", [(b"1 (UID 9 BODY[] {%d}" % len(raw), raw), b")"]

            def fake_send(account, settings, msg, from_addr, login_user):
                captured["msg"] = msg
                captured["from_addr"] = from_addr
                captured["login_user"] = login_user

            try:
                eng_mod.IMAPSession = FakeSess
                r.send_reply_email = fake_send
                ctx = engine.fetch_reply_context(acc["id"], "INBOX", "9")
                self.assertEqual(captured["folder"], "INBOX")
                self.assertEqual(captured["uid"], "9")
                self.assertEqual(ctx["to"], "reply-desk@example.jp")
                self.assertEqual(ctx["login_user"], "me@qq.com")
                from_addr = engine.send_reply(acc["id"], to_text=ctx["to"], subject=ctx["subject"],
                                              full_body="好的，周三见。", orig=ctx)
                self.assertEqual(from_addr, "me@qq.com")
                self.assertEqual(captured["from_addr"], "me@qq.com")
                self.assertEqual(str(captured["msg"]["In-Reply-To"]), "<orig-123@example.jp>")
            finally:
                eng_mod.IMAPSession = orig_session
                r.send_reply_email = orig_send
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestAndroidQrSync(unittest.TestCase):
    def test_fetch_android_release_prefers_fixed_asset_name(self):
        import json as _json
        import io as _io
        from mail_guard import ui as ui_mod

        payload = {
            "tag_name": "android-v1.2.0",
            "html_url": "https://github.com/shanhong2021/MailGuard-Android/releases/tag/android-v1.2.0",
            "assets": [
                {"name": "notes.txt", "browser_download_url": "https://example/notes.txt"},
                {"name": "other.apk", "browser_download_url": "https://example/other.apk"},
                {"name": "MailGuard-Android.apk",
                 "browser_download_url": "https://github.com/shanhong2021/MailGuard-Android/releases/download/android-v1.2.0/MailGuard-Android.apk"},
            ],
        }

        class FakeResp(_io.BytesIO):
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        orig_urlopen = __import__("urllib.request", fromlist=["urlopen"]).urlopen
        import urllib.request
        try:
            urllib.request.urlopen = lambda *a, **k: FakeResp(_json.dumps(payload).encode("utf-8"))
            tag, url = ui_mod.fetch_android_release()
            self.assertEqual(tag, "android-v1.2.0")
            self.assertTrue(url.endswith("/MailGuard-Android.apk"))
        finally:
            urllib.request.urlopen = orig_urlopen


class TestReplyAttachments(unittest.TestCase):
    def test_validate_and_build_mime_attachments(self):
        import tempfile
        from mail_guard import reply as r
        with tempfile.TemporaryDirectory() as td:
            txt_path = os.path.join(td, "行程确认.txt")
            with open(txt_path, "w", encoding="utf-8") as fh:
                fh.write("附件里的中文内容：周三下午三点。")
            bin_path = os.path.join(td, "photo.png")
            raw_png = b"\x89PNG\r\n\x1a\n" + bytes(range(256))
            with open(bin_path, "wb") as fh:
                fh.write(raw_png)

            # 去重且保持顺序
            validated = r.validate_attachments([txt_path, txt_path, bin_path])
            self.assertEqual(len(validated), 2)
            msg = r.build_reply_message(
                from_addr="lili201126@yahoo.co.jp", to_text="f@example.com", subject="Re: 附件",
                full_body="见附件。\n", orig={"message_id": "<m1@x>", "references": ""},
                attachments=[txt_path, bin_path],
            )
            self.assertTrue(msg.is_multipart(), "带附件时必须是 multipart/mixed")
            self.assertEqual(msg.get_content_type(), "multipart/mixed")
            parsed = email.message_from_bytes(msg.as_bytes(), policy=email.policy.default)
            parts = list(parsed.walk())
            texts = [p.get_content() for p in parts if p.get_content_type() == "text/plain"]
            self.assertTrue(any("见附件。" in t for t in texts), "正文 text/plain 部分丢失")
            atts = {p.get_filename(): p.get_payload(decode=True) for p in parts if p.get_filename()}
            self.assertEqual(set(atts.keys()), {"行程确认.txt", "photo.png"}, f"中文附件名解析异常：{atts.keys()}")
            self.assertIn("周三下午三点", atts["行程确认.txt"].decode("utf-8"))
            self.assertEqual(atts["photo.png"], raw_png)
            self.assertEqual(parsed["In-Reply-To"], "<m1@x>")

            with self.assertRaises(r.ReplySendError):
                r.validate_attachments([os.path.join(td, "missing.pdf")])
            with self.assertRaises(r.ReplySendError):
                r.validate_attachments([td])
            old_max = r.MAX_ATTACHMENT_BYTES
            try:
                r.MAX_ATTACHMENT_BYTES = 16
                with self.assertRaises(r.ReplySendError):
                    r.validate_attachments([bin_path])
            finally:
                r.MAX_ATTACHMENT_BYTES = old_max


if __name__ == "__main__":
    unittest.main(verbosity=2)
