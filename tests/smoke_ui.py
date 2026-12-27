# -*- coding: utf-8 -*-
"""GUI 启动与面板按钮冒烟测试（无真实账号，不联网）。"""
import os
import shutil
import sys
import tempfile
import tkinter as tk

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mail_guard import config
from mail_guard.engine import MailItem
from mail_guard.storage import Storage
from mail_guard.ui import AccountDialog, App, PANEL_BUTTONS, ReplyDialog, ScopeDialog, Worker


def fake_item(panel: str, account_id: str = "a1", provider: str = "QQ", uid: str = "1") -> MailItem:
    return MailItem(key=f"k-{account_id}-{uid}", account_id=account_id, account_label="测试账号", provider=provider,
                    shade=0, panel=panel, folder="INBOX", uid=uid, sender="a@example.com",
                    sender_name="", subject="测试邮件", date_str="2026-12-26 10:00", snippet="")


def main():
    tmp = tempfile.mkdtemp(prefix="mg_ui_smoke_")
    try:
        storage = Storage(tmp)
        app = App(storage)
        app.withdraw()
        app.update()
        # 主窗口必须留出任务栏边距，且关键按钮在窗口可视范围内
        assert app.winfo_rooty() + app.winfo_height() <= app.winfo_screenheight() - 30, "主窗口超出屏幕底部"
        assert "完整正文" in app.preview.master.cget("text"), "预览标题未标明完整正文"
        probe = fake_item(config.PANEL_WHITE, uid="probe")
        app.on_row_selected(probe)
        assert "正在加载完整正文" in app.preview.get("1.0", "end")
        app._apply_preview_body(probe.key, "正文第一行\n正文第二行")
        rendered = app.preview.get("1.0", "end")
        assert "正在加载完整正文" not in rendered, "加载提示未被完整正文替换"
        assert "\n──────────────────────────────────────────────\n正文第一行\n正文第二行\n" in rendered
        for panel, cats in PANEL_BUTTONS.items():
            app.switch_panel(panel)
            app.update()
            assert app.mail_list.empty_hint and "\n" in app.mail_list.empty_hint, f"{panel}: 空列表缺少说明提示"
            visible = {c for c, b in app.action_buttons.items() if b.winfo_manager()}
            assert visible == set(cats), f"{panel}: {visible} != {set(cats)}"
            # 删除按钮在所有面板保持可见；勾选后（含垃圾箱、含后台同步中）都可用
            assert bool(app.btn_clear.winfo_manager()), f"{panel}: 删除按钮不可见"
            assert app.btn_clear.winfo_rootx() + app.btn_clear.winfo_width() < app.winfo_rootx() + app.winfo_width()
            assert app.btn_clear.winfo_rooty() + app.btn_clear.winfo_height() < app.winfo_rooty() + app.winfo_height()
            app.current_items[panel] = [fake_item(panel, uid="1"), fake_item(panel, uid="2")]
            app._render_table()
            app.var_select_all.set(True)
            app.on_select_all()
            assert app.btn_clear._enabled, f"{panel}: 全选后删除按钮未启用"
            # 后台同步期间也不应把已勾选的删除按钮变灰（任务在 Worker 队列中串行执行）
            app.on_busy(True)
            assert app.btn_clear._enabled, f"{panel}: 同步中删除按钮被误禁用"
            # 选中邮件后分类按钮立即亮起，同步中也不变灰；实时刷新不冲掉选中状态
            app.mail_list.selected = 0
            app._refresh_buttons()
            assert all(b._enabled for b in app.action_buttons.values()), f"{panel}: 选中后分类按钮仍灰色"
            app._apply_panels({p: app.current_items[p] for p in config.PANELS})
            assert app.mail_list.selected == 0, f"{panel}: 实时刷新冲掉了选中状态"
            assert all(b._enabled for b in app.action_buttons.values()), f"{panel}: 刷新后分类按钮变灰"
            # 移动后 UID 变化但内容相同，也要保住选中与按钮状态
            app.current_items[panel] = [fake_item(panel, uid="99")] + app.current_items[panel][1:]
            app._apply_panels({p: app.current_items[p] for p in config.PANELS})
            assert app.mail_list.selected == 0, f"{panel}: UID 变化后丢失选中"
            assert all(b._enabled for b in app.action_buttons.values()), f"{panel}: UID 变化后分类按钮变灰"
            app.on_busy(False)
        app.append_log("error", "[QQ-账号1]", "网络异常测试")
        assert "网络异常测试" in app.log_text.get("1.0", "end")

        # 虚拟列表：600 封邮件只绘制可见的十几行，避免整表重绘把主线程卡死
        app.deiconify()
        app.geometry("1000x640+0+0")
        app.update()
        app.current_items[config.PANEL_GREY] = [
            fake_item(config.PANEL_GREY, uid=str(i)) for i in range(1, 601)
        ]
        app.switch_panel(config.PANEL_GREY)
        app.update()
        assert len(app.mail_list.items) == 600
        drawn_rows = len(app.mail_list.find_all())
        assert drawn_rows < 200, f"列表未虚拟化：一次绘制了 {drawn_rows} 个图元"
        # 面板推送合并：连续多次 on_panels 只触发一次延后刷新
        app.on_panels({p: app.current_items[p] for p in config.PANELS})
        assert app._panels_job is not None, "面板推送未合并"
        app._apply_pending_panels()
        assert len(app.mail_list.items) == 600

        # Shift+点击范围勾选 / Ctrl+A 全选（上一封点击为锚点，再 Shift 点击连续勾选或取消）
        app.current_items[config.PANEL_GREY] = [
            fake_item(config.PANEL_GREY, uid=str(i)) for i in range(1, 6)
        ]
        app.switch_panel(config.PANEL_GREY)
        app.update()
        ml = app.mail_list
        ml.apply_click(0, True)
        assert ml.checked == {0} and ml._anchor == 0, "单击复选框未记住锚点"
        # 只勾选复选框（没点中整行）时，上方「加入白/黑/码」按钮也必须亮起可点
        assert ml.selected == -1, "此断言假设只点了复选框"
        assert all(b._enabled for b in app.action_buttons.values()), "只勾选邮件时加入按钮仍灰色"
        ml.apply_click(4, True, shift=True)
        assert ml.checked == {0, 1, 2, 3, 4}, f"Shift 点击未连续勾选：{ml.checked}"
        assert app.var_select_all.get() and app.btn_clear._enabled, "全选后全选框/删除按钮未联动"
        assert [it.uid for it in app._manual_targets()] == ["1", "2", "3", "4", "5"], "批量加入未取勾选的邮件"
        ml.apply_click(2, True, shift=True)
        assert ml.checked == {3, 4}, f"已勾选行 Shift 点击应整段取消：{ml.checked}"
        assert not app.var_select_all.get(), "部分勾选时全选框未取消"
        assert all(b._enabled for b in app.action_buttons.values()), "部分勾选时加入按钮不应变灰"
        # 点击行本身选中后，Shift 点击其它行也能连续勾选（无需点复选框列）
        ml.apply_click(1, False)
        assert ml.selected == 1 and ml._anchor == 1
        ml.apply_click(0, False, shift=True)
        assert ml.checked == {0, 1, 3, 4} and ml.selected == 0, (ml.checked, ml.selected)
        # 全选框取消 → 清空；Ctrl+A → 全选当前面板
        app.var_select_all.set(False)
        app.on_select_all()
        assert ml.checked == set()
        assert app._on_select_all_key() == "break"
        assert len(ml.checked) == 5 and app.btn_clear._enabled, "Ctrl+A 未全选"
        # 焦点在输入框时 Ctrl+A 不拦截，保留文本框自身的全选
        ent = tk.Entry(app)
        ent.pack()
        app.update()
        # 无交互桌面会话里 Tk 焦点可能不在应用窗口上，这里固定焦点归属再验证不劫持 Ctrl+A
        app.focus_get = lambda: ent
        try:
            assert app._on_select_all_key() is None, "输入框内的 Ctrl+A 被劫持"
        finally:
            del app.focus_get
        ent.destroy()
        app.withdraw()

        # 账号管理弹窗：删除按钮必须在可视区域内且能真正删除账号
        storage.add_account({"provider": "QQ", "alias": "QQ-账号1", "username": "a@qq.com",
                             "auth_code": "1234567890abcdef", "enabled": True})
        dlg = AccountDialog(app, storage)
        dlg.update()
        ops = dlg.winfo_children()[2]
        labels = []
        for b in ops.winfo_children():
            for item in b.find_withtag("all"):
                try:
                    labels.append(b.itemcget(item, "text"))
                except Exception:
                    pass
        assert "删除账号" in labels, f"删除账号按钮缺失: {labels}"
        assert ops.winfo_y() + ops.winfo_height() <= dlg.winfo_height(), "操作按钮被裁切"
        dlg.tree.selection_set(dlg.tree.get_children()[0])
        import tkinter.messagebox as mb
        orig = mb.askyesno
        mb.askyesno = lambda *a, **k: True
        try:
            dlg.delete_account()
        finally:
            mb.askyesno = orig
        assert len(storage.get_accounts()) == 0, "账号未被删除"
        dlg.destroy()

        # 顶部账号栏：同一种邮箱合并为一个下拉框，不逐个堆叠
        qq1 = storage.add_account({"provider": "QQ", "alias": "QQ-甲", "username": "q1@qq.com",
                                   "auth_code": "1234567890abcdef", "enabled": True})
        storage.add_account({"provider": "QQ", "alias": "QQ-乙", "username": "q2@qq.com",
                             "auth_code": "1234567890abcdef", "enabled": True})
        gmail_acc = storage.add_account({"provider": "Gmail", "alias": "Gmail-乙",
                                         "username": "g@gmail.com", "auth_code": "1234567890abcdef",
                                         "enabled": True})
        app.refresh_account_bar()
        assert set(app.provider_combos) == {"QQ", "Gmail"}, f"下拉框分组错误: {set(app.provider_combos)}"
        qq_values = app.provider_combos["QQ"]["combo"]["values"]
        assert len(qq_values) == 3 and "QQ-甲" in qq_values[1] and "QQ-乙" in qq_values[2], qq_values
        app.current_items[config.PANEL_WHITE] = [
            fake_item(config.PANEL_WHITE, qq1["id"], "QQ"),
            fake_item(config.PANEL_WHITE, gmail_acc["id"], "Gmail"),
        ]
        app.switch_panel(config.PANEL_WHITE)
        # 选择 Gmail 下拉框中的具体账号
        gmail_combo = app.provider_combos["Gmail"]
        target = next(t for t, k in gmail_combo["choices"] if k == gmail_acc["id"])
        gmail_combo["var"].set(target)
        app._on_provider_selected("Gmail")
        assert app.account_filter == gmail_acc["id"], "下拉框选择账号未切换筛选"
        assert [i.account_id for i in app._visible_items()] == [gmail_acc["id"]]
        # 账号独立显示：选中某个账号后，侧栏各面板数量、面板徽标与列表都只统计该账号自己的邮件
        cnt_text = app.panel_count.cget("text")
        assert "1 封" in cnt_text and "仅" in cnt_text, f"筛选账号后数量未独立显示：{cnt_text}"
        assert app.nav_buttons[config.PANEL_WHITE]._text.endswith("1"), "侧栏白箱数量混入了其它账号"
        app._clear_account_filter()
        assert app.account_filter is None and len(app.mail_list.items) == 2, "点击数量提示未恢复全部账号"
        assert app.panel_count.cget("text") == "2 封", app.panel_count.cget("text")
        assert app.nav_buttons[config.PANEL_WHITE]._text.endswith("2"), "全部账号时白箱数量应为 2"
        # 选择「全部 QQ」按服务商筛选
        qq_combo = app.provider_combos["QQ"]
        all_qq = next(t for t, k in qq_combo["choices"] if k == "provider:QQ")
        qq_combo["var"].set(all_qq)
        app._on_provider_selected("QQ")
        assert app.account_filter == "provider:QQ", "下拉框按服务商筛选失败"
        assert [i.provider for i in app._visible_items()] == ["QQ"]
        # 高清自绘卡片：图像已生成，胶囊/重连区域命中判定与点选回调正确
        import types as _types
        from mail_guard.card_style import BTN_X, PILL_X
        qq_info = app.provider_combos["QQ"]
        assert qq_info["photo"] is not None, "卡片高清图未生成"
        assert app._card_hit_part(_types.SimpleNamespace(x=PILL_X + 10)) == "pill"
        assert app._card_hit_part(_types.SimpleNamespace(x=BTN_X + 5)) == "btn"
        assert app._card_hit_part(_types.SimpleNamespace(x=2)) is None
        app._on_card_motion("QQ", _types.SimpleNamespace(x=PILL_X + 10))
        assert qq_info["hover"] == "pill" and qq_info["render_key"][3] == "pill"
        app._on_card_leave("QQ")
        assert qq_info["hover"] is None
        app._choose_provider_label("Gmail", next(t for t, k in app.provider_combos["Gmail"]["choices"]
                                                 if k == gmail_acc["id"]))
        assert app.account_filter == gmail_acc["id"], "自绘卡片下拉回调未生效"
        app.account_filter = "provider:QQ"
        app._render_table()
        assert app.nav_buttons[config.PANEL_WHITE]._text.endswith("1"), "按 QQ 筛选后白箱数量混入了 Gmail"
        # 点「全部账号」恢复
        app.set_account_filter(None)
        assert app.account_filter is None and len(app._visible_items()) == 2
        # 自定义文件夹视图：选中文件夹后主列表显示该文件夹邮件，支持加入名单与删除，切回面板自动恢复
        orig_submit = app.worker.submit
        try:
            app.worker.submit = lambda _task: None
            app.account_filter = None
            # 分账号文件夹映射：QQ 有「朋友」和共有的「工作」，Gmail 只有「工作」和「账单」
            app._on_extra_event("folders_map", {
                qq1["id"]: ["朋友", "工作"], gmail_acc["id"]: ["工作", "账单"],
            })
            all_vals = list(app.folder_combo["values"])
            assert "朋友" in all_vals and "账单" in all_vals, f"全部账号时未汇总全部自定义文件夹：{all_vals}"

            # 选中 QQ 账号：下拉列表只显示 QQ 的自定义文件夹，不出现 Gmail 的「账单」
            app.set_account_filter(qq1["id"])
            q_vals = list(app.folder_combo["values"])
            assert "朋友" in q_vals and "工作" in q_vals and "账单" not in q_vals, f"QQ 文件夹下拉未独立：{q_vals}"

            # 选中 Gmail 账号：下拉列表只显示 Gmail 的文件夹，不出现 QQ 的「朋友」
            app.set_account_filter(gmail_acc["id"])
            g_vals = list(app.folder_combo["values"])
            assert "工作" in g_vals and "账单" in g_vals and "朋友" not in g_vals, f"Gmail 文件夹下拉未独立：{g_vals}"

            # 在 Gmail 范围下选「工作」，列表只显示 Gmail 的邮件
            app.open_custom_folder("工作")
            work_items = [fake_item("folder", qq1["id"], "QQ", uid="w1"),
                          fake_item("folder", gmail_acc["id"], "Gmail", uid="w2")]
            app._on_extra_event("folder_items", ("工作", work_items))
            assert app.custom_folder == "工作" and len(app._visible_items()) == 1
            assert app._visible_items()[0].account_id == gmail_acc["id"]

            # 切到 QQ 账号（QQ 也有「工作」）：保持「工作」打开并立即只显示 QQ 的邮件
            app.set_account_filter(qq1["id"])
            assert app.custom_folder == "工作" and app.folder_var.get() == "工作"
            assert [i.account_id for i in app._visible_items()] == [qq1["id"]]

            # 在 QQ 的「朋友」视图下通过 Gmail 卡片切到 Gmail（没有「朋友」）：自动退回当前面板并只给 Gmail 文件夹
            app.open_custom_folder("朋友")
            app._on_extra_event("folder_items", ("朋友", [fake_item("folder", qq1["id"], "QQ", uid="f1")]))
            assert app.custom_folder == "朋友"
            g_label = next(t for t, k in app.provider_combos["Gmail"]["choices"] if k == gmail_acc["id"])
            app._choose_provider_label("Gmail", g_label)
            assert app.account_filter == gmail_acc["id"]
            assert app.custom_folder is None, "切到无该文件夹的邮箱后仍停留在旧文件夹"
            assert app.folder_var.get() == "选择自定义文件夹…"
            assert list(app.folder_combo["values"]) == ["选择自定义文件夹…", "工作", "账单"]

            # 回到全部账号，验证四面板推送不会打断自定义文件夹视图
            app.set_account_filter(None)
            assert app.account_filter is None
            app.open_custom_folder("朋友")
            app._on_extra_event("folder_items", ("朋友", [
                fake_item("folder", qq1["id"], "QQ", uid="f1"),
                fake_item("folder", gmail_acc["id"], "Gmail", uid="f2")]))
            assert app.custom_folder == "朋友" and len(app._visible_items()) == 2
            app._apply_panels({p: list(app.current_items.get(p, [])) for p in config.PANELS})
            assert app.custom_folder == "朋友"
            app.switch_panel(config.PANEL_WHITE)
            assert app.custom_folder is None and app.folder_var.get() == "选择自定义文件夹…"
            assert len(app._visible_items()) == 2
        finally:
            app.worker.submit = orig_submit
        assert "HotmailJP" in config.PROVIDERS, "Hotmail 日本预设缺失"
        # 加入名单范围弹窗：整域按品牌根域名给出，可选“整个域名 / 仅此地址”
        sd = ScopeDialog(app, "ae-item-radar45@newarrival.aliexpress.com", config.CAT_BLACK)
        assert sd.domain == "aliexpress.com", f"整域根域名错误：{sd.domain}"
        sd._choose("domain")
        assert sd.result == "domain"
        sd2 = ScopeDialog(app, "promo@gmail.com", config.CAT_WHITE)
        assert sd2.domain == "gmail.com"
        sd2._choose("sender")
        assert sd2.result == "sender"
        sd3 = ScopeDialog(app, "a@example.com", config.CAT_GREY)
        sd3._choose(None)
        assert sd3.result is None
        # 批量勾选多个不同发件人：弹窗按列表展示，公共邮箱域名单独识别（整域时降级为单地址）
        sd4 = ScopeDialog(app, ["a@brand-a.com", "b@sub.brand-b.com", "c@gmail.com"], config.CAT_BLACK)
        assert sd4.multi and len(sd4.senders) == 3
        assert sd4.free_domains == ["gmail.com"], sd4.free_domains
        assert sd4.domain == "" and sd4.sender == "a@brand-a.com"
        sd4._choose("domain")
        assert sd4.result == "domain"

        # 回复邮件：选中行时按钮亮起，无选中变灰；ReplyDialog 支持 Reply-To 覆盖、引用更新与发送回调
        app.switch_panel(config.PANEL_WHITE)
        app.current_items[config.PANEL_WHITE] = [fake_item(config.PANEL_WHITE, uid="r1")]
        app._render_table()
        app.mail_list.selected = -1
        app._refresh_buttons()
        assert not app.btn_reply._enabled, "未选中邮件时回复按钮不应可用"
        app.mail_list.selected = 0
        app._refresh_buttons()
        assert app.btn_reply._enabled, "选中邮件后回复按钮仍灰色"
        assert app.btn_reply.winfo_rootx() + app.btn_reply.winfo_width() < app.btn_clear.winfo_rootx(), \
            "回复按钮与右侧删除按钮重叠或超出工具栏"

        orig_fetch_ctx = app.engine.fetch_reply_context
        orig_send_reply = app.engine.send_reply
        try:
            app.engine.fetch_reply_context = lambda aid, folder, uid: {
                "to": "replyto@example.com", "subject": "Re: 测试邮件",
                "message_id": "<m-1@x>", "references": "", "orig_from": "a <a@example.com>",
                "orig_date": "2026-12-26 10:00", "orig_subject": "测试邮件", "body": "原邮件正文",
                "delivered_to": "", "to_header": "", "login_user": "",
            }
            sent_calls = []

            def fake_send(aid, **kw):
                sent_calls.append((aid, kw))
                return "me@qq.com"

            app.engine.send_reply = fake_send
            ritem = app.current_items[config.PANEL_WHITE][0]
            app.deiconify()
            app.update()
            dlg = ReplyDialog(app, app.engine, ritem, cached_body=None)
            dlg.deiconify()
            app.update()
            # 等待后台加载回调执行
            import time as _time
            deadline = _time.time() + 3
            while dlg.context is None and _time.time() < deadline:
                _time.sleep(0.02)
                app.update()
            app.update()
            assert dlg.context is not None, "ReplyDialog 未拉取到回复上下文"
            assert dlg.to_var.get() == "replyto@example.com", "Reply-To 未优先作为收件人"
            assert dlg.subject_var.get() == "Re: 测试邮件"
            assert "原邮件正文" in dlg.body_text.get("quote_start", "end"), "引用正文未插入引用区"
            # 模拟用户输入回复正文后发送（不弹模态框阻塞，直接替换 messagebox）
            import tkinter.messagebox as _mb
            orig_info, orig_err = _mb.showinfo, _mb.showerror
            infos, errs = [], []
            _mb.showinfo = lambda *a, **k: infos.append(a)
            _mb.showerror = lambda *a, **k: errs.append(a)
            try:
                # 底部按钮栏和附件栏必须完整落在窗口可视范围内（不被正文 Text 挤出窗口）
                app.update()
                dlg_top = dlg.winfo_rooty()
                dlg_h = dlg.winfo_height()
                for w in (dlg.btn_send, dlg.btn_add_att):
                    rel_bottom = w.winfo_rooty() + w.winfo_height() - dlg_top
                    assert rel_bottom <= dlg_h - 4, f"{w._text} 被挤出窗口底部（rel_bottom={rel_bottom}, h={dlg_h}）"
                assert dlg_top + dlg_h <= dlg.winfo_screenheight() - 20, "回复窗口超出屏幕底部任务栏区域"
                # 附件选择、列表显示、去重、大小限制与移除
                from mail_guard import ui as _ui_mod
                att1 = os.path.join(tmp, "附件甲.txt")
                att2 = os.path.join(tmp, "photo.jpg")
                open(att1, "w", encoding="utf-8").write("hello 附件")
                open(att2, "wb").write(b"\xff\xd8\xff" + b"x" * 2048)
                orig_ask = _ui_mod.filedialog.askopenfilenames
                try:
                    _ui_mod.filedialog.askopenfilenames = lambda **k: (att1, att2, att1)
                    dlg.add_attachments()
                finally:
                    _ui_mod.filedialog.askopenfilenames = orig_ask
                assert dlg.attachments == [att1, att2], f"附件去重失败：{dlg.attachments}"
                assert dlg.att_listbox.winfo_manager(), "添加附件后附件列表未显示"
                app.update()
                # 加了附件后发送按钮仍必须在窗口内
                assert dlg.btn_send.winfo_rooty() + dlg.btn_send.winfo_height() - dlg_top <= dlg.winfo_height() - 4
                dlg.att_listbox.selection_set(0)
                dlg.remove_selected_attachments()
                assert dlg.attachments == [att2], f"移除所选附件失败：{dlg.attachments}"
                dlg.attachments = [att1, att2]
                dlg._refresh_attachment_ui()

                dlg.body_text.insert("1.0", "这是我的回复！\n")
                dlg.send_reply()
                deadline = _time.time() + 3
                while not infos and not errs and _time.time() < deadline:
                    _time.sleep(0.03)
                    app.update()
                app.update()
                assert len(sent_calls) == 1 and not errs, f"回复未成功调用 engine.send_reply：{errs}"
                assert "这是我的回复！" in sent_calls[0][1]["full_body"]
                assert "原邮件正文" in sent_calls[0][1]["full_body"]
                assert sent_calls[0][1].get("attachments") == [att1, att2], "附件列表未传给 engine.send_reply"
                assert not dlg.winfo_exists(), "发送成功后对话框应自动关闭"
            finally:
                _mb.showinfo, _mb.showerror = orig_info, orig_err
        finally:
            app.engine.fetch_reply_context = orig_fetch_ctx
            app.engine.send_reply = orig_send_reply
        # 安卓下载二维码弹窗：底部按钮栏不被二维码挤出窗口，发新版自动同步链接后二维码即时刷新
        app.deiconify()
        app.update()
        from mail_guard.ui import AndroidDownloadDialog
        qdlg = AndroidDownloadDialog(app, app.storage)
        qdlg.geometry("+10+10")
        app.update()
        found_close = []
        def _walk(w):
            for c in w.winfo_children():
                if getattr(c, "_text", "") == "关闭":
                    found_close.append(c)
                _walk(c)
        _walk(qdlg)
        assert found_close, "二维码弹窗缺少关闭按钮"
        assert found_close[0].winfo_rooty() + found_close[0].winfo_height() <= qdlg.winfo_rooty() + qdlg.winfo_height() - 2
        qdlg.destroy()
        app.withdraw()
        app.update()
        app.on_close()

        # 后台任务优先级：人工加入/删除必须排在自动同步前，且定时刷新不堆积
        w = Worker(app.engine, lambda *a: None)
        w.submit(("refresh",))
        w.submit(("refresh",))
        w.submit(("manual", {}, config.CAT_WHITE))
        w.submit(("delete", []))
        assert w.has_urgent(), "人工操作未标记为紧急任务"
        order = [w._queue.get_nowait()[2][0] for _ in range(3)]
        assert order == ["manual", "delete", "refresh"], f"任务优先级错误：{order}"
        assert w._queue.empty(), "重复定时刷新未去重"
        print("UI_SMOKE_OK")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
