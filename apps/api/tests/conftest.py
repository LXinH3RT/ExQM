"""pytest 全局配置。

两件事：
1. 把临时目录重定向到仓库内的 `.pytest-tmp/`。本机系统 TEMP 目录不可写，
   `tempfile.mkdtemp()` 会静默回退到 CWD，导致测试垃圾堆在项目根目录。
2. 每个测试会话结束清理该目录，避免残留。

这也是为什么此前项目根目录出现过几十个 `exqm-*` / `tiku-test-*` 目录。

**关于「别碰真实库」**：这里刻意不放断言。各 test 模块在 import app.* 之前
就把 `TIKU_DB_PATH` 指到了自己的临时库（`config.py` 在模块级读环境变量，
改晚了不生效）。在 conftest 里加一道「DB_PATH 是否为真实库」的检查看似稳妥，
实际是**假防护**：它只拦得住「没自己设路径」的模块，而真正出过事的是
`python probe.py` 那种直接运行的临时探针——根本不经过 pytest。
探针侧的正解见 `.tmp-probe/*/probe_env.py`。
"""
from __future__ import annotations

import atexit
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
_TMP_ROOT = ROOT / ".pytest-tmp"
_TMP_ROOT.mkdir(parents=True, exist_ok=True)

# 关键：tempfile 在本进程内所有 mkdtemp/mkstemp 都落到这里
tempfile.tempdir = str(_TMP_ROOT)

sys.path.insert(0, str(ROOT / "apps" / "api"))


def _cleanup() -> None:
    shutil.rmtree(_TMP_ROOT, ignore_errors=True)


atexit.register(_cleanup)
