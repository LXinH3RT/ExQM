"""pytest 全局配置。

两件事：
1. 把临时目录重定向到仓库内的 `.pytest-tmp/`。本机系统 TEMP 目录不可写，
   `tempfile.mkdtemp()` 会静默回退到 CWD，导致测试垃圾堆在项目根目录。
2. 每个测试会话结束清理该目录，避免残留。

这也是为什么此前项目根目录出现过几十个 `exqm-*` / `tiku-test-*` 目录。

**关于「别碰真实库」**：这里刻意不放「运行中检查 DB_PATH」的断言，而是
在 pytest 加载任何 test 模块之前先把 `TIKU_DB_PATH` / `TIKU_DATA_DIR`
指向 `.pytest-tmp/` 下的会话级临时路径。`config.py` 在模块级读环境变量，
只要有任何测试模块先 import 了 `app.*`，全局 `engine` 就绑定到当时的
`DB_PATH`；后面别的模块再改环境变量已经晚了。此前真实库被覆盖的根因
正是新测试模块 import app 前没设路径，导致后续 `test_quarantine` 的
`init_db()` 跑在真实库上。这里给出默认值后，单个模块忘了设也只会落到
临时库；记得自己设路径的模块仍可在 import app 前覆盖它。
"""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
_TMP_ROOT = ROOT / ".pytest-tmp"
_TMP_ROOT.mkdir(parents=True, exist_ok=True)

tempfile.tempdir = str(_TMP_ROOT)
os.environ.setdefault("TIKU_DB_PATH", str(_TMP_ROOT / "conftest-default.db"))
os.environ.setdefault("TIKU_DATA_DIR", str(_TMP_ROOT / "conftest-data"))
os.environ.setdefault("TIKU_LIBRARY_DIR", str(_TMP_ROOT / "conftest-library"))

sys.path.insert(0, str(ROOT / "apps" / "api"))


def _cleanup() -> None:
    shutil.rmtree(_TMP_ROOT, ignore_errors=True)


atexit.register(_cleanup)


def build_migrated_db(engine):
    """在一个已存在的 engine 上建库并跑**完整迁移**。

    ## 为什么测试不该用裸 `Base.metadata.create_all`

    部分不变式**只存在于迁移里**，不在声明式模型里。最典型的是
    `uq_source_slot`（`db.py` 的 `_mig_0002`）——它是「题号在同一文档内
    唯一」的唯一保证来源，模型侧刻意不重复声明。

    用 `create_all` 建库的测试里这条索引根本不存在，于是「题号撞车」这类
    用例**测不出真东西**，覆盖是假象。

    ## 用法

        from conftest import build_migrated_db
        engine = create_engine(f"sqlite:///{tmp_path/'db.sqlite3'}")
        build_migrated_db(engine)

    传自己的 engine 而不是用全局的 `init_db()`：测试要能并发、要互不影响。
    实现上直接调迁移函数而不调 `migrate()`——后者绑死了模块级 `engine`，
    为测试改它的签名会把生产路径也牵连进来。
    """
    from app import models  # noqa: F401
    from app.db import (
        _current_version, _set_version, _tables, Base, MIGRATIONS,
        SCHEMA_VERSION,
    )

    Base.metadata.create_all(engine)

    with engine.begin() as conn:
        if "schema_meta" not in _tables(conn):
            conn.exec_driver_sql(
                "CREATE TABLE IF NOT EXISTS schema_meta ("
                "key TEXT PRIMARY KEY, value TEXT)")
        current = _current_version(conn)
        for version, _label, fn in MIGRATIONS:
            if version <= current:
                continue
            fn(conn)
            _set_version(conn, version)

    return SCHEMA_VERSION
