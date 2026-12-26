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
from mail_guard.ui import AccountDialog, App, PANEL_BUTTONS


def fake_item(panel: str, account_id: str = "a1", provider: str = "QQ") -> MailItem:
    return MailItem(key=f"k-{account_id}", account_id=account_id, account_label="测试账号", provider=provider,
                    shade=0, panel=panel, folder="INBOX", uid="1", sender="a@example.com",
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
        for panel, cats in PANEL_BUTTONS.items():
            app.switch_panel(panel)
            app.update()
            visible = {c for c, b in app.action_buttons.items() if b.winfo_manager()}
            assert visible == set(cats), f"{panel}: {visible} != {set(cats)}"
            # 删除按钮在所有面板保持可见；勾选后（含垃圾箱、含后台同步中）都可用
            assert bool(app.btn_clear.winfo_manager()), f"{panel}: 删除按钮不可见"
            assert app.btn_clear.winfo_rootx() + app.btn_clear.winfo_width() < app.winfo_rootx() + app.winfo_width()
            assert app.btn_clear.winfo_rooty() + app.btn_clear.winfo_height() < app.winfo_rooty() + app.winfo_height()
            app.current_items[panel] = [fake_item(panel), fake_item(panel)]
            app._render_table()
            app.var_select_all.set(True)
            app.on_select_all()
            assert app.btn_clear._enabled, f"{panel}: 全选后删除按钮未启用"
            # 后台同步期间也不应把已勾选的删除按钮变灰（任务在 Worker 队列中串行执行）
            app.on_busy(True)
            assert app.btn_clear._enabled, f"{panel}: 同步中删除按钮被误禁用"
            app.on_busy(False)
        app.append_log("error", "[QQ-账号1]", "网络异常测试")
        assert "网络异常测试" in app.log_text.get("1.0", "end")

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

        # 顶部账号标签：点击标签内文字/标签也应立即切换该账号筛选
        storage.add_account({"provider": "QQ", "alias": "QQ-甲", "username": "q1@qq.com",
                             "auth_code": "1234567890abcdef", "enabled": True})
        gmail_acc = storage.add_account({"provider": "Gmail", "alias": "Gmail-乙",
                                         "username": "g@gmail.com", "auth_code": "1234567890abcdef",
                                         "enabled": True})
        app.refresh_account_bar()
        app.current_items[config.PANEL_WHITE] = [
            fake_item(config.PANEL_WHITE, "q1", "QQ"),
            fake_item(config.PANEL_WHITE, gmail_acc["id"], "Gmail"),
        ]
        app.switch_panel(config.PANEL_WHITE)
        target_lbl = None
        for chip in app.chip_frame.winfo_children():
            for sub in chip.winfo_children():
                if isinstance(sub, tk.Label) and "Gmail-乙" in sub.cget("text"):
                    target_lbl = sub
        assert target_lbl is not None, "Gmail 账号标签缺失"
        target_lbl.event_generate("<Button-1>")
        assert app.account_filter == gmail_acc["id"], "点击账号标签文字未切换筛选"
        assert [i.account_id for i in app._visible_items()] == [gmail_acc["id"]]
        assert "HotmailJP" in config.PROVIDERS, "Hotmail 日本预设缺失"
        app.on_close()
        print("UI_SMOKE_OK")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
