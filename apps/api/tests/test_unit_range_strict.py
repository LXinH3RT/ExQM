"""单元范围必须只认 `unit_id`。

## 缺陷（报告 3.4 Step 2）

候选条件是 `q.unit_id in units or 知识点 ⊆ 所选单元的并集`。取并集意味着
把「知识点恰好都落在所勾章节里」也当成入选条件：

    只勾第 13 章 → 一道 unit_id=16（学生还没学）的题照样进池

现有测试 `test_unit_ids_allows_non_contiguous_selection` 只覆盖「单章对齐」
的情形，测不出这个漏口——它构造的题 `unit_id` 与知识点是一致的。

## 为什么改成单一判据

「题挂在第 16 章」是它的事实归属；「知识点标签落在 13 章」是标注结果。
两者冲突时，前者更可信——它是拆解时按原卷章节落的，后者可能标错。

代价是跨章题不再自动入选。那种题的正解是人工 `scope_override` 显式放行，
而不是靠标签蒙进去。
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

from app.models import Book, Question, Unit  # noqa: E402
from app.services.paper_builder import _candidates  # noqa: E402


@pytest.fixture()
def env(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite3'}",
                           connect_args={"check_same_thread": False})
    build_migrated_db(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    session = factory()
    tb = Book(title="九上", subject="数学", grade=9, semester="上册",
              role="textbook", publisher="人教版", edition_year=2024)
    session.add(tb)
    session.flush()

    unit13 = Unit(book_id=tb.id, seq=13, name="第十三章",
                  knowledge_points=["旋转的性质"])
    unit16 = Unit(book_id=tb.id, seq=16, name="第十六章",
                  knowledge_points=["圆的性质"])
    session.add_all([unit13, unit16])
    session.flush()

    normal = Question(stem="第十三章的题", q_type="单选题", difficulty=3,
                      knowledge_points=["旋转的性质"], scope_status="ok",
                      scope_computed="ok", status="confirmed",
                      answer_status="present", subject="数学", grade=9,
                      semester="上册", content_hash="c13", unit_id=unit13.id,
                      options=["A", "B"])
    cross = Question(stem="挂16章但知识点是13章的题", q_type="单选题",
                     difficulty=3, knowledge_points=["旋转的性质"],
                     scope_status="ok", scope_computed="ok",
                     status="confirmed", answer_status="present",
                     subject="数学", grade=9, semester="上册",
                     content_hash="c16", unit_id=unit16.id,
                     options=["A", "B"])
    session.add_all([normal, cross])
    session.commit()
    ids = {"textbook": tb.id, "unit13": unit13.id, "unit16": unit16.id}
    session.close()

    yield factory, ids


def test_only_selected_unit_is_included(env):
    r"""只勾第 13 章时，挂第 16 章的题**不能**进池。

    这是漏口的直接复现：`cross` 的 `unit_id` 是 16，但知识点「旋转的性质」
    恰好在 13 章的纲里。旧判据用「知识点 ⊆ 所选单元并集」把它放进来了——
    学生还没学第 16 章。
    """
    factory, ids = env
    session = factory()
    textbook = session.get(Book, ids["textbook"])

    pool = _candidates(session, textbook, [ids["unit13"]],
                       include_extension=False)
    stems = {q.stem for items in pool.values() for q in items}

    assert "第十三章的题" in stems
    assert "挂16章但知识点是13章的题" not in stems, (
        f"第 16 章的题混进了只勾第 13 章的池：{stems}")
    session.close()


def test_selecting_both_units_includes_both(env):
    """两章都勾时两题都在——单一判据不能变成「只认第一章」。"""
    factory, ids = env
    session = factory()
    textbook = session.get(Book, ids["textbook"])

    pool = _candidates(session, textbook, [ids["unit13"], ids["unit16"]],
                       include_extension=False)
    stems = {q.stem for items in pool.values() for q in items}
    assert stems == {"第十三章的题", "挂16章但知识点是13章的题"}, stems
    session.close()


def test_question_without_unit_is_excluded(env):
    """`unit_id` 为空的题不进池——它没有章节归属。

    这类题（跨册提优、人工补录）应由人工 `scope_override` 显式放行，
    不该靠「知识点恰好匹配」混进来。
    """
    factory, ids = env
    session = factory()
    orphan = Question(stem="无单元题", q_type="单选题", difficulty=3,
                      knowledge_points=["旋转的性质"], scope_status="ok",
                      scope_computed="ok", status="confirmed",
                      answer_status="present", subject="数学", grade=9,
                      semester="上册", content_hash="orphan", unit_id=None,
                      options=["A", "B"])
    session.add(orphan)
    session.commit()

    textbook = session.get(Book, ids["textbook"])
    pool = _candidates(session, textbook, [ids["unit13"]],
                       include_extension=False)
    stems = {q.stem for items in pool.values() for q in items}
    assert "无单元题" not in stems, f"无单元归属的题混进了池：{stems}"
    session.close()
