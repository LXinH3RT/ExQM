"""三表模型与撞车矩阵的端到端测试。

覆盖 docs/数据模型与实施决策.md §4 的六种撞车情形与三层字段保护。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-test-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import pytest  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app.db import Base, SessionLocal, engine, init_db, info  # noqa: E402
from app.models import (  # noqa: E402
    Book, ImportBatch, Question, QuestionSource, ReviewQueue, Unit,
)
from app.services import identity as id_svc  # noqa: E402
from app.services.bundle_import import import_bundle  # noqa: E402


@pytest.fixture(autouse=True)
def _db():
    Base.metadata.drop_all(engine)
    init_db()
    yield


def make_bundle(questions, *, title="2026-2027学年八年级期中考试",
                source_file="八年级期中.pdf", doc_date=None, grade=8):
    book = {
        "role": "paper_set", "subject": "数学", "grade": grade,
        "semester": "上册", "publisher": "人教版", "edition_year": 2024,
        "title": title, "source_file": source_file,
    }
    if doc_date:
        book["doc_date"] = doc_date
    return {"schema_version": 1, "book": book, "questions": questions}


def q(no, stem, **kw):
    base = {
        "stem": stem, "q_type": "单选题", "difficulty": 2,
        "knowledge_points": ["整式乘除"], "question_no": no,
        "options": ["A", "B", "C", "D"],
    }
    base.update(kw)
    return base

def do_import(bundle):
    with SessionLocal() as db:
        result = import_bundle(db, bundle)
        db.commit()
        return result


def counts():
    with SessionLocal() as db:
        return {
            "questions": db.scalar(select(func.count()).select_from(Question)),
            "sources": db.scalar(select(func.count()).select_from(QuestionSource)),
            "batches": db.scalar(select(func.count()).select_from(ImportBatch)),
            "reviews": db.scalar(select(func.count()).select_from(ReviewQueue)),
        }


# ------------------------------------------------------------ 基础

def test_schema_version_recorded():
    meta = info()
    assert meta["version"] == meta["expected"]
    for t in ("questions", "question_sources", "import_batches", "review_queue", "answer_staging"):
        assert t in meta["tables"]


def test_migrate_is_idempotent():
    from app.db import migrate
    migrate()
    migrate()
    assert info()["version"] == info()["expected"]


def test_book_key_includes_source_file():
    """同名同版本但源文件不同的两份卷子，必须是两个 book。"""
    b1 = make_bundle([q("1", "题目甲")], source_file="A.pdf")
    b2 = make_bundle([q("1", "题目甲")], source_file="B.pdf")
    do_import(b1)
    do_import(b2)
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Book)) == 2


def test_doc_date_extracted_from_title():
    from app.services.bundle_import import extract_doc_date
    assert extract_doc_date("厦门市大同中学2026-2027学年（上）期中考试") == "2026-01-01"
    assert extract_doc_date("FY27秋季-因式分解第一讲") is None
    assert extract_doc_date(None) is None


# ------------------------------------------------------------ 六种撞车

def test_case1_idempotent():
    """同槽位 + 内容全同 → 静默跳过，不计数、不改任何字段。"""
    b = make_bundle([q("1", "题目甲"), q("2", "题目乙")])
    r1 = do_import(b)
    assert r1["questions_new"] == 2
    r2 = do_import(b)
    assert r2["questions_skipped"] == 2
    assert r2["questions_new"] == 0
    c = counts()
    assert c["questions"] == 2
    assert c["sources"] == 2


def test_case2_revision_pure_text():
    """同槽位 + 纯文字差异 → 原地更新内容。"""
    do_import(make_bundle([q("1", "下列算式中，计算结果正确的是（ ）")]))
    r = do_import(make_bundle([q("1", "下列算式中，计算结果错误的是（ ）")]))
    assert r["questions_updated"] == 1
    with SessionLocal() as db:
        stem = db.scalar(select(Question.stem))
        assert "错误" in stem


def test_short_stem_change_is_revision_not_misplacement():
    """短题干：相似度不可靠，但只要没跌到「完全不像」就按修订处理，不拆题。

    拆题的代价是产生一条重复题；修订的代价只是可能少一次人工确认。
    """
    do_import(make_bundle([q("1", "计算：2+3")]))
    r = do_import(make_bundle([q("1", "计算：2+3=")]))
    assert r["questions_updated"] == 1
    assert counts()["questions"] == 1


def test_case3_high_risk_keeps_old_and_queues():
    """同槽位 + 差异涉及公式 → 保留旧内容，新内容入待复核。"""
    do_import(make_bundle([q("1", "已知 $x^2=4$，求 x 的值并说明理由")]))
    r = do_import(make_bundle([q("1", "已知 $x^3=8$，求 x 的值并说明理由")]))
    assert r["questions_to_review"] == 1
    assert r["questions_updated"] == 0
    with SessionLocal() as db:
        stem = db.scalar(select(Question.stem))
        assert "x^2" in stem  # 旧内容仍在
        item = db.scalar(select(ReviewQueue))
        assert item.kind == "high_risk_revision"
        assert "x^3" in (item.incoming or {}).get("stem", "")


def test_case3_ocr_source_also_high_risk():
    """纯文字题但来源是 OCR → 同样转人工。判据是产生方式，不只是有无公式。"""
    do_import(make_bundle([q("1", "下列方程中属于一元二次方程的是（ ）", content_format="ocr")]))
    r = do_import(make_bundle([q("1", "下列方程中属于一元一次方程的是（ ）", content_format="ocr")]))
    assert r["questions_to_review"] == 1


def test_case4_misplaced_creates_second_question():
    """题号相同但题干差很多 → 视为两道题，进待复核。"""
    do_import(make_bundle([q("3", "下列算式正确的是（ ）")]))
    r = do_import(make_bundle([q("3", "如图，求三角形面积的最大值并说明理由")]))
    assert r["questions_misplaced"] == 1
    c = counts()
    assert c["questions"] == 2
    assert c["reviews"] == 1
    with SessionLocal() as db:
        nos = [s.question_no for s in db.scalars(
            select(QuestionSource).where(QuestionSource.unbound == 0)).all()]
        assert nos == ["3"]  # 槽位由新题占用，旧行已让位


def test_case6_new_question():
    do_import(make_bundle([q("1", "题目甲")]))
    r = do_import(make_bundle([q("2", "完全不同的另一道题目内容")]))
    assert r["questions_new"] == 1
    assert counts()["questions"] == 2


def test_case5_source_merge_across_books():
    """不同卷子的同一道题 → 合并来源，不新增题目。"""
    stem = "下列算式中，计算结果正确的是（ ）"
    b2025 = make_bundle([q("1", stem)], title="2025年初一数学卷",
                        source_file="2025.pdf", doc_date="2025-01-01")
    b2026 = make_bundle([q("7", stem)], title="2026年初一数学卷",
                        source_file="2026.pdf", doc_date="2026-01-01")
    do_import(b2025)
    r = do_import(b2026)
    assert r["sources_merged"] == 1
    c = counts()
    assert c["questions"] == 1
    assert c["sources"] == 2


# ------------------------------------------------------------ 三层保护

def test_answer_not_wiped_by_empty_reimport():
    """空白卷重导不得抹掉已补答案（核心流程：空白卷入、一月后补答案）。"""
    stem = "下列算式中，计算结果正确的是（ ）"
    do_import(make_bundle([q("1", stem, answer="")]))
    do_import(make_bundle([q("1", stem, answer="42")]))
    with SessionLocal() as db:
        assert db.scalar(select(Question.answer)) == "42"
    # 再导一次空白版本
    do_import(make_bundle([q("1", stem, answer="")]))
    with SessionLocal() as db:
        assert db.scalar(select(Question.answer)) == "42"
        assert db.scalar(select(Question.answer_status)) == "present"


def test_human_review_status_preserved():
    """重导不得把已确认题目打回草稿。"""
    do_import(make_bundle([q("1", "下列算式中，计算结果正确的是（ ）")]))
    with SessionLocal() as db:
        question = db.scalar(select(Question))
        question.status = "confirmed"
        question.scope_status = "ok"
        db.commit()
    do_import(make_bundle([q("1", "下列算式中，计算结果错误的是（ ）")]))
    with SessionLocal() as db:
        question = db.scalar(select(Question))
        assert question.status == "confirmed", "人工审核状态被覆盖"
        assert question.scope_status == "ok"


def test_source_revision_aligns_by_seq_not_qno():
    """题号从 3 修正为 8：按 seq 对齐，来源行数不变且题号被更新。"""
    s1 = "下列算式中，计算结果正确的是（ ）"
    s2 = "已知一个多边形的内角和是它的外角和的二倍，求这个多边形的边数"
    do_import(make_bundle([q("1", s1), q("3", s2)]))
    r = do_import(make_bundle([q("1", s1), q("8", s2)]))
    c = counts()
    assert c["sources"] == 2, f"来源行数应保持 2，实际 {c['sources']}"
    with SessionLocal() as db:
        nos = sorted(s.question_no for s in db.scalars(select(QuestionSource)).all())
        assert nos == ["1", "8"], nos
        assert r["questions_skipped"] + r["questions_updated"] == 2


# ------------------------------------------------------------ 答案派生

def test_answer_derived_from_latest_source():
    """两个来源答案不同 → 两份都保留，派生值取期次最新的。"""
    stem = "下列算式中，计算结果正确的是（ ）"
    b2025 = make_bundle([q("1", stem, answer="旧答案")], title="2025年初一数学卷",
                        source_file="2025.pdf", doc_date="2025-01-01")
    b2026 = make_bundle([q("7", stem, answer="新答案")], title="2026年初一数学卷",
                        source_file="2026.pdf", doc_date="2026-01-01")
    do_import(b2025)
    do_import(b2026)
    with SessionLocal() as db:
        question = db.scalar(select(Question))
        assert question.answer == "新答案"
        sources = db.scalars(select(QuestionSource).order_by(QuestionSource.id)).all()
        assert [s.answer for s in sources] == ["旧答案", "新答案"]


def test_answer_status_defaults_missing():
    do_import(make_bundle([q("1", "无答案的题", answer="")]))
    with SessionLocal() as db:
        assert db.scalar(select(Question.answer_status)) == "missing"


def _make_grade8_textbook():
    """建一册八年级纲，返回 textbook_id。供组卷池相关测试复用。"""
    with SessionLocal() as db:
        tb = Book(role="textbook", subject="数学", grade=8, semester="上册",
                  publisher="人教版", edition_year=2024, title="八年级数学上册",
                  source_file="")
        db.add(tb)
        db.flush()
        db.add(Unit(book_id=tb.id, seq=1, name="第一单元", knowledge_points=["整式乘除"]))
        db.commit()
        return tb.id


def test_missing_answer_in_paper_pool_by_default():
    """无答案题**默认**可以进组卷池。

    这是产品决定：没有答案不等于题目不可用。教师出卷时经常还没拿到答案册，
    若不允许入池，整个库在拿到答案前都抽不出题。答案区以「略」占位。
    """
    from app.services import paper_builder

    tb_id = _make_grade8_textbook()
    do_import(make_bundle([q("1", "有答案的题", answer="42")]))
    do_import(make_bundle([q("2", "无答案的题", answer="")], source_file="另一份.pdf"))

    with SessionLocal() as db:
        for question in db.scalars(select(Question)).all():
            question.status = "confirmed"
        db.commit()

    with SessionLocal() as db:
        unit_ids = [u.id for u in db.scalars(select(Unit)).all()]
        pool = paper_builder._candidates(db, db.get(Book, tb_id), unit_ids, False)
        all_q = [x for v in pool.values() for x in v]
        assert len(all_q) == 2, "有答案与无答案的题都应入池"
        assert {x.answer_status for x in all_q} == {"present", "missing"}


def test_ai_draft_in_paper_pool_by_default():
    """ai_draft 默认也算可用答案。

    这是产品决定：AI 答案可能有错，但「有答案可参考」比「印个略字」有用，
    错的等到人工发现再改。想回到严格模式，把 Setting 写成 {"value": false}。
    """
    from app.services import paper_builder

    tb_id = _make_grade8_textbook()
    do_import(make_bundle([q("1", "AI 草稿答案的题", answer="42",
                             answer_status="ai_draft")]))

    with SessionLocal() as db:
        for question in db.scalars(select(Question)).all():
            question.status = "confirmed"
        db.commit()

    with SessionLocal() as db:
        unit_ids = [u.id for u in db.scalars(select(Unit)).all()]
        pool = paper_builder._candidates(db, db.get(Book, tb_id), unit_ids, False)
        assert [x for v in pool.values() for x in v], "ai_draft 应默认入池"

    # 显式关掉后应被排除
    from app.models import Setting

    with SessionLocal() as db:
        db.add(Setting(key=paper_builder.ALLOW_AI_DRAFT_KEY, value={"value": False}))
        db.commit()
    with SessionLocal() as db:
        unit_ids = [u.id for u in db.scalars(select(Unit)).all()]
        pool = paper_builder._candidates(db, db.get(Book, tb_id), unit_ids, False)
        assert not [x for v in pool.values() for x in v], "关掉开关后应排除"


def test_missing_answer_renders_as_lue():
    """答案区：无答案印「略」，AI 答案照印但标注待核。"""
    from app.services.pdf_render import _answer_display

    ans, _a, hint = _answer_display({"answer": "", "answer_status": "missing"})
    assert ans == "略" and hint == "missing"

    # 有答案的题原样输出，不加提示
    ans2, _a2, hint2 = _answer_display({"answer": "42", "answer_status": "present"})
    assert ans2 == "42" and hint2 == ""

    # ai_draft 有内容就印出来，但带「待核」提示
    ans3, _a3, hint3 = _answer_display(
        {"answer": "可能是42", "answer_status": "ai_draft"})
    assert ans3 == "可能是42" and hint3 == "ai"
