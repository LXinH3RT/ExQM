"""删书必须连题目一起清掉。

钉住一次实测出来的隐患：`Question.unit_id` 的级联是 `SET NULL`，
删书后题目本体不会消失，只会失去归属。实测删掉一本含 73 题的试卷，
`questions` 表仍是 99 行——这些题若 `status='confirmed'` 会被组卷继续
抽出来印进卷子，而界面上已经找不到来源。「删了却还在用」比没有删除更危险。

三条判据：
1. 删试卷：它导入的题被删，别的书的题不受影响；
2. 删课本纲：单元被清、题目失去归属，但**不按单元误删别的书的题**；
3. 题图文件按「是否仍被引用」决定去留，共享图不能被误删。
"""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-delbook-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app import config  # noqa: E402
from app.db import Base, SessionLocal, engine, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Book, Question, QuestionSource  # noqa: E402
from app.services.bundle_import import import_bundle  # noqa: E402

TEXTBOOK = {
    "schema_version": 1,
    "book": {
        "role": "textbook", "subject": "数学", "grade": 8, "semester": "上册",
        "publisher": "人教版", "edition_year": 2025,
        "title": "人教版数学八年级上册（2025）", "source_file": "八上.pdf",
    },
    "units": [{"seq": 13, "name": "三角形",
               "knowledge_points": ["三角形的概念"]}],
}


def _paper(title, sf, questions):
    return {
        "schema_version": 1,
        "book": {"role": "paper", "subject": "数学", "grade": 8,
                 "semester": "上册", "publisher": "人教版",
                 "edition_year": 2025, "title": title, "source_file": sf},
        "questions": questions,
    }


def _q(stem, no):
    return {"stem": stem, "q_type": "解答题", "difficulty": 2,
            "knowledge_points": ["三角形的概念"], "question_no": no}


@pytest.fixture()
def client():
    Base.metadata.drop_all(engine)
    init_db()
    with SessionLocal() as db:
        import_bundle(db, TEXTBOOK)
        import_bundle(db, _paper("卷甲", "a.pdf", [
            _q("甲卷第一题，求三角形面积。", "1"),
            _q("甲卷第二题，证明三角形全等。", "2"),
        ]))
        import_bundle(db, _paper("卷乙", "b.pdf", [
            _q("乙卷第一题，求三角形周长。", "1"),
        ]))
        db.commit()
    yield TestClient(app)


def _n_questions() -> int:
    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(Question))


def _book(title: str) -> int:
    with SessionLocal() as db:
        b = db.scalar(select(Book).where(Book.title == title))
        assert b is not None, f"找不到 {title}"
        return b.id


def test_delete_paper_removes_its_questions(client):
    """删试卷：它导入的题要被删掉，另一份卷子的题不受影响。"""
    before = _n_questions()
    assert before == 3

    bid = _book("卷甲")
    r = client.delete(f"/api/books/{bid}")
    assert r.status_code == 200, r.text
    assert r.json()["removed_questions"] == 2

    assert _n_questions() == 1, "卷甲的 2 道题应被删除，卷乙的 1 道应保留"
    with SessionLocal() as db:
        left = db.scalars(select(Question.stem)).all()
    assert any("乙卷" in s for s in left), "不该动别的卷子的题"


def test_delete_paper_purge_false_keeps_questions(client):
    """显式要求保留题目时，题不应被删（供「只撤书册、题另有用处」用）。"""
    bid = _book("卷甲")
    r = client.delete(f"/api/books/{bid}?purge=false")
    assert r.status_code == 200, r.text
    assert r.json()["removed_questions"] == 0
    assert _n_questions() == 3


def test_delete_textbook_does_not_eat_other_books_questions(client):
    """删课本纲不能按单元误删：题属于试卷，删纲只应让它们失去归属。

    这是最容易写错的一条——若按 `unit_id` 删题，会把所有用这本纲的
    试卷题一起删光。
    """
    before = _n_questions()
    bid = _book("人教版数学八年级上册（2025）")
    r = client.delete(f"/api/books/{bid}")
    assert r.status_code == 200, r.text
    assert _n_questions() == before, "删纲不该删掉任何题目本体"


def test_delete_textbook_refused_when_used_by_paper(client):
    """被组卷引用的课本纲必须拒绝删除。"""
    bid = _book("人教版数学八年级上册（2025）")
    with SessionLocal() as db:
        from app.models import Paper
        db.add(Paper(textbook_id=bid, title="用这本纲的卷子",
                     subject="数学", grade=8, semester="上册",
                     config={}, total_score=100))
        db.commit()
    r = client.delete(f"/api/books/{bid}")
    assert r.status_code == 400
    assert "组卷" in r.json()["detail"]


def test_delete_missing_book_404(client):
    r = client.delete("/api/books/999999")
    assert r.status_code == 404


def test_image_files_only_removed_when_unreferenced(client, monkeypatch, tmp_path):
    """共享题图不能被误删：仍被别的题引用的图要留下。"""
    lib = tmp_path / "library"
    lib.mkdir(parents=True)
    monkeypatch.setattr(config, "LIBRARY_DIR", lib)

    keep = lib / "shared.png"
    drop = lib / "only_mine.png"
    keep.write_bytes(b"\x89PNG\r\n\x1a\n")
    drop.write_bytes(b"\x89PNG\r\n\x1a\n")

    with SessionLocal() as db:
        mine = db.scalar(select(Question).where(Question.stem.like("甲卷第一题%")))
        other = db.scalar(select(Question).where(Question.stem.like("乙卷%")))
        mine.images = [{"path": "shared.png"}, {"path": "only_mine.png"}]
        other.images = [{"path": "shared.png"}]
        db.commit()

    bid = _book("卷甲")
    r = client.delete(f"/api/books/{bid}")
    assert r.status_code == 200, r.text
    assert not drop.exists(), "只被我引用的图应被删掉"
    assert keep.exists(), "仍被别的题引用的共享图不能删"


def test_source_rows_cleared(client):
    """删试卷后，它的来源行不应残留。"""
    bid = _book("卷甲")
    client.delete(f"/api/books/{bid}")
    with SessionLocal() as db:
        n = db.scalar(select(func.count()).select_from(QuestionSource))
    assert n == 1, "只剩卷乙那 1 条来源"
