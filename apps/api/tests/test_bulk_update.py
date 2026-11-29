"""批量改题目状态：组卷前的必要出口。

拆解产物一律 draft，组卷池只收 confirmed。99 道题逐题点确认不现实，
所以需要按筛选条件批量改。这里钉住三件事：
1. 正常批量改成 confirmed，且只影响命中的题
2. 目标值与筛选值不混淆（都用 status 会改 0 条却不报错）
3. 无 ids 也无筛选条件时拒绝执行，避免误刷全库
"""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-bulk-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app.db import Base, SessionLocal, engine, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Question  # noqa: E402
from app.services.bundle_import import import_bundle  # noqa: E402

TEXTBOOK = {
    "schema_version": 1,
    "book": {
        "role": "textbook", "subject": "数学", "grade": 8, "semester": "上册",
        "publisher": "人教版", "edition_year": 2025,
        "title": "人教版数学八年级上册（2025）", "source_file": "八上.pdf",
    },
    "units": [{"seq": 13, "name": "三角形",
               "knowledge_points": ["三角形的概念", "三角形的三边关系"]}],
}


def _paper(title, sf, questions):
    return {
        "schema_version": 1,
        "book": {"role": "paper", "subject": "数学", "grade": 8, "semester": "上册",
                 "publisher": "人教版", "edition_year": 2025,
                 "title": title, "source_file": sf},
        "questions": questions,
    }


@pytest.fixture(autouse=True)
def _db():
    Base.metadata.drop_all(engine)
    init_db()
    with SessionLocal() as db:
        import_bundle(db, TEXTBOOK)
        import_bundle(db, _paper("卷甲", "a.pdf", [
            {"stem": "甲卷第一题，求三角形面积。", "q_type": "解答题", "difficulty": 2,
             "knowledge_points": ["三角形的概念"], "question_no": "1"},
            {"stem": "甲卷第二题，判断三边关系。", "q_type": "填空题", "difficulty": 2,
             "knowledge_points": ["三角形的三边关系"], "question_no": "2"},
        ]))
        import_bundle(db, _paper("卷乙", "b.pdf", [
            {"stem": "乙卷第一题，求三角形周长。", "q_type": "解答题", "difficulty": 3,
             "knowledge_points": ["三角形的概念"], "question_no": "1"},
        ]))
        db.commit()
    yield


@pytest.fixture
def client():
    return TestClient(app)


def _statuses():
    with SessionLocal() as db:
        return [q.status for q in db.scalars(select(Question).order_by(Question.id)).all()]


def test_bulk_by_ids(client):
    with SessionLocal() as db:
        ids = [q.id for q in db.scalars(select(Question).order_by(Question.id)).all()]
    r = client.post("/api/questions/bulk",
                    json={"ids": ids[:2], "set_status": "confirmed"})
    assert r.status_code == 200, r.text
    assert r.json() == {"matched": 2, "changed": 2}
    assert _statuses() == ["confirmed", "confirmed", "draft"]


def test_bulk_by_batch_filter(client):
    """按批次筛选：只改该批次的题，不碰别的卷子。"""
    batches = client.get("/api/books/batches").json()
    b_id = next(b["id"] for b in batches if b["source_file"] == "a.pdf")
    r = client.post("/api/questions/bulk",
                    json={"batch_id": b_id, "set_status": "confirmed"})
    assert r.json()["matched"] == 2
    assert _statuses() == ["confirmed", "confirmed", "draft"]


def test_target_status_not_confused_with_filter(client):
    """目标值与筛选值必须是两个 key。

    若都用 `status`，`{"status":"confirmed"}` 会变成「筛选 confirmed 的题、
    再改成 confirmed」，结果是 changed=0 却返回 200——不报错，但什么也没做。
    """
    r = client.post("/api/questions/bulk",
                    json={"status": "confirmed", "set_status": "confirmed"})
    # 带 status 筛选时它只当筛选条件：此时没有题为 confirmed，命中 0
    assert r.status_code == 200
    assert r.json()["matched"] == 0
    assert _statuses() == ["draft", "draft", "draft"]


def test_bulk_refuses_without_scope(client):
    """既无 ids 也无筛选条件时必须拒绝，防止误刷全库。"""
    r = client.post("/api/questions/bulk", json={"set_status": "confirmed"})
    assert r.status_code == 400
    assert "all_scope" in r.json()["detail"]
    assert _statuses() == ["draft", "draft", "draft"]


def test_bulk_all_scope_opt_in(client):
    """显式 all_scope=true 时允许作用于全库（前端会二次确认）。"""
    r = client.post("/api/questions/bulk",
                    json={"set_status": "confirmed", "all_scope": True})
    assert r.status_code == 200, r.text
    assert r.json() == {"matched": 3, "changed": 3}
    assert _statuses() == ["confirmed", "confirmed", "confirmed"]


def test_bulk_rejects_bad_value(client):
    r = client.post("/api/questions/bulk", json={"set_status": "做完了"})
    assert r.status_code == 400
    assert "set_status" in r.json()["detail"]


def test_bulk_requires_some_target(client):
    r = client.post("/api/questions/bulk", json={"subject": "数学"})
    assert r.status_code == 400


def test_bulk_scope_only_keeps_status(client):
    """只改对纲结论时，审核状态不能被动到。"""
    r = client.post("/api/questions/bulk",
                    json={"q_type": "解答题", "set_scope_status": "extension"})
    assert r.status_code == 200
    assert r.json()["matched"] == 2
    with SessionLocal() as db:
        rows = db.scalars(select(Question).order_by(Question.id)).all()
        assert [q.status for q in rows] == ["draft", "draft", "draft"]
        assert rows[0].scope_status == "extension"
        assert rows[1].scope_status != "extension"   # 填空题不在筛选内


def test_bulk_then_pool_is_usable(client):
    """批量确认后，组卷池应当真的能出题。

    这是这个接口存在的全部理由——确认状态点完，组卷要能抽到题。
    """
    client.post("/api/questions/bulk",
                json={"set_status": "confirmed", "all_scope": True})
    tb = next(b for b in client.get("/api/books/textbooks").json()
              if b["grade"] == 8 and b["semester"] == "上册")
    stats = client.get(f"/api/questions/type-stats?textbook_id={tb['id']}").json()["stats"]
    assert sum(stats.values()) == 3, f"三题都该可用：{stats}"

    r = client.post("/api/papers", json={
        "textbook_id": tb["id"], "unit_from": 13, "unit_to": 13,
        "counts": stats, "total_score": 100, "seed": 5,
    })
    assert r.status_code == 200, r.text
    assert len(r.json()["items"]) == 3
