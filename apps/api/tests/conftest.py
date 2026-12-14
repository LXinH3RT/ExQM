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

tempfile.tempdir = str(_TMP_ROOT)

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
