# -*- coding: utf-8 -*-
"""GUI 启动与面板按钮冒烟测试（无真实账号，不联网）。"""
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mail_guard import config
from mail_guard.storage import Storage
from mail_guard.ui import AccountDialog, App, PANEL_BUTTONS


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
            assert bool(app.btn_clear.winfo_manager()) == (panel in (config.PANEL_CODE, config.PANEL_GREY))
            if app.btn_clear.winfo_manager():
                assert app.btn_clear.winfo_rootx() + app.btn_clear.winfo_width() < app.winfo_rootx() + app.winfo_width()
                assert app.btn_clear.winfo_rooty() + app.btn_clear.winfo_height() < app.winfo_rooty() + app.winfo_height()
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
        app.on_close()
        print("UI_SMOKE_OK")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
