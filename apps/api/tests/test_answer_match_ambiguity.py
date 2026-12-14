"""答案匹配：同题号跨批次必须暂存，不能自动落库。

## 缺陷（报告称为「全仓最高风险的静默写错」）

`match_answers` 的 `by_no` 是 `{题号: 单个来源}`。用户按 `book_title`
模糊指定批次时可能命中多个批次，而"第 3 题"在**每份卷子里都存在**，
于是后者覆盖前者，被标成 `level="exact"`、`confidence=1.0`、
`need_review=False`——**自动写进库**，但写到了错误的那份卷子。

这类错误不会报错、不会进待审核，用户只有在核对答案时才会发现某道题的
答案对不上，而那时已经分不清是哪次操作造成的。

## 改法

按题号收集**全部**候选：唯一命中才自动落库；多于一个标 `ambiguous` +
`need_review=True`，交给人工选。宁可多一次点击。
"""
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

from app.db import Base  # noqa: E402
from conftest import build_migrated_db  # noqa: E402
from app.models import (  # noqa: E402
    Book, ImportBatch, Question, QuestionSource,
)
from app.services.answer_matcher import ParsedItem, match_answers  # noqa: E402


@pytest.fixture()
def env(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite3'}",
                           connect_args={"check_same_thread": False})
    build_migrated_db(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    session = factory()
    book = Book(title="同一本书", subject="数学", grade=9, semester="上册",
                role="paper_set", publisher="人教版", edition_year=2013)
    session.add(book)
    session.flush()

    batches = []
    for name in ("上半期.pdf", "下半期.pdf"):
        b = ImportBatch(book_id=book.id, doc_kind="paper", source_file=name)
        session.add(b)
        batches.append(b)
    session.flush()

    for b in batches:
        for no in ("1", "2"):
            q = Question(stem=f"{b.source_file} 第{no}题", q_type="解答题",
                         difficulty=3, knowledge_points=["椭圆"],
                         scope_status="ok", status="present",
                         subject="数学", grade=9, semester="上册",
                         content_hash=f"{b.id}-{no}")
            session.add(q)
            session.flush()
            session.add(QuestionSource(
                question_id=q.id, batch_id=b.id, question_no=no,
                seq_in_batch=int(no)))

    session.commit()
    ids = {"book": book.id, "batches": [b.id for b in batches]}
    session.close()

    yield factory, ids


def item(no: str, answer: str = "答案") -> ParsedItem:
    return ParsedItem(question_no=no, answer=answer, raw=f"{no}. {answer}")


def test_single_batch_still_matches_exactly(env):
    """只指定一个批次时，唯一命中仍应自动落库（回归）。

    收紧不能把正常路径也堵死——那会让「按批次补答案」这个主流程不可用。
    """
    factory, ids = env
    session = factory()
    results = match_answers(session, [item("1")],
                            batch_id=ids["batches"][0])
    assert len(results) == 1
    assert results[0].matched, "单批次唯一命中应可自动落库"
    assert results[0].best.level == "exact"
    session.close()


def test_cross_batch_same_number_is_ambiguous(env):
    r"""两批次都有第 1 题时，必须暂存而不是随便选一个。

    早先 `by_no` 是字典，后写入的覆盖前面的，然后标成 exact、自动落库。
    """
    factory, ids = env
    session = factory()
    results = match_answers(session, [item("1")], book_id=ids["book"])
    assert len(results) == 1

    result = results[0]
    assert not result.matched, "歧义时不该自动落库"
    assert len(result.candidates) == 2, f"应列出两个候选：{result.candidates}"
    for cand in result.candidates:
        assert cand.level == "ambiguous", cand.level
        assert cand.need_review is True
    session.close()


def test_ambiguous_candidates_cover_all_batches(env):
    """歧义候选要覆盖**每个**批次，不能只给一个。"""
    factory, ids = env
    session = factory()
    results = match_answers(session, [item("1")], book_id=ids["book"])

    batch_ids = {c.batch_id for c in results[0].candidates}
    assert batch_ids == set(ids["batches"]), batch_ids
    session.close()


def test_unique_number_across_batches_matches(env):
    """某题号只在**一个**批次里存在时，应正常匹配。

    歧义判定只针对真正重复的题号，不能让不重复的题号也被拦下。
    """
    factory, ids = env
    session = factory()
    b = session.get(ImportBatch, ids["batches"][0])
    q = Question(stem="独有题", q_type="解答题", difficulty=3,
                 knowledge_points=["椭圆"], scope_status="ok",
                 status="present", subject="数学", grade=9,
                 semester="上册", content_hash="unique-9")
    session.add(q)
    session.flush()
    session.add(QuestionSource(question_id=q.id, batch_id=b.id,
                               question_no="9", seq_in_batch=9))
    session.commit()
    session.close()

    session = factory()
    results = match_answers(session, [item("9")], book_id=ids["book"])
    assert results[0].matched, "唯一题号不该被判歧义"
    assert results[0].best.question_no == "9"
    session.close()


def test_unknown_number_does_not_match(env):
    """库里没有的题号不匹配，也不该误挂到别的题上。"""
    factory, ids = env
    session = factory()
    results = match_answers(session, [item("99")], batch_id=ids["batches"][0])
    assert not results[0].matched
    assert results[0].candidates == []
    session.close()
