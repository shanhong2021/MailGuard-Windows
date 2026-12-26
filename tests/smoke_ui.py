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
from mail_guard.ui import AccountDialog, App, PANEL_BUTTONS, ScopeDialog, Worker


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
        ml.apply_click(4, True, shift=True)
        assert ml.checked == {0, 1, 2, 3, 4}, f"Shift 点击未连续勾选：{ml.checked}"
        assert app.var_select_all.get() and app.btn_clear._enabled, "全选后全选框/删除按钮未联动"
        ml.apply_click(2, True, shift=True)
        assert ml.checked == {3, 4}, f"已勾选行 Shift 点击应整段取消：{ml.checked}"
        assert not app.var_select_all.get(), "部分勾选时全选框未取消"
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
        ent.focus_set()
        app.update()
        assert app._on_select_all_key() is None, "输入框内的 Ctrl+A 被劫持"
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
        # 选择「全部 QQ」按服务商筛选
        qq_combo = app.provider_combos["QQ"]
        all_qq = next(t for t, k in qq_combo["choices"] if k == "provider:QQ")
        qq_combo["var"].set(all_qq)
        app._on_provider_selected("QQ")
        assert app.account_filter == "provider:QQ", "下拉框按服务商筛选失败"
        assert [i.provider for i in app._visible_items()] == ["QQ"]
        # 点「全部账号」恢复
        app.set_account_filter(None)
        assert app.account_filter is None and len(app._visible_items()) == 2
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
