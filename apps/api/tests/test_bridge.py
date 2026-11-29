"""桌面端桥接的往返测试：导出的 bundle 必须能被原样导回，且不产生重复题。

这条护栏的意义：导出端（bridge.py）与导入端（bundle_import.py）是两套独立代码，
它们之间只有 schema 这一个契约。任一端的字段名改了而另一端没跟上，症状会是
「桌面端改完题目导回后，题库里多出一堆重复题」——这比导入报错难查得多，
因为每一步都返回成功。

因此这里的断言全部围绕「往返后库内状态不变」：
- 题目总数不变
- 内容哈希不变（身份没漂）
- 答案不丢
- 题图不丢
"""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-bridge-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import pytest  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app.db import Base, SessionLocal, engine, init_db  # noqa: E402
from app.models import Book, Question, QuestionSource, Unit  # noqa: E402
from app.services import bridge  # noqa: E402
from app.services.bundle_import import import_bundle, validate_bundle  # noqa: E402


@pytest.fixture(autouse=True)
def _db():
    Base.metadata.drop_all(engine)
    init_db()
    yield


TEXTBOOK = {
    "schema_version": 1,
    "book": {
        "role": "textbook", "subject": "数学", "grade": 8, "semester": "上册",
        "publisher": "人教版", "edition_year": 2025,
        "title": "人教版数学八年级上册（2025）", "source_file": "八上.pdf",
    },
    "units": [
        {"seq": 13, "name": "三角形",
         "knowledge_points": ["三角形的概念", "三角形的三边关系"]},
    ],
}

PAPER = {
    "schema_version": 1,
    "book": {
        "role": "paper", "subject": "数学", "grade": 8, "semester": "上册",
        "publisher": "人教版", "edition_year": 2025,
        "title": "八年级期中卷", "source_file": "期中.pdf",
    },
    "questions": [
        {
            "stem": "下列长度的三条线段能组成三角形的是？",
            "q_type": "单选题", "difficulty": 2,
            "knowledge_points": ["三角形的三边关系"],
            "options": ["1,2,3", "2,3,4", "1,1,3", "3,3,7"],
            "question_no": "1", "answer": "B",
        },
        {
            "stem": "若三角形两边长为 3 和 5，求第三边 $x$ 的取值范围。",
            "q_type": "填空题", "difficulty": 3,
            "knowledge_points": ["三角形的三边关系"],
            "question_no": "2", "answer": "2<x<8",
        },
    ],
}


def _seed():
    with SessionLocal() as db:
        import_bundle(db, TEXTBOOK)
        result = import_bundle(db, PAPER)
        db.commit()
        return result


def _snapshot():
    """库内全部题目的关键状态，用于比对往返前后。"""
    with SessionLocal() as db:
        rows = db.scalars(select(Question).order_by(Question.id)).all()
        return [
            {
                "id": q.id,
                "hash": q.content_hash,
                "stem": q.stem,
                "answer": q.answer,
                "answer_status": q.answer_status,
                "q_type": q.q_type,
                "images": q.images,
                "knowledge_points": q.knowledge_points,
            }
            for q in rows
        ]


def test_export_batch_is_valid_bundle():
    r = _seed()
    data = _export(_first_batch_id())
    assert validate_bundle(data) == "question"
    assert len(data["questions"]) == 2
    # 题号与答案都要带出来
    nos = [q.get("question_no") for q in data["questions"]]
    assert nos == ["1", "2"]
    assert data["questions"][0]["answer"] == "B"
    # 挂靠教材纲，保证回导时按同一本纲对纲
    assert data["source_textbook_title"] == "人教版数学八年级上册（2025）"


def test_roundtrip_is_idempotent():
    """导出再导入，库内状态必须完全不变——这是桥接的核心保证。"""
    _seed()
    before = _snapshot()
    batch_id = _first_batch_id()

    data = _export(batch_id)
    with SessionLocal() as db:
        result = import_bundle(db, data)
        db.commit()

    after = _snapshot()
    assert len(after) == len(before), "往返后不应产生新题"
    assert [x["hash"] for x in after] == [x["hash"] for x in before], "身份不应漂移"
    assert [x["answer"] for x in after] == [x["answer"] for x in before], "答案不应丢失"
    # 全部命中幂等分支
    assert result["questions_new"] == 0
    assert result["questions_skipped"] == 2


def test_roundtrip_preserves_images():
    """题图必须在往返中保留。

    题图不参与 content_hash，若导出端漏了 images，回导会被判幂等而静默丢图，
    库里还会多出一个孤儿文件——正是本项目此前踩过的坑。
    """
    with SessionLocal() as db:
        import_bundle(db, TEXTBOOK)
        import_bundle(db, {**PAPER, "questions": [{
            "stem": "如图，求 $\\angle A$ 的度数。", "q_type": "解答题", "difficulty": 3,
            "knowledge_points": ["三角形的概念"], "question_no": "1",
            "images": [{"data_url": "data:image/png;base64,"
                        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="}],
        }]})
        db.commit()

    before = _snapshot()
    assert before[0]["images"], "前置条件：题图应已入库"

    data = _export(_first_batch_id())
    assert data["questions"][0].get("images"), "导出必须带出题图"

    with SessionLocal() as db:
        import_bundle(db, data)
        db.commit()
    after = _snapshot()
    assert after[0]["images"] == before[0]["images"], "往返后题图不应丢失或改变"


def test_export_book_merges_batches():
    """整本导出跨批次合并，同一道题只出现一次。"""
    with SessionLocal() as db:
        import_bundle(db, TEXTBOOK)
        import_bundle(db, PAPER)
        # 第二份卷子只含第 1 题（同一道题的另一来源）
        import_bundle(db, {**PAPER,
                           "book": {**PAPER["book"], "title": "八年级期末卷",
                                    "source_file": "期末.pdf"},
                           "questions": [PAPER["questions"][0]]})
        db.commit()

    with SessionLocal() as db:
        book = db.scalar(select(Book).where(Book.title == "八年级期中卷"))
        data = bridge.export_book(db, book.id)
    assert validate_bundle(data) == "question"
    # 期中卷与期末卷是两本书，这里只导期中那本
    assert len(data["questions"]) == 2


def test_export_empty_batch_raises():
    """没有题目的批次导出时应明确报错，而不是产出空 bundle。

    纲（catalog）导入不产生批次，因此这里手工造一个空批次，
    模拟「批次建了但所有题都被体检隔离」的情形。
    """
    from app.models import ImportBatch

    with SessionLocal() as db:
        import_bundle(db, TEXTBOOK)
        book = db.scalar(select(Book).where(Book.role == "paper"))
        if book is None:
            book = Book(role="paper", subject="数学", grade=8, semester="上册",
                        publisher="人教版", edition_year=2025,
                        title="空卷", source_file="empty.pdf")
            db.add(book)
            db.flush()
        batch = ImportBatch(book_id=book.id, doc_kind="paper",
                            source_file="empty.pdf", question_count=0)
        db.add(batch)
        db.commit()
        tb = batch.id

    with pytest.raises(ValueError, match="没有可导出的题目"):
        with SessionLocal() as db:
            bridge.export_batch(db, tb)


def test_exported_role_normalized():
    """导出时的 role 必须是三档之一，不能把旧值漏给客户端。"""
    with SessionLocal() as db:
        import_bundle(db, TEXTBOOK)
        import_bundle(db, {**PAPER, "book": {**PAPER["book"], "role": "self_made"}})
        db.commit()
    data = _export(_first_batch_id())
    assert data["book"]["role"] == "paper"


def _first_batch_id() -> int:
    """取「试卷」那个批次（库里同时有纲与卷两个批次）。"""
    from app.models import ImportBatch

    with SessionLocal() as db:
        return db.scalar(
            select(ImportBatch.id)
            .join(Book, ImportBatch.book_id == Book.id)
            .where(Book.role == "paper")
            .order_by(ImportBatch.id.desc()))


def _export(batch_id: int) -> dict:
    with SessionLocal() as db:
        return bridge.export_batch(db, batch_id)
