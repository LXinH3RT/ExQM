"""答案清单解析与回填的测试。

核心场景来自实际使用：空白卷先入库，一到个把月后才拿到答案；
答案文档常常只有题号、没有题干。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-ans-")
os.environ.setdefault("TIKU_DB_PATH", str(Path(_TMP) / "test.db"))
os.environ.setdefault("TIKU_DATA_DIR", _TMP)

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import pytest  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app.db import Base, SessionLocal, engine, init_db  # noqa: E402
from app.models import AnswerStaging, Question, QuestionSource  # noqa: E402
from app.services import answer_matcher  # noqa: E402
from app.services.bundle_import import import_bundle  # noqa: E402


@pytest.fixture(autouse=True)
def _db():
    Base.metadata.drop_all(engine)
    init_db()
    yield


def bundle(questions, source_file="卷.pdf", title="八年级数学期中卷"):
    return {"schema_version": 1,
            "book": {"role": "paper_set", "subject": "数学", "grade": 8,
                     "semester": "上册", "publisher": "人教版", "edition_year": 2024,
                     "title": title, "source_file": source_file},
            "questions": questions}


def q(no, stem, **kw):
    d = {"stem": stem, "q_type": "单选题", "difficulty": 2,
         "knowledge_points": ["整式乘除"], "question_no": no, "options": ["A"]}
    d.update(kw)
    return d


def do_import(b):
    with SessionLocal() as db:
        r = import_bundle(db, b)
        db.commit()
        return r


# ------------------------------------------------------------ 解析

def test_parse_dot_style():
    items = answer_matcher.parse_answer_text("1.B 2.C 3.D 4.A")
    assert [i.question_no for i in items] == ["1", "2", "3", "4"]
    assert [i.answer for i in items] == ["B", "C", "D", "A"]


def test_parse_fullwidth_and_newline():
    items = answer_matcher.parse_answer_text("1．B\n2．A\n3．C")
    assert len(items) == 3
    assert items[0].answer == "B"


def test_parse_range_notation():
    """「1-5 BACDA」这种区间写法要展开成 5 条。"""
    items = answer_matcher.parse_answer_text("1-5 BACDA")
    assert [i.question_no for i in items] == ["1", "2", "3", "4", "5"]
    assert [i.answer for i in items] == ["B", "A", "C", "D", "A"]


def test_parse_solution_text():
    items = answer_matcher.parse_answer_text("1. 解：原式=3\n2. 证明：略")
    assert len(items) >= 2
    assert "原式" in items[0].answer


def test_parse_empty():
    assert answer_matcher.parse_answer_text("") == []
    assert answer_matcher.parse_answer_text("   ") == []


# ------------------------------------------------------------ 匹配

def _seed_paper():
    do_import(bundle([
        q("1", "下列算式中，计算结果正确的是（ ）"),
        q("2", "已知一个多边形的内角和是它的外角和的二倍，求边数"),
        q("3", "先化简，再求值：(a+b)²-a(a+2b)，其中 a=1，b=-1"),
    ]))


def test_exact_match_is_auto_applied():
    """题号精确命中 → 直接落库，不需要人工确认。"""
    _seed_paper()
    with SessionLocal() as db:
        items = answer_matcher.parse_answer_text("1.B 2.三 3.2")
        results = answer_matcher.match_answers(db, items)
        assert all(r.matched for r in results), [r.candidates for r in results]
        out = answer_matcher.apply_matches(db, results)
        db.commit()
        assert len(out["applied"]) == 3
        assert out["unmatched_count"] == 0
    with SessionLocal() as db:
        answers = {s.question_no: s.answer for s in db.scalars(select(QuestionSource)).all()}
        assert answers["1"] == "B"


def test_unmatched_goes_to_staging():
    """题号不存在 → 进暂存区，原文不丢。"""
    _seed_paper()
    with SessionLocal() as db:
        items = answer_matcher.parse_answer_text("1.B 9.Z 10.Y")
        results = answer_matcher.match_answers(db, items)
        out = answer_matcher.apply_matches(db, results)
        db.commit()
        assert len(out["applied"]) == 1
        assert out["unmatched_count"] == 2
        staged = db.scalars(select(AnswerStaging)).all()
        assert len(staged) == 2
        assert {s.question_no for s in staged} == {"9", "10"}
        assert all(s.raw_text for s in staged)


def test_backfill_does_not_create_questions():
    """回填只改答案，不新增题目。"""
    _seed_paper()
    with SessionLocal() as db:
        before = db.scalar(select(func.count()).select_from(Question))
    with SessionLocal() as db:
        items = answer_matcher.parse_answer_text("1.B 2.C 3.D")
        results = answer_matcher.match_answers(db, items)
        answer_matcher.apply_matches(db, results)
        db.commit()
    with SessionLocal() as db:
        after = db.scalar(select(func.count()).select_from(Question))
    assert before == after == 3


def test_answer_status_becomes_present():
    _seed_paper()
    with SessionLocal() as db:
        items = answer_matcher.parse_answer_text("1.B")
        results = answer_matcher.match_answers(db, items)
        answer_matcher.apply_matches(db, results)
        db.commit()
    with SessionLocal() as db:
        src = db.scalar(select(QuestionSource).where(QuestionSource.question_no == "1"))
        assert src.answer_status == "present"
        assert src.question.answer == "B"


def test_rematch_after_new_questions():
    """暂存区条目在新题补入后可以重新匹配上。"""
    _seed_paper()
    with SessionLocal() as db:
        items = answer_matcher.parse_answer_text("9.Z")
        results = answer_matcher.match_answers(db, items)
        answer_matcher.apply_matches(db, results)
        db.commit()
        assert db.scalar(select(func.count()).select_from(AnswerStaging)) == 1

    # 补入题号为 9 的题
    do_import(bundle([q("9", "补的第九题，内容足够长以便匹配")], source_file="卷.pdf"))

    with SessionLocal() as db:
        out = answer_matcher.rematch_staging(db)
        db.commit()
        assert out["checked"] == 1
        assert out["matched"] == 1
        src = db.scalar(select(QuestionSource).where(QuestionSource.question_no == "9"))
        assert src.answer == "Z"
