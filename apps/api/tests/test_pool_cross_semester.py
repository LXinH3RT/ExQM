"""组卷池的学期放宽：同一题跨学期出现时两个学期都能抽到。

## 缺陷

`uq_question_content` 是 `(subject, grade, content_hash)`，**不含 semester**，
而哈希输入也不含它。于是同一道题在七上与七下出现会被并成**一条记录**——
另一个学期就永久抽不到。

这不是理论风险：同一道题在不同学期的卷子里出现是常态（经典题型反复考）。

## 为什么改查询而不改唯一约束

提高唯一约束的维度需要重建表（SQLite 不能 ALTER 约束），而既有数据里已经
有「本该两条、实际一条」的记录——迁移要做拆分，而拆分需要判断「哪条属于
哪个学期」，依据只有来源行。风险远大于收益。

改查询只动一行：题目自身学期匹配**或** 它在该学期留下过来源行。来源行
天然记录了真实出现位置，比冗余字段更可信。
"""
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(ROOT / "apps" / "api" / "tests"))

from conftest import build_migrated_db  # noqa: E402

from app.models import (  # noqa: E402
    Book, ImportBatch, Question, QuestionSource, Unit,
)
from app.services.paper_builder import _candidates  # noqa: E402


@pytest.fixture()
def env(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite3'}",
                           connect_args={"check_same_thread": False})
    build_migrated_db(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    session = factory()
    textbook = Book(title="七上数学", subject="数学", grade=7,
                    semester="上册", role="textbook", publisher="人教版",
                    edition_year=2024)
    session.add(textbook)
    session.flush()
    unit = Unit(book_id=textbook.id, seq=1, name="单元",
                knowledge_points=["有理数"])
    session.add(unit)
    session.flush()

    paper_upper = Book(title="七上期中", subject="数学", grade=7,
                       semester="上册", role="paper_set", publisher="人教版",
                       edition_year=2024)
    paper_lower = Book(title="七下期中", subject="数学", grade=7,
                       semester="下册", role="paper_set", publisher="人教版",
                       edition_year=2024)
    session.add_all([paper_upper, paper_lower])
    session.flush()

    batch_upper = ImportBatch(book_id=paper_upper.id, doc_kind="paper",
                              source_file="上.pdf")
    batch_lower = ImportBatch(book_id=paper_lower.id, doc_kind="paper",
                              source_file="下.pdf")
    session.add_all([batch_upper, batch_lower])
    session.flush()

    upper_only = Question(stem="只在上册出现", q_type="单选题",
                          difficulty=3, knowledge_points=["有理数"],
                          scope_status="ok", status="confirmed",
                          answer_status="present", subject="数学", grade=7,
                          semester="上册", content_hash="upper",
                          unit_id=unit.id, options=["A", "B"])
    cross = Question(stem="两学期都出现", q_type="单选题", difficulty=3,
                     knowledge_points=["有理数"], scope_status="ok",
                     status="confirmed", answer_status="present",
                     subject="数学", grade=7, semester="下册",
                     content_hash="cross", unit_id=unit.id,
                     options=["A", "B"])
    session.add_all([upper_only, cross])
    session.flush()

    session.add_all([
        QuestionSource(question_id=upper_only.id, batch_id=batch_upper.id,
                       question_no="1", seq_in_batch=1),
        QuestionSource(question_id=cross.id, batch_id=batch_upper.id,
                       question_no="2", seq_in_batch=2),
        QuestionSource(question_id=cross.id, batch_id=batch_lower.id,
                       question_no="2", seq_in_batch=2),
    ])
    session.commit()
    ids = {"textbook": textbook.id, "unit": unit.id,
           "upper_only": upper_only.id, "cross": cross.id}
    session.close()

    yield factory, ids


def stems(pool) -> set[str]:
    return {q.stem for items in pool.values() for q in items}


def test_question_with_source_in_that_semester_is_available(env):
    r"""上册组卷时，那道「记录属于下册、但在上册卷子里出现过」的题要能抽到。

    这是缺陷的直接复现：`cross` 的 `semester` 字段是下册（后导入覆盖），
    但它在上册卷子里有来源行。原实现按字段严格匹配，于是上册组卷永远
    抽不到它。
    """
    factory, ids = env
    session = factory()
    textbook = session.get(Book, ids["textbook"])

    pool = _candidates(session, textbook, [ids["unit"]],
                       include_extension=False)
    got = stems(pool)

    assert "两学期都出现" in got, f"上册抽不到跨学期题：{got}"
    assert "只在上册出现" in got
    session.close()


def test_question_without_source_in_that_semester_is_excluded(env):
    r"""下册组卷时，只在上册出现过的题不该混进来。

    放宽不能变成「全放」——那样学期的意义就没了，可能抽到学生还没学到的题。
    """
    factory, ids = env
    session = factory()
    textbook = session.get(Book, ids["textbook"])
    textbook.semester = "下册"
    session.flush()

    pool = _candidates(session, textbook, [ids["unit"]],
                       include_extension=False)
    got = stems(pool)

    assert "两学期都出现" in got, f"下册抽不到：{got}"
    assert "只在上册出现" not in got, f"上册独有的题混进了下册：{got}"
    session.close()


def test_other_grade_never_mixes(env):
    """放宽只针对同学科同年级，别跨年级串题。"""
    factory, ids = env
    session = factory()
    textbook = session.get(Book, ids["textbook"])
    textbook.grade = 8
    session.flush()

    pool = _candidates(session, textbook, [ids["unit"]],
                       include_extension=False)
    assert stems(pool) == set(), f"跨年级串题了：{stems(pool)}"
    session.close()
