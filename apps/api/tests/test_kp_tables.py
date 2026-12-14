"""知识点四表：建表、回填、去重、跨册共享。

## 为什么从 JSON 数组升级

知识点原先只是 `units` / `questions` 里的字符串数组。三件事因此做不出来：

- **别名**：「椭圆的标准方程」与「椭圆方程」是同一考点，只能靠
  `match_approximate` 去修饰词比较。修饰词表既不能收 `相似`/`全等`
  这类会误并的词，又永远漏掉新写法。有了 `kp_alias`，一次人工确认永久生效。
- **共享**：同一考点在两册里各存一份字符串，改一处另一处不知道。
- **统计**：「这个知识点出过多少题」只能扫全表反序列化 JSON。

## 迁移只建表回填，不改读写

报告要求四步：建表回填 → 按纲 JOIN → 双写 → 读数切换。这是第一步：
`units.knowledge_points` 与 `questions.knowledge_points` 原样保留，
既有代码路径不受影响，回退只需忽略新表。

## `INSERT OR IGNORE` 吞掉了 NOT NULL 失败（实测）

第一版回填时 `question_kp.source` 声明了 `default='import'`，但
`exec_driver_sql` 走原生 SQL，**模型默认值不生效**。插入因 NOT NULL
失败又被 `OR IGNORE` 静默吞掉：建表成功、`question_kp` 回填 **0 行**、
没有任何报错。

症状看起来像「回填逻辑没跑到」，实际是约束失败被掩埋。下面的
`test_backfill_actually_inserts` 就是守这个形态。
"""
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(ROOT / "apps" / "api" / "tests"))

from conftest import build_migrated_db  # noqa: E402

from app.models import Book, KPDef, Question, Unit  # noqa: E402


@pytest.fixture()
def seeded(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite3'}",
                           connect_args={"check_same_thread": False})
    build_migrated_db(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    session = factory()
    tb = Book(title="八上", subject="数学", grade=8, semester="上册",
              role="textbook", publisher="人教版", edition_year=2024)
    session.add(tb)
    session.flush()
    u1 = Unit(book_id=tb.id, seq=13, name="第十三章",
              knowledge_points=["整式的化简求值", "同底数幂的乘法"])
    u2 = Unit(book_id=tb.id, seq=14, name="第十四章",
              knowledge_points=["积的乘方"])
    session.add_all([u1, u2])
    session.flush()
    session.add(Question(
        stem="题一", q_type="解答题", difficulty=3,
        knowledge_points=["整式的化简求值"], scope_status="ok",
        scope_computed="ok", status="present", subject="数学", grade=8,
        semester="上册", content_hash="h1", unit_id=u1.id))
    session.commit()
    ids = {"unit13": u1.id, "unit14": u2.id, "book": tb.id}
    session.close()

    with engine.begin() as conn:
        from app.db import _backfill_kp_rows

        _backfill_kp_rows(conn, "units", "unit_kp", "unit_id")
        _backfill_kp_rows(conn, "questions", "question_kp", "question_id")

    yield engine, ids


def test_tables_exist(seeded):
    """四张表都要建出来。"""
    engine, _ids = seeded
    with engine.connect() as conn:
        names = {r[0] for r in conn.exec_driver_sql(
            "SELECT name FROM sqlite_master WHERE type='table'").all()}
    for table in ("kp_def", "kp_alias", "unit_kp", "question_kp"):
        assert table in names, f"缺少表 {table}"


def test_backfill_actually_inserts(seeded):
    r"""回填必须真的插入行，不能因 `OR IGNORE` 静默失败。

    这是实测踩过的形态：`question_kp.source` 有 `default`，但原生 SQL
    不走模型默认值，插入因 NOT NULL 失败、被 `OR IGNORE` 吞掉，
    于是回填 0 行且无报错。
    """
    engine, ids = seeded
    with engine.connect() as conn:
        kp = conn.exec_driver_sql(
            "SELECT COUNT(*) FROM kp_def").fetchone()[0]
        uk = conn.exec_driver_sql(
            "SELECT COUNT(*) FROM unit_kp").fetchone()[0]
        qk = conn.exec_driver_sql(
            "SELECT COUNT(*) FROM question_kp").fetchone()[0]
        units_with_kp = conn.exec_driver_sql(
            "SELECT COUNT(*) FROM units WHERE knowledge_points "
            "IS NOT NULL AND knowledge_points != ''").fetchone()[0]
        questions_with_kp = conn.exec_driver_sql(
            "SELECT COUNT(*) FROM questions WHERE knowledge_points "
            "IS NOT NULL AND knowledge_points != ''").fetchone()[0]

    assert kp == 3, f"应建 3 个知识点行，实际 {kp}"
    assert uk > 0, f"unit_kp 回填为 0——OR IGNORE 吞掉了失败（应 ≥ {units_with_kp} 行）"
    assert qk > 0, f"question_kp 回填为 0——OR IGNORE 吞掉了失败（应 ≥ {questions_with_kp} 行）"


def test_backfill_keeps_link_count(seeded):
    """每条 (来源行, 知识点) 都要有一条关联。"""
    engine, ids = seeded
    with engine.connect() as conn:
        r = conn.exec_driver_sql(
            "SELECT COUNT(*) FROM unit_kp WHERE unit_id = ?",
            (ids["unit13"],)).fetchone()[0]
    assert r == 2, f"unit13 有 2 个知识点，关联 {r} 条"


def test_same_name_shares_one_row(seeded):
    """同名知识点只建一行——这正是升级要的「共享」。"""
    engine, _ids = seeded
    with engine.connect() as conn:
        dupes = conn.exec_driver_sql(
            "SELECT name, COUNT(*) c FROM kp_def GROUP BY name HAVING c > 1"
        ).all()
    assert not dupes, f"同名知识点被重复建行：{dupes}"


def test_cross_textbook_shared(seeded):
    """同一知识点出现在两册时共用一个 `kp_id`。

    这是 JSON 数组做不到的：两册各存一份字符串，改动不知道对方存在。
    """
    engine, _ids = seeded
    with engine.connect() as conn:
        conn.exec_driver_sql(
            "INSERT INTO books(title, subject, grade, semester, role, "
            "publisher, edition_year, created_at) VALUES ('八下','数学',8,"
            "'下册','textbook','人教版',2026, '2026-01-01')")
        book2 = conn.exec_driver_sql(
            "SELECT id FROM books WHERE title='八下'").fetchone()[0]
        conn.exec_driver_sql(
            "INSERT INTO units(book_id, seq, name, knowledge_points) "
            "VALUES (?, 1, '第一章', ?)",
            (book2, '["整式的化简求值"]'))
        unit2 = conn.exec_driver_sql("SELECT last_insert_rowid()").fetchone()[0]

        from app.db import _backfill_kp_rows

        _backfill_kp_rows(conn, "units", "unit_kp", "unit_id")
        conn.commit()

        rows = conn.exec_driver_sql(
            "SELECT kp_id FROM unit_kp WHERE unit_id = ?", (unit2,)).all()
        kp_id = rows[0][0]
        total_for_kp = conn.exec_driver_sql(
            "SELECT COUNT(*) FROM unit_kp WHERE kp_id = ?", (kp_id,)).fetchone()[0]

    assert total_for_kp == 2, f"两册各有一章含它，应共 2 条关联，实际 {total_for_kp}"


def test_alias_table_rejects_duplicate():
    """同一个写法只能指向一个考点（别名全局唯一）。

    否则同一句「椭圆方程」可以同时是「椭圆的标准方程」与「椭圆的定义」，
    自动对纲就会在两者间随机挑。
    """
    engine = create_engine("sqlite://")
    build_migrated_db(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "INSERT INTO kp_def(name) VALUES ('椭圆的标准方程')")
        conn.exec_driver_sql("INSERT INTO kp_def(name) VALUES ('椭圆的定义')")

    with pytest.raises(Exception):
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO kp_alias(kp_id, alias) VALUES (1, '椭圆方程')")
            conn.exec_driver_sql(
                "INSERT INTO kp_alias(kp_id, alias) VALUES (2, '椭圆方程')")


def test_old_json_columns_untouched(seeded):
    """第一步迁移不改读写：旧 JSON 列必须原样保留。

    这样即使后续步骤出问题，回退只需忽略新表，不涉及数据还原。
    """
    engine, ids = seeded
    with engine.connect() as conn:
        packed = conn.exec_driver_sql(
            "SELECT knowledge_points FROM units WHERE id = ?",
            (ids["unit13"],)).fetchone()[0]
    import json

    names = json.loads(packed)
    assert "整式的化简求值" in names, f"旧 JSON 列被改动了：{names}"


def test_migration_is_recorded():
    """v15 必须登记。"""
    from app.db import MIGRATIONS

    versions = [v for v, _lb, _fn in MIGRATIONS]
    assert 15 in versions, versions
