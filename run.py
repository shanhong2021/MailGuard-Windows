# -*- coding: utf-8 -*-
"""打包入口（单文件 exe）。"""
import sys

from mail_guard.main import main

if __name__ == "__main__":
    sys.exit(main())
