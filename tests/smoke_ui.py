# -*- coding: utf-8 -*-
"""GUI 启动与面板按钮冒烟测试（无真实账号，不联网）。"""
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mail_guard import config
from mail_guard.storage import Storage
from mail_guard.ui import App, PANEL_BUTTONS


def main():
    tmp = tempfile.mkdtemp(prefix="mg_ui_smoke_")
    try:
        storage = Storage(tmp)
        app = App(storage)
        app.withdraw()
        app.update()
        for panel, cats in PANEL_BUTTONS.items():
            app.switch_panel(panel)
            app.update()
            visible = {c for c, b in app.action_buttons.items() if b.winfo_manager()}
            assert visible == set(cats), f"{panel}: {visible} != {set(cats)}"
            assert bool(app.btn_clear.winfo_manager()) == (panel in (config.PANEL_CODE, config.PANEL_GREY))
        app.append_log("error", "[QQ-账号1]", "网络异常测试")
        assert "网络异常测试" in app.log_text.get("1.0", "end")
        app.on_close()
        print("UI_SMOKE_OK")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
