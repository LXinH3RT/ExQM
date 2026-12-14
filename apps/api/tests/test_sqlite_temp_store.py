"""SQLite 的 `temp_store=MEMORY` 是必需的，不是优化。

## 事故经过

`sync_question_kp`（知识点双写）接进导入流程后，**91 条无关测试**报：

    OperationalError: (sqlite3.OperationalError) unable to open database file

报错指向数据库文件，排查时很容易往库路径、权限、WAL 上绕。实际根因是：

1. 本机 `%TEMP%` 目录**不可写**（`PermissionError`）；
2. SQLite 在 **savepoint 内做外键检查**时可能创建语句级日志临时文件；
3. 创建失败后 SQLite 报的就是「unable to open database file」；
4. 触发条件隐蔽：只有「savepoint 里新建父表行 + 子表行」才会走到那条
   路径（`kp_def` 新建 + `question_kp` 插入），所以 m2 的单表操作全过。

`PRAGMA temp_store=MEMORY` 让临时结构放内存，不再依赖外部目录。

## 为什么不用环境变量绕

试过 `SQLITE_TMPDIR`，无效——SQLite 用它做的是别的事。`conftest.py`
把 Python 的 `tempfile.tempdir` 指到 `.pytest-tmp/` 也无效：**SQLite 不
经过 Python 的 tempfile**。

MEMORY 是唯一不受外部目录影响的选择，且 SQLite 的临时结构本来也不该
落盘——它们是语句级的，进程退出无意义。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))


def test_temp_store_is_memory():
    """连接建立后 `temp_store` 必须是 2（MEMORY）。"""
    from sqlalchemy import text

    from app.db import engine

    with engine.connect() as conn:
        value = conn.execute(text("PRAGMA temp_store")).scalar()
    assert value == 2, f"temp_store={value}，应为 2 (MEMORY)"


def test_pragma_listed_in_connect_handler():
    """pragma 要写在 connect 事件里，否则只对某条连接生效。"""
    src = (ROOT / "apps" / "api" / "app" / "db.py").read_text(encoding="utf-8")

    handler_start = src.find("def _sqlite_pragmas")
    assert handler_start != -1, "找不到 connect 处理器"

    handler_end = src.find("\nclass ", handler_start)
    handler = src[handler_start:handler_end]

    assert "PRAGMA temp_store=MEMORY" in handler, \
        "temp_store 不在 connect 处理器里——只对某条连接生效"


def test_savepoint_with_kp_tables_survives():
    r"""savepoint 内「新建 kp_def + 插 question_kp + 插 question_sources」必须成功。

    这是事故的直接复现。没有 temp_store=MEMORY 时，在本机环境下这条会报
    「unable to open database file」（误导性报错）。
    """
    import tempfile

    import pytest
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from conftest import build_migrated_db

    tmp = Path(tempfile.mkdtemp(prefix="tiku-sp-", dir=ROOT / ".pytest-tmp"))
    engine = create_engine(
        f"sqlite:///{tmp / 'sp.db'}",
        connect_args={"check_same_thread": False})
    build_migrated_db(engine)

    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        try:
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA temp_store=MEMORY")
        finally:
            cur.close()

    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    from app.models import (
        Book, ImportBatch, KPDef, Question, QuestionKP, QuestionSource,
    )

    session = factory()
    try:
        book = Book(title="卷", subject="数学", grade=8, semester="上册",
                    role="paper", publisher="人教版", edition_year=2025)
        session.add(book)
        session.flush()
        batch = ImportBatch(book_id=book.id, doc_kind="paper",
                            source_file="x.pdf")
        session.add(batch)
        session.flush()

        with session.begin_nested():
            q = Question(stem="题", q_type="填空题", difficulty=2,
                         subject="数学", grade=8, semester="上册",
                         content_hash="sp1", knowledge_points=["全等三角形"])
            session.add(q)
            session.flush()
            kp = KPDef(name="全等三角形")
            session.add(kp)
            session.flush()
            session.add(QuestionKP(question_id=q.id, kp_id=kp.id,
                                   source="import"))
            session.flush()
            session.add(QuestionSource(
                question_id=q.id, batch_id=batch.id, question_no="1",
                seq_in_batch=1, answer="", answer_status="missing"))
            session.flush()
        session.commit()
    finally:
        session.close()
        engine.dispose()

    assert True
