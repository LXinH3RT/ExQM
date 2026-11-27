"""pytest 全局配置。

两件事：
1. 把临时目录重定向到仓库内的 `.pytest-tmp/`。本机系统 TEMP 目录不可写，
   `tempfile.mkdtemp()` 会静默回退到 CWD，导致测试垃圾堆在项目根目录。
2. 每个测试会话结束清理该目录，避免残留。

这也是为什么此前项目根目录出现过几十个 `exqm-*` / `tiku-test-*` 目录。
"""
from __future__ import annotations

import atexit
import shutil
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
_TMP_ROOT = ROOT / ".pytest-tmp"
_TMP_ROOT.mkdir(parents=True, exist_ok=True)

# 关键：tempfile 在本进程内所有 mkdtemp/mkstemp 都落到这里
tempfile.tempdir = str(_TMP_ROOT)


def _cleanup() -> None:
    shutil.rmtree(_TMP_ROOT, ignore_errors=True)


atexit.register(_cleanup)
