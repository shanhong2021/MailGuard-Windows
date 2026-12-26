# -*- coding: utf-8 -*-
"""邮件四分类管家入口（Tkinter，无需 Qt 运行库）。"""
from __future__ import annotations

import os
import sys
import traceback
from datetime import datetime

from .config import APP_NAME, data_dir
from .storage import Storage
from .ui import App


def _trace(msg: str) -> None:
    try:
        with open(os.path.join(data_dir(), "startup.log"), "a", encoding="utf-8") as f:
            f.write(f"{datetime.now().isoformat(timespec='seconds')} {msg}\n")
    except OSError:
        pass


def main() -> int:
    _trace(f"START pid={os.getpid()}")
    try:
        storage = Storage()
        app = App(storage)
        _trace("WINDOW_SHOWN")
        app.mainloop()
        _trace("EXIT")
        return 0
    except Exception:
        text = traceback.format_exc()
        try:
            with open(os.path.join(data_dir(), "error.log"), "a", encoding="utf-8") as f:
                f.write(text + "\n")
        except OSError:
            pass
        sys.stderr.write(text)
        try:
            import tkinter.messagebox as mb
            mb.showerror(f"{APP_NAME} 启动异常", f"发生错误，详情已写入 error.log：\n{text[-600:]}")
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
