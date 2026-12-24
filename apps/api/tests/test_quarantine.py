"""待复核队列：不合格题目不入库，补全后可采纳。

这条链路的必要性：拆解产物出错时，最坏的结果不是报错，而是**半成品悄悄进库**。
它会占着组卷配额，抽中后印出来是一段乱码或空白，而系统每一步都返回成功。
因此导入端对单题做体检，不合格的转到 review_queue；人工在界面上补全后
才真正建成题目。

测试覆盖三件事：
1. 缺陷题不入库，且队列里能看到原因与原始内容
2. 补全后采纳，题目正确入库
3. 补全得不够仍然被拒（不能靠「采纳」把坏数据搬进题库）
"""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-quarantine-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app.db import Base, SessionLocal, engine, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Book, Question, ReviewQueue  # noqa: E402
from app.services import identity as id_svc  # noqa: E402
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


def _bundle(questions):
    return {
        "schema_version": 1,
        "book": {
            "role": "paper", "subject": "数学", "grade": 8, "semester": "上册",
            "publisher": "人教版", "edition_year": 2025,
            "title": "校验卷", "source_file": "test.pdf",
        },
        "questions": questions,
    }


@pytest.fixture(autouse=True)
def _db():
    Base.metadata.drop_all(engine)
    init_db()
    with SessionLocal() as db:
        import_bundle(db, TEXTBOOK)
        db.commit()
    yield


@pytest.fixture
def client():
    return TestClient(app)


def test_check_rejects_empty_stem():
    assert "题干为空" in "；".join(id_svc.check_question_ready(
        {"stem": "   ", "q_type": "计算题", "knowledge_points": ["x"]}))


def test_check_rejects_placeholder_only_stem():
    """只剩占位符或标点的题面等于没有题面。"""
    for bad in ("[图]", "（  ）", "...", "＿＿＿"):
        problems = id_svc.check_question_ready(
            {"stem": bad, "q_type": "填空题", "knowledge_points": ["x"]})
        assert problems, f"{bad!r} 应被拒"


def test_check_accepts_short_real_stem():
    """真题目可以很短，不能设长度阈值误伤。"""
    ok = {"stem": "口算：2+3=", "q_type": "计算题", "knowledge_points": ["x"]}
    assert id_svc.check_question_ready(ok) == []


def test_check_rejects_missing_knowledge_points():
    problems = id_svc.check_question_ready(
        {"stem": "一道正常的题目", "q_type": "计算题", "knowledge_points": []})
    assert any("知识点" in p for p in problems)


def test_check_rejects_single_option_choice():
    problems = id_svc.check_question_ready(
        {"stem": "一道选择题", "q_type": "单选题",
         "knowledge_points": ["x"], "options": ["只有一个"]})
    assert any("选项" in p for p in problems)


def test_check_rejects_empty_image():
    problems = id_svc.check_question_ready(
        {"stem": "如图求解", "q_type": "解答题", "knowledge_points": ["x"],
         "images": [{"caption": "无路径"}]})
    assert any("题图" in p for p in problems)


def test_bad_questions_quarantined_not_stored(client):
    """缺陷题不入库，但要在队列里留下可补全的原始内容。"""
    r = client.post("/api/ingest/import", json=_bundle([
        {"stem": "正常题目：计算 $1+1$。", "q_type": "计算题", "difficulty": 2,
         "knowledge_points": ["三角形的概念"], "question_no": "1"},
        {"stem": "[图]", "q_type": "单选题", "difficulty": 2,
         "knowledge_points": ["三角形的概念"], "question_no": "2",
         "options": ["A", "B"]},
        {"stem": "选项不足的选择题", "q_type": "单选题", "difficulty": 2,
         "knowledge_points": ["三角形的概念"], "question_no": "4",
         "options": ["只有一个"]},
    ]))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["questions_new"] == 1
    assert body["questions_quarantined"] == 2

    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Question)) == 1
        assert db.scalar(select(func.count()).select_from(ReviewQueue)) == 2

    items = client.get("/api/answers/review?kind=bad_question").json()
    assert len(items) == 2
    for it in items:
        assert it["incoming"], "必须带原始候选内容"
        assert it["batch_id"], "必须带批次以便补全后入库"
        assert "未入库" in it["note"] and "待补全" in it["note"]


def test_accept_completed_question_creates_it(client):
    """补全后采纳，题目应真正入库。"""
    client.post("/api/ingest/import", json=_bundle([
        {"stem": "选项不足的选择题", "q_type": "单选题", "difficulty": 2,
         "knowledge_points": ["三角形的概念"], "question_no": "4",
         "options": ["只有一个"]},
    ]))
    item = client.get("/api/answers/review?kind=bad_question").json()[0]
    assert "选项" in item["note"]

    r = client.post(f"/api/answers/review/{item['id']}/resolve?action=accept",
                    json={"patch": {"options": ["A. 1", "B. 2", "C. 3", "D. 4"]}})
    assert r.status_code == 200, r.text
    qid = r.json()["question_id"]
    assert qid

    q = client.get(f"/api/questions/{qid}").json()
    assert q["options"] == ["A. 1", "B. 2", "C. 3", "D. 4"]
    assert q["question_no"] == "4"
    assert q["q_type"] == "单选题"
    assert client.get("/api/answers/review?kind=bad_question").json() == []


def test_accept_incomplete_still_rejected(client):
    """补全得不够时不能被采纳——否则「采纳」只是把坏数据搬进题库。"""
    client.post("/api/ingest/import", json=_bundle([
        {"stem": "选项不足的选择题", "q_type": "单选题", "difficulty": 2,
         "knowledge_points": ["三角形的概念"], "question_no": "4",
         "options": ["只有一个"]},
    ]))
    item = client.get("/api/answers/review?kind=bad_question").json()[0]

    r = client.post(f"/api/answers/review/{item['id']}/resolve?action=accept",
                    json={"patch": {"stem": "改了个题干但选项还是不够"}})
    assert r.status_code == 400
    assert "仍不满足入库条件" in r.json()["detail"]
    assert len(client.get("/api/answers/review?kind=bad_question").json()) == 1

    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Question)) == 0


def test_reject_discards_without_storing(client):
    """丢弃后不入库、队列清空。"""
    client.post("/api/ingest/import", json=_bundle([
        {"stem": "[图]", "q_type": "填空题", "difficulty": 2,
         "knowledge_points": ["三角形的概念"], "question_no": "2"},
    ]))
    item = client.get("/api/answers/review?kind=bad_question").json()[0]
    r = client.post(f"/api/answers/review/{item['id']}/resolve?action=reject")
    assert r.status_code == 200
    assert client.get("/api/answers/review?kind=bad_question").json() == []
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Question)) == 0


def test_all_quarantined_flags_batch(client):
    """整批全废时要给出明确提示，而不是静默成功。"""
    r = client.post("/api/ingest/import", json=_bundle([
        {"stem": "[图]", "q_type": "填空题", "difficulty": 2,
         "knowledge_points": ["三角形的概念"], "question_no": "1"},
    ]))
    body = r.json()
    assert body.get("all_quarantined") is True
    assert any("整批" in w for w in body["warnings"])

def test_adopt_path_image_uses_recorded_source_dir(client, tmp_path):
    """bad_question 采纳时必须能解析 `images[].path`（4.4）。

    CLI 拆解产物用 path 指向 bundle 同目录的题图；被隔离后 `source_dir`
    必须随 ReviewQueue 保存下来，否则采纳时 `_save_image(..., None)` 直接
    报错，只能整包重导。
    """
    img_dir = tmp_path / "figs"
    img_dir.mkdir()
    (img_dir / "fig.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 64)
    data = _bundle([{
        "stem": "[图]", "q_type": "解答题",
        "difficulty": 2, "knowledge_points": ["三角形的概念"],
        "question_no": "1", "images": [{"path": "fig.png"}],
    }])
    with SessionLocal() as db:
        import_bundle(db, data, source_dir=img_dir)
        db.commit()

    item = client.get("/api/answers/review?kind=bad_question").json()[0]
    r = client.post(
        f"/api/answers/review/{item['id']}/resolve?action=accept",
        json={"patch": {"stem": "如图，求阴影部分的面积。"}})
    assert r.status_code == 200, r.text
    qid = r.json()["question_id"]
    assert qid
    with SessionLocal() as db:
        q = db.get(Question, qid)
        assert q is not None
        assert q.images and q.images[0]["path"].endswith(".png"), q.images
