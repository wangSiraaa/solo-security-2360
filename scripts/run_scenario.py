#!/usr/bin/env python3
"""运行图书车修词委托端到端演练（题目情节的可执行证据）。

用法::

    python3 scripts/run_scenario.py [证据目录]

默认证据目录为 /workspace/cart-work；每一幕的独立账本在其下的
act*/ 子目录，汇总报告为 report.md / report.txt / report.json。
退出码 0 表示全部断言通过。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from synth_ime.scenario import run_all  # noqa: E402

if __name__ == "__main__":
    root = sys.argv[1] if len(sys.argv) > 1 else "/workspace/cart-work"
    report = run_all(root=root, echo=True)
    raise SystemExit(0 if report["ok"] else 1)
