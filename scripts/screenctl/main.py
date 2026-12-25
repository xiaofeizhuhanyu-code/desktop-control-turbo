#!/usr/bin/env python3
"""screenctl 直接入口：python3 screenctl/main.py <命令> ...

等价于从工作区根目录执行 python3 -m screenctl.cli ...
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from screenctl.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
