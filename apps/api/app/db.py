"""数据库连接、初始化与轻量迁移框架。

迁移策略：无 Alembic。一张 schema_meta 表记录版本号，一组按序执行的 SQL 步骤。
每步幂等（IF NOT EXISTS / 先查 PRAGMA 再 ALTER），因此重复启动无副作用。

为什么需要它：库一旦开始积累真实题目，就必须能安全升级表结构。
现在埋十几行，比事后补建便宜一个数量级。
"""
from __future__ import annotations

import logging

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import DB_PATH, ensure_dirs

log = logging.getLogger(__name__)

ensure_dirs()
engine = create_engine(
    f"sqlite:///{DB_PATH}",
    connect_args={"check_same_thread": False, "timeout": 30},
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@event.listens_for(engine, "connect")
def _sqlite_pragmas(dbapi_conn, _record):
    """WAL 提升并发读，busy_timeout 避免写冲突直接报错，外键约束让 ondelete 真正生效。"""
    cur = dbapi_conn.cursor()
    try:
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.execute("PRAGMA foreign_keys=ON")
    finally:
        cur.close()


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ---------------------------------------------------------------- 迁移步骤
# 每步是 (版本号, 说明, 执行函数)。执行函数接收 connection，必须幂等。

def _columns(conn, table: str) -> set[str]:
    rows = conn.exec_driver_sql(f"PRAGMA table_info({table})").all()
    return {r[1] for r in rows}


def _add_column(conn, table: str, name: str, ddl: str) -> bool:
    """缺列才加。返回是否真的加过。"""
    if table not in _tables(conn):
        return False
    if name in _columns(conn, table):
        return False
    conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    log.info("migrate: %s.%s added", table, name)
    return True


def _tables(conn) -> set[str]:
    rows = conn.exec_driver_sql(
        "SELECT name FROM sqlite_master WHERE type='table'").all()
    return {r[0] for r in rows}


def _indexes(conn) -> set[str]:
    rows = conn.exec_driver_sql(
        "SELECT name FROM sqlite_master WHERE type='index'").all()
    return {r[0] for r in rows}


def _mig_0001_baseline(conn) -> None:
    """基线版本。旧库（tiku 原版五表）在此处补齐缺失列，供后续迁移接手。"""
    # 原版 questions 表缺这些列；新库由 create_all 建全，此处不会触发
    for name, ddl in (
        ("answer_status", "TEXT NOT NULL DEFAULT 'missing'"),
        ("answer_image", "TEXT"),
        ("stem_html", "TEXT"),
        ("content", "JSON"),
        ("content_format", "TEXT NOT NULL DEFAULT 'text'"),
        ("source_project", "TEXT"),
        ("source_question_id", "TEXT"),
        ("question_no", "TEXT"),
        ("updated_at", "DATETIME"),
    ):
        _add_column(conn, "questions", name, ddl)
    _add_column(conn, "books", "source_file", "TEXT NOT NULL DEFAULT ''")
    _add_column(conn, "books", "doc_date", "TEXT")


def _mig_0002_source_partial_unique(conn) -> None:
    """题号在同一文档内唯一。部分索引：question_no IS NULL 的行不参与。

    这是题号唯一性的唯一保证来源，不在模型声明式里重复声明——
    create_all() 对已存在的表不会补加约束，两套并存只会造成命名混乱。
    """
    if "question_sources" not in _tables(conn):
        return
    if "uq_source_slot" in _indexes(conn):
        return
    conn.exec_driver_sql(
        "CREATE UNIQUE INDEX uq_source_slot "
        "ON question_sources (batch_id, question_no) "
        "WHERE question_no IS NOT NULL AND unbound = 0")
    log.info("migrate: uq_source_slot created")


def _mig_0003_legacy_answer_backfill(conn) -> None:
    """旧库回填：空答案题的 answer_status 置 missing，避免无答案题静默进组卷池。"""
    if "questions" not in _tables(conn):
        return
    cols = _columns(conn, "questions")
    if "answer_status" not in cols:
        return
    conn.exec_driver_sql(
        "UPDATE questions SET answer_status='missing' "
        "WHERE (answer IS NULL OR trim(answer)='') AND answer_status='present'")


MIGRATIONS: list[tuple[int, str, callable]] = [
    (1, "baseline: 补列兜底（旧库升级用）", _mig_0001_baseline),
    (2, "question_sources 题号部分唯一索引", _mig_0002_source_partial_unique),
    (3, "旧库空答案回填 missing", _mig_0003_legacy_answer_backfill),
]

SCHEMA_VERSION = MIGRATIONS[-1][0]


def _current_version(conn) -> int:
    if "schema_meta" not in _tables(conn):
        return 0
    row = conn.exec_driver_sql(
        "SELECT value FROM schema_meta WHERE key='version'").first()
    if not row or row[0] is None:
        return 0
    try:
        return int(row[0])
    except (TypeError, ValueError):
        return 0


def _set_version(conn, version: int) -> None:
    conn.exec_driver_sql(
        "INSERT INTO schema_meta(key, value) VALUES('version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(version),))


def migrate() -> None:
    """按序执行未应用的迁移。幂等，可重复运行。"""
    with engine.begin() as conn:
        base_exists = "schema_meta" in _tables(conn)
        if not base_exists:
            conn.exec_driver_sql(
                "CREATE TABLE IF NOT EXISTS schema_meta ("
                "key TEXT PRIMARY KEY, value TEXT)")
        current = _current_version(conn)
        for version, label, fn in MIGRATIONS:
            if version <= current:
                continue
            fn(conn)
            _set_version(conn, version)
            log.info("migrate: v%d applied — %s", version, label)


def init_db() -> None:
    from . import models  # noqa: F401  确保模型注册

    Base.metadata.create_all(engine)
    migrate()


def info() -> dict:
    """调试用：当前库版本与表清单。"""
    with engine.connect() as conn:
        return {
            "version": _current_version(conn),
            "expected": SCHEMA_VERSION,
            "tables": sorted(_tables(conn)),
        }
