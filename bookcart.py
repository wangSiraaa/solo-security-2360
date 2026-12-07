#!/usr/bin/env python3
"""图书车业务入口的根目录便捷启动器：等价于 ``python3 -m synth_ime.cart``。"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from synth_ime.cart import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
